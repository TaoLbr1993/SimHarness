"""Check typed moment discovery and a direct seek through the existing replay API."""

import asyncio
import json
from pathlib import Path
from uuid import UUID

from fastapi.testclient import TestClient
from ui.models.replay import ReplayWindow
from ui.models.replay_moments import ReplayMoments

from trafficverse.adapters.messaging import ParquetReplayDataLogger
from trafficverse.bootstrap import build_core_api
from trafficverse.domain.models import SimulationFrame, TrafficSnapshot

ROOT = Path(__file__).resolve().parents[3]
RUN = "2026-11-12-19-45-08"
WORKSPACE = UUID(int=210)
EXPERIMENT = UUID(int=211)


def _client(root: Path) -> TestClient:
    directory = root / "simulations" / RUN
    directory.mkdir(parents=True)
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
        directory, trajectory_hz=20, parquet_batch_rows=3, snapshot_interval_ms=500
    )

    async def record() -> None:
        for i in range(1, 11):
            await logger.record_frame(
                SimulationFrame(
                    traffic=TrafficSnapshot(
                        experiment_id=EXPERIMENT,
                        simulation_time_ms=i * 50,
                        sequence=i,
                        vehicles=(),
                        traffic_lights=(),
                        collision_vehicle_ids=("car+A",) if i >= 6 else (),
                    )
                )
            )
        await logger.flush()

    asyncio.run(record())
    return TestClient(
        build_core_api(
            ROOT / "configs/scenarios/core-run-town04.yaml",
            repository_root=ROOT,
            artifact_root=root / "maps",
            sumo_artifact_root=root / "sumo",
            configuration_root=root / "config",
            simulation_artifact_root=root / "simulations",
            test_artifact_root=root / "tests",
            ephemeral_workspaces=True,
        )
    )


def test_moments_are_scoped_bounded_and_match_reconstructed_frames(tmp_path: Path) -> None:
    prefix = f"/api/v1/simulations/{RUN}"
    url = f"{prefix}/moments"
    params = {"workspace_id": str(WORKSPACE), "vehicle_id": "car+A"}
    with _client(tmp_path) as client:
        response = client.get(url, params=params)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        report = ReplayMoments.model_validate(response.json())
        assert report.experiment_id == EXPERIMENT and report.run_id == RUN
        assert report.frames == 10 and report.collisions == 1 and report.brakes == report.stops == 0
        (event,) = report.items
        assert event.kind == "collision" and event.vehicle_id == "car+A" and event.speed_mps is None
        for timestamp in (event.simulation_time_ms, 50, event.simulation_time_ms):
            seek = client.get(f"{prefix}/replay", params={"from_time_ms": timestamp, "limit": 2})
            replay = ReplayWindow.model_validate(seek.json())
            assert replay.frames[0].simulation_time_ms == timestamp
            if timestamp == event.simulation_time_ms:
                assert replay.frames[0].sequence == event.sequence
                assert event.vehicle_id in replay.frames[0].collision_vehicle_ids
        assert client.get(url, params={"workspace_id": str(EXPERIMENT)}).status_code == 404
        assert client.post(url, params=params).status_code == 405
        assert client.get(url).status_code == 422
        for key, value in (
            ("vehicle_id", ""),
            ("limit", "101"),
            ("brake_ms", "0"),
            ("stop_mps", "-1"),
            ("brake_mps2", "NaN"),
            ("stop_ms", "900000"),
            ("path", "other"),
        ):
            assert client.get(url, params={**params, key: value}).status_code == 422
