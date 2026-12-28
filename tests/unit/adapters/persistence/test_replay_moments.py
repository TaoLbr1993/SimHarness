"""Use the production replay logger to exercise sparse snapshots and bounded scans."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from uuid import UUID

import pyarrow.parquet as pq  # type: ignore[import-untyped]
import pytest

from trafficverse.adapters.messaging import ParquetReplayDataLogger
from trafficverse.adapters.persistence import FileSimulationHistoryStore
from trafficverse.adapters.persistence.replay_moments import FileReplayMomentStore
from trafficverse.application.replay_moments import ReplayMomentService
from trafficverse.domain.enums import AutomationLevel, ErrorCode, VehicleAction
from trafficverse.domain.errors import TrafficVerseError
from trafficverse.domain.models import (
    SimulationFrame,
    TrafficLightState,
    TrafficSnapshot,
    Vector3,
    VehicleState,
)
from trafficverse.domain.models.replay_moments import MomentQuery, ReplayMoments

RUN = "2026-11-24-11-00-15"
WORKSPACE = UUID(int=1098)
EXPERIMENT = UUID(int=1099)


def _car(i: int, identifier: str, speed: float, acceleration: float) -> VehicleState:
    return VehicleState(
        experiment_id=EXPERIMENT,
        vehicle_id=identifier,
        simulation_time_ms=i * 100,
        sequence=i * 2,
        automation_level=AutomationLevel.HUMAN,
        position=Vector3(x=7, y=12),
        speed_mps=speed,
        acceleration_mps2=acceleration,
        heading_rad=0,
        lane_id="west_0",
        controller_id="sumo",
        action=VehicleAction.KEEP_LANE,
        risk_score=0,
    )


def _write_run(root: Path, count: int = 21, skipped: tuple[int, ...] = ()) -> Path:
    directory = root / RUN
    directory.mkdir()
    (directory / "run.json").write_text(
        json.dumps(
            {
                "run_id": RUN,
                "experiment_id": str(EXPERIMENT),
                "run_kind": "simulation",
            }
        ),
        encoding="utf-8",
    )
    (directory / "configuration.json").write_text(
        json.dumps({"workspace_id": str(WORKSPACE)}), encoding="utf-8"
    )
    logger = ParquetReplayDataLogger(
        directory, trajectory_hz=10, parquet_batch_rows=13, snapshot_interval_ms=500
    )

    async def write() -> None:
        for i in range(1, count + 1):
            if i in skipped:
                continue
            braking = -5 if i == 6 else -3 if i % 20 in (4, 5, 6) else 0
            cars = [_car(i, "bus", 6, braking), _car(i, "parked", 0.3, 0)]
            if i != 10:
                cars.append(_car(i, "taxi", 0, 0))
            if i == 11:
                cars.append(_car(i, "single", 5, -12))
            await logger.record_frame(
                SimulationFrame(
                    traffic=TrafficSnapshot(
                        experiment_id=EXPERIMENT,
                        simulation_time_ms=i * 100,
                        sequence=i * 2,
                        vehicles=tuple(cars),
                        traffic_lights=(
                            TrafficLightState(
                                signal_id="S",
                                simulation_time_ms=i * 100,
                                phase="r" if i <= 5 else "G",
                                remaining_ms=10,
                            ),
                        )
                        if i < 13
                        else (),
                        collision_vehicle_ids=()
                        if i < 6
                        else ("bus",)
                        if i < 9
                        else ("bus", "taxi"),
                    )
                )
            )
        await logger.flush()

    asyncio.run(write())
    return directory


def _moments(root: Path, **options: object) -> ReplayMoments:
    service = ReplayMomentService(FileReplayMomentStore(root))
    query = MomentQuery.model_validate({"workspace_id": WORKSPACE, **options})
    return asyncio.run(service.moments(RUN, query))


def test_persistent_conditions_across_snapshots_and_sparse_updates_are_merged(
    tmp_path: Path,
) -> None:
    _write_run(tmp_path)
    report = _moments(tmp_path)
    assert report.frames == 21 and report.collision_data
    assert (report.brakes, report.stops, report.collisions) == (1, 2, 2)
    (brake,) = [item for item in report.items if item.kind == "brake"]
    assert (brake.start_ms, brake.end_ms, brake.simulation_time_ms) == (400, 600, 600)
    assert brake.sequence == 12 and brake.acceleration_mps2 == -5
    stops = sorted(
        (item.vehicle_id, item.start_ms, item.end_ms)
        for item in report.items
        if item.kind == "stop"
    )
    assert stops == [("parked", 100, 2100), ("taxi", 1100, 2100)]
    collisions = sorted(
        (item.vehicle_id, item.simulation_time_ms)
        for item in report.items
        if item.kind == "collision"
    )
    assert collisions == [("bus", 600), ("taxi", 900)]
    filtered = _moments(tmp_path, vehicle_id="bus")
    assert len(filtered.items) == 2 and all(i.vehicle_id == "bus" for i in filtered.items)
    assert not _moments(tmp_path, vehicle_id="never-seen").items
    assert _moments(tmp_path, brake_mps2=3.1, stop_mps=0.1).brakes == 0
    assert _moments(tmp_path, brake_ms=201, stop_ms=1001).stops == 1
    assert len(_moments(tmp_path, limit=1).items) == 3


def test_long_replay_seeks_from_last_snapshot_and_never_uses_full_table(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_run(tmp_path, count=1200)
    monkeypatch.setattr(pq, "read_table", lambda *a, **k: pytest.fail("whole table"))
    report = _moments(tmp_path, limit=3)
    assert report.frames == 1200 and report.brakes == 60
    assert len([r for r in report.items if r.kind == "brake"]) == 3
    store = FileSimulationHistoryStore(tmp_path)
    for when in (119_800, 600, 150, 1000, 1300, 119_800, 119_801):
        page = store.get_replay(RUN, from_time_ms=when, limit=2)
        i = (when + 99) // 100
        assert [f.sequence for f in page.frames] == [i * 2, (i + 1) * 2]
        assert page.next_time_ms == ((i + 2) * 100 if i + 2 <= 1200 else None)
        frame = page.frames[0]
        cars = {v.vehicle_id: v for v in frame.vehicles}
        assert cars["parked"].speed_mps == 0.3 and ("taxi" in cars) == (i != 10)
        assert bool(frame.traffic_lights) == (i < 13)
        if i < 13:
            assert frame.traffic_lights[0].phase == ("G" if i > 5 else "r")
    assert not store.get_replay(RUN, from_time_ms=999_999, limit=1).frames


def test_missing_samples_break_continuous_events_even_at_snapshot_boundary(tmp_path: Path) -> None:
    _write_run(tmp_path, skipped=(5,))
    report = _moments(tmp_path)
    assert report.frames == 20 and report.brakes == 0
    parked = next(item for item in report.items if item.vehicle_id == "parked")
    assert (parked.start_ms, parked.end_ms) == (600, 2100)


def test_damaged_highway_replay_does_not_hide_other_saved_results(tmp_path: Path) -> None:
    _write_run(tmp_path)
    damaged = tmp_path / "2026-11-24-11-00-16"
    (damaged / "replay").mkdir(parents=True)
    (damaged / "configuration.json").write_text('{"engine":"highway"}', encoding="utf-8")
    (damaged / "run.json").write_text("{}", encoding="utf-8")
    (damaged / "replay/frames.parquet").write_bytes(b"truncated")
    store = FileSimulationHistoryStore(tmp_path)
    summaries = {item.run_id: item for item in store.list_runs()}
    assert summaries[RUN].replay_available
    assert not summaries[damaged.name].replay_available
    assert summaries[damaged.name].status_reason is not None


def test_old_frames_without_collision_field_do_not_infer_crashes(tmp_path: Path) -> None:
    directory = _write_run(tmp_path)
    frames = directory / "replay/frames.parquet"
    old = pq.read_table(frames).drop_columns(["collision_vehicle_ids"])
    pq.write_table(old, frames, write_statistics=False)
    report = _moments(tmp_path)
    assert not report.collision_data and report.collisions == 0
    assert report.brakes == 1 and report.stops == 2
    page = FileSimulationHistoryStore(tmp_path).get_replay(RUN, from_time_ms=600, limit=1)
    assert page.frames[0].collision_vehicle_ids == ()


def test_invalid_or_mismatched_metadata_is_rejected_without_disclosing_files(
    tmp_path: Path,
) -> None:
    directory = _write_run(tmp_path)
    with pytest.raises(TrafficVerseError) as err:
        _moments(tmp_path, workspace_id=UUID(int=0))
    assert err.value.code == ErrorCode.RESOURCE_NOT_FOUND
    (directory / "run.json").write_text(
        json.dumps({"experiment_id": str(UUID(int=4))}), encoding="utf8"
    )
    with pytest.raises(TrafficVerseError) as err:
        _moments(tmp_path)
    assert str(tmp_path) not in str(err.value)
    (directory / "replay/manifest.json").write_text("{}", encoding="utf-8")
    with pytest.raises(TrafficVerseError):
        _moments(tmp_path)
