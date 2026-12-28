"""Local vehicle observations derived from one authoritative traffic frame."""

from math import isfinite
from uuid import UUID

from pydantic import Field

from trafficverse.domain.models.common import StrictModel
from trafficverse.domain.models.simulation import DomainEvent
from trafficverse.domain.models.vehicle import VehicleRoadContext, VehicleState


class RelativeMotion(StrictModel):
    speed_delta_mps: float = Field(allow_inf_nan=False)
    same_lane_offset_m: float | None = Field(default=None, allow_inf_nan=False)
    bumper_gap_m: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class NearbyVehicle(StrictModel):
    vehicle: VehicleState
    distance_m: float = Field(ge=0, allow_inf_nan=False)
    relative: RelativeMotion | None = None


class DrivingContext(StrictModel):
    road: VehicleRoadContext | None = None
    leader_id: str | None = None
    follower_id: str | None = None


class VehicleObservation(StrictModel):
    ego: VehicleState
    radius_m: float = Field(gt=0, allow_inf_nan=False)
    nearby_vehicles: tuple[NearbyVehicle, ...] = ()
    driving_context: DrivingContext | None = None


def driving_context(
    road: VehicleRoadContext | None, neighbors: tuple[NearbyVehicle, ...]
) -> DrivingContext:
    ahead: list[tuple[float, str]] = []
    behind: list[tuple[float, str]] = []
    for neighbor in neighbors:
        if neighbor.relative is None:
            continue
        offset = neighbor.relative.same_lane_offset_m
        if offset is None or offset == 0:
            continue
        candidates = ahead if offset > 0 else behind
        candidates.append((abs(offset), neighbor.vehicle.vehicle_id))
    return DrivingContext(
        road=road,
        leader_id=min(ahead)[1] if ahead else None,
        follower_id=min(behind)[1] if behind else None,
    )


def restrict_observation(observation: VehicleObservation, radius_m: float) -> VehicleObservation:
    """Clip an observation to an inclusive radius without inventing unobserved vehicles."""
    if not isfinite(radius_m) or radius_m <= 0:
        raise ValueError("radius_m must be finite and positive")
    if radius_m >= observation.radius_m:
        return observation
    neighbors = tuple(n for n in observation.nearby_vehicles if n.distance_m <= radius_m)
    context = observation.driving_context
    return VehicleObservation(
        ego=observation.ego,
        radius_m=radius_m,
        nearby_vehicles=neighbors,
        driving_context=driving_context(context.road, neighbors) if context is not None else None,
    )


class LocalObservationFrame(StrictModel):
    experiment_id: UUID
    simulation_time_ms: int = Field(ge=0)
    sequence: int = Field(ge=0)
    radius_m: float = Field(gt=0, allow_inf_nan=False)
    observations: tuple[VehicleObservation, ...] = ()
    events: tuple[DomainEvent, ...] = ()
