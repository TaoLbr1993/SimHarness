"""Composition roots for the database-free Core Run and later product adapters."""

from __future__ import annotations

import importlib.util
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import FastAPI

from trafficverse.adapters.carla import CarlaAdapter
from trafficverse.adapters.highway_env.adapter import HighwayTrafficEngineAdapter
from trafficverse.adapters.messaging import FrameBroker, ParquetReplayDataLogger
from trafficverse.adapters.persistence import (
    FileSimulationHistoryStore,
    FileWorkspaceRepository,
    InMemoryExperimentRepository,
    InMemoryWorkspaceRepository,
    RunMetadataExperimentRepository,
)
from trafficverse.adapters.persistence.decision_archive import FileDecisionArchiveStore
from trafficverse.adapters.persistence.lab_store import FileLabStore, lab_directory
from trafficverse.adapters.persistence.replay_moments import FileReplayMomentStore
from trafficverse.adapters.sumo import SumoTrafficEngineAdapter
from trafficverse.agent_harness.sessions import AgentSessionService
from trafficverse.api import ApiDependencies, RuntimeDirectory, create_app
from trafficverse.api.command_bus import ExperimentCommandBus
from trafficverse.api.lab_page import LabPage
from trafficverse.api.map_catalog import MapCatalog
from trafficverse.api.models import ReadinessComponent
from trafficverse.application.decision_archive import DecisionArchiveService
from trafficverse.application.experiment_registry import ExperimentRegistry
from trafficverse.application.lab_service import StrategyLab
from trafficverse.application.replay_moments import ReplayMomentService
from trafficverse.application.simulation_configuration_service import (
    SimulationConfigurationService,
)
from trafficverse.application.simulation_history_service import SimulationHistoryService
from trafficverse.application.simulation_manager import SimulationManager
from trafficverse.application.simulation_runner import SimulationRunner
from trafficverse.application.workspace_service import WorkspaceService
from trafficverse.config.lab import load_lab_spec
from trafficverse.config.loader import load_scenario, validate_map_manifest
from trafficverse.config.models import MapManifest, ScenarioConfig
from trafficverse.controllers import controller_for_sumo_package
from trafficverse.domain.enums import (
    ComponentStatus,
    ExperimentStatus,
    RequirementMode,
    SimulationRunKind,
)
from trafficverse.domain.models import SimulationConfigurationDraft, SimulationRunInput
from trafficverse.domain.models.strategy_lab import LabSpec
from trafficverse.maps.engine_configuration import EngineConfigurationStore
from trafficverse.maps.highway import HighwayScenario, load_highway_scenario
from trafficverse.maps.sumo_display import sumo_display_geojson
from trafficverse.maps.sumo_package import (
    SumoScenarioPackage,
    load_sumo_package,
    stage_sumo_package,
)
from trafficverse.ports import (
    CarlaPort,
    DataLoggerPort,
    EventPublisherPort,
    ExperimentRepositoryPort,
    TrafficEnginePort,
)
from trafficverse.ports.strategy_lab import LabStepPort
from trafficverse.roi import CoordinateTransformer, RoiDefinition, RoiSynchronizer
from trafficverse.roi.signal_synchronizer import SignalSynchronizer


@dataclass(frozen=True, slots=True)
class AppContainer:
    """Explicit dependencies available to the application layer."""

    traffic: TrafficEnginePort
    carla: CarlaPort
    experiments: ExperimentRepositoryPort
    events: EventPublisherPort
    data_logger: DataLoggerPort


