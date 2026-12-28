"""Calculate comparable per-tick measurements independently of a driver's sensing radius."""

from __future__ import annotations

from collections.abc import Callable
from math import sqrt
from typing import cast, get_args
from uuid import UUID

from trafficverse.application.vehicle_observation import local_observations
from trafficverse.domain.models.driving_policy import PolicyResponse
from trafficverse.domain.models.observation import LocalObservationFrame, VehicleObservation
from trafficverse.domain.models.simulation import SimulationFrame
from trafficverse.domain.models.strategy_lab import (
    LabDecision,
    LabDifference,
    LabDriver,
    LabEpisode,
    LabEvent,
    LabEventType,
    LabMetrics,
    LabSample,
    LabSpec,
    LabVehicle,
)
from trafficverse.domain.models.vehicle import VehicleState


def ego_frame(frame: SimulationFrame, radius_m: float) -> LocalObservationFrame:
    return local_observations(frame, radius_m=radius_m, vehicle_ids=("ego",))


def leader_gap(observation: VehicleObservation) -> tuple[str | None, float | None, float | None]:
    """Instantaneous same-lane bumper gap and closing TTC. No extrapolation across edges."""
    context = observation.driving_context
    if context is None or context.leader_id is None:
        return None, None, None
    for other in observation.nearby_vehicles:
        if other.vehicle.vehicle_id == context.leader_id and other.relative is not None:
            closing = -other.relative.speed_delta_mps
            gap = other.relative.bumper_gap_m
            ttc = gap / closing if gap is not None and closing > 1e-6 else None
            return context.leader_id, gap, ttc
    return None, None, None


def _pose(frame: SimulationFrame, vehicle: VehicleState) -> LabVehicle:
    road = frame.traffic.vehicle_road_context.get(vehicle.vehicle_id)
    length = road.vehicle_length_m if road is not None else None
    return LabVehicle(
        vehicle_id=vehicle.vehicle_id,
        x_m=round(vehicle.position.x, 3),
        y_m=round(vehicle.position.y, 3),
        heading_rad=round(vehicle.heading_rad, 5),
        speed_mps=round(vehicle.speed_mps, 4),
        length_m=length or 4.5,
        lane_id=vehicle.lane_id,
    )


def measure(
    frame: SimulationFrame,
    local: LocalObservationFrame,
    decision: LabDecision,
    previous_distance_m: float,
    step_ms: int,
) -> LabSample:
    traffic = frame.traffic
    # Covers the full bounded lab networks. Only the clipped 'local' goes to the driver.
    truth = ego_frame(frame, 1_000_000.0).observations
    ego = truth[0].ego if truth else None
    leader, gap, ttc = leader_gap(truth[0]) if truth else (None, None, None)
    rejected_ids = {
        event.payload["vehicle_id"]
        for event in frame.events
        if event.event_type == "vehicle.control.rejected"
        and isinstance(event.payload, dict)
        and isinstance(event.payload.get("vehicle_id"), str)
    }
    requested = decision.acceleration_mps2
    actual = ego.acceleration_mps2 if ego else None
    # Keep direction disagreements distinct from rejections. Motion can be constrained by
    # traffic rules or the engine, but the samples alone cannot establish a cause.
    opposite = (
        "ego" not in rejected_ids
        and requested is not None
        and actual is not None
        and ((requested >= 0.1 and actual <= -0.1) or (requested <= -0.1 and actual >= 0.1))
    )
    return LabSample(
        time_ms=traffic.simulation_time_ms,
        sequence=traffic.sequence,
        vehicles=tuple(_pose(frame, vehicle) for vehicle in traffic.vehicles),
        signals={signal.signal_id: signal.phase for signal in traffic.traffic_lights},
        speed_mps=ego.speed_mps if ego else None,
        acceleration_mps2=actual,
        opposite_acceleration=opposite,
        distance_m=previous_distance_m + (ego.speed_mps * step_ms / 1000 if ego else 0),
        leader_id=leader,
        gap_m=gap,
        ttc_s=ttc,
        observed_ids=tuple(
            other.vehicle.vehicle_id for obs in local.observations for other in obs.nearby_vehicles
        ),
        radius_m=local.radius_m,
        lead_rejected="lead" in rejected_ids,
        collision="ego" in traffic.collision_vehicle_ids,
        decision=decision.model_copy(update={"rejected": "ego" in rejected_ids}),
    )


