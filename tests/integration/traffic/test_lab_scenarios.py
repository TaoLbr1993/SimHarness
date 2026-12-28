"""Verify strategy-lab events using real native dynamics and staged map packages."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from uuid import uuid4

import pytest

from trafficverse.adapters.highway_env.adapter import HighwayTrafficEngineAdapter
from trafficverse.adapters.sumo import SumoTrafficEngineAdapter
from trafficverse.config.models import SumoConfig, TrafficEngineConfig
from trafficverse.domain.models import ControlCommand, TrafficSnapshot, VehicleState
from trafficverse.maps.shared_scene import shared_highway_config
from trafficverse.maps.sumo_package import load_sumo_package, stage_sumo_package
from trafficverse.ports.simulation import TrafficEnginePort

ROOT = Path(__file__).resolve().parents[3] / "configs" / "maps"
SUMO = pytest.param(
    "sumo",
    marks=pytest.mark.skipif(
        os.getenv("TRAFFICVERSE_SUMO_PACKAGE_INTEGRATION") != "1" or not shutil.which("sumo"),
        reason="set TRAFFICVERSE_SUMO_PACKAGE_INTEGRATION=1 with host SUMO available",
    ),
)
pytestmark = [
    pytest.mark.integration,
    pytest.mark.traffic,
    pytest.mark.parametrize("engine", ["highway", SUMO]),
]


def _run(
    tmp_path: Path,
    engine: str,
    scene: str,
    *,
    intervention: tuple[str, int, int, float] | None = None,
    end_ms: int = 20_000,
) -> dict[int, TrafficSnapshot]:
    package = load_sumo_package(ROOT / scene / f"{scene}.sumocfg", allowed_root=ROOT)
    adapter: TrafficEnginePort
    config: TrafficEngineConfig
    if engine == "sumo":
        output = tmp_path / "sumo"
        adapter = SumoTrafficEngineAdapter(uuid4())
        config = SumoConfig(
            launch_mode="managed",
            config_file=str(stage_sumo_package(package, output / "package")),
            step_ms=package.step_ms,
            begin_time_ms=package.begin_time_ms,
            expected_version=None,
            output_directory=str(output),
            connect_retries=30,
        )
    else:
        adapter = HighwayTrafficEngineAdapter(uuid4())
        config = shared_highway_config(package, end_ms)
    frames: dict[int, TrafficSnapshot] = {}
    try:
        adapter.load(config)
        for now in range(0, end_ms, package.step_ms):
            if intervention:
                target, start, end, speed = intervention
                if start <= now < end:
                    command = ControlCommand(desired_speed_mps=speed)
                    assert not adapter.apply_step_controls({target: command})
                elif now == end:
                    adapter.release_speed_controls((target,))
            frame = adapter.step(now + package.step_ms)
            assert frame.simulation_time_ms == now + package.step_ms
            assert not frame.collision_vehicle_ids
            frames[frame.simulation_time_ms] = frame
    finally:
        adapter.close()
    return frames


def _car(frame: TrafficSnapshot, name: str) -> VehicleState:
    return next(v for v in frame.vehicles if v.vehicle_id == name)


def test_braking_propagates_down_the_platoon(tmp_path: Path, engine: str) -> None:
    frames = _run(tmp_path, engine, "lab-brake-wave", intervention=("lead", 5000, 9000, 3.0))
    minimum_times = []
    for name in ("lead", "ego", "trail", "tail"):
        assert _car(frames[5000], name).speed_mps > 15
        low = min(frames, key=lambda ms: _car(frames[ms], name).speed_mps)
        assert 5000 < low < 16_000
        assert _car(frames[low], name).speed_mps < 11
        assert _car(frames[20_000], name).speed_mps > 12
        minimum_times.append(low)
    assert minimum_times == sorted(set(minimum_times))
    assert _car(frames[9000], "lead").speed_mps == pytest.approx(3, abs=0.1)
    assert _car(frames[9000], "courier").speed_mps > 18


@pytest.mark.parametrize("yielding", [False, True])
def test_mainline_yield_changes_merge_order(tmp_path: Path, engine: str, yielding: bool) -> None:
    intervention = ("ego", 1500, 9000, 12.0) if yielding else None
    frames = _run(tmp_path, engine, "lab-merge", intervention=intervention)
    assert _car(frames[50], "ego").lane_id == "main_0"
    assert _car(frames[50], "ramp").lane_id == "entry_0"
    arrivals = {
        name: next(ms for ms, frame in frames.items() if _car(frame, name).lane_id == "outlet_0")
        for name in ("lead", "ego", "ramp")
    }
    if yielding:
        assert arrivals["lead"] < arrivals["ramp"] < arrivals["ego"]
        assert min(_car(frame, "ramp").speed_mps for frame in frames.values()) > 3
    else:
        assert arrivals["lead"] < arrivals["ego"] < arrivals["ramp"]
        assert _car(frames[9000], "ramp").speed_mps < 0.1


def test_vehicle_bumper_waits_at_red_until_green(tmp_path: Path, engine: str) -> None:
    frames = _run(tmp_path, engine, "lab-signal", end_ms=40_000)
    for ms, frame in frames.items():
        light = next(s for s in frame.traffic_lights if s.signal_id == "sumo-tls:square:3")
        if ms < 12_000:
            assert light.phase == "RED"
            for name in ("lead", "ego", "trail"):
                assert _car(frame, name).lane_id == "west_in_0"
                road = frame.vehicle_road_context[name]
                assert road.lane_center_position_m is not None
                assert road.vehicle_length_m is not None
                assert road.lane_center_position_m + road.vehicle_length_m / 2 <= 200.51
        elif 12_050 <= ms < 31_000:
            assert light.phase == "GREEN"
    assert _car(frames[7500], "north").lane_id == "north_out_0"
    assert _car(frames[11_500], "lead").speed_mps < 0.1
    assert _car(frames[11_500], "ego").speed_mps < 0.1
    assert _car(frames[19_000], "ego").lane_id == "east_out_0"
    assert _car(frames[32_000], "late_south").lane_id == "north_in_0"
    assert _car(frames[40_000], "late_south").lane_id == "south_out_0"
