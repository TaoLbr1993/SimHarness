"""Derive range-based local observations from an immutable simulation frame."""

from collections import defaultdict
from collections.abc import Iterable, Iterator
from itertools import chain
from math import floor, hypot, isfinite

from trafficverse.domain.enums import AutomationLevel
from trafficverse.domain.models.observation import (
    LocalObservationFrame,
    NearbyVehicle,
    RelativeMotion,
    VehicleObservation,
    driving_context,
)
from trafficverse.domain.models.simulation import SimulationFrame
from trafficverse.domain.models.vehicle import VehicleRoadContext, VehicleState


def _relative_motion(
    ego: VehicleState, other: VehicleState, roads: dict[str, VehicleRoadContext]
) -> RelativeMotion:
    own = roads.get(ego.vehicle_id)
    nearby = roads.get(other.vehicle_id)
    offset = gap = None
    if (
        own is not None
        and nearby is not None
        and ego.lane_id == other.lane_id
        and own.lane_center_position_m is not None
        and nearby.lane_center_position_m is not None
    ):
        offset = nearby.lane_center_position_m - own.lane_center_position_m
        if own.vehicle_length_m is not None and nearby.vehicle_length_m is not None:
            gap = max(0.0, abs(offset) - (own.vehicle_length_m + nearby.vehicle_length_m) / 2)
    return RelativeMotion(
        speed_delta_mps=other.speed_mps - ego.speed_mps, same_lane_offset_m=offset, bumper_gap_m=gap
    )


def _candidate_vehicles(
    vehicles: tuple[VehicleState, ...], egos: tuple[VehicleState, ...], radius_m: float
) -> Iterator[tuple[VehicleState, Iterable[VehicleState]]]:
    if len(egos) < 2:
        for ego in egos:
            yield ego, vehicles
        return
    # Cells at least one meter wide also support tiny positive radii without overflow.
    cell_width = max(1.0, radius_m)
    cells: dict[tuple[int, int], list[VehicleState]] = defaultdict(list)

    def cell(vehicle: VehicleState) -> tuple[int, int] | None:
        position = vehicle.position
        if not isfinite(position.x) or not isfinite(position.y):
            return None
        return floor(position.x / cell_width), floor(position.y / cell_width)

    for vehicle in vehicles:
        key = cell(vehicle)
        if key is not None:
            cells[key].append(vehicle)
    for ego in egos:
        key = cell(ego)
        if key is None:
            yield ego, ()
            continue
        x, y = key
        buckets = [cells.get((i, j), ()) for i in range(x - 1, x + 2) for j in range(y - 1, y + 2)]
        yield ego, chain.from_iterable(buckets)


def local_observations(
    frame: SimulationFrame,
    *,
    radius_m: float,
    vehicle_ids: tuple[str, ...] = (),
    automation_levels: tuple[AutomationLevel, ...] = (),
    all_vehicles: bool = False,
    include_road_context: bool = True,
) -> LocalObservationFrame:
    """Select egos by ID/level, with neighbors inside an inclusive XY radius in meters."""
    ids, levels = set(vehicle_ids), set(automation_levels)
    vehicles = frame.traffic.vehicles
    roads = frame.traffic.vehicle_road_context
    observations = []
    egos = (
        vehicles
        if all_vehicles
        else tuple(
            vehicle
            for vehicle in vehicles
            if vehicle.vehicle_id in ids or vehicle.automation_level in levels
        )
    )
    for ego, candidates in _candidate_vehicles(vehicles, egos, radius_m):
        neighbors = []
        for other in candidates:
            if other.vehicle_id == ego.vehicle_id:
                continue
            distance = hypot(other.position.x - ego.position.x, other.position.y - ego.position.y)
            if distance <= radius_m:
                neighbors.append(
                    NearbyVehicle(
                        vehicle=other,
                        distance_m=distance,
                        relative=_relative_motion(ego, other, roads)
                        if include_road_context
                        else None,
                    )
                )
        neighbors.sort(key=lambda item: (item.distance_m, item.vehicle.vehicle_id))
        observations.append(
            VehicleObservation(
                ego=ego,
                radius_m=radius_m,
                nearby_vehicles=tuple(neighbors),
                driving_context=driving_context(roads.get(ego.vehicle_id), tuple(neighbors))
                if include_road_context
                else None,
            )
        )
    return LocalObservationFrame(
        experiment_id=frame.traffic.experiment_id,
        simulation_time_ms=frame.traffic.simulation_time_ms,
        sequence=frame.traffic.sequence,
        radius_m=radius_m,
        observations=tuple(observations),
        events=frame.events,
    )
