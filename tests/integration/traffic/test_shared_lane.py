"""Numerical checks against HighwayEnv's unmodified curve projection."""

from pathlib import Path
from uuid import UUID

import pytest

from trafficverse.adapters.highway_env.adapter import HighwayTrafficEngineAdapter
from trafficverse.domain.models import TrafficSnapshot
from trafficverse.maps.shared_scene import shared_highway_config
from trafficverse.maps.sumo_package import load_sumo_package

pytestmark = [pytest.mark.integration, pytest.mark.traffic]


def test_curve_cache_separates_lanes_and_tracks_mutable_positions() -> None:
    from trafficverse.adapters.highway_env.shared_lane import (
        ProjectionCache,
        lane_sdk,
        make_lane,
        np,
    )

    cache: ProjectionCache = {}
    first = make_lane(((0, 0), (15, 2), (30, 2)), 3.5, 15, cache)
    second = make_lane(((0, 4), (15, 6), (30, 6)), 3.5, 15, cache)
    point = np.asarray([8.0, -0.5])
    for lane in (first, second):
        baseline = lane_sdk.PolyLaneFixedWidth.local_coordinates(lane, point)
        assert lane.local_coordinates(point) == baseline
        assert lane.local_coordinates(point.copy()) == baseline
    assert len(cache) == 2
    assert first.local_coordinates(point) != second.local_coordinates(point)
    point[0] += 1e-8
    assert first.local_coordinates(point) == lane_sdk.PolyLaneFixedWidth.local_coordinates(
        first, point
    )
    assert len(cache) == 3


def test_cached_curve_keeps_native_frame_values(monkeypatch: pytest.MonkeyPatch) -> None:
    from trafficverse.adapters.highway_env.shared_lane import SharedCurve, lane_sdk

    directory = Path(__file__).resolve().parents[3] / "configs/maps/lab-brake-wave"
    package = load_sumo_package(directory / "lab-brake-wave.sumocfg", allowed_root=directory)

    def run() -> list[TrafficSnapshot]:
        adapter = HighwayTrafficEngineAdapter(UUID(int=1))
        try:
            adapter.load(shared_highway_config(package, 300))
            return [adapter.step(ms) for ms in range(50, 301, 50)]
        finally:
            adapter.close()

    optimized = run()
    monkeypatch.setattr(
        SharedCurve, "local_coordinates", lane_sdk.PolyLaneFixedWidth.local_coordinates
    )
    assert optimized == run()
