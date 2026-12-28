"""Build native HighwayEnv lanes from the shared scene's Cartesian geometry."""

from __future__ import annotations

import importlib
from collections.abc import Sequence
from typing import Any

lane_sdk: Any = importlib.import_module("highway_env.road.lane")
np: Any = importlib.import_module("numpy")

# One owner per shared runtime, emptied at every physics step. Lane identity is
# part of the key because adjacent lanes project the same point differently.
ProjectionCache = dict[tuple[int, float, float], tuple[float, float]]


class SharedCurve(lane_sdk.PolyLaneFixedWidth):  # type: ignore[misc]
    """Keep the SDK's reverse projection order and cache results for one step."""

    def __init__(
        self, coordinates: Any, width_m: float, speed_mps: float, cache: ProjectionCache
    ) -> None:
        super().__init__(coordinates, width=width_m, speed_limit=speed_mps)
        self._cache = cache
        # A long spline has a pose per metre. Keep the SDK's exact sample
        # origins and directions, excluding its separately handled endpoint.
        # Short junction connectors are cheaper to scan directly.
        self._samples = None
        if len(self.curve.poses) > 16:
            self._samples = np.ascontiguousarray(
                np.asarray([(*p.position, *p.normal) for p in self.curve.poses[:-1]]).T
            )

    def _project(self, position: Any) -> tuple[float, float]:
        if self._samples is None:
            longitudinal, lateral = super().local_coordinates(position)
            return longitudinal, lateral

        curve = self.curve
        end = curve.poses[-1]
        projection = end.project_onto_normal(position)
        if projection >= 0:
            return curve.s_samples[-1] + projection, end.project_onto_orthonormal(position)

        # Only skip poses whose dot product is strictly negative. Round both
        # products upward by one ULP so cancellation or a fused multiply-add
        # in the SDK cannot discard a candidate at a sign boundary.
        x, y, nx, ny = self._samples
        upper_x = np.nextafter((position[0] - x) * nx, np.inf)
        upper_y = np.nextafter((position[1] - y) * ny, np.inf)
        for index in np.flatnonzero(upper_x >= -upper_y)[::-1]:
            pose = curve.poses[index]
            projection = pose.project_onto_normal(position)
            # Preserve the SDK's strict test, including points exactly on a
            # tangent. Nearest-point search would change the chosen segment.
            if 0 <= projection < pose.distance_to_origin(position):
                return curve.s_samples[index] + projection, pose.project_onto_orthonormal(position)

        start = curve.poses[0]
        return start.project_onto_normal(position), start.project_onto_orthonormal(position)

    def local_coordinates(self, position: Any) -> tuple[float, float]:
        # A vehicle may mutate its position array in-place. Use values, never
        # array identity or rounded coordinates near a lane or stop-line boundary.
        key = (id(self), float(position[0]), float(position[1]))
        coordinates = self._cache.get(key)
        if coordinates is None:
            coordinates = self._project(position)
            self._cache[key] = coordinates
        return coordinates


def make_lane(
    points: Sequence[tuple[float, float]],
    width_m: float,
    speed_mps: float,
    cache: ProjectionCache,
) -> Any:
    coordinates = np.asarray([(x, -y) for x, y in points])
    direction = coordinates[-1] - coordinates[0]
    length = float(np.linalg.norm(direction))
    if length <= 0:
        raise ValueError("shared lane must have positive length")
    relative = coordinates - coordinates[0]
    longitudinal = relative @ (direction / length)
    lateral = relative @ np.asarray([-direction[1], direction[0]]) / length
    lane: Any
    if np.all(np.abs(lateral) < 1e-6) and np.all(np.diff(longitudinal) >= 0):
        lane = lane_sdk.StraightLane(
            coordinates[0], coordinates[-1], width=width_m, speed_limit=speed_mps
        )
    else:
        lane = SharedCurve(coordinates, width_m, speed_mps, cache)
    lane.source_points = coordinates
    return lane
