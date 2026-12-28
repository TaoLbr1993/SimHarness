from __future__ import annotations

import json
import math
from pathlib import Path
from typing import cast, get_args
from uuid import UUID

import pytest

from trafficverse.agent_harness.config import Binding
from trafficverse.agent_harness.headless import load_headless_config
from trafficverse.agent_harness.loader import load_agent
from trafficverse.agent_harness.tracing import DecisionHistory, capture_decision
from trafficverse.controllers.driving_policies import DrivingDecision, PolicyName, decide
from trafficverse.domain.enums import AutomationLevel, LaneChangeDirection, VehicleAction
from trafficverse.domain.models.common import Vector3
from trafficverse.domain.models.observation import (
    LocalObservationFrame,
    NearbyVehicle,
    RelativeMotion,
    VehicleObservation,
    driving_context,
    restrict_observation,
)
from trafficverse.domain.models.vehicle import VehicleRoadContext, VehicleState

POLICIES: tuple[PolicyName, ...] = ("eco", "balanced", "swift")
ALL_POLICIES: tuple[PolicyName, ...] = get_args(PolicyName)


def _car(identifier: str, speed: float, lane: str = "east_1") -> VehicleState:
    return VehicleState(
        experiment_id=UUID(int=4),
        vehicle_id=identifier,
        simulation_time_ms=50,
        sequence=1,
        automation_level=AutomationLevel.HUMAN,
        position=Vector3(x=0.0, y=0.0),
        speed_mps=speed,
        acceleration_mps2=0.0,
        heading_rad=0.0,
        lane_id=lane,
        controller_id="engine",
        action=VehicleAction.KEEP_LANE,
        risk_score=0.0,
    )


def _neighbor(
    offset: float,
    *,
    speed_delta: float = 0.0,
    acceleration: float = 0.0,
    name: str = "front",
    lane: str = "east_1",
    speed: float = 10.0,
) -> NearbyVehicle:
    return NearbyVehicle(
        vehicle=_car(name, speed + speed_delta, lane).model_copy(
            update={"acceleration_mps2": acceleration}
        ),
        distance_m=abs(offset),
        relative=RelativeMotion(
            speed_delta_mps=speed_delta,
            same_lane_offset_m=offset if lane == "east_1" else None,
            bumper_gap_m=max(0.0, abs(offset) - 5.0) if lane == "east_1" else None,
        ),
    )


def _observation(
    *neighbors: NearbyVehicle, speed: float = 10.0, limit: float | None = 20.0
) -> VehicleObservation:
    road = VehicleRoadContext(lane_speed_limit_mps=limit, vehicle_length_m=5.0)
    return VehicleObservation(
        ego=_car("ego", speed),
        radius_m=100.0,
        nearby_vehicles=neighbors,
        driving_context=driving_context(road, neighbors),
    )


def _acceleration(decision: DrivingDecision) -> float:
    assert decision.command is not None
    assert decision.command.desired_acceleration_mps2 is not None
    return decision.command.desired_acceleration_mps2


def test_clear_road_distinguishes_profiles_without_changing_lanes_or_safety() -> None:
    observation = _observation(speed=0.0)
    decisions = [decide(name, observation) for name in POLICIES]
    assert [_acceleration(d) for d in decisions] == pytest.approx([1.1, 1.9, 2.8])
    assert [d.target_speed_mps for d in decisions] == pytest.approx([16.4, 18.6, 20.0])
    for decision in decisions:
        assert decision.reason == "accelerate"
        assert decision.leader_id is None and decision.gap_m is None
        assert decision.command is not None
        assert decision.command.lane_change == LaneChangeDirection.NONE
        assert not decision.command.safety_checks_override
        assert decision.command.desired_speed_mps is None


def test_mixed_fleet_loads_all_six_local_policies_and_leaves_the_ramp_leader_native() -> None:
    config = load_headless_config(
        Path(__file__).resolve().parents[3] / "configs/headless.policy-fleet.yaml"
    )
    expected: dict[str, PolicyName] = {
        "ego": "merge_assist",
        "lead": "idm",
        "trail": "smooth",
        "swift": "defensive",
        "courier": "preview",
        "ramp_tail": "queue",
    }
    assert config.map_id == "lab-merge" and len(config.bindings) == len(expected)
    for binding in config.bindings:
        (identifier,) = binding.vehicle_ids
        assert not binding.all_vehicles
        model = load_agent(binding)
        observation = _observation().model_copy(update={"ego": _car(identifier, 10.0)})
        (action,) = model.decide((observation,))
        reference = decide(expected.pop(identifier), observation)
        assert action.vehicle_id == identifier
        assert action.desired_acceleration_mps2 == _acceleration(reference)
    assert not expected


