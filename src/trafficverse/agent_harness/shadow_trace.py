"""Pair a recorded observation with the request that consumed it."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from trafficverse.api.models import ExternalLocalStepRequest, VehicleControlRequest
from trafficverse.domain.models.observation import LocalObservationFrame
from trafficverse.domain.models.vehicle import VehicleState

_MAX_LINE_BYTES = 16 * 1024 * 1024


class _Step(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    request: ExternalLocalStepRequest
    response: LocalObservationFrame


@dataclass(frozen=True, slots=True)
class Transition:
    before: LocalObservationFrame
    recorded: tuple[VehicleControlRequest, ...]
    after: LocalObservationFrame
    reset_memory: bool


@dataclass(slots=True)
class TraceStats:
    lines: int = 0
    invalid_lines: int = 0
    oversized_lines: int = 0
    unpaired_requests: int = 0
    transitions: int = 0
    warmup_frames: int = 0
    eligible_frames: int = 0
    experiment_id: UUID | None = None


def valid_action(action: VehicleControlRequest) -> bool:
    values = (action.desired_speed_mps, action.desired_acceleration_mps2)
    return all(value is None or isfinite(value) for value in values)


def _belongs(vehicle: VehicleState, frame: LocalObservationFrame) -> bool:
    # Historical SUMO files wrote the next sequence on individual vehicles.
    # The enclosing response is the authoritative input frame in either format.
    return (
        vehicle.experiment_id == frame.experiment_id
        and vehicle.simulation_time_ms == frame.simulation_time_ms
        and (
            vehicle.sequence == frame.sequence
            or (vehicle.controller_id == "sumo" and vehicle.sequence == frame.sequence + 1)
        )
        and len(vehicle.vehicle_id) <= 200
        and all(
            isfinite(value)
            for value in (
                vehicle.speed_mps,
                vehicle.acceleration_mps2,
                vehicle.heading_rad,
                vehicle.position.x,
                vehicle.position.y,
                vehicle.position.z,
            )
        )
    )


def _valid_step(step: _Step, experiment_id: UUID | None) -> bool:
    frame = step.response
    if experiment_id is not None and frame.experiment_id != experiment_id:
        return False
    if step.request.expected_sequence + 1 != frame.sequence:
        return False
    if any(not valid_action(action) for action in step.request.actions):
        return False
    if any(event.experiment_id != frame.experiment_id for event in frame.events):
        return False
    vehicles: set[str] = set()
    for item in frame.observations:
        if item.ego.vehicle_id in vehicles or not _belongs(item.ego, frame):
            return False
        vehicles.add(item.ego.vehicle_id)
        if any(not _belongs(other.vehicle, frame) for other in item.nearby_vehicles):
            return False
    return True


def _lines(path: Path, stats: TraceStats) -> Iterator[_Step | None]:
    with path.open("rb") as stream:
        while raw := stream.readline(_MAX_LINE_BYTES + 1):
            stats.lines += 1
            if len(raw) > _MAX_LINE_BYTES:
                # Discard the rest of the same line in bounded chunks.
                while raw and not raw.endswith(b"\n"):
                    raw = stream.readline(_MAX_LINE_BYTES + 1)
                stats.oversized_lines += 1
                yield None
                continue
            try:
                step = _Step.model_validate_json(raw.removeprefix(b"\xef\xbb\xbf"))
            except (ValueError, RecursionError, OverflowError):
                yield None
                continue
            yield step if _valid_step(step, stats.experiment_id) else None


def transitions(path: Path, stats: TraceStats) -> Iterator[Transition]:
    """Keep only adjacent frames from one experiment, breaking memory across gaps."""
    previous: LocalObservationFrame | None = None
    last_sequence = last_time = -1
    reset = True
    for step in _lines(path, stats):
        if (
            step is None
            or step.response.sequence <= last_sequence
            or step.response.simulation_time_ms <= last_time
        ):
            stats.invalid_lines += 1
            previous = None
            reset = True
            continue
        frame = step.response
        stats.experiment_id = frame.experiment_id
        last_sequence, last_time = frame.sequence, frame.simulation_time_ms
        if previous is not None and previous.sequence == step.request.expected_sequence:
            stats.transitions += 1
            yield Transition(previous, step.request.actions, frame, reset)
            reset = False
        else:
            if step.request.expected_sequence != 0 or step.request.actions:
                stats.unpaired_requests += 1
            reset = True
        previous = frame
