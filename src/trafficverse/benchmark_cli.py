"""Batch strategy lab runs, preserve their replays and emit CI-friendly results."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from trafficverse.adapters.persistence.lab_store import FileLabStore
from trafficverse.agent_harness.lab_driver import load_lab_driver
from trafficverse.api.lab_page import LabPage
from trafficverse.application.benchmark import assess, run_status, sensing_grids
from trafficverse.application.lab_experiment import compare
from trafficverse.bootstrap import LabRuntime
from trafficverse.config.benchmark import load_benchmark
from trafficverse.config.loader import load_scenario
from trafficverse.domain.errors import TrafficVerseError
from trafficverse.domain.models.benchmark import BenchmarkSummary, CaseResult
from trafficverse.domain.models.strategy_lab import LabDriver, LabMetrics, LabReport, LabSpec
from trafficverse.maps.sumo_package import load_sumo_package

_EXIT = {"passed": 0, "failed": 1, "error": 2, "incomparable": 3}
Traces = dict[str, dict[str, list[float | None]]]


def _assets(root: Path, spec: LabSpec) -> str:
    directory = root / "configs/maps" / spec.scene
    package = load_sumo_package(directory / f"{spec.scene}.sumocfg", allowed_root=directory)
    digest = hashlib.sha256()
    for name in package.files:
        # Normalize text checkouts so a Windows checkout matches the same inputs on CI.
        data = (directory / name).read_bytes().replace(b"\r\n", b"\n")
        digest.update(name.encode("utf-8") + b"\0" + hashlib.sha256(data).digest())
    return digest.hexdigest()


def _trace(report: LabReport) -> dict[str, list[float | None]]:
    speeds: dict[str, list[float | None]] = {}
    for episode in report.episodes:
        samples = episode.samples
        # Only the thumbnail is sampled. Full 50 ms poses stay in the individual replay.
        count = min(80, len(samples))
        speeds[episode.driver] = [
            samples[round(i * (len(samples) - 1) / max(1, count - 1))].speed_mps
            for i in range(count)
        ]
    return speeds


def _read_baseline(path: Path) -> BenchmarkSummary:
    try:
        return BenchmarkSummary.model_validate_json(path.read_bytes())
    except (OSError, ValidationError) as error:
        raise ValueError("Expected a readable benchmark summary.json as --baseline.") from error


def _csv(directory: Path, summary: BenchmarkSummary) -> None:
    with (
        (directory / "summary.csv").open("w", encoding="utf-8-sig", newline="") as rows,
        (directory / "checks.csv").open("w", encoding="utf-8-sig", newline="") as details,
    ):
        results, checks = csv.writer(rows), csv.writer(details)
        common = ("case", "scene", "engine", "driver")
        results.writerow([*common, "status", "replay", "error", *LabMetrics.model_fields])
        checks.writerow(
            [
                *common,
                "scope",
                "metric",
                "status",
                "reason",
                "actual",
                "operator",
                "target",
                "reference",
                "delta",
            ]
        )
        for index, case in enumerate(summary.cases, 1):
            key = (index, case.spec.scene, case.spec.engine)
            if case.error_code:
                results.writerow(
                    [*key, "", "error", "", case.error_code, *([""] * len(LabMetrics.model_fields))]
                )
                continue
            path = f"reports/{case.report_id}/report.html"
            for row in case.drivers:
                results.writerow(
                    [
                        *key,
                        row.driver,
                        row.status,
                        path,
                        "",
                        *row.metrics.model_dump().values(),
                    ]
                )
                for check in row.checks:
                    delta = (
                        check.actual - check.reference
                        if check.reference is not None and check.actual is not None
                        else None
                    )
                    checks.writerow(
                        [
                            *key,
                            row.driver,
                            check.scope,
                            check.metric,
                            check.status,
                            check.reason,
                            check.actual,
                            check.operator,
                            check.target,
                            check.reference,
                            delta,
                        ]
                    )


def _publish(
    directory: Path, template: str, language: str, summary: BenchmarkSummary, traces: Traces
) -> None:
    _csv(directory, summary)
    payload = summary.model_dump_json(indent=2)
    grids = json.dumps(sensing_grids(summary.cases), allow_nan=False)
    html = (
        template.replace("{{language}}", "en" if language == "en" else "zh-CN")
        .replace("{{grids}}", grids)
        .replace("{{traces}}", json.dumps(traces, allow_nan=False).replace("<", "\\u003c"))
        .replace("{{summary}}", payload.replace("<", "\\u003c"))
    )
    (directory / "index.html").write_text(html, encoding="utf-8")
    # Publish summary.json last. A partial write cannot become the next baseline.
    temporary = directory / "summary.tmp"
    temporary.write_text(payload + "\n", encoding="utf-8")
    temporary.replace(directory / "summary.json")


def run_benchmark(
    root: Path,
    config: Path,
    agent_config: Path | None,
    baseline: Path | None,
    output: Path,
    language: str,
) -> int:
    """Run isolated cases sequentially so the same host can be used for CI and the UI."""
    plan = load_benchmark(config, include_agent=agent_config is not None)
    previous = _read_baseline(baseline) if baseline is not None else None
    if previous is not None and not plan.max_regression:
        raise ValueError("Using --baseline requires at least one max_regression setting.")
    runtime = LabRuntime(root, load_scenario(root / "configs/scenarios/core-run-town04.yaml"))
    run_id, created = uuid4(), datetime.now(timezone.utc)
    directory = output.resolve() / str(run_id)
    pages = LabPage(root / "ui/web/lab")
    store = FileLabStore(directory / "reports")
    try:
        web = root / "ui/web/benchmark"
        template = (web / "index.html").read_text(encoding="utf-8")
        template = template.replace(
            "{{sensing_css}}", (web / "sensing.css").read_text(encoding="utf-8")
        ).replace("{{sensing_js}}", (web / "sensing.js").read_text(encoding="utf-8"))
        directory.mkdir(parents=True, exist_ok=False)
    except OSError as error:
        raise ValueError(
            "Cannot load the benchmark page or create its output directory."
        ) from error
    cases: list[CaseResult] = []
    traces: Traces = {}
    for index, spec in enumerate(plan.cases, 1):
        # A custom wrapper may have its own state beyond the lab's per-episode
        # memory. Give each independent case a fresh wrapper.
        agent = load_lab_driver(agent_config) if agent_config is not None else None
        label = f"[{index}/{len(plan.cases)}] {spec.engine} · {spec.scene}"
        last: LabDriver | None = None

        def progress(driver: LabDriver, fraction: float, title: str = label) -> None:
            nonlocal last
            if driver != last:
                print(f"{title} · {driver} ({fraction:.0%})", file=sys.stderr)
                last = driver

        try:
            assets = _assets(root, spec)
            report = asyncio.run(
                compare(
                    runtime,
                    spec,
                    uuid4(),
                    datetime.now(timezone.utc),
                    progress,
                    agent=agent,
                )
            )
            result = assess(plan, report, assets, previous)
            store.save(report)
            folder = store.root / str(report.report_id)
            (folder / "report.html").write_text(
                pages.render(spec, report, language), encoding="utf-8"
            )
            traces[str(report.report_id)] = _trace(report)
        except (TrafficVerseError, OSError, ValueError, ImportError, RuntimeError) as error:
            # Do not export configuration snippets, provider responses or model secrets.
            code = (
                error.code.value if isinstance(error, TrafficVerseError) else type(error).__name__
            )
            print(f"{label} · {code}", file=sys.stderr)
            result = CaseResult(
                spec=spec, report_id=None, prefix_matches=False, drivers=(), error_code=code
            )
        cases.append(result)
    summary = BenchmarkSummary(
        run_id=run_id,
        created_at=created,
        baseline_id=previous.run_id if previous else None,
        status=run_status(cases),
        limits=plan.limits,
        max_regression=plan.max_regression,
        cases=tuple(cases),
    )
    try:
        _publish(directory, template, language, summary, traces)
    except OSError as error:
        raise ValueError("Could not write the benchmark summary.") from error
    print(
        json.dumps(
            {
                "run_id": str(run_id),
                "status": summary.status,
                "exit_code": _EXIT[summary.status],
                "cases": len(cases),
                "drivers": sum(len(case.drivers) for case in cases),
                "summary": str(directory / "summary.json"),
                "html": str(directory / "index.html"),
            },
            ensure_ascii=False,
        )
    )
    return _EXIT[summary.status]