def test_gap_control_uses_nearest_same_lane_vehicle_and_signed_closing_speed() -> None:
    front = _neighbor(23.0, speed_delta=-1.0)
    observation = _observation(
        _neighbor(-6.0, name="rear"),
        _neighbor(3.0, lane="east_0", name="parallel"),
        _neighbor(56.0, name="far"),
        front,
    )
    decisions = [decide(policy, observation) for policy in POLICIES]
    assert [d.desired_gap_m for d in decisions] == pytest.approx([24.5, 18.0, 13.5])
    assert _acceleration(decisions[0]) < _acceleration(decisions[1]) < _acceleration(decisions[2])
    assert decisions[1].reason == "follow"
    assert decisions[1].leader_id == "front"
    assert decisions[1].gap_m == 18.0
    assert decisions[1].closing_speed_mps == 1.0
    assert decisions[1] == decide("balanced", _observation(front))


@pytest.mark.parametrize("policy", POLICIES)
def test_leader_braking_is_visible_before_speed_changes(policy: PolicyName) -> None:
    level = decide(policy, _observation(_neighbor(23.0)))
    braking = decide(policy, _observation(_neighbor(23.0, acceleration=-4.5)))
    assert _acceleration(braking) < _acceleration(level)
    assert _acceleration(braking) < 0


@pytest.mark.parametrize("policy", ALL_POLICIES)
@pytest.mark.parametrize("offset", [0.0, 5.0, 11.0])
def test_closing_on_stopped_leader_requests_bounded_braking(
    policy: PolicyName, offset: float
) -> None:
    decision = decide(policy, _observation(_neighbor(offset, speed_delta=-10.0)))
    assert decision.reason == "brake"
    assert _acceleration(decision) == -6.0


@pytest.mark.parametrize("policy", ALL_POLICIES)
def test_queue_hold_and_departure_do_not_send_a_persistent_stop(policy: PolicyName) -> None:
    waiting = decide(policy, _observation(_neighbor(6.0, speed=0.0), speed=0.0))
    assert waiting.reason == "stop"
    assert _acceleration(waiting) == 0.0
    assert waiting.command is not None and not waiting.command.stop_requested
    leaving = decide(policy, _observation(_neighbor(10.0, speed=0.0, speed_delta=2.0), speed=0.0))
    assert _acceleration(leaving) > 0.0


def test_zero_limit_is_a_real_limit_and_near_stop_does_not_reverse() -> None:
    braking = decide("swift", _observation(speed=0.03, limit=0.0))
    assert braking.reason == "speed_limit"
    assert -0.03 / 0.05 <= _acceleration(braking) < 0
    assert decide("swift", _observation(speed=0, limit=0.0)).reason == "stop"
    assert decide("swift", _observation(speed=20.0)).reason == "cruise"


@pytest.mark.parametrize("policy", ALL_POLICIES)
@pytest.mark.parametrize("step_ms", [50, 100, 1000])
def test_last_braking_step_cannot_send_a_slow_vehicle_backwards(
    policy: PolicyName, step_ms: int
) -> None:
    observation = _observation(speed=0.1, limit=0)
    ego = observation.ego.model_copy(update={"simulation_time_ms": 4 * step_ms, "sequence": 4})
    decision = decide(policy, observation.model_copy(update={"ego": ego}))
    assert 0.1 + _acceleration(decision) * step_ms / 1000 == pytest.approx(0.0)


def test_eco_brakes_early_but_reserves_strong_braking_for_rapid_closing() -> None:
    nearby = decide("eco", _observation(_neighbor(18.0, acceleration=-4.5)))
    closing = decide("eco", _observation(_neighbor(18.0, speed_delta=-6.0)))
    assert _acceleration(nearby) == pytest.approx(-2.4)
    assert -6.0 < _acceleration(closing) < _acceleration(nearby)
    assert closing.reason == "brake"