def _rising_edges(
    samples: tuple[LabSample, ...],
    predicate: Callable[[LabSample], bool],
) -> tuple[LabSample, ...]:
    return tuple(
        sample
        for i, sample in enumerate(samples)
        if predicate(sample) and (i == 0 or not predicate(samples[i - 1]))
    )


def _events(
    spec: LabSpec,
    samples: tuple[LabSample, ...],
    brakes: tuple[LabSample, ...],
    collisions: tuple[LabSample, ...],
    driver: LabDriver,
) -> tuple[LabEvent, ...]:
    events: list[LabEvent] = []

    def add(kind: LabEventType, time_ms: int, vehicle_id: str | None = None) -> None:
        if samples[0].time_ms <= time_ms <= samples[-1].time_ms:
            events.append(LabEvent(kind=kind, time_ms=time_ms, vehicle_id=vehicle_id))

    pulses = [s for s in samples if s.lead_speed_request_mps is not None and not s.lead_rejected]
    if pulses:
        add("pulse_start", pulses[0].decision.observed_ms, "lead")
        add("pulse_end", pulses[-1].time_ms, "lead")
    for rejected in _rising_edges(samples, lambda s: s.lead_rejected):
        add("control_rejected", rejected.time_ms, "lead")
    if pulses and spec.scene == "lab-brake-wave":
        for car in ("lead", "ego", "trail", "tail"):
            times = (
                (v.speed_mps, s.time_ms)
                for s in samples
                if s.time_ms >= pulses[0].time_ms
                for v in s.vehicles
                if v.vehicle_id == car
            )
            minimum = min(times, default=None)
            if minimum is not None:
                events.append(
                    LabEvent(
                        kind="wave_min",
                        time_ms=minimum[1],
                        vehicle_id=car,
                        speed_mps=minimum[0],
                    )
                )
    if driver != "native" or spec.origin:
        add("handoff", max(spec.branch_ms, samples[0].time_ms), "ego")
    # Bookmark the first accepted request for each distinctive rule, never the replayed prefix.
    pending = set(get_args(PolicyResponse))
    for sample in samples:
        decision = sample.decision
        if decision.observed_ms < spec.branch_ms or decision.rejected:
            continue
        if decision.reason in pending:
            pending.remove(decision.reason)
            add(
                cast(PolicyResponse, decision.reason),
                sample.time_ms,
                decision.influence_id or "ego",
            )
    if spec.scene == "lab-merge":
        for car in ("ramp", "ego", "trail", "ramp_tail"):
            merged = next(
                (
                    s
                    for s in samples
                    if any(
                        v.vehicle_id == car and v.lane_id.startswith("outlet_") for v in s.vehicles
                    )
                ),
                None,
            )
            if merged:
                add("merged", merged.time_ms, car)
    if spec.scene == "lab-signal":
        green = next(
            (s for s in samples if s.signals.get("sumo-tls:square:3", "").upper() == "GREEN"), None
        )
        if green:
            add("green", green.time_ms, "ego")
        for car in ("lead", "ego", "trail"):
            crossed = next(
                (
                    s
                    for s in samples
                    if any(
                        v.vehicle_id == car and v.lane_id.startswith("east_out_")
                        for v in s.vehicles
                    )
                ),
                None,
            )
            if crossed:
                add("crossed", crossed.time_ms, car)
    for kind, group in (
        ("hard_brake", brakes),
        ("collision", collisions),
        ("control_rejected", _rising_edges(samples, lambda s: s.decision.rejected)),
        ("opposite_acceleration", _rising_edges(samples, lambda s: s.opposite_acceleration)),
    ):
        for sample in group:
            events.append(LabEvent(kind=kind, time_ms=sample.time_ms, vehicle_id="ego"))
    active = [s for s in samples if s.speed_mps is not None]
    for before, after in zip(samples, samples[1:], strict=False):
        if before.speed_mps is not None and after.speed_mps is None:
            add("departed", after.time_ms, "ego")
        if after.leader_id and before.leader_id != after.leader_id:
            add("leader_change", after.time_ms, after.leader_id)
    if active:
        slow = min(active, key=lambda s: s.speed_mps or 0)
        add("slowest", slow.time_ms, "ego")
        peak = min(active, key=lambda s: s.acceleration_mps2 or 0)
        if (peak.acceleration_mps2 or 0) < 0:
            add("peak_braking", peak.time_ms, "ego")
    gaps = [s for s in active if s.gap_m is not None]
    if gaps:
        closest = min(gaps, key=lambda s: s.gap_m or 0)
        add("closest", closest.time_ms, closest.leader_id)
    closing = [s for s in active if s.ttc_s is not None]
    if closing:
        approach = min(closing, key=lambda s: s.ttc_s or 0)
        add("min_ttc", approach.time_ms, approach.leader_id)
    return tuple(sorted(events, key=lambda event: event.time_ms))


