"""Replay recorded observations through one trusted, explicitly selected Agent."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from uuid import uuid4

import yaml

from trafficverse.api.models import ExternalStepRequest, VehicleControlRequest
from trafficverse.domain.models.observation import VehicleObservation

from .agent import DrivingAgent
from .config import Binding
from .headless import load_headless_config
from .loader import load_agent
from .shadow_metrics import Proposals, ShadowMetrics, ShadowReport, StopReason
from .shadow_page import render_report
from .shadow_trace import TraceStats, transitions, valid_action
from .skills.provider import FileSkillProvider

logger = logging.getLogger(__name__)
_MAX_ROWS = 100_000


def _selected(item: VehicleObservation, binding: Binding, vehicle: str | None) -> bool:
    if vehicle is not None:
        return item.ego.vehicle_id == vehicle
    return (
        binding.all_vehicles
        or item.ego.vehicle_id in binding.vehicle_ids
        or item.ego.automation_level.value in binding.automation_levels
    )


def _propose(
    agent: DrivingAgent, sequence: int, observations: tuple[VehicleObservation, ...]
) -> Proposals:
    started = perf_counter_ns()
    try:
        allowed = {item.ego.vehicle_id for item in observations}
        proposals = []
        for value in agent.decide(observations):
            # Validate even instances constructed via model_copy/model_construct.
            raw = value.model_dump() if isinstance(value, VehicleControlRequest) else value
            action = VehicleControlRequest.model_validate(raw)
            if action.vehicle_id not in allowed or not valid_action(action):
                raise ValueError("Invalid vehicle or action")
            allowed.remove(action.vehicle_id)
            proposals.append(action)
        actions = ExternalStepRequest(expected_sequence=sequence, actions=tuple(proposals)).actions
    except Exception:
        # A wrapper's exception or validation error can contain private payloads.
        logger.warning("shadow.proposal_failed sequence=%s", sequence)
        return Proposals(failed=True, elapsed_ms=(perf_counter_ns() - started) / 1e6)
    return Proposals(actions=actions, elapsed_ms=(perf_counter_ns() - started) / 1e6)


def _evaluate(
    metrics: ShadowMetrics,
    trace: Path,
    binding: Binding,
    skills_directory: Path | None,
    vehicle: str | None,
    stride: int,
    limit: int,
    from_ms: int = 0,
) -> ShadowReport:
    stats = TraceStats()
    reason: StopReason = "eof"
    provider = FileSkillProvider(skills_directory)
    agent: DrivingAgent | None = None
    driver = ""
    for pair in transitions(trace, stats):
        # Validate and align the whole prefix, but start the stride, wrapper and
        # per-vehicle memory at the first qualifying decision input.
        if pair.before.simulation_time_ms < from_ms:
            stats.warmup_frames += 1
            continue
        if pair.reset_memory:
            agent = None
        selected = tuple(
            item for item in pair.before.observations if _selected(item, binding, vehicle)
        )
        if selected:
            if agent is None:
                # Defer loading until the first aligned matching frame. Reset
                # stateful wrappers as well as built-in Memory across corrupt gaps.
                try:
                    model = load_agent(binding)
                except Exception:
                    raise ValueError("Cannot load shadow wrapper. Check model settings") from None
                driver = type(model).__name__
                agent = DrivingAgent(binding, model, provider)
            stats.eligible_frames += 1
            if (stats.eligible_frames - 1) % stride == 0:
                if metrics.observations + len(selected) > _MAX_ROWS:
                    reason = "row_limit"
                    break
                result = _propose(agent, pair.before.sequence, selected)
                metrics.add(pair, tuple(item.ego.vehicle_id for item in selected), result)
                if metrics.frames >= limit:
                    reason = "limit"
                    break
        # Only the historical request belongs with this observed next state.
        # Include skipped transitions so sampling does not create fictitious gaps.
        if agent is not None and binding.memory.enabled:
            agent.record_transition(selected, pair.recorded, pair.after)
    return metrics.summary(
        driver=driver,
        vehicle=vehicle,
        from_ms=from_ms,
        stride=stride,
        limit=limit,
        trace=stats,
        stop_reason=reason,
    )


def run_shadow(
    *,
    trace: Path,
    agent_config: Path,
    output: Path,
    vehicle: str | None = None,
    from_ms: int = 0,
    stride: int = 1,
    limit: int = 500,
) -> int:
    """Write a bilingual proposal comparison without starting a simulation."""
    if isinstance(from_ms, bool) or not isinstance(from_ms, int) or from_ms < 0:
        raise ValueError("Expected --from-ms to be a non-negative integer")
    if not 1 <= limit <= 10_000 or not 1 <= stride <= 100_000:
        raise ValueError("Expected limit in 1..10000 and stride in 1..100000")
    if vehicle is not None and (not vehicle.strip() or len(vehicle) > 200):
        raise ValueError("Vehicle identifier must contain 1 to 200 characters")
    if not trace.is_file():
        raise ValueError("Expected a local steps.jsonl file")
    if not agent_config.is_file():
        raise ValueError("Expected a local headless agent configuration")
    try:
        config = load_headless_config(agent_config)
    except (OSError, ValueError, yaml.YAMLError):
        raise ValueError("Cannot read the shadow agent's headless configuration") from None
    if len(config.bindings) != 1:
        raise ValueError("Shadow evaluation requires exactly one binding")
    folder = output / str(uuid4())
    try:
        output.mkdir(parents=True, exist_ok=True)
        # Stream CSV rows to disk and publish only complete runs.
        with TemporaryDirectory(dir=output, prefix=".shadow-") as staging:
            pending = Path(staging) / "report"
            pending.mkdir()
            with (pending / "comparisons.csv").open(
                "w", encoding="utf-8-sig", newline=""
            ) as stream:
                report = _evaluate(
                    ShadowMetrics(stream),
                    trace,
                    config.bindings[0],
                    config.skills_directory,
                    vehicle,
                    stride,
                    limit,
                    from_ms=from_ms,
                )
            (pending / "summary.json").write_text(
                report.model_dump_json(indent=2), encoding="utf-8"
            )
            (pending / "report.html").write_text(render_report(report, "zh"), encoding="utf-8")
            (pending / "report.en.html").write_text(render_report(report, "en"), encoding="utf-8")
            pending.rename(folder)
    except OSError:
        raise ValueError("Cannot read trace or write the shadow report directory") from None
    print(
        json.dumps(
            {
                "ok": True,
                "mode": report.mode,
                **({"from_ms": report.from_ms} if report.from_ms else {}),
                "frames": report.frames,
                "observations": report.observations,
                "changed": report.changed,
                "shadow_coverage": report.shadow_coverage,
                "fallback_count": report.fallback_count,
                "failed_frames": report.failed_frames,
                "stop_reason": report.stop_reason,
                "output": str(folder),
                "report": str(folder / "report.html"),
                "report_en": str(folder / "report.en.html"),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0
