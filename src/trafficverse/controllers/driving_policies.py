"""Stateless longitudinal driving policies for a single local observation."""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite, sqrt
from typing import Literal

from trafficverse.controllers.anticipation import merge_target, preview_braking
from trafficverse.domain.models.driving_policy import DecisionReason as DecisionReason
from trafficverse.domain.models.driving_policy import PolicyName as PolicyName
from trafficverse.domain.models.observation import NearbyVehicle, VehicleObservation
from trafficverse.domain.models.vehicle import ControlCommand


@dataclass(frozen=True, slots=True)
class DrivingDecision:
    """One step of longitudinal intent. Positive closing speed means the gap is shrinking."""

    command: ControlCommand | None
    reason: DecisionReason
    target_speed_mps: float | None = None
    leader_id: str | None = None
    gap_m: float | None = None
    desired_gap_m: float | None = None
    closing_speed_mps: float | None = None
    influence_id: str | None = None


@dataclass(frozen=True, slots=True)
class _Profile:
    limit_fraction: float
    headway_s: float
    standstill_m: float
    max_accel_mps2: float
    comfortable_decel_mps2: float


_BALANCED = _Profile(0.93, 1.55, 2.5, 1.9, 2.9)
_PROFILES: dict[PolicyName, _Profile] = {
    "eco": _Profile(0.82, 2.10, 3.5, 1.1, 2.4),
    "balanced": _BALANCED,
    "swift": _Profile(1.00, 1.15, 2.0, 2.8, 3.4),
    "idm": _Profile(1.00, 1.50, 2.0, 1.6, 2.0),
    "defensive": _Profile(0.90, 1.75, 3.0, 1.6, 3.0),
    "smooth": _Profile(0.90, 2.10, 3.0, 1.65, 2.65),
    "preview": _BALANCED,
    "queue": _BALANCED,
    "merge_assist": _BALANCED,
}
# The native HighwayEnv adapter accepts up to 6 m/s². Commands last one physics
# step even when an agent group makes decisions less frequently.
_MAX_BRAKE_MPS2 = 6.0
_MIN_BRAKE_HORIZON_S = 0.05
_DEFER = DrivingDecision(command=None, reason="yield_engine")


def _leader(observation: VehicleObservation) -> NearbyVehicle | Literal["unknown"] | None:
    """Use longitudinal offsets, never Euclidean distance as a surrogate bumper gap."""
    nearest: NearbyVehicle | None = None
    nearest_offset = float("inf")
    for other in observation.nearby_vehicles:
        if other.vehicle.lane_id != observation.ego.lane_id:
            continue
        motion = other.relative
        if motion is None or motion.same_lane_offset_m is None:
            return "unknown"
        offset = motion.same_lane_offset_m
        if offset < 0:
            continue
        # A zero offset is an overlap even if the context has no leader ID.
        if offset < nearest_offset or (
            offset == nearest_offset
            and nearest is not None
            and other.vehicle.vehicle_id < nearest.vehicle.vehicle_id
        ):
            nearest, nearest_offset = other, offset
    context = observation.driving_context
    if (
        context
        and context.leader_id is not None
        and nearest_offset > 0
        and (nearest is None or nearest.vehicle.vehicle_id != context.leader_id)
    ):
        return "unknown"
    return nearest


def _free_road(speed: float, target: float, profile: _Profile) -> tuple[float, DecisionReason]:
    if target == 0:
        if speed == 0:
            return 0.0, "stop"
        return -profile.comfortable_decel_mps2, "speed_limit"
    error = target - speed
    if error < 0:
        return max(0.7 * error, -profile.comfortable_decel_mps2), "speed_limit"
    if error < 0.01:
        return 0.0, "cruise"
    return min(0.7 * error, profile.max_accel_mps2), "accelerate"


@dataclass(frozen=True, slots=True)
class _Following:
    """Finite measurements for the nearest confirmed leader in the same lane."""

    gap_m: float
    closing_mps: float
    leader_speed_mps: float
    leader_accel_mps2: float