class CoreRuntimeFactory:
    """Constructs one fixed-scenario runtime per API experiment."""

    def __init__(
        self,
        scenario: ScenarioConfig,
        repository_root: Path,
        broker: FrameBroker,
        maps: MapCatalog,
        sumo_artifact_root: Path,
    ) -> None:
        self._scenario = _resolve_scenario_paths(scenario, repository_root)
        self._repository = InMemoryExperimentRepository()
        self._broker = broker
        self._maps = maps
        self._sumo_artifact_root = sumo_artifact_root
        self._registry = ExperimentRegistry(maximum_running=1)
        self._managers: dict[UUID, SimulationManager] = {}
        self._runners: dict[UUID, SimulationRunner] = {}
        self._carla_modes: dict[UUID, RequirementMode] = {}
        self._engine_names: dict[UUID, str] = {}

    async def create(
        self,
        experiment_id: UUID,
        scenario_id: UUID,
        map_id: str | None,
        run_input: SimulationRunInput | None,
    ) -> SimulationManager:
        del scenario_id
        await self._repository.create(experiment_id)
        run_directory = (
            run_input.directory
            if run_input is not None
            else self._sumo_artifact_root / str(experiment_id)
        )
        experiments: ExperimentRepositoryPort = (
            RunMetadataExperimentRepository(
                self._repository,
                experiment_id=experiment_id,
                run_directory=run_input.directory,
            )
            if run_input is not None
            else self._repository
        )
        selected_map_id = map_id or self._scenario.scenario.map_id
        highway = (
            load_highway_scenario(run_input.highway_config_path)
            if run_input is not None and run_input.highway_config_path is not None
            else None
            if run_input is not None
            else self._maps.highway_package(selected_map_id)
        )
        package = (
            None
            if highway is not None
            else (
                load_sumo_package(
                    run_input.sumo_config_path,
                    allowed_root=run_input.directory,
                    package_id=run_input.map_id,
                )
                if run_input is not None and run_input.sumo_config_path is not None
                else self._maps.sumo_package(selected_map_id)
            )
        )
        if highway is not None:
            if run_input is None:
                run_directory = self._sumo_artifact_root.parent / "highway" / str(experiment_id)
            scenario = self._scenario.model_copy(
                update={
                    "highway": highway.config,
                    "scenario": self._scenario.scenario.model_copy(
                        update={
                            "name": highway.display_name,
                            "map_id": highway.map_id,
                            "seed": highway.config.seed,
                        }
                    ),
                    "simulation": self._scenario.simulation.model_copy(
                        update={
                            "start_time_ms": 0,
                            "step_ms": highway.config.step_ms,
                            "duration_ms": highway.config.duration_ms,
                        }
                    ),
                    "carla": self._scenario.carla.model_copy(
                        update={"mode": RequirementMode.DISABLED}
                    ),
                }
            )
            # Revalidate the assembled scenario rather than bypass cross-field invariants.
            scenario = ScenarioConfig.model_validate(scenario.model_dump())
            run_directory.mkdir(parents=True, exist_ok=True)
            (run_directory / "highway.json").write_text(
                highway.model_dump_json(indent=2), encoding="utf-8"
            )
            manager = SimulationManager(
                scenario=scenario,
                carla_map_name="HIGHWAY_2D",
                controller=controller_for_sumo_package(highway.map_id),
                traffic=HighwayTrafficEngineAdapter(experiment_id),
                carla=CarlaAdapter(),
                experiments=experiments,
                data_logger=self._replay_logger(scenario, run_directory),
                frame_publisher=self._broker,
                registry=self._registry,
            )
        elif package is not None:
            scenario = self._scenario_for_sumo_package(
                package,
                experiment_id,
                run_input=run_input,
            )
            manager = SimulationManager(
                scenario=scenario,
                carla_map_name="SUMO_2D",
                traffic=SumoTrafficEngineAdapter(experiment_id),
                carla=CarlaAdapter(),
                experiments=experiments,
                data_logger=self._replay_logger(scenario, run_directory),
                controller=controller_for_sumo_package(package.package_id),
                frame_publisher=self._broker,
                registry=self._registry,
            )
        else:
            scenario, manifest, map_directory = self._scenario_for_map(selected_map_id)
            focus = scenario.roi.focus
            definition = RoiDefinition(
                radius_m=scenario.roi.radius_m,
                buffer_m=scenario.roi.buffer_m,
                max_actors=scenario.roi.max_actors,
                focus_x=focus.x if focus.mode == "fixed" else None,
                focus_y=focus.y if focus.mode == "fixed" else None,
                focus_vehicle_id=focus.vehicle_id if focus.mode == "follow_vehicle" else None,
            )
            manager = SimulationManager(
                scenario=scenario,
                carla_map_name=manifest.carla_map,
                traffic=SumoTrafficEngineAdapter(experiment_id),
                carla=CarlaAdapter(),
                experiments=experiments,
                data_logger=self._replay_logger(scenario, run_directory),
                roi_planner=RoiSynchronizer(
                    definition,
                    CoordinateTransformer.from_yaml(
                        map_directory / "registration.yaml",
                        max_error_m=manifest.max_registration_error_m,
                    ),
                    blueprint_id=scenario.carla.fallback_blueprints[0],
                ),
                signal_planner=SignalSynchronizer.from_assets(
                    Path(scenario.traffic.network),
                    Path(scenario.traffic.signals),
                    strict=manifest.strict_signal_mapping,
                ),
                frame_publisher=self._broker,
                registry=self._registry,
            )
        runner = SimulationRunner(manager)
        self._managers[experiment_id] = manager
        self._runners[experiment_id] = runner
        self._carla_modes[experiment_id] = scenario.carla.mode
        self._engine_names[experiment_id] = "highway" if highway is not None else "sumo"
        runner.start()
        return manager

    @staticmethod
    def _replay_logger(
        scenario: ScenarioConfig,
        run_directory: Path,
    ) -> ParquetReplayDataLogger:
        return ParquetReplayDataLogger(
            run_directory,
            trajectory_hz=scenario.logging.trajectory_hz,
            parquet_batch_rows=scenario.logging.parquet_batch_rows,
            snapshot_interval_ms=scenario.replay.snapshot_interval_ms,
        )

    def _scenario_for_sumo_package(
        self,
        package: SumoScenarioPackage,
        experiment_id: UUID,
        *,
        run_input: SimulationRunInput | None = None,
    ) -> ScenarioConfig:
        output_directory = (
            run_input.directory
            if run_input is not None
            else self._sumo_artifact_root / str(experiment_id)
        )
        if run_input is None:
            package_id = package.package_id
            staged_config = stage_sumo_package(package, output_directory / "package")
            package = load_sumo_package(
                staged_config,
                allowed_root=output_directory,
                package_id=package_id,
            )
        else:
            if run_input.sumo_config_path is None:
                raise ValueError("SUMO run input requires a SUMO configuration")
            staged_config = run_input.sumo_config_path
        duration_ms = package.duration_ms or self._scenario.simulation.duration_ms
        routes_path = package.route_paths[0] if package.route_paths else package.config_path
        signals_path = (
            package.additional_paths[0] if package.additional_paths else package.network_path
        )
        return self._scenario.model_copy(
            update={
                "scenario": self._scenario.scenario.model_copy(
                    update={"name": package.display_name, "map_id": package.package_id}
                ),
                "simulation": self._scenario.simulation.model_copy(
                    update={
                        "start_time_ms": package.begin_time_ms,
                        "step_ms": package.step_ms,
                        "duration_ms": duration_ms,
                    }
                ),
                "traffic": self._scenario.traffic.model_copy(
                    update={
                        "network": str(package.network_path),
                        "routes": str(routes_path),
                        "signals": str(signals_path),
                    }
                ),
                "sumo": self._scenario.sumo.model_copy(
                    update={
                        "launch_mode": "managed",
                        "step_ms": package.step_ms,
                        "begin_time_ms": package.begin_time_ms,
                        "config_file": str(staged_config),
                        "expected_version": None,
                        "output_directory": str(output_directory),
                        "freeze_collisions": package.package_id
                        in {
                            "mixed-automation-obstacle",
                            "mixed-automation-occasional-accident",
                        },
                    }
                ),
                "carla": self._scenario.carla.model_copy(update={"mode": RequirementMode.DISABLED}),
            }
        )

    def _scenario_for_map(self, map_id: str | None) -> tuple[ScenarioConfig, MapManifest, Path]:
        selected_map_id = map_id or self._scenario.scenario.map_id
        map_directory = self._maps.directory(selected_map_id)
        manifest = validate_map_manifest(
            map_directory / "manifest.yaml",
            expected_carla_version=self._scenario.carla.expected_version,
            expected_sumo_version=self._scenario.sumo.expected_version,
        )
        network = str(map_directory / "network.json")
        routes = str(map_directory / "routes.yaml")
        signals = str(map_directory / "signals.yaml")
        sumo_config_file = str(map_directory / "map.sumocfg")
        scenario = self._scenario.model_copy(
            update={
                "scenario": self._scenario.scenario.model_copy(update={"map_id": selected_map_id}),
                "traffic": self._scenario.traffic.model_copy(
                    update={"network": network, "routes": routes, "signals": signals}
                ),
                "map_registration": self._scenario.map_registration.model_copy(
                    update={"manifest": str(map_directory / "manifest.yaml")}
                ),
                "sumo": self._scenario.sumo.model_copy(update={"config_file": sumo_config_file}),
            }
        )
        return scenario, manifest, map_directory

    async def readiness(self) -> tuple[ReadinessComponent, ...]:
        selected_modes = tuple(self._carla_modes.values())
        carla_mode = (
            RequirementMode.DISABLED
            if selected_modes and all(mode is RequirementMode.DISABLED for mode in selected_modes)
            else self._scenario.carla.mode
        )
        carla_message: str | None
        if carla_mode is RequirementMode.DISABLED:
            carla_status = ComponentStatus.DISABLED
            carla_required = False
            carla_message = "CARLA disabled; global 2D mode is available"
        else:
            prepared = [
                manager
                for manager in self._managers.values()
                if manager.experiment_id is not None and not manager.carla_degraded
            ]
            carla_status = ComponentStatus.HEALTHY if prepared else ComponentStatus.DEGRADED
            carla_required = carla_mode is RequirementMode.REQUIRED
            carla_message = (
                None
                if prepared
                else "CARLA connection will be validated while preparing the experiment"
            )
        return (
            ReadinessComponent(
                component=(
                    "highway"
                    if self._engine_names and set(self._engine_names.values()) == {"highway"}
                    else "sumo"
                ),
                status=(
                    ComponentStatus.HEALTHY
                    if any(manager.experiment_id is not None for manager in self._managers.values())
                    else ComponentStatus.DEGRADED
                ),
                required=True,
                message="Traffic engine is validated while preparing the experiment",
            ),
            ReadinessComponent(
                component="carla",
                status=carla_status,
                required=carla_required,
                message=carla_message,
            ),
        )

    async def close(self) -> None:
        for runner in tuple(self._runners.values()):
            await runner.close()
        for manager in tuple(self._managers.values()):
            if manager.experiment_id is None:
                continue
            if await manager.get_status() is not ExperimentStatus.COMPLETED:
                await manager.stop("SERVER_SHUTDOWN")
        self._runners.clear()
        self._managers.clear()
        self._carla_modes.clear()
        self._engine_names.clear()


