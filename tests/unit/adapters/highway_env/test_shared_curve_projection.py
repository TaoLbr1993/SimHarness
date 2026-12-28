"""Compare projection math in isolation, without starting an environment."""

from __future__ import annotations

from typing import Any

import pytest


@pytest.mark.parametrize(
    "points",
    [
        ((0, 0), (3, 0.1), (6.2, 0)),  # Short connector.
        ((0, 0), (30, 0), (62, 1.3), (81, -2.5)),  # Straight section and a bend.
        ((0, 0), (16, 20), (17, 25), (12, 21), (-3, 2)),  # Reversed heading.
        ((3e6, 8e6), (3e6 + 25, 8e6 + 25), (3e6 + 80, 8e6 + 79)),
    ],
)
def test_projection_matches_sdk_at_samples_tangents_and_beyond_lane(
    points: tuple[tuple[float, float], ...],
) -> None:
    pytest.importorskip("highway_env")
    from trafficverse.adapters.highway_env.shared_lane import lane_sdk, make_lane, np

    lane = make_lane(points, 3.5, 15, {})
    reference = lane_sdk.PolyLaneFixedWidth.local_coordinates
    for pose in lane.curve.poses[::3]:
        # Include the boundaries of the SDK's two strict sign/distance tests.
        lateral = pose.position + pose.orthonormal * 0.75
        for point in (
            pose.position,
            pose.position + 0.5 * pose.normal,
            pose.position - 3 * pose.normal,
            lateral,
            np.nextafter(lateral, np.inf),
            np.nextafter(lateral, -np.inf),
        ):
            assert lane.local_coordinates(point) == reference(lane, point)
    rng = np.random.default_rng(42)
    for point in lane.source_points[0] + rng.uniform(-120, 120, size=(50, 2)):
        assert lane.local_coordinates(point) == reference(lane, point)


def test_long_curve_skips_negative_samples_before_scalar_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("highway_env")
    from trafficverse.adapters.highway_env.shared_lane import lane_sdk, make_lane

    lane = make_lane(((0, 0), (500, 1), (1000, 3)), 3.5, 15, {})
    position = lane.position(5.5, 0.4)
    pose_type = type(lane.curve.poses[0])
    dot = pose_type.project_onto_normal
    call_count = 0

    def counted(pose: Any, point: Any) -> Any:
        nonlocal call_count
        call_count += 1
        return dot(pose, point)

    monkeypatch.setattr(pose_type, "project_onto_normal", counted)
    expected = lane_sdk.PolyLaneFixedWidth.local_coordinates(lane, position)
    assert call_count > 990
    call_count = 0
    assert lane.local_coordinates(position) == expected
    assert call_count <= 3
