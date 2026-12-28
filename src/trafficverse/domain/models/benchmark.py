"""Portable benchmark conditions and results without model credentials or prompts."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from trafficverse.domain.models.common import StrictModel
from trafficverse.domain.models.strategy_lab import LabDriver, LabMetrics, LabSpec

Metric = Literal[
    "collisions",
    "min_gap_m",
    "hard_brakes",
    "peak_braking_mps2",
    "rms_jerk_mps3",
    "min_ttc_s",
    "risk_ms",
    "rejected",
    "distance_m",
    "stopped_ms",
]
Threshold = Annotated[float, Field(ge=0, allow_inf_nan=False, strict=True)]
Status = Literal["passed", "failed", "incomparable", "error"]
Unavailable = Literal[
    "prefix_mismatch",
    "incomplete_run",
    "no_agent_controls",
    "no_yield_controls",
    "missing_metric",
    "no_matching_case",
    "different_assets",
    "no_matching_driver",
    "invalid_reference",
]


class BenchmarkPlan(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    cases: tuple[LabSpec, ...] = Field(min_length=1)
    limits: dict[Metric, Threshold] = Field(min_length=1)
    max_regression: dict[Metric, Threshold] = Field(default_factory=dict)

    @model_validator(mode="after")
    def unique_conditions(self) -> BenchmarkPlan:
        # A driver roster change can be compared on the common policies.
        keys = [case.model_dump_json(exclude={"drivers"}) for case in self.cases]
        if len(set(keys)) != len(keys):
            raise ValueError("Combine drivers for repeated cases with identical settings.")
        return self


class MetricCheck(StrictModel):
    scope: Literal["limit", "baseline"]
    metric: Metric
    operator: Literal[">=", "<="]
    actual: float | None = Field(allow_inf_nan=False)
    target: float | None = Field(allow_inf_nan=False)
    reference: float | None = Field(default=None, allow_inf_nan=False)
    status: Literal["passed", "failed", "regressed", "unavailable"]
    reason: Unavailable | None = None


class DriverResult(StrictModel):
    driver: LabDriver
    metrics: LabMetrics
    status: Status
    checks: tuple[MetricCheck, ...] = Field(min_length=1)


class CaseResult(StrictModel):
    spec: LabSpec
    report_id: UUID | None
    asset_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    prefix_matches: bool
    drivers: tuple[DriverResult, ...]
    error_code: str | None = None

    @model_validator(mode="after")
    def check_identity(self) -> CaseResult:
        if self.error_code is None:
            if self.report_id is None or self.asset_sha256 is None:
                raise ValueError("A completed case requires a report and asset fingerprint.")
            if tuple(item.driver for item in self.drivers) != self.spec.drivers:
                raise ValueError("The case must contain exactly the configured drivers in order.")
        elif self.drivers or self.report_id is not None:
            raise ValueError("A failed run cannot publish a replay.")
        return self


class BenchmarkSummary(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    run_id: UUID
    created_at: AwareDatetime
    baseline_id: UUID | None
    status: Status
    limits: dict[Metric, Threshold] = Field(min_length=1)
    max_regression: dict[Metric, Threshold]
    cases: tuple[CaseResult, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def unambiguous_results(self) -> BenchmarkSummary:
        BenchmarkPlan(cases=tuple(c.spec for c in self.cases), limits=self.limits)
        return self