class LabRuntime:
    """Assemble a private run directory, manager and broker for each comparison arm."""

    def __init__(self, repository_root: Path, scenario: ScenarioConfig) -> None:
        self._root = repository_root
        self._scenario = _with_packaged_sumo(scenario)

    def _catalog(self, spec: LabSpec) -> MapCatalog:
        directory = self._root / "configs/maps" / spec.scene
        return MapCatalog(
            (directory,),
            package_root=directory,
            artifact_root=self._root / "artifacts/maps",
        )

    def network(self, spec: LabSpec) -> dict[str, object]:
        package = self._catalog(spec).sumo_package(spec.scene)
        if package is None:
            raise ValueError(f"unavailable comparison map: {spec.scene}")
        return sumo_display_geojson(package.network_path)

    @asynccontextmanager
    async def open(self, spec: LabSpec, experiment_id: UUID) -> AsyncIterator[LabStepPort]:
        async with lab_directory() as root:
            maps = self._catalog(spec)
            factory = CoreRuntimeFactory(
                self._scenario,
                self._root,
                FrameBroker(),
                maps,
                root / "sumo",
            )
            try:
                storage = EngineConfigurationStore(
                    highway_resolver=maps.highway_package,
                    highway_network=_highway_network,
                    package_resolver=maps.sumo_package,
                    configuration_root=root / "config",
                    simulation_artifact_root=root / "runs",
                    test_artifact_root=root / "tests",
                )
                draft = SimulationConfigurationDraft(
                    workspace_id=uuid4(),
                    scenario_id=uuid4(),
                    scene_name=spec.scene,
                    map_id=spec.scene,
                    duration_ms=spec.duration_ms,
                    engine=spec.engine,
                    automation_demands=(),
                )
                snapshot = storage.save(draft)
                run_input = storage.prepare_run(
                    snapshot.configuration_id,
                    SimulationRunKind.TEST,
                    draft.workspace_id,
                    draft.scenario_id,
                    spec.scene,
                )
                manager = await factory.create(
                    experiment_id, draft.scenario_id, spec.scene, run_input
                )
                manager.enable_external_stepping()
                await manager.prepare(experiment_id)
                await manager.start()
                yield manager
            finally:
                try:
                    await factory.close()
                finally:
                    await maps.close()


