"""Thresholds are metric-specific and baseline comparisons require matching inputs."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import get_args
from uuid import uuid4

import pytest
from pydantic import ValidationError

from trafficverse.application.benchmark import assess, run_status, sensing_grids
from trafficverse.config.benchmark import load_benchmark
from trafficverse.domain.models.benchmark import BenchmarkPlan, BenchmarkSummary
from trafficverse.domain.models.driving_policy import PolicyName
from trafficverse.domain.models.strategy_lab import LabEpisode, LabMetrics, LabReport, LabSpec

ROOT = Path(__file__).resolve().parents[3]
ASSETS = "a" * 64


def _plan() -> BenchmarkPlan:
    case = LabSpec(
        scene="lab-brake-wave",
        engine="sumo",
        drivers=("native", "balanced"),
        duration_ms=20_000,
        branch_ms=3000,
        radius_m=100,
        decision_ms=50,
    )
    return BenchmarkPlan(
        cases=(case,),
        limits={"collisions": 0, "min_gap_m": 1.0, "hard_brakes": 2},
        max_regression={"min_gap_m": 0.25, "hard_brakes": 1},
    )


def _report(spec: LabSpec, **changes: object) -> LabReport:
    metrics = LabMetrics(
        observed_ms=20_000,
        distance_m=240,
        mean_speed_mps=12,
        peak_braking_mps2=3.0,
        hard_brakes=1,
        collisions=0,
        stopped_ms=0,
        min_gap_m=2.0,
        min_ttc_s=None,
        risk_ms=0,
        decisions=0,
        controls=0,
        rejected=0,
    )
    return LabReport(
        report_id=uuid4(),
        created_at=datetime.now(timezone.utc),
        spec=spec,
        step_ms=50,
        prefix_matches=True,
        network={},
        episodes=tuple(
            LabEpisode(
                driver=driver,
                experiment_id=uuid4(),
                events=(),
                samples=(),
                metrics=metrics if driver == "native" else metrics.model_copy(update=changes),
            )
            for driver in spec.drivers
        ),
    )


def _reference(plan: BenchmarkPlan) -> BenchmarkSummary:
    case = assess(plan, _report(plan.cases[0]), ASSETS, None)
    return BenchmarkSummary(
        run_id=uuid4(),
        created_at=datetime.now(timezone.utc),
        baseline_id=None,
        status="passed",
        limits=plan.limits,
        max_regression=plan.max_regression,
        cases=(case,),
    )


def test_default_suite_is_offline_and_agents_are_explicit(tmp_path: Path) -> None:
    path = ROOT / "configs/benchmark.yaml"
    plan = load_benchmark(path, include_agent=False)
    assert {case.scene for case in plan.cases} == {"lab-brake-wave", "lab-merge", "lab-signal"}
    assert all(c.engine == "sumo" and "agent" not in c.drivers for c in plan.cases)
    assert not sensing_grids([assess(plan, _report(c), ASSETS, None) for c in plan.cases])
    external = load_benchmark(path, include_agent=True)
    assert all(c.drivers.count("agent") == 1 for c in external.cases)
    config = tmp_path / "external.yaml"
    config.write_text(external.model_dump_json(), encoding="utf-8")
    with pytest.raises(ValueError, match="--agent-config"):
        load_benchmark(config, include_agent=False)


def test_policy_suite_covers_new_models_and_checks_jerk_without_inventing_legacy_data() -> None:
    path = ROOT / "configs/benchmark.policies.yaml"
    plan = load_benchmark(path, include_agent=False)
    assert len(plan.cases) == 3
    assert sum(len(c.drivers) for c in plan.cases) == 17
    assert set(get_args(PolicyName)) - {"eco"} <= {d for c in plan.cases for d in c.drivers}
    assert "merge_assist" in plan.cases[1].drivers
    assert "queue" in plan.cases[2].drivers
    case = assess(plan, _report(plan.cases[0], rms_jerk_mps3=11.0), ASSETS, None)
    assert case.drivers[0].checks[-1].reason == "missing_metric"
    assert case.drivers[1].checks[-1].status == "failed"
    with pytest.raises(ValueError, match="agent"):
        load_benchmark(path, include_agent=True)


def test_sensing_example_has_one_controlled_grid_and_native_reference() -> None:
    plan = load_benchmark(ROOT / "configs/benchmark.sensing.yaml", include_agent=False)
    assert len(plan.cases) == 9
    for spec in plan.cases:
        assert spec.engine == "sumo" and spec.scene == "lab-brake-wave"
        assert spec.drivers == ("native", "balanced")
        assert spec.branch_ms == 3000 and spec.duration_ms == 20_000
        assert spec.pulse and (spec.pulse.start_ms, spec.pulse.end_ms) == (5000, 9000)
    rows = [assess(plan, _report(c), ASSETS, None) for c in reversed(plan.cases)]
    balanced, native = sensing_grids(rows)
    assert balanced["driver"] == "balanced" and native["driver"] == "native"
    assert balanced["radii"] == [15, 30, 100]
    assert balanced["intervals"] == [50, 200, 500]
    assert balanced["indices"] == native["indices"] == [[8, 7, 6], [5, 4, 3], [2, 1, 0]]
    assert not balanced["unavailable"]


@pytest.mark.parametrize(
    ("change", "assets"),
    [
        ({"scene": "lab-signal"}, ASSETS),
        ({"engine": "highway"}, ASSETS),
        ({"branch_ms": 4000}, ASSETS),
        ({"duration_ms": 19_000}, ASSETS),
        ({"pulse": None}, ASSETS),
        ({}, "b" * 64),
    ],
)
def test_sensing_never_pools_incompatible_conditions(
    change: dict[str, object], assets: str
) -> None:
    plan = load_benchmark(ROOT / "configs/benchmark.sensing.yaml", include_agent=False)
    cases = [assess(plan, _report(c), ASSETS, None) for c in plan.cases]
    altered = plan.cases[4].model_copy(update=change)
    cases[4] = assess(plan, _report(altered), assets, None)
    groups = sensing_grids(cases)
    assert len(groups) == 2
    assert all(g["indices"][1] == [3, None, 5] for g in groups)
    assert sensing_grids([cases[0], cases[4], cases[8]]) == []


def test_sensing_preserves_missing_data_and_current_coverage_separately() -> None:
    plan = load_benchmark(ROOT / "configs/benchmark.sensing.yaml", include_agent=False)
    cases = [assess(plan, _report(c), ASSETS, None) for c in plan.cases[:4]]
    cases[1] = assess(plan, _report(cases[1].spec, observed_ms=950), ASSETS, None)
    cases[2] = assess(plan, _report(cases[2].spec, min_gap_m=None), ASSETS, None)
    balanced, native = sensing_grids(cases)
    assert balanced["unavailable"] == {1: "incomplete_run"}
    assert not native["unavailable"]
    assert balanced["indices"] == [[0, 1, 2], [3, None, None]]
    assert cases[2].drivers[1].metrics.min_gap_m is None
    assert cases[2].drivers[1].metrics.risk_ms == 0


def test_new_ego_collision_flag_fails_zero_limit_and_regresses_against_clean_run() -> None:
    plan = _plan().model_copy(update={"max_regression": {"collisions": 0.0}})
    case = assess(plan, _report(plan.cases[0], collisions=1), ASSETS, _reference(plan))
    assert case.drivers[0].status == "passed"
    checks = [check for check in case.drivers[1].checks if check.metric == "collisions"]
    assert [check.status for check in checks] == ["failed", "regressed"]
    assert checks[-1].reference == 0 and checks[-1].actual == 1


def test_threshold_and_regression_boundaries() -> None:
    plan = _plan()
    previous = _reference(plan)
    at_limit = _report(plan.cases[0], min_gap_m=1.75, hard_brakes=2)
    case = assess(plan, at_limit, ASSETS, previous)
    assert run_status([case]) == "passed"
    below_limit = _report(plan.cases[0], min_gap_m=1.74, hard_brakes=3)
    case = assess(plan, below_limit, ASSETS, previous)
    assert case.drivers[0].status == "passed"
    assert run_status([case]) == "failed"
    gap = [c for c in case.drivers[1].checks if c.metric == "min_gap_m"]
    assert [c.status for c in gap] == ["passed", "regressed"]
    assert gap[1].reference == 2.0 and gap[1].target == 1.75
    brakes = [c for c in case.drivers[1].checks if c.metric == "hard_brakes"]
    assert [c.status for c in brakes] == ["failed", "regressed"]


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"min_gap_m": None}, "missing_metric"),
        ({"min_gap_m": float("nan")}, "missing_metric"),
        ({"observed_ms": 19_950}, "incomplete_run"),
    ],
)
def test_missing_measurements_are_not_a_pass(changes: dict[str, object], reason: str) -> None:
    plan = _plan()
    case = assess(plan, _report(plan.cases[0], **changes), ASSETS, _reference(plan))
    assert run_status([case]) == "incomparable"
    assert any(c.reason == reason for c in case.drivers[1].checks)


@pytest.mark.parametrize(
    ("change", "assets", "reason"),
    [
        ({"engine": "highway"}, ASSETS, "no_matching_case"),
        ({"radius_m": 75.0}, ASSETS, "no_matching_case"),
        ({"decision_ms": 500}, ASSETS, "no_matching_case"),
        ({"branch_ms": 500}, ASSETS, "no_matching_case"),
        ({}, "b" * 64, "different_assets"),
    ],
)
def test_different_inputs_are_incomparable(
    change: dict[str, object], assets: str, reason: str
) -> None:
    plan = _plan()
    spec = plan.cases[0].model_copy(update=change)
    case = assess(plan, _report(spec), assets, _reference(plan))
    assert run_status([case]) == "incomparable"
    assert all(
        c.reason == reason for row in case.drivers for c in row.checks if c.scope == "baseline"
    )


@pytest.mark.parametrize("requested,rejected", [(0, 0), (3, 3)])
def test_missing_the_yield_window_is_inconclusive(requested: int, rejected: int) -> None:
    case = (
        _plan()
        .cases[0]
        .model_copy(
            update={"scene": "lab-merge", "drivers": ("native", "yield_merge"), "branch_ms": 9500}
        )
    )
    plan = _plan().model_copy(update={"cases": (case,)})
    result = assess(plan, _report(case, controls=requested, rejected=rejected), ASSETS, None)
    assert result.drivers[0].status == "passed"
    assert all(c.status == "unavailable" for c in result.drivers[1].checks)
    assert all(c.reason == "no_yield_controls" for c in result.drivers[1].checks)


def test_added_driver_keeps_old_baselines_and_requires_accepted_agent_controls() -> None:
    plan = _plan()
    previous = _reference(plan)
    spec = plan.cases[0].model_copy(update={"drivers": ("native", "balanced", "agent")})
    case = assess(plan, _report(spec, controls=1, rejected=1), ASSETS, previous)
    assert [r.status for r in case.drivers] == ["passed", "passed", "incomparable"]
    assert all(c.reason == "no_agent_controls" for c in case.drivers[2].checks)
    case = assess(plan, _report(spec, controls=1), ASSETS, previous)
    assert case.drivers[-1].checks[-1].reason == "no_matching_driver"


def test_prefix_mismatch_and_duplicate_cases_are_rejected() -> None:
    plan = _plan()
    report = _report(plan.cases[0]).model_copy(update={"prefix_matches": False})
    case = assess(plan, report, ASSETS, None)
    assert run_status([case]) == "incomparable"
    assert all(c.reason == "prefix_mismatch" for row in case.drivers for c in row.checks)
    with pytest.raises(ValidationError, match="repeated cases"):
        BenchmarkPlan(cases=plan.cases * 2, limits=plan.limits)


@pytest.mark.parametrize("value", [-1.0, True, float("inf"), float("nan")])
def test_invalid_thresholds_fail_configuration(value: object) -> None:
    with pytest.raises(ValidationError):
        BenchmarkPlan.model_validate({**_plan().model_dump(), "limits": {"min_gap_m": value}})