def _urgent_braking(front: _Following, profile: _Profile) -> float | None:
    # Reserve one second of closing distance beyond the relative braking distance.
    # Use the comfort limit unless matching the leader requires stronger braking.
    remaining = front.gap_m - profile.standstill_m
    closing = front.closing_mps
    braking_distance = remaining - max(0.0, closing)
    if braking_distance <= 0:
        return -_MAX_BRAKE_MPS2
    if closing > 0:
        required = closing * closing / (2 * braking_distance)
        if required > profile.comfortable_decel_mps2:
            return -min(_MAX_BRAKE_MPS2, required)
    return None


def _follow(front: _Following, speed: float, profile: _Profile) -> tuple[float, DecisionReason]:
    # React to the leader's measured braking before a large speed difference builds.
    leader_brake = min(0.0, max(-_MAX_BRAKE_MPS2, front.leader_accel_mps2))
    error = front.gap_m - profile.standstill_m - profile.headway_s * speed
    acceleration = 0.19 * error - 0.80 * front.closing_mps + 0.38 * leader_brake
    if acceleration <= -profile.comfortable_decel_mps2:
        return -profile.comfortable_decel_mps2, "brake"
    return acceleration, "follow"


def _idm(
    front: _Following | None, speed: float, target: float, profile: _Profile
) -> tuple[float, float | None]:
    """Intelligent Driver Model with a dynamic gap and a fourth-power free-road term."""
    # Ratios above 2 already saturate the shared braking bound. Cap before taking powers.
    interaction = 0.0
    desired = None
    if front:
        scale = 2 * sqrt(profile.max_accel_mps2 * profile.comfortable_decel_mps2)
        desired = profile.standstill_m + max(
            0.0, speed * (profile.headway_s + front.closing_mps / scale)
        )
        interaction = min(3.0, desired / max(0.01, front.gap_m)) ** 2
    return profile.max_accel_mps2 * (1 - min(2.0, speed / target) ** 4 - interaction), desired


def _defensive(front: _Following, speed: float, profile: _Profile) -> tuple[float, float]:
    """Compare stopping distances with a 4.5 m/s² braking leader and a reaction delay."""
    braking = profile.comfortable_decel_mps2
    leader_runout = front.leader_speed_mps * front.leader_speed_mps / (2 * 4.5)
    extra = max(0.0, speed * speed / (2 * braking) - leader_runout)
    desired = profile.standstill_m + speed * profile.headway_s + extra
    # Solve v * headway + v² / (2 * braking) <= available stopping distance.
    remaining = max(0.0, front.gap_m - profile.standstill_m)
    delay = braking * profile.headway_s
    bound = sqrt(delay * delay + 2 * braking * (remaining + leader_runout)) - delay
    safe_speed = min(bound, remaining / profile.headway_s)
    return max(-braking, 0.9 * (safe_speed - speed)), desired


def _in_queue(
    front: _Following, speed: float, profile: _Profile
) -> tuple[float, DecisionReason, float]:
    """Use a short low-speed gap and respond to a leader pulling away from rest."""
    desired = profile.standstill_m + speed * (0.85 + 0.7 * min(1.0, speed / 8))
    if front.leader_speed_mps < 0.25 and front.gap_m <= profile.standstill_m + 0.6:
        return -profile.comfortable_decel_mps2, "stop" if speed == 0 else "queue_follow", desired
    starting = speed < 2.5 and front.leader_speed_mps > speed + 0.25
    feedforward = min(2.0, max(-3.0, front.leader_accel_mps2))
    acceleration = 0.34 * (front.gap_m - desired) - 0.95 * front.closing_mps + 0.45 * feedforward
    return (
        max(-profile.comfortable_decel_mps2, acceleration),
        "queue_start" if starting else "queue_follow",
        desired,
    )


