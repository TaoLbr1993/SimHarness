"""Read only motion and collision fields from a verified simulation recording."""

from __future__ import annotations

from collections.abc import Iterator
from math import isfinite
from pathlib import Path
from uuid import UUID

from trafficverse.adapters.persistence.history_files import formal_run, metadata
from trafficverse.adapters.persistence.replay_stream import DeltaCursor, Row, integer, replay_rows
from trafficverse.domain.enums import ErrorCode
from trafficverse.domain.errors import TrafficVerseError
from trafficverse.domain.models.replay_moments import Motion, MotionDelta, MotionTrace

_INDEX = ("experiment_id", "simulation_time_ms", "sequence")
_FRAMES = (*_INDEX, "is_snapshot", "collision_vehicle_ids")
_VEHICLES = (*_INDEX, "record_kind", "vehicle_id", "speed_mps", "acceleration_mps2")


def _identifier(value: object) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 200:
        raise ValueError("invalid replay ID")
    return value


def _value(value: object) -> float:
    if not isinstance(value, (int, float)) or not isfinite(value):
        raise ValueError("invalid replay motion")
    return float(value)


def _delta(
    frame: Row,
    rows: Iterator[Row],
    experiment: str,
    selected: str | None,
) -> MotionDelta:
    now = integer(frame, "simulation_time_ms")
    snapshot = frame["is_snapshot"]
    if not isinstance(snapshot, bool) or frame["experiment_id"] != experiment:
        raise ValueError("incorrect replay scope")
    changes: list[Motion] = []
    removed: list[str] = []
    seen: set[str] = set()
    for row in rows:
        if row["experiment_id"] != experiment or integer(row, "simulation_time_ms") != now:
            raise ValueError("incorrect vehicle scope")
        identifier = _identifier(row["vehicle_id"])
        if selected is not None and identifier != selected:
            continue
        if identifier in seen:
            raise ValueError("duplicate vehicle")
        seen.add(identifier)
        if row["record_kind"] == "REMOVE":
            removed.append(identifier)
            continue
        if row["record_kind"] not in ("UPSERT", "SNAPSHOT"):
            raise ValueError("unknown replay delta")
        speed = _value(row["speed_mps"])
        if speed < 0:
            raise ValueError("invalid speed")
        changes.append(Motion(identifier, speed, _value(row["acceleration_mps2"])))
    raw = frame.get("collision_vehicle_ids")
    collisions = None
    if isinstance(raw, list):
        collisions = tuple(
            _identifier(item) for item in raw if selected is None or item == selected
        )
    return MotionDelta(
        integer(frame, "sequence"), now, snapshot, tuple(changes), tuple(removed), collisions
    )


def _frames(
    directory: Path,
    experiment_id: UUID,
    selected: str | None,
    expected: int | None,
) -> Iterator[MotionDelta]:
    with (
        replay_rows(directory / "frames.parquet", columns=_FRAMES, frames=True) as (_, frames),
        replay_rows(directory / "vehicle_states.parquet", columns=_VEHICLES) as (_, vehicles),
    ):
        cursor = DeltaCursor(vehicles)
        last_time = -1
        count = 0
        experiment = str(experiment_id)
        for frame in frames:
            if integer(frame, "simulation_time_ms") <= last_time:
                raise ValueError("out-of-order replay time")
            if not count and not frame["is_snapshot"]:
                raise ValueError("missing initial snapshot")
            last_time = integer(frame, "simulation_time_ms")
            count += 1
            yield _delta(frame, cursor.at(integer(frame, "sequence")), experiment, selected)
        if not cursor.complete() or (expected is not None and count != expected):
            raise ValueError("incomplete replay")


class FileReplayMomentStore:
    """No separate index. Each invocation streams only the requested recording."""

    def __init__(self, simulations_root: Path) -> None:
        self._root = simulations_root.resolve()

    def trace(self, run_id: str, workspace_id: UUID, vehicle_id: str | None) -> MotionTrace:
        try:
            run, experiment = formal_run(self._root, run_id, workspace_id)
            directory = run / "replay"
            if experiment is None or directory.resolve() != directory or directory.is_symlink():
                raise ValueError("incomplete scope")
            manifest = metadata(directory, "manifest.json")
            if (
                manifest.get("schema_version") != "1.0"
                or manifest.get("format") != "snapshot-delta-parquet"
                or manifest.get("complete") is not True
            ):
                raise ValueError("incomplete recording")
            for name in (
                "frames.parquet",
                "vehicle_states.parquet",
                "traffic_light_states.parquet",
            ):
                path = directory / name
                if path.is_symlink() or not path.is_file() or path.resolve() != path:
                    raise ValueError("unavailable recording")
            expected = integer(manifest, "frame_count") if "frame_count" in manifest else None
            interval = (
                integer(manifest, "sample_interval_ms") if "sample_interval_ms" in manifest else 0
            )
        except (OSError, ValueError, RecursionError, OverflowError):
            raise TrafficVerseError(
                ErrorCode.RESOURCE_NOT_FOUND, "Replay recording unavailable"
            ) from None
        return MotionTrace(
            experiment, interval, _frames(directory, experiment, vehicle_id, expected)
        )
