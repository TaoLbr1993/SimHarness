"""Evaluate each driver independently against limits and matched historical runs."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import TypedDict

from trafficverse.domain.models.benchmark import (
    BenchmarkPlan,
    BenchmarkSummary,
    CaseResult,
    DriverResult,
    Metric,
    MetricCheck,
    Status,
    Unavailable,
)
from trafficverse.domain.models.strategy_lab import LabDriver, LabMetrics, LabReport, LabSpec

_MINIMUMS = frozenset({"min_gap_m", "min_ttc_s", "distance_m"})


def _coverage(
    spec: LabSpec, prefix_matches: bool, driver: LabDriver, metrics: LabMetrics
) -> Unavailable | None:
    if not prefix_matches:
        return "prefix_mismatch"
    if metrics.observed_ms != spec.duration_ms:
        return "incomplete_run"
    if driver == "agent" and metrics.controls <= metrics.rejected:
        return "no_agent_controls"
    if driver == "yield_merge" and metrics.controls <= metrics.rejected:
        return "no_yield_controls"
    return None


class SensingGrid(TypedDict):
    """Positions refer to the original cases so values and replay links stay together."""

    driver: LabDriver
    radii: list[float]
    intervals: list[int]
    indices: list[list[int | None]]
    unavailable: dict[int, Unavailable]


def sensing_grids(cases: Sequence[CaseResult]) -> list[SensingGrid]:
    """Vary exactly two inputs. A change to the roster does not change a driver's run."""
    groups: dict[tuple[str, str, LabDriver], dict[tuple[float, int], int]] = {}
    for index, case in enumerate(cases):
        if case.asset_sha256 is None or case.error_code:
            continue
        spec = case.spec
        fixed = spec.model_dump_json(exclude={"drivers", "radius_m", "decision_ms"})
        for driver in spec.drivers:
            group = groups.setdefault((fixed, case.asset_sha256, driver), {})
            group[spec.radius_m, spec.decision_ms] = index

    grids: list[SensingGrid] = []
    for (_, _, driver), positions in groups.items():
        radii = sorted({r for r, _ in positions})
        intervals = sorted({i for _, i in positions})
        # A diagonal sweep cannot isolate either parameter. Require a repeated
        # radius and a repeated interval, while retaining holes in partial grids.
        if min(len(radii), len(intervals)) < 2 or max(len(radii), len(intervals)) == len(positions):
            continue
        unavailable: dict[int, Unavailable] = {}
        for index in positions.values():
            case = cases[index]
            row = next(item for item in case.drivers if item.driver == driver)
            problem = _coverage(case.spec, case.prefix_matches, driver, row.metrics)
            if problem:
                unavailable[index] = problem
        grids.append(
            SensingGrid(
                driver=driver,
                radii=radii,
                intervals=intervals,
                indices=[[positions.get((r, i)) for i in intervals] for r in radii],
                unavailable=unavailable,
            )
        )
    return sorted(grids, key=lambda g: (g["driver"] == "native", g["driver"] != "balanced"))


def _reference(
    previous: BenchmarkSummary, spec: LabSpec, assets: str, driver: LabDriver
) -> tuple[LabMetrics | None, Unavailable | None]:
    # Adding a new driver should not invalidate the other independent runs.
    parameters = spec.model_dump(exclude={"drivers"})
    for candidate in previous.cases:
        if candidate.spec.model_dump(exclude={"drivers"}) != parameters:
            continue
        if candidate.error_code is not None:
            return None, "invalid_reference"
        if candidate.asset_sha256 != assets:
            return None, "different_assets"
        for row in candidate.drivers:
            if row.driver == driver:
                if _coverage(spec, candidate.prefix_matches, driver, row.metrics):
                    return None, "invalid_reference"
                return row.metrics, None
        return None, "no_matching_driver"
    return None, "no_matching_case"


def _metric(metrics: LabMetrics | None, name: Metric) -> float | None:
    if metrics is None:
        return None
    value = getattr(metrics, name)
    if value is None or not math.isfinite(value):
        return None
    return float(value)


def _check(
    metric: Metric,
    current: LabMetrics,
    limit: float,
    problem: Unavailable | None,
    *,
    historical: bool = False,
    previous: LabMetrics | None = None,
) -> MetricCheck:
    actual = _metric(current, metric)
    reference = _metric(previous, metric)
    higher = metric in _MINIMUMS
    target: float | None = limit
    if historical:
        target = None if reference is None else reference + (-limit if higher else limit)
    if actual is None or target is None:
        problem = problem or "missing_metric"
    if problem is not None or actual is None or target is None:
        status = "unavailable"
    elif (actual >= target if higher else actual <= target) or math.isclose(
        actual, target, rel_tol=0, abs_tol=1e-9
    ):
        status = "passed"
    else:
        status = "regressed" if historical else "failed"
    return MetricCheck(
        scope="baseline" if historical else "limit",
        metric=metric,
        operator=">=" if higher else "<=",
        actual=actual,
        target=target,
        reference=reference,
        status=status,
        reason=problem,
    )


def _driver_status(checks: Sequence[MetricCheck]) -> Status:
    if any(c.status in {"failed", "regressed"} for c in checks):
        return "failed"
    if any(c.status == "unavailable" for c in checks):
        return "incomparable"
    return "passed"


def assess(
    plan: BenchmarkPlan,
    report: LabReport,
    assets: str,
    previous: BenchmarkSummary | None,
) -> CaseResult:
    rows = []
    for episode in report.episodes:
        driver, metrics = episode.driver, episode.metrics
        problem = _coverage(report.spec, report.prefix_matches, driver, metrics)
        checks = [_check(k, metrics, v, problem) for k, v in plan.limits.items()]
        if previous is not None:
            historic, issue = _reference(previous, report.spec, assets, driver)
            checks.extend(
                _check(k, metrics, v, problem or issue, historical=True, previous=historic)
                for k, v in plan.max_regression.items()
            )
        rows.append(
            DriverResult(
                driver=driver, metrics=metrics, status=_driver_status(checks), checks=tuple(checks)
            )
        )
    return CaseResult(
        spec=report.spec,
        asset_sha256=assets,
        report_id=report.report_id,
        prefix_matches=report.prefix_matches,
        drivers=tuple(rows),
    )


def run_status(cases: Sequence[CaseResult]) -> Status:
    if not cases or any(case.error_code is not None for case in cases):
        return "error"
    statuses = {row.status for case in cases for row in case.drivers}
    if "failed" in statuses:
        return "failed"
    if "incomparable" in statuses:
        return "incomparable"
    return "passed"