@pytest.mark.parametrize("policy", POLICIES)
def test_steady_following_has_no_acceleration_at_the_desired_gap(policy: PolicyName) -> None:
    gap = decide(policy, _observation(_neighbor(20.0))).desired_gap_m
    assert gap is not None
    decision = decide(policy, _observation(_neighbor(gap + 5.0)))
    assert decision.reason == "follow"
    assert _acceleration(decision) == pytest.approx(0)


@pytest.mark.parametrize("policy", ALL_POLICIES)
def test_missing_or_unreliable_context_hands_only_this_vehicle_back_to_engine(
    policy: PolicyName,
) -> None:
    missing_gap = _neighbor(15.0).model_copy(
        update={"relative": RelativeMotion(speed_delta_mps=0.0, same_lane_offset_m=15.0)}
    )
    for observation in (
        _observation(limit=None),
        _observation().model_copy(update={"driving_context": None}),
        _observation(speed=float("inf")),
        _observation(missing_gap),
        _observation(_neighbor(15.0).model_copy(update={"relative": None})),
        _observation(_neighbor(15.0, acceleration=float("nan"))),
        _observation(_neighbor(15.0)).model_copy(update={"nearby_vehicles": ()}),
    ):
        decision = decide(policy, observation)
        assert decision.command is None
        assert decision.reason == "yield_engine"


def test_unknown_profile_fails_explicitly() -> None:
    with pytest.raises(ValueError, match="policy"):
        decide(cast(PolicyName, "unknown"), _observation())


@pytest.mark.parametrize(
    ("name", "wrapper"),
    [
        ("eco", "EcoDriver"),
        ("balanced", "BalancedDriver"),
        ("swift", "SwiftDriver"),
        ("idm", "IdmDriver"),
        ("defensive", "DefensiveDriver"),
        ("smooth", "SmoothDriver"),
        ("preview", "PreviewDriver"),
        ("queue", "QueueDriver"),
        ("merge_assist", "MergeAssistDriver"),
    ],
)
def test_driver_loading_trace_and_per_vehicle_fallback(name: PolicyName, wrapper: str) -> None:
    binding = Binding(
        name=name,
        all_vehicles=True,
        wrapper=f"trafficverse.agent_harness.models.rules:{wrapper}",
    )
    model = load_agent(binding)
    assert model.decide(()) == ()
    good = _observation()
    bad = _observation(limit=None).model_copy(update={"ego": _car("other", 10.0)})
    frame = LocalObservationFrame(
        experiment_id=good.ego.experiment_id,
        simulation_time_ms=50,
        sequence=1,
        radius_m=100.0,
        observations=(bad, good),
    )
    history = DecisionHistory(UUID(int=54))
    with capture_decision(history, binding, frame, frame.observations) as capture:
        actions = model.decide(frame.observations)
        assert capture is not None
        capture.finish(actions)
    assert [a.vehicle_id for a in actions] == ["ego"]
    assert actions[0].desired_acceleration_mps2 == _acceleration(decide(name, good))
    record = history.get(1)
    assert record.fallback_count == 1
    assert [item["reason"] for item in json.loads(record.output_text)] == [
        "yield_engine",
        decide(name, good).reason,
    ]


def test_idm_uses_a_dynamic_gap_and_free_road_power_term() -> None:
    clear = decide("idm", _observation())
    assert _acceleration(clear) == pytest.approx(1.6 * (1 - 0.5**4))
    closing = decide("idm", _observation(_neighbor(25, speed_delta=-2)))
    desired = 2 + 10 * 1.5 + 10 * 2 / (2 * math.sqrt(1.6 * 2))
    assert closing.desired_gap_m == pytest.approx(desired)
    assert _acceleration(closing) == pytest.approx(1.6 * (1 - 0.5**4 - (desired / 20) ** 2))
    assert closing.reason == "idm_follow"
    assert decide("idm", _observation(speed=0, limit=0)).reason == "stop"


def test_defensive_uses_extra_stopping_distance_at_equal_speed() -> None:
    observation = _observation(_neighbor(23))
    assert _acceleration(decide("balanced", observation)) == pytest.approx(0)
    cautious = decide("defensive", observation)
    assert cautious.reason == "stopping_distance"
    assert cautious.desired_gap_m is not None and cautious.desired_gap_m > 18
    assert _acceleration(cautious) < 0
    faster = decide("defensive", _observation(_neighbor(23, speed_delta=4)))
    assert faster.desired_gap_m is not None and faster.desired_gap_m < cautious.desired_gap_m


