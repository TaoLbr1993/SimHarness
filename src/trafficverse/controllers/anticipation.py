"""Short-range predictions from a single vehicle's observations, in road coordinates."""

from __future__ import annotations

from math import cos, isfinite, sin

from trafficverse.domain.models.observation import NearbyVehicle, VehicleObservation


def preview_braking(observation: VehicleObservation) -> tuple[float, str] | None:
    """Return a deceleration cap and the ID that caused it, never a substitute leader."""
    ego = observation.ego
    ahead: list[tuple[float, str, NearbyVehicle]] = []
    for nearby in observation.nearby_vehicles:
        other, motion = nearby.vehicle, nearby.relative
        if (
            other.lane_id == ego.lane_id
            and motion is not None
            and motion.same_lane_offset_m is not None
            and motion.same_lane_offset_m > 0
        ):
            ahead.append((motion.same_lane_offset_m, other.vehicle_id, nearby))
    ahead.sort(key=lambda item: (item[0], item[1]))
    caps: list[tuple[float, str]] = []
    for _, identifier, nearby in ahead[:2]:
        car, motion = nearby.vehicle, nearby.relative
        if (
            motion is None
            or motion.bumper_gap_m is None
            or not isfinite(car.speed_mps)
            or not isfinite(car.acceleration_mps2)
            or car.acceleration_mps2 >= -0.5
        ):
            continue
        # Extrapolate only an observed slowdown, for 1.25 s at most. Preserve
        # one second of room so a distant slowdown has a weaker effect.
        predicted = max(0.0, car.speed_mps + 1.25 * max(-6.0, car.acceleration_mps2))
        closing = ego.speed_mps - predicted
        if closing <= 0.5:
            continue
        room = max(1.0, motion.bumper_gap_m - ego.speed_mps - 2.5)
        caps.append((-min(2.6, closing * closing / (2 * room)), identifier))
    return min(caps, default=None)


def merge_target(observation: VehicleObservation, cruise_mps: float) -> tuple[float, str] | None:
    """Choose the soonest converging vehicle ahead using the ego tangent as a local axis.

    The horizon is a constant-velocity estimate. Parallel traffic, opposing or
    perpendicular approaches and vehicles crossing behind are outside this rule.
    No map IDs, departure times or unobserved intentions are needed.
    """
    ego = observation.ego
    road = observation.driving_context.road if observation.driving_context else None
    if not isfinite(ego.heading_rad) or road is None or cruise_mps <= 0:
        return None
    forward_x, forward_y = cos(ego.heading_rad), sin(ego.heading_rad)
    candidates: list[tuple[float, float, str, float]] = []
    for nearby in observation.nearby_vehicles:
        other = nearby.vehicle
        if other.lane_id in (ego.lane_id, road.left_lane_id, road.right_lane_id):
            continue
        angle = other.heading_rad - ego.heading_rad
        if not isfinite(angle) or not isfinite(other.speed_mps) or cos(angle) < 0.75:
            continue
        dx, dy = other.position.x - ego.position.x, other.position.y - ego.position.y
        ahead = dx * forward_x + dy * forward_y
        lateral = dy * forward_x - dx * forward_y
        approach = other.speed_mps * sin(angle)
        if not 0 < ahead < 5 * cruise_mps or abs(approach) < 0.75:
            continue
        seconds = -lateral / approach
        if not 0 < seconds <= 5:
            continue
        projected = ahead + seconds * (other.speed_mps * cos(angle) - ego.speed_mps)
        # A speed-dependent on/off boundary alternates the throttle on successive
        # ticks as ego slows. Use a fixed cruise horizon and taper at each edge.
        weight = min(
            1.0,
            (5 - seconds) / 0.8,
            seconds / 0.65,
            5 - ahead / cruise_mps,
            (4 - projected / cruise_mps) / 0.8,
            projected / 5.0,
            (abs(approach) - 0.75) / 0.75,
        )
        if weight <= 0:
            continue
        floor = min(9.0, 0.65 * cruise_mps)
        desired = max(floor, 0.94 * other.speed_mps)
        if desired < cruise_mps:
            target = cruise_mps + weight * (desired - cruise_mps)
            candidates.append((seconds, ahead, other.vehicle_id, target))
    if not candidates:
        return None
    _, _, identifier, target = min(candidates)
    return target, identifier
