"""Read a local benchmark plan without initializing any models."""

from pathlib import Path

import yaml
from pydantic import ValidationError

from trafficverse.domain.models.benchmark import BenchmarkPlan
from trafficverse.domain.models.strategy_lab import MAX_LAB_DRIVERS, LabSpec


def load_benchmark(path: Path, *, include_agent: bool) -> BenchmarkPlan:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        plan = BenchmarkPlan.model_validate(data)
    except ValidationError as error:
        field = error.errors(include_input=False, include_url=False)[0]
        location = ".".join(map(str, field["loc"])) or "plan"
        raise ValueError(f"Invalid benchmark {location}: {field['msg']}") from None
    except (OSError, yaml.YAMLError) as error:
        raise ValueError(f"Cannot read benchmark plan: {path}") from error
    cases: list[LabSpec] = []
    for spec in plan.cases:
        if "agent" in spec.drivers and not include_agent:
            raise ValueError("An agent driver requires an explicit --agent-config.")
        if include_agent and "agent" not in spec.drivers:
            if len(spec.drivers) == MAX_LAB_DRIVERS:
                raise ValueError(
                    f"Remove one driver from {spec.scene} to make room for the agent "
                    f"(maximum {MAX_LAB_DRIVERS} per case)."
                )
            spec = LabSpec.model_validate(
                {**spec.model_dump(), "drivers": (*spec.drivers, "agent")}
            )
        cases.append(spec)
    return BenchmarkPlan(cases=tuple(cases), limits=plan.limits, max_regression=plan.max_regression)
