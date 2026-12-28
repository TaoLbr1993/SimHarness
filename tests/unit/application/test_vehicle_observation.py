from math import hypot
from random import Random
from uuid import UUID

import pytest
from pydantic import ValidationError

from trafficverse.api.models import ExternalLocalStepRequest
from trafficverse.application.vehicle_observation import local_observations
from trafficverse.domain.enums import AutomationLevel, VehicleAction
from trafficverse.domain.models import SimulationFrame, TrafficSnapshot, Vector3, VehicleState
from trafficverse.domain.models.observation import restrict_observation
from trafficverse.domain.models.vehicle import VehicleRoadContext


def _vehicle(vehicle_id: str, x: float, y: float, z: float = 0) -> VehicleState:
    return VehicleState(
        experiment_id=UUID(int=1),
        vehicle_id=vehicle_id,
        simulation_time_ms=1000,
        sequence=4,
        automation_level=AutomationLevel.L0,
        position=Vector3(x=x, y=y, z=z),
        speed_mps=1,
        acceleration_mps2=0,
        heading_rad=0,
        lane_id="lane",
        controller_id="sumo",
        action=VehicleAction.KEEP_LANE,
        risk_score=0,
    )


def test_range_observations_are_local_inclusive_and_deterministic() -> None:
    vehicles = (
        _vehicle("ego", 0, 0),
        _vehicle("boundary", 3, 4, 100),
        _vehicle("outside", 5.01, 0),
        _vehicle("near", 1, 0),
    )
    frame = SimulationFrame(
        traffic=TrafficSnapshot(
            experiment_id=UUID(int=1),
            simulation_time_ms=1000,
            sequence=4,
            vehicles=vehicles,
        )
    )
    result = local_observations(frame, radius_m=5, vehicle_ids=("ego", "missing"))
    assert (result.experiment_id, result.sequence, result.simulation_time_ms) == (
        UUID(int=1),
        4,
        1000,
    )
    assert len(result.observations) == 1
    assert result.observations[0].ego.vehicle_id == "ego"
    assert result.observations[0].radius_m == 5
    assert [
        (n.vehicle.vehicle_id, n.distance_m) for n in result.observations[0].nearby_vehicles
    ] == [
        ("near", 1),
        ("boundary", 5),
    ]
    assert local_observations(frame, radius_m=5).observations == ()


@pytest.mark.parametrize("radius", [0, -1, float("inf"), float("nan")])
def test_invalid_radius_is_rejected_before_stepping(radius: float) -> None:
    with pytest.raises(ValidationError):
        ExternalLocalStepRequest(expected_sequence=0, radius_m=radius)


@pytest.mark.parametrize("radius_m", [0.01, 5, 12.5, 50])
def test_multiple_egos_match_brute_force_at_grid_boundaries(radius_m: float) -> None:
    random = Random(5)
    points: list[tuple[float, float]] = [(-5, 0), (-2, 4), (0, 0), (3, 4), (5, 0), (0, -5), (0, 0)]
    points.extend((random.uniform(-100, 100), random.uniform(-100, 100)) for _ in range(80))
    vehicles = tuple(_vehicle(str(index), x, y) for index, (x, y) in enumerate(points))
    frame = SimulationFrame(
        traffic=TrafficSnapshot(
            experiment_id=UUID(int=1),
            simulation_time_ms=0,
            sequence=0,
            vehicles=vehicles,
        )
    )
    result = local_observations(frame, radius_m=radius_m, all_vehicles=True)
    assert [o.ego for o in result.observations] == list(vehicles)
    for observation in result.observations:
        ego = observation.ego
        expected = []
        for other in vehicles:
            distance = hypot(other.position.x - ego.position.x, other.position.y - ego.position.y)
            if ego.vehicle_id != other.vehicle_id and distance <= radius_m:
                expected.append((distance, other.vehicle_id))
        assert [
            (n.distance_m, n.vehicle.vehicle_id) for n in observation.nearby_vehicles
        ] == sorted(expected)


def test_relative_motion_uses_lane_positions_and_recomputes_leaders_when_cropped() -> None:
    # XY proximity alone gives the wrong leader on a curved lane and at a crossing.
    vehicles = (
        _vehicle("ego", 0, 0),
        _vehicle("farther-along-lane", 3, 4),
        _vehicle("leader", 7, 0).model_copy(update={"speed_mps": 4}),
        _vehicle("follower", -3, 0),
        _vehicle("crossing", 0, 1).model_copy(update={"lane_id": "other"}),
        _vehicle("unknown", 1, 0),
    )
    positions = {"ego": 50, "farther-along-lane": 70, "leader": 60, "follower": 47, "crossing": 51}
    roads = {
        identifier: VehicleRoadContext(
            lane_center_position_m=position, vehicle_length_m=6 if identifier == "leader" else 4
        )
        for identifier, position in positions.items()
    }
    snapshot = TrafficSnapshot(
        experiment_id=UUID(int=1),
        sequence=4,
        simulation_time_ms=1000,
        vehicles=vehicles,
        vehicle_road_context=roads,
    )
    assert "vehicle_road_context" not in snapshot.model_dump()
    (observation,) = local_observations(
        SimulationFrame(traffic=snapshot), radius_m=20, vehicle_ids=("ego",)
    ).observations
    assert observation.driving_context is not None
    assert observation.driving_context.leader_id == "leader"
    assert observation.driving_context.follower_id == "follower"
    motion = {
        n.vehicle.vehicle_id: n.relative
        for n in observation.nearby_vehicles
        if n.relative is not None
    }
    assert len(motion) == len(observation.nearby_vehicles)
    assert motion["leader"].speed_delta_mps == 3
    assert motion["leader"].same_lane_offset_m == 10
    assert motion["leader"].bumper_gap_m == 5
    assert motion["follower"].same_lane_offset_m == -3
    assert motion["follower"].bumper_gap_m == 0
    for identifier in ("crossing", "unknown"):
        assert motion[identifier].same_lane_offset_m is None
        assert motion[identifier].bumper_gap_m is None

    cropped = restrict_observation(observation, 5)
    assert cropped.radius_m == 5
    assert cropped.driving_context is not None
    assert cropped.driving_context.leader_id == "farther-along-lane"
    assert cropped.driving_context.follower_id == "follower"
    assert cropped.driving_context.road == roads["ego"]
    assert restrict_observation(cropped, 100) is cropped
    empty_leaders = restrict_observation(cropped, 1).driving_context
    assert empty_leaders is not None and empty_leaders.leader_id is None
    with pytest.raises(ValueError):
        restrict_observation(cropped, float("nan"))