def test_smoothing_uses_measured_acceleration_and_physics_time_without_hidden_state() -> None:
    obs = _observation()
    initial = decide("smooth", obs)
    assert initial.reason == "jerk_limit"
    assert _acceleration(initial) == pytest.approx(1.2 * 0.05)
    ego = obs.ego.model_copy(update={"acceleration_mps2": 0.4, "simulation_time_ms": 200})
    later = decide("smooth", obs.model_copy(update={"ego": ego}))
    assert _acceleration(later) == pytest.approx(0.4 + 1.2 * 0.2)
    assert initial == decide("smooth", obs)
    bad = ego.model_copy(update={"acceleration_mps2": float("nan")})
    assert decide("smooth", obs.model_copy(update={"ego": bad})).command is None


def test_preview_reacts_to_visible_upstream_braking_without_changing_the_actual_leader() -> None:
    lead = _neighbor(31)
    upstream = _neighbor(49, name="upstream", acceleration=-5)
    observation = _observation(lead, upstream)
    result = decide("preview", observation)
    assert result == decide("preview", _observation(upstream, lead))
    assert result.reason == "anticipate"
    assert result.leader_id == "front" and result.influence_id == "upstream"
    assert _acceleration(result) < 0
    assert _acceleration(decide("preview", _observation(lead))) > 0
    assert decide("preview", _observation(lead, _neighbor(-8, acceleration=-6))) == decide(
        "preview", _observation(lead)
    )


def test_queue_distinguishes_holding_from_following_a_restarting_leader() -> None:
    holding = _observation(_neighbor(7.5, speed=0), speed=0)
    starting = _observation(_neighbor(8, speed=0, speed_delta=1, acceleration=2), speed=0)
    assert _acceleration(decide("queue", holding)) == 0
    departure = decide("queue", starting)
    assert departure.reason == "queue_start"
    assert _acceleration(departure) > _acceleration(decide("balanced", starting))
    assert decide("queue", _observation()) == decide("balanced", _observation())


def _side_car(name: str, heading: float, x: float = 25.0, y: float = -6.0) -> NearbyVehicle:
    car = _car(name, 7.0, lane="approach").model_copy(
        update={"position": Vector3(x=x, y=y), "heading_rad": heading}
    )
    return NearbyVehicle(vehicle=car, distance_m=math.hypot(x, y))


def test_merge_assist_uses_geometry_and_does_not_replace_a_closer_leader() -> None:
    entering = _side_car("visitor", 0.36)
    other_side = _side_car("far", -0.3, x=32, y=8)
    result = decide("merge_assist", _observation(entering, other_side))
    assert result == decide("merge_assist", _observation(other_side, entering))
    assert result.reason == "make_space" and result.influence_id == "visitor"
    assert result.leader_id is None and result.gap_m is None
    assert _acceleration(result) < 0
    braking = decide("merge_assist", _observation(entering, _neighbor(9, speed_delta=-10)))
    assert braking.reason == "brake" and _acceleration(braking) == -6
    assert braking.influence_id is None


@pytest.mark.parametrize(
    "other",
    [
        _side_car("parallel", 0.0),
        _side_car("outward", -0.36),
        _side_car("behind", 0.36, x=-10),
        _side_car("crossing", math.pi / 2),
        _side_car("oncoming", math.pi),
        _side_car("far", 0.36, x=90),
    ],
)
def test_merge_assist_ignores_non_converging_vehicles(other: NearbyVehicle) -> None:
    assert decide("merge_assist", _observation(other)) == decide("balanced", _observation())


def test_merge_does_not_flip_the_throttle_when_speed_crosses_a_horizon() -> None:
    # Five seconds of ego travel moves from just below to just above 50 m.
    side = _side_car("visitor", 0.36, x=50)
    before = decide("merge_assist", _observation(side, speed=9.99))
    after = decide("merge_assist", _observation(side, speed=10.01))
    assert before.reason == after.reason == "make_space"
    assert abs(_acceleration(before) - _acceleration(after)) < 0.05


def test_low_radius_clips_both_preview_and_converging_vehicles() -> None:
    lead = _neighbor(21)
    braking = _neighbor(49, name="second", acceleration=-6)
    for name, other in (("preview", braking), ("merge_assist", _side_car("visitor", 0.36))):
        limited = restrict_observation(_observation(lead, other), 22)
        assert decide(cast(PolicyName, name), limited) == decide("balanced", limited)