def _with_packaged_sumo(scenario: ScenarioConfig) -> ScenarioConfig:
    """Find the optional Python distribution without changing the server's process PATH."""
    if scenario.sumo.binary == "sumo" and shutil.which("sumo") is None:
        package = importlib.util.find_spec("sumo")
        if package and package.submodule_search_locations:
            for location in package.submodule_search_locations:
                binary = shutil.which("sumo", path=str(Path(location) / "bin"))
                if binary:
                    return scenario.model_copy(
                        update={
                            "sumo": scenario.sumo.model_copy(update={"binary": binary}),
                        }
                    )
    return scenario


def build_core_api(
    scenario_path: Path,
    *,
    repository_root: Path,
    carla_mode: RequirementMode | None = None,
    artifact_root: Path | None = None,
    sumo_artifact_root: Path | None = None,
    configuration_root: Path | None = None,
    simulation_artifact_root: Path | None = None,
    test_artifact_root: Path | None = None,
    workspace_catalog_path: Path | None = None,
    ephemeral_workspaces: bool = False,
) -> FastAPI:
    scenario = load_scenario(scenario_path)
    if carla_mode is not None:
        scenario = scenario.model_copy(
            update={"carla": scenario.carla.model_copy(update={"mode": carla_mode})}
        )
    resolved = _resolve_scenario_paths(scenario, repository_root)
    map_directory = Path(resolved.map_registration.manifest).parent
    maps_root = repository_root / "configs/maps"
    built_in_directories = tuple(
        sorted(
            (
                directory
                for directory in maps_root.iterdir()
                if directory.is_dir() and not directory.name.startswith(".")
            ),
            key=lambda path: path.name,
        )
    )
    if map_directory not in built_in_directories:
        built_in_directories = (*built_in_directories, map_directory)
    broker = FrameBroker()
    maps = MapCatalog(
        built_in_directories,
        artifact_root=artifact_root or repository_root / "artifacts/maps",
        package_root=maps_root,
        default_duration_ms=resolved.simulation.duration_ms,
        highway_network=_highway_network,
    )
    factory = CoreRuntimeFactory(
        resolved,
        repository_root,
        broker,
        maps,
        sumo_artifact_root=sumo_artifact_root or repository_root / "artifacts/sumo",
    )
    configuration_storage = EngineConfigurationStore(
        highway_resolver=maps.highway_package,
        highway_network=_highway_network,
        package_resolver=maps.sumo_package,
        configuration_root=configuration_root or repository_root / "configs/configs",
        simulation_artifact_root=(
            simulation_artifact_root or repository_root / "artifacts/simulations"
        ),
        test_artifact_root=test_artifact_root or repository_root / "artifacts/tests",
    )
    runtimes = RuntimeDirectory(factory.create)
    lab_config = repository_root / "configs/lab.yaml"
    artifacts = (simulation_artifact_root or repository_root / "artifacts/simulations").parent
    dependencies = ApiDependencies(
        runtimes=runtimes,
        maps=maps,
        commands=ExperimentCommandBus(runtimes),
        broker=broker,
        readiness=factory.readiness,
        workspaces=WorkspaceService(
            InMemoryWorkspaceRepository()
            if ephemeral_workspaces
            else FileWorkspaceRepository(
                workspace_catalog_path
                or (
                    (simulation_artifact_root or repository_root / "artifacts/simulations").parent
                    / "workspaces/catalog.json"
                )
            )
        ),
        configurations=SimulationConfigurationService(configuration_storage),
        histories=SimulationHistoryService(
            FileSimulationHistoryStore(
                simulation_artifact_root or repository_root / "artifacts/simulations"
            )
        ),
        shutdown=factory.close,
        replay_moments=ReplayMomentService(
            FileReplayMomentStore(
                simulation_artifact_root or repository_root / "artifacts/simulations"
            )
        ),
        decision_archive=DecisionArchiveService(
            FileDecisionArchiveStore(
                simulation_artifact_root or repository_root / "artifacts/simulations",
                artifacts / "agent-sessions",
            )
        ),
        lab=StrategyLab(
            load_lab_spec(lab_config),
            LabRuntime(repository_root, resolved),
            FileLabStore(artifacts / "lab"),
            LabPage(repository_root / "ui/web/lab"),
        )
        if lab_config.is_file()
        else None,
        agent_sessions=AgentSessionService(
            runtimes,
            history_root=(
                simulation_artifact_root.parent
                if simulation_artifact_root
                else repository_root / "artifacts"
            )
            / "agent-sessions",
        ),
    )
    return create_app(dependencies)


def _resolve_scenario_paths(scenario: ScenarioConfig, repository_root: Path) -> ScenarioConfig:
    def resolved(value: str) -> str:
        path = Path(value)
        return str(path if path.is_absolute() else repository_root / path)

    network = resolved(scenario.traffic.network)
    routes = resolved(scenario.traffic.routes)
    signals = resolved(scenario.traffic.signals)
    sumo_config_file = resolved(scenario.sumo.config_file)
    return scenario.model_copy(
        update={
            "traffic": scenario.traffic.model_copy(
                update={"network": network, "routes": routes, "signals": signals}
            ),
            "map_registration": scenario.map_registration.model_copy(
                update={"manifest": resolved(scenario.map_registration.manifest)}
            ),
            "sumo": scenario.sumo.model_copy(update={"config_file": sumo_config_file}),
        }
    )


def _highway_network(package: HighwayScenario) -> dict[str, object]:
    adapter = HighwayTrafficEngineAdapter(uuid4())
    try:
        adapter.load(package.config)
        return adapter.network_geojson()
    finally:
        adapter.close()