def _request(
    policy: PolicyName, speed: float, target: float, front: _Following | None
) -> tuple[float, DecisionReason, float | None]:
    """Compute normal longitudinal intent before applying emergency and engine limits."""
    profile = _PROFILES[policy]
    acceleration, reason = _free_road(speed, target, profile)
    if policy == "idm" and target > 0:
        acceleration, desired = _idm(front, speed, target, profile)
        return acceleration, "idm_follow" if front else reason, desired
    if front is None:
        return acceleration, reason, None
    desired = profile.standstill_m + speed * profile.headway_s
    following, follow_reason = _follow(front, speed, profile)
    if policy == "defensive":
        limit, desired = _defensive(front, speed, profile)
        if limit < following:
            following, follow_reason = limit, "stopping_distance"
    elif policy == "queue" and front.leader_speed_mps <= 5 and front.gap_m <= 20:
        following, follow_reason, desired = _in_queue(front, speed, profile)
    if following < acceleration:
        acceleration, reason = following, follow_reason
    elif follow_reason == "queue_start" and acceleration > 0:
        # A pulling-away leader can ask for more than the free-road acceleration cap.
        reason = "queue_start"
    return acceleration, reason, desired


def decide(policy: PolicyName, observation: VehicleObservation) -> DrivingDecision:
    """Request acceleration for this step, or defer a vehicle with insufficient context."""
    profile = _PROFILES.get(policy)
    if profile is None:
        raise ValueError(f"Unknown driving policy: {policy!r}")
    speed = observation.ego.speed_mps
    context = observation.driving_context
    road = context.road if context is not None else None
    if road is None or road.lane_speed_limit_mps is None or not isfinite(speed):
        return _DEFER
    target = road.lane_speed_limit_mps * profile.limit_fraction
    leader = _leader(observation)
    if leader == "unknown":
        return _DEFER
    front = None
    if leader is not None:
        motion = leader.relative
        if (
            motion is None
            or motion.bumper_gap_m is None
            or not isfinite(leader.vehicle.speed_mps)
            or not isfinite(leader.vehicle.acceleration_mps2)
        ):
            return _DEFER
        front = _Following(
            motion.bumper_gap_m,
            -motion.speed_delta_mps,
            leader.vehicle.speed_mps,
            leader.vehicle.acceleration_mps2,
        )
    acceleration, reason, desired_gap = _request(policy, speed, target, front)
    if not isfinite(acceleration) or (desired_gap is not None and not isfinite(desired_gap)):
        return _DEFER
    # Native HighwayEnv starts at t=0 and may step more slowly than the lab.
    # Its external acceleration is active for every substep of this one frame.
    ego = observation.ego
    step_ms = ego.simulation_time_ms // max(1, ego.sequence)
    horizon_s = max(_MIN_BRAKE_HORIZON_S, min(1000, step_ms) / 1000)
    influence = None
    urgent = _urgent_braking(front, profile) if front else None
    if urgent is not None:
        acceleration, reason = min(urgent, acceleration), "brake" if speed else "stop"
    elif policy == "smooth" and target > 0 and reason != "stop":
        previous = ego.acceleration_mps2
        if not isfinite(previous):
            return _DEFER
        # Leave extra room and ramp braking faster than positive acceleration.
        delta = (2.4 if min(previous, acceleration) < 0 else 1.2) * horizon_s
        limited = min(previous + delta, max(previous - delta, acceleration))
        # A comfort preference must not command acceleration when braking is required.
        if acceleration <= 0:
            limited = min(0.0, limited)
        if limited != acceleration:
            acceleration, reason = limited, "jerk_limit"
    elif policy == "preview" and front is not None:
        forecast = preview_braking(observation)
        if forecast is not None and forecast[0] < acceleration:
            acceleration, influence = forecast
            reason = "anticipate"
    elif policy == "merge_assist":
        merging = merge_target(observation, target)
        if merging is not None and merging[0] < target:
            limit = max(-2.5, 0.85 * (merging[0] - speed))
            if limit < acceleration:
                acceleration, reason = limit, "make_space"
                target, influence = merging
    acceleration = max(
        -_MAX_BRAKE_MPS2, -speed / horizon_s, min(profile.max_accel_mps2, acceleration)
    )
    return DrivingDecision(
        command=ControlCommand(desired_acceleration_mps2=acceleration),
        reason=reason,
        target_speed_mps=target,
        leader_id=leader.vehicle.vehicle_id if leader else None,
        gap_m=front.gap_m if front else None,
        desired_gap_m=desired_gap,
        closing_speed_mps=front.closing_mps if front else None,
        influence_id=influence,
    )
