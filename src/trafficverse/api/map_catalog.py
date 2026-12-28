"""Validated built-in and imported map publication service."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from uuid import UUID, uuid4

import yaml
from pydantic import ValidationError

from trafficverse.api.models import GeneratedScenarioSummary, MapImportJob, MapSummary
from trafficverse.config.loader import load_map_manifest, validate_map_manifest
from trafficverse.config.models import MapManifest
from trafficverse.domain.enums import ErrorCode
from trafficverse.domain.errors import ConfigurationError, TrafficVerseError
from trafficverse.maps.compiler import SUMO_NOT_GENERATED, SUMO_NOT_RUN, OpenDriveMapCompiler
from trafficverse.maps.errors import MapCompileError, SumoPackageError
from trafficverse.maps.highway import HighwayScenario, load_highway_scenario
from trafficverse.maps.sumo_display import sumo_display_geojson
from trafficverse.maps.sumo_package import SumoScenarioPackage, load_sumo_package
from trafficverse.maps.validation import validate_compiled_bundle

_SUMO_DISPLAY_SCHEMA = "sumo-net/display-1.0"
_PREVIEW_ONLY = "OpenDRIVE preview only. SUMO assets have not been generated."
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _MapEntry:
    directory: Path
    highway: HighwayScenario | None = None
    manifest: MapManifest | None = None
    package: SumoScenarioPackage | None = None
    errors: tuple[str, ...] = ()
    config_path: Path | None = None
    generated_scenario: GeneratedScenarioSummary | None = None


def _validate_manifest(path: Path) -> MapManifest:
    manifest = load_map_manifest(path)
    return validate_map_manifest(
        path,
        expected_carla_version=manifest.carla_version,
        expected_network_schema_version=manifest.network_schema_version,
    )


def _is_preview(manifest: MapManifest) -> bool:
    return (
        manifest.sumo_version == SUMO_NOT_GENERATED
        or manifest.sumo_generation_command == SUMO_NOT_RUN
    )


def _compile_preview(job_root: Path, map_id: str, payload: bytes) -> _MapEntry:
    """Keep staging I/O, compilation and cross-file validation off the API loop."""
    source = job_root / "staging" / "source.xodr"
    output = job_root / "staging" / "compiled"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(payload)
    result = OpenDriveMapCompiler().compile(
        source,
        output,
        map_id=map_id,
        source_repository="local-upload",
        source_ref=f"sha256:{hashlib.sha256(payload).hexdigest()}",
    )
    manifest = _validate_manifest(result.manifest_path)
    network = validate_compiled_bundle(output)
    if manifest.map_id != map_id or network.map_id != map_id:
        raise MapCompileError("compiled map identifiers do not match the import job")
    published = job_root / "published"
    output.rename(published)
    return _MapEntry(directory=published, manifest=manifest)


class MapCatalog:
    def __init__(
        self,
        built_in_directories: tuple[Path, ...],
        *,
        artifact_root: Path,
        package_root: Path | None = None,
        default_duration_ms: int | None = None,
        highway_network: Callable[[HighwayScenario], dict[str, object]] | None = None,
        maximum_upload_bytes: int = 20 * 1024 * 1024,
    ) -> None:
        if maximum_upload_bytes <= 0:
            raise ValueError("maximum map upload size must be positive")
        self._highway_network = highway_network
        self._default_duration_ms = default_duration_ms
        self._artifact_root = artifact_root
        self._maximum_upload_bytes = maximum_upload_bytes
        self._package_root = package_root.resolve() if package_root is not None else None
        self._registered_directories: set[Path] = set()
        self._entries: dict[str, _MapEntry] = {}
        self._jobs: dict[UUID, MapImportJob] = {}
        self._tasks: dict[UUID, asyncio.Task[None]] = {}
        for directory in built_in_directories:
            self._register_directory(directory, package_root=package_root or directory)
            self._registered_directories.add(directory.resolve())

    @property
    def maximum_upload_bytes(self) -> int:
        return self._maximum_upload_bytes

    def list_maps(self) -> tuple[MapSummary, ...]:
        self._discover_new_packages()
        summaries = []
        for map_id, entry in sorted(self._entries.items()):
            if entry.highway is not None:
                highway = entry.highway
                summaries.append(
                    MapSummary(
                        map_id=map_id,
                        kind="highway",
                        display_name=highway.display_name,
                        validated=True,
                        network_schema_version="highway/display-1.0",
                        manifest_available=False,
                        engine_step_ms=highway.config.step_ms,
                        engine_duration_ms=highway.config.duration_ms,
                        files=("highway.yaml",),
                    )
                )
                continue
            if entry.manifest is not None:
                manifest = _validate_manifest(entry.directory / "manifest.yaml")
                summaries.append(
                    MapSummary(
                        map_id=map_id,
                        kind="core_run",
                        display_name=_PREVIEW_ONLY if _is_preview(manifest) else manifest.carla_map,
                        carla_map=manifest.carla_map,
                        carla_version=manifest.carla_version,
                        validated=manifest.validated,
                        network_schema_version=manifest.network_schema_version,
                        files=tuple(sorted(manifest.files)),
                    )
                )
                continue
            package = entry.package
            summaries.append(
                MapSummary(
                    map_id=map_id,
                    kind="sumo",
                    display_name=package.display_name if package is not None else map_id,
                    validated=package is not None and not entry.errors,
                    network_schema_version=_SUMO_DISPLAY_SCHEMA,
                    manifest_available=False,
                    sumo_config_file=(package.config_path.name if package is not None else None),
                    sumo_step_ms=package.step_ms if package is not None else None,
                    engine_step_ms=package.step_ms if package is not None else None,
                    engine_duration_ms=(
                        package.duration_ms or self._default_duration_ms
                        if package is not None
                        else None
                    ),
                    sumo_begin_time_ms=package.begin_time_ms if package is not None else 0,
                    sumo_end_time_ms=package.end_time_ms if package is not None else None,
                    files=(
                        package.files
                        if package is not None
                        else ((entry.config_path.name,) if entry.config_path is not None else ())
                    ),
                    validation_errors=entry.errors,
                    generated_scenario=entry.generated_scenario,
                )
            )
        return tuple(summaries)

    def _discover_new_packages(self) -> None:
        """Discover published native packages without rebuilding existing catalog entries."""
        root = self._package_root
        if root is None or not root.is_dir():
            return
        for directory in sorted(root.iterdir()):
            if directory.name.startswith(".") or not directory.is_dir():
                continue
            resolved = directory.resolve()
            if not resolved.is_relative_to(root) or resolved in self._registered_directories:
                continue
            # Core manifest assets retain their startup validation path. Empty/staging
            # directories are not registered, so later completed publication is discoverable.
            if (directory / "manifest.yaml").is_file() or not (
                any(directory.glob("*.sumocfg")) or (directory / "highway.yaml").is_file()
            ):
                continue
            self._register_directory(directory, package_root=root)
            self._registered_directories.add(resolved)

    def manifest(self, map_id: str) -> MapManifest:
        entry = self._require_entry(map_id)
        if entry.manifest is None:
            raise TrafficVerseError(
                ErrorCode.MAP_ASSET_INVALID,
                "native SUMO packages do not use a Town04 map manifest",
            )
        return _validate_manifest(entry.directory / "manifest.yaml")

    def directory(self, map_id: str) -> Path:
        return self._require_entry(map_id).directory

    def sumo_package(self, map_id: str) -> SumoScenarioPackage | None:
        entry = self._require_entry(map_id)
        if entry.manifest is not None and _is_preview(entry.manifest):
            raise TrafficVerseError(ErrorCode.MAP_ASSET_INVALID, _PREVIEW_ONLY)
        if entry.errors:
            raise TrafficVerseError(
                ErrorCode.MAP_ASSET_INVALID,
                "SUMO scenario package is not runnable",
                details={"configuration": "; ".join(entry.errors)},
            )
        return entry.package

    def highway_package(self, map_id: str) -> HighwayScenario | None:
        return self._require_entry(map_id).highway

    def network_geojson(self, map_id: str) -> dict[str, object]:
        entry = self._require_entry(map_id)
        if entry.errors:
            raise TrafficVerseError(
                ErrorCode.MAP_ASSET_INVALID,
                "SUMO scenario package is not renderable",
                details={"configuration": "; ".join(entry.errors)},
            )
        if entry.highway is not None:
            if self._highway_network is None:
                raise TrafficVerseError(
                    ErrorCode.COMPONENT_UNAVAILABLE,
                    "HighwayEnv preview is unavailable; install the highway extra",
                )
            return self._highway_network(entry.highway)
        if entry.package is not None:
            return sumo_display_geojson(entry.package.network_path)
        payload = json.loads((entry.directory / "network.geojson").read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise TrafficVerseError(ErrorCode.MAP_ASSET_INVALID, "network GeoJSON is invalid")
        return payload

    async def import_opendrive(self, payload: bytes) -> MapImportJob:
        if not payload:
            raise TrafficVerseError(ErrorCode.MAP_ASSET_INVALID, "OpenDRIVE upload is empty")
        if len(payload) > self._maximum_upload_bytes:
            raise TrafficVerseError(
                ErrorCode.MAP_ASSET_INVALID,
                "OpenDRIVE upload exceeds the configured size limit",
            )
        job_id = uuid4()
        job = MapImportJob(job_id=job_id, status="PENDING")
        self._jobs[job_id] = job
        task = asyncio.create_task(self._compile(job_id, payload))
        self._tasks[job_id] = task
        task.add_done_callback(partial(self._finish_import, job_id))
        return job

    def import_job(self, job_id: UUID) -> MapImportJob:
        job = self._jobs.get(job_id)
        if job is None:
            raise TrafficVerseError(
                ErrorCode.RESOURCE_NOT_FOUND,
                f"map import job does not exist: {job_id}",
            )
        return job

    async def wait_for_job(self, job_id: UUID) -> MapImportJob:
        task = self._tasks.get(job_id)
        if task is not None:
            # A caller timing out must not cancel an import shared by other callers.
            await asyncio.wait((task,))
        return self.import_job(job_id)

    async def close(self) -> None:
        if self._tasks:
            await asyncio.gather(*self._tasks.values(), return_exceptions=True)

    async def _compile(self, job_id: UUID, payload: bytes) -> None:
        self._jobs[job_id] = self._jobs[job_id].model_copy(update={"status": "RUNNING"})
        map_id = f"imported-{job_id}"
        entry = await asyncio.to_thread(
            _compile_preview, self._artifact_root / str(job_id), map_id, payload
        )
        self._register_entry(map_id, entry)
        self._jobs[job_id] = MapImportJob(job_id=job_id, status="SUCCEEDED", map_id=map_id)

    def _finish_import(self, job_id: UUID, task: asyncio.Task[None]) -> None:
        """Consume every outcome, including cancellation before the coroutine starts."""
        self._tasks.pop(job_id, None)
        try:
            task.result()
            return
        except asyncio.CancelledError:
            code, reason = ErrorCode.COMPONENT_UNAVAILABLE, "map import was cancelled"
        except ConfigurationError:
            code, reason = ErrorCode.MAP_ASSET_INVALID, "compiled map manifest validation failed"
        except (ValueError, yaml.YAMLError) as error:
            code, reason = ErrorCode.MAP_ASSET_INVALID, str(error)
        except Exception:
            _LOGGER.exception(
                "map.import_failed",
                extra={
                    "component": "map_catalog",
                    "event": "map.import_failed",
                    "job_id": str(job_id),
                },
            )
            code, reason = ErrorCode.COMPONENT_UNAVAILABLE, "map import worker failed"
        self._jobs[job_id] = MapImportJob(
            job_id=job_id, status="FAILED", error_code=code.value, errors=(reason,)
        )

    def _register_directory(self, directory: Path, *, package_root: Path) -> None:
        highway_path = directory / "highway.yaml"
        if highway_path.is_file():
            if not highway_path.resolve().is_relative_to(package_root.resolve()):
                raise ValueError("HighwayEnv configuration must remain within the map root")
            highway = load_highway_scenario(highway_path)
            if highway.map_id in self._entries:
                raise ValueError("duplicate HighwayEnv scenario ID")
            self._entries[highway.map_id] = _MapEntry(directory=directory, highway=highway)
            return
        manifest_path = directory / "manifest.yaml"
        if manifest_path.is_file():
            manifest = _validate_manifest(manifest_path)
            self._register_entry(manifest.map_id, _MapEntry(directory=directory, manifest=manifest))
            return
        config_paths = tuple(sorted(directory.glob("*.sumocfg")))
        multiple = len(config_paths) > 1
        for config_path in config_paths:
            map_id = (
                f"{directory.name}-{config_path.name.removesuffix('.sumocfg')}"
                if multiple
                else directory.name
            )
            try:
                package = load_sumo_package(
                    config_path,
                    allowed_root=package_root,
                    package_id=map_id,
                )
                generated_scenario = self._generated_scenario(directory)
                entry = _MapEntry(
                    directory=directory,
                    package=package,
                    config_path=config_path,
                    generated_scenario=generated_scenario,
                )
            except (SumoPackageError, OSError, ValueError) as error:
                entry = _MapEntry(
                    directory=directory,
                    errors=(str(error),),
                    config_path=config_path,
                )
            self._register_entry(map_id, entry)

    @staticmethod
    def _generated_scenario(directory: Path) -> GeneratedScenarioSummary | None:
        """Read optional draft parameters from the package's selected manifest only."""
        manifest_path = next(iter(sorted(directory.glob("*.manifest.json"))), None)
        if manifest_path is None:
            return None
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        spec = payload.get("spec") if isinstance(payload, dict) else None
        if not isinstance(spec, dict) or not {"trafficforge", "nl2map"}.intersection(spec):
            return None
        try:
            # Read legacy packages without rewriting their immutable manifest or map ID.
            metadata = spec["trafficforge"] if "trafficforge" in spec else spec["nl2map"]
            return GeneratedScenarioSummary.model_validate(metadata)
        except ValidationError as error:
            details = "; ".join(
                f"{'.'.join(map(str, item['loc']))}: {item['msg']}"
                for item in error.errors(include_input=False, include_url=False)
            )
            raise SumoPackageError(f"invalid TrafficForge scenario metadata: {details}") from error

    def _register_entry(self, map_id: str, entry: _MapEntry) -> None:
        if map_id in self._entries:
            raise ValueError(f"duplicate map or SUMO package id: {map_id}")
        self._entries[map_id] = entry

    def _require_entry(self, map_id: str) -> _MapEntry:
        entry = self._entries.get(map_id)
        if entry is None:
            raise TrafficVerseError(
                ErrorCode.RESOURCE_NOT_FOUND,
                f"map does not exist: {map_id}",
            )
        return entry
