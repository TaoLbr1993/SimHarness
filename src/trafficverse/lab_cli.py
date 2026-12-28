"""Command-line composition for comparisons with no desktop or network server."""

from __future__ import annotations

import asyncio
import csv
import json
import sys
from collections.abc import Mapping
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TextIO
from uuid import uuid4

from trafficverse.adapters.persistence.lab_store import FileLabStore
from trafficverse.agent_harness.lab_driver import load_lab_driver
from trafficverse.api.lab_page import LabPage
from trafficverse.api.models import ExternalLocalStepRequest, VehicleControlRequest
from trafficverse.application.lab_experiment import RecordStep, compare
from trafficverse.bootstrap import LabRuntime
from trafficverse.config.lab import load_lab_spec
from trafficverse.config.loader import load_scenario
from trafficverse.domain.models.observation import LocalObservationFrame
from trafficverse.domain.models.strategy_lab import MAX_LAB_DRIVERS, LabDriver, LabReport, LabSpec
from trafficverse.domain.models.vehicle import ControlCommand


def _trace_writer(folder: Path, stack: ExitStack) -> RecordStep:
    """Stream exact inputs alongside each resulting ego view in the headless JSONL format."""
    folder.mkdir()
    files: dict[LabDriver, TextIO] = {}

    def write(
        driver: LabDriver,
        expected: int,
        controls: Mapping[str, ControlCommand],
        after: LocalObservationFrame,
    ) -> None:
        if driver not in files:
            path = folder / f"{driver}.jsonl"
            files[driver] = stack.enter_context(path.open("x", encoding="utf-8"))
        request = ExternalLocalStepRequest(
            expected_sequence=expected,
            radius_m=after.radius_m,
            vehicle_ids=("ego",),
            include_road_context=True,
            actions=tuple(
                VehicleControlRequest(
                    vehicle_id=vehicle_id,
                    desired_acceleration_mps2=command.desired_acceleration_mps2,
                    desired_speed_mps=command.desired_speed_mps,
                    lane_change=command.lane_change,
                    stop_requested=command.stop_requested,
                )
                for vehicle_id, command in controls.items()
            ),
        )
        record = {
            "request": request.model_dump(mode="json"),
            "response": after.model_dump(mode="json"),
        }
        files[driver].write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")

    return write


def _write_metrics(path: Path, report: LabReport) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["driver", *report.episodes[0].metrics.model_dump()])
        for episode in report.episodes:
            writer.writerow([episode.driver, *episode.metrics.model_dump().values()])


def run_lab(
    root: Path,
    config: Path,
    agent_config: Path | None,
    output: Path,
    language: str,
    scene: str | None,
    engine: str | None,
    *,
    record_steps: bool = False,
    drivers: tuple[LabDriver, ...] | None = None,
) -> int:
    """Compare controlled ego episodes; include a custom binding only by explicit opt-in."""
    settings = load_lab_spec(config).model_dump()
    if scene is not None and scene != settings["scene"]:
        settings.update(scene=scene, pulse=None, branch_ms=0)
        settings["drivers"] = [d for d in settings["drivers"] if d != "yield_merge"]
        if scene == "lab-merge" and len(settings["drivers"]) < MAX_LAB_DRIVERS:
            settings["drivers"].insert(1, "yield_merge")
    if engine:
        settings["engine"] = engine
    if drivers is not None:
        settings["drivers"] = list(drivers) if "native" in drivers else ["native", *drivers]
    if agent_config and "agent" not in settings["drivers"]:
        settings["drivers"] = [*settings["drivers"], "agent"]
    if not agent_config and "agent" in settings["drivers"]:
        raise ValueError("An agent driver requires an explicit --agent-config.")
    if len(settings["drivers"]) > MAX_LAB_DRIVERS:
        raise ValueError(
            f"Choose at most {MAX_LAB_DRIVERS} drivers including native and any agent."
        )
    spec = LabSpec.model_validate(settings)
    runtime = LabRuntime(root, load_scenario(root / "configs/scenarios/core-run-town04.yaml"))
    last: LabDriver | None = None

    def progress(driver: LabDriver, fraction: float) -> None:
        nonlocal last
        if driver != last:
            print(f"[{fraction:4.0%}] {spec.engine} · {spec.scene} · {driver}", file=sys.stderr)
            last = driver

    store = FileLabStore(output)
    store.root.mkdir(parents=True, exist_ok=True)
    # Publish a complete run in one rename. A failed arm must not leave partial traces in history.
    with TemporaryDirectory(dir=store.root, prefix=".comparison-") as work:
        staging = Path(work)
        with ExitStack() as stack:
            report = asyncio.run(
                compare(
                    runtime,
                    spec,
                    uuid4(),
                    datetime.now(timezone.utc),
                    progress,
                    agent=load_lab_driver(agent_config) if agent_config else None,
                    parent=store.report(spec.origin.report_id) if spec.origin else None,
                    record_step=_trace_writer(staging / "steps", stack) if record_steps else None,
                )
            )
        page = LabPage(root / "ui/web/lab")
        FileLabStore(staging).save(report)
        draft = staging / str(report.report_id)
        _write_metrics(draft / "metrics.csv", report)
        (draft / "report.html").write_text(page.render(spec, report, language), encoding="utf-8")
        if record_steps:
            (staging / "steps").rename(draft / "steps")
        directory = draft.rename(store.root / draft.name)
    html = directory / "report.html"
    print(
        json.dumps(
            {
                "report_id": str(report.report_id),
                "html": str(html),
                "steps": {
                    ep.driver: str(directory / "steps" / f"{ep.driver}.jsonl")
                    for ep in report.episodes
                }
                if record_steps
                else {},
                "prefix_matches": report.prefix_matches,
                "metrics": {ep.driver: ep.metrics.model_dump() for ep in report.episodes},
            },
            indent=2,
            ensure_ascii=False,
        )
    )
    return 0
