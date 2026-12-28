"""Run policies against identical isolated scenarios through the external-step protocol."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from uuid import UUID, uuid4

from pydantic import JsonValue, TypeAdapter

from trafficverse.application.lab_telemetry import (
    differences,
    ego_frame,
    leader_gap,
    measure,
    summarize,
)
from trafficverse.controllers.driving_policies import decide
from trafficverse.domain.enums import ErrorCode, LaneChangeDirection
from trafficverse.domain.errors import TrafficVerseError
from trafficverse.domain.models.observation import LocalObservationFrame
from trafficverse.domain.models.strategy_lab import (
    LabDecision,
    LabDriver,
    LabEpisode,
    LabMetrics,
    LabReference,
    LabReferencePoint,
    LabReport,
    LabSample,
    LabSpec,
)
from trafficverse.domain.models.vehicle import ControlCommand
from trafficverse.ports.strategy_lab import LabAgentPort, LabRuntimePort, LabStepPort

Progress = Callable[[LabDriver, float], None]
ArmResult = Callable[[LabDriver, LabMetrics], None]
RecordStep = Callable[[LabDriver, int, Mapping[str, ControlCommand], LocalObservationFrame], None]
Action = tuple[ControlCommand | None, LabDecision]


class LabCancelled(Exception):
    """Stop at a tick boundary, releasing the current simulator before acknowledging."""


def _action(
    driver: LabDriver,
    local: LocalObservationFrame,
    agent: LabAgentPort | None,
) -> Action:
    now_ms = local.simulation_time_ms
    obs = local.observations[0]
    leader, gap, _ = leader_gap(obs)
    if driver == "agent":
        if agent is None:
            raise ValueError("use --agent-config to supply a local agent")
        command = agent.decide(local)
        return command, LabDecision(
            reason="agent" if command else "yield_engine",
            observed_ms=now_ms,
            leader_id=leader,
            observed_gap_m=gap,
            acceleration_mps2=command.desired_acceleration_mps2 if command else None,
            speed_mps=(0 if command.stop_requested else command.desired_speed_mps)
            if command
            else None,
            stop_requested=bool(command and command.stop_requested),
            lane_change=command.lane_change.value
            if command and command.lane_change != LaneChangeDirection.NONE
            else None,
        )
    if driver == "yield_merge":
        # An explicit open-loop control experiment, not a sensor-derived policy.
        if 1500 <= now_ms < 9000:
            return ControlCommand(desired_speed_mps=12), LabDecision(
                reason="yield_merge",
                observed_ms=now_ms,
                speed_mps=12,
                leader_id=leader,
                observed_gap_m=gap,
            )
        return None, LabDecision(reason="yield_engine", observed_ms=now_ms)
    if driver == "native":
        return None, LabDecision(reason="native", observed_ms=now_ms)
    choice = decide(driver, obs)
    command = choice.command
    return command, LabDecision(
        reason=choice.reason,
        observed_ms=now_ms,
        acceleration_mps2=command.desired_acceleration_mps2 if command else None,
        target_speed_mps=choice.target_speed_mps,
        leader_id=choice.leader_id,
        influence_id=choice.influence_id,
        observed_gap_m=choice.gap_m,
        desired_gap_m=choice.desired_gap_m,
    )


def _pulse_active(spec: LabSpec, now_ms: int, last: LabSample | None) -> bool:
    return (
        spec.pulse is not None
        and spec.pulse.start_ms <= now_ms < spec.pulse.end_ms
        and last is not None
        and any(v.vehicle_id == "lead" for v in last.vehicles)
    )


def branch_source(spec: LabSpec, parent: LabReport | None) -> LabEpisode | None:
    """Permit forks only from recorded inputs at real ticks on the same road and engine."""
    if spec.origin is None:
        return None
    if parent is None or parent.report_id != spec.origin.report_id:
        raise TrafficVerseError(ErrorCode.RESOURCE_NOT_FOUND, "branch source not found")
    if (spec.scene, spec.engine, spec.pulse) != (
        parent.spec.scene,
        parent.spec.engine,
        parent.spec.pulse,
    ):
        raise TrafficVerseError(
            ErrorCode.SCENARIO_VALIDATION_FAILED, "a fork must preserve scene, engine and pulse"
        )
    for episode in parent.episodes:
        if episode.driver != spec.origin.driver:
            continue
        prefix = episode.samples[: spec.branch_ms // 50]
        if (
            len(prefix) * 50 == spec.branch_ms
            and prefix[-1].speed_mps is not None
            and all(
                s.time_ms == i * 50 and s.decision.observed_ms == s.time_ms - 50
                for i, s in enumerate(prefix, 1)
            )
        ):
            # Earlier portable reports only stored one radius for the entire arm.
            if any(s.radius_m is None for s in prefix):
                return episode.model_copy(
                    update={
                        "samples": tuple(
                            s
                            if s.radius_m
                            else s.model_copy(update={"radius_m": parent.spec.radius_m})
                            for s in episode.samples
                        )
                    }
                )
            return episode
    raise TrafficVerseError(
        ErrorCode.SCENARIO_VALIDATION_FAILED, "select an available episode and active ego frame"
    )


def _recorded_control(intent: LabDecision) -> ControlCommand | None:
    if intent.reason in {"native", "waiting", "yield_engine"}:
        return None
    return ControlCommand(
        desired_speed_mps=None if intent.stop_requested else intent.speed_mps,
        desired_acceleration_mps2=intent.acceleration_mps2,
        stop_requested=intent.stop_requested,
        lane_change=LaneChangeDirection(intent.lane_change or "NONE"),
    )


async def _drive(
    runtime: LabStepPort,
    spec: LabSpec,
    driver: LabDriver,
    agent: LabAgentPort | None,
    progress: Callable[[float], None],
    source: LabEpisode | None,
    record_step: RecordStep | None,
) -> tuple[LabSample, ...]:
    if runtime.step_ms != 50:
        raise ValueError("strategy lab networks require a 50 ms physics step")
    samples: list[LabSample] = []
    collision_seen = False
    before: LocalObservationFrame | None = None
    next_due_ms = spec.branch_ms
    while not samples or samples[-1].time_ms < spec.duration_ms:
        last = samples[-1] if samples else None
        now_ms = last.time_ms if last else 0
        progress(now_ms / spec.duration_ms)
        controlled = driver != "native" and now_ms >= spec.branch_ms
        intent = LabDecision(
            reason="waiting" if controlled and before else "native", observed_ms=now_ms
        )
        command = None
        controls: dict[str, ControlCommand] = {}
        if _pulse_active(spec, now_ms, last) and spec.pulse:
            controls["lead"] = ControlCommand(desired_speed_mps=spec.pulse.speed_mps)
        due = controlled and now_ms >= next_due_ms and before and before.observations
        if source is not None and now_ms < spec.branch_ms:
            intent = source.samples[len(samples)].decision
            command = _recorded_control(intent)
        elif due and before:
            command, intent = _action(driver, before, agent)
            next_due_ms = now_ms + spec.decision_ms
        if command:
            controls["ego"] = command
        frame = await runtime.step_external(last.sequence if last else 0, controls)
        if frame.traffic.simulation_time_ms != now_ms + runtime.step_ms:
            raise TrafficVerseError(ErrorCode.SUMO_TIME_MISMATCH, "invalid comparison time step")
        radius = spec.radius_m
        if source and frame.traffic.simulation_time_ms < spec.branch_ms:
            radius = source.samples[len(samples)].radius_m or radius
        after = ego_frame(frame, radius)
        if record_step is not None:
            record_step(driver, last.sequence if last else 0, controls, after)
        if due and before and driver == "agent" and agent:
            agent.record_transition(before, command, after)
        sample = measure(frame, after, intent, last.distance_m if last else 0, runtime.step_ms)
        lead = controls.get("lead")
        samples.append(
            sample.model_copy(
                update={
                    "collision": sample.collision and not collision_seen,
                    "lead_speed_request_mps": lead.desired_speed_mps if lead else None,
                }
            )
        )
        collision_seen = collision_seen or sample.collision
        before = after
        if frame.traffic.episode_ended:
            break
    return tuple(samples)


def _prefix_matches(episodes: list[LabEpisode], branch_ms: int, source: LabEpisode | None) -> bool:
    """Compare every visible pose, speed and signal including the branch input."""

    def prefix(episode: LabEpisode) -> list[tuple[object, ...]]:
        return [
            (
                s.time_ms,
                s.sequence,
                s.vehicles,
                s.signals,
                s.collision,
                s.leader_id,
                s.decision.rejected,
                s.lead_rejected,
                tuple(
                    round(value, 7) if value is not None else None
                    for value in (s.speed_mps, s.acceleration_mps2, s.gap_m, s.ttc_s)
                ),
            )
            for s in episode.samples
            if s.time_ms <= max(branch_ms, 50)
        ]

    baseline = prefix(source or episodes[0])
    return len(baseline) == max(branch_ms // 50, 1) and all(
        prefix(other) == baseline for other in episodes
    )


def _reference(parent: LabReport | None, source: LabEpisode | None) -> LabReference | None:
    if source is None or parent is None:
        return None
    return LabReference(
        driver=source.driver,
        duration_ms=parent.spec.duration_ms,
        radius_m=parent.spec.radius_m,
        decision_ms=parent.spec.decision_ms,
        metrics=source.metrics,
        samples=tuple(
            LabReferencePoint(
                time_ms=sample.time_ms,
                speed_mps=sample.speed_mps,
                acceleration_mps2=sample.acceleration_mps2,
                gap_m=sample.gap_m,
                ttc_s=sample.ttc_s,
            )
            for sample in source.samples
        ),
    )


async def compare(
    runtime: LabRuntimePort,
    spec: LabSpec,
    report_id: UUID,
    created_at: datetime,
    progress: Progress,
    agent: LabAgentPort | None = None,
    parent: LabReport | None = None,
    *,
    record_step: RecordStep | None = None,
    on_result: ArmResult | None = None,
) -> LabReport:
    """Compare each driver in a fresh engine, never mutating an existing interactive run."""
    if ("agent" in spec.drivers) != (agent is not None):
        raise ValueError("the agent variant requires exactly one explicit --agent-config")
    source = branch_source(spec, parent)
    episodes: list[LabEpisode] = []
    network = TypeAdapter(dict[str, JsonValue]).validate_python(runtime.network(spec))
    for index, driver in enumerate(spec.drivers):

        def step(fraction: float, position: int = index, name: LabDriver = driver) -> None:
            progress(name, (position + fraction) / len(spec.drivers))

        step(0)
        experiment_id = uuid4()
        async with runtime.open(spec, experiment_id) as engine:
            samples = await _drive(engine, spec, driver, agent, step, source, record_step)
            episodes.append(summarize(spec, driver, experiment_id, samples, engine.step_ms))
        if on_result is not None:
            on_result(driver, episodes[-1].metrics)
        step(1)
    return LabReport(
        report_id=report_id,
        spec=spec,
        created_at=created_at,
        step_ms=50,
        network=network,
        prefix_matches=_prefix_matches(episodes, spec.branch_ms, source),
        episodes=tuple(episodes),
        differences=differences(episodes, spec.branch_ms),
        reference=_reference(parent, source),
    )