def differences(episodes: list[LabEpisode], branch_ms: int) -> tuple[LabDifference, ...]:
    """Compare only simultaneous active ego samples, never extrapolate a departed vehicle."""
    baseline = {
        s.time_ms: s.speed_mps
        for s in episodes[0].samples
        if s.time_ms > branch_ms and s.speed_mps is not None
    }
    results = []
    for other in episodes[1:]:
        paired = (
            (s.speed_mps - baseline[s.time_ms], s.time_ms, s.speed_mps)
            for s in other.samples
            if s.time_ms in baseline and s.speed_mps is not None
        )
        peak = max(paired, key=lambda pair: abs(pair[0]), default=None)
        if peak is not None:
            delta, time_ms, speed = peak
            results.append(
                LabDifference(
                    driver=other.driver,
                    time_ms=time_ms,
                    native_speed_mps=baseline[time_ms],
                    driver_speed_mps=speed,
                    delta_mps=delta,
                )
            )
    return tuple(results)


def _rms_jerk(samples: tuple[LabSample, ...], step_ms: int) -> float | None:
    """Use consecutive engine responses, including ticks between scheduled decisions."""
    changes = [
        (after.acceleration_mps2 - before.acceleration_mps2) * 1000 / step_ms
        for before, after in zip(samples, samples[1:], strict=False)
        if after.time_ms - before.time_ms == step_ms
        and before.speed_mps is not None
        and after.speed_mps is not None
        and before.acceleration_mps2 is not None
        and after.acceleration_mps2 is not None
    ]
    return sqrt(sum(j * j for j in changes) / len(changes)) if changes else None


def summarize(
    spec: LabSpec,
    driver: LabDriver,
    experiment_id: UUID,
    samples: tuple[LabSample, ...],
    step_ms: int,
) -> LabEpisode:
    """Measure all motion. Attribute decisions only after handoff. Collision IDs are cumulative."""
    active = tuple(s for s in samples if s.speed_mps is not None)
    if not active:
        raise ValueError("the lab ego did not enter the scenario")
    brakes = _rising_edges(samples, lambda s: (s.acceleration_mps2 or 0) <= -3)
    collisions = _rising_edges(samples, lambda s: s.collision)[:1]
    new_inputs = tuple(s for s in samples if s.decision.observed_ms >= spec.branch_ms)
    observed_ms = len(active) * step_ms
    metrics = LabMetrics(
        observed_ms=observed_ms,
        distance_m=active[-1].distance_m,
        mean_speed_mps=active[-1].distance_m * 1000 / observed_ms,
        peak_braking_mps2=max(0.0, max(-(s.acceleration_mps2 or 0) for s in active)),
        hard_brakes=len(brakes),
        collisions=len(collisions),
        stopped_ms=sum((s.speed_mps or 0) < 0.1 for s in active) * step_ms,
        min_gap_m=min((s.gap_m for s in active if s.gap_m is not None), default=None),
        min_ttc_s=min((s.ttc_s for s in active if s.ttc_s is not None), default=None),
        risk_ms=sum(s.ttc_s is not None and s.ttc_s < 1.5 for s in active) * step_ms,
        decisions=sum(s.decision.reason not in ("waiting", "native") for s in new_inputs),
        controls=sum(
            s.decision.reason not in ("waiting", "native", "yield_engine") for s in new_inputs
        ),
        rejected=sum(s.decision.rejected for s in new_inputs),
        rms_jerk_mps3=_rms_jerk(new_inputs, step_ms),
    )
    return LabEpisode(
        driver=driver,
        experiment_id=experiment_id,
        metrics=metrics,
        samples=samples,
        events=_events(spec, samples, brakes, collisions, driver),
    )
