"""File-backed reports, published with a final small manifest after a successful comparison."""

from __future__ import annotations

import asyncio
import heapq
import logging
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import mkdtemp
from uuid import UUID

from pydantic import ValidationError

from trafficverse.domain.enums import ErrorCode
from trafficverse.domain.errors import TrafficVerseError
from trafficverse.domain.models.strategy_lab import LabJob, LabReport

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lab_directory() -> AsyncIterator[Path]:
    """Release a private arm directory after the simulator closes its files.

    TraCI's non-blocking close lets managed SUMO finish flushing XML after
    the last command. Windows forbids unlinking those files in the meantime.
    Retry only transient sharing failures, without waiting on the API thread.
    """
    root = Path(mkdtemp(prefix="simharness-lab-")).resolve()
    try:
        yield root
    finally:
        delays = (0.05, 0.1, 0.2, 0.4, 0.8)
        for attempt in range(len(delays) + 1):
            try:
                await asyncio.to_thread(shutil.rmtree, root)
                break
            except OSError as error:
                if getattr(error, "winerror", None) not in {5, 32, 33, 145} or attempt == len(
                    delays
                ):
                    raise
                await asyncio.sleep(delays[attempt])


class FileLabStore:
    """Reports contain only simulated traffic, configuration and numeric action traces."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def _file(self, report_id: UUID, name: str) -> Path:
        path = self.root / str(report_id) / name
        if path.resolve() != path or not path.is_file():
            raise TrafficVerseError(ErrorCode.RESOURCE_NOT_FOUND, "comparison not found")
        return path

    def save(self, report: LabReport) -> None:
        directory = self.root / str(report.report_id)
        directory.mkdir(parents=True, exist_ok=False)
        job = LabJob(
            report_id=report.report_id,
            created_at=report.created_at,
            spec=report.spec,
            state="completed",
            progress=1.0,
            completed_metrics={ep.driver: ep.metrics for ep in report.episodes},
        )
        (directory / "report.json").write_text(report.model_dump_json(), encoding="utf-8")
        manifest = directory / "summary.tmp"
        manifest.write_text(job.model_dump_json(), encoding="utf-8")
        manifest.replace(directory / "summary.json")

    def recent(self, limit: int) -> tuple[LabJob, ...]:
        """Only read small manifests. A damaged or incomplete run cannot hide a valid one."""
        jobs: list[LabJob] = []
        if not self.root.is_dir():
            return ()
        for path in self.root.iterdir():
            try:
                identifier = UUID(path.name)
            except ValueError:
                continue
            try:
                jobs.append(self.job(identifier))
            except TrafficVerseError:
                logger.warning("lab.unavailable_manifest report_id=%s", identifier)
        return tuple(heapq.nlargest(limit, jobs, key=lambda job: job.created_at))

    def job(self, report_id: UUID) -> LabJob:
        path = self._file(report_id, "summary.json")
        try:
            job = LabJob.model_validate_json(path.read_bytes())
            if job.report_id == report_id and job.state == "completed":
                self._file(report_id, "report.json")
                return job
        except (OSError, ValidationError) as error:
            raise TrafficVerseError(ErrorCode.RESOURCE_NOT_FOUND, "invalid comparison") from error
        raise TrafficVerseError(ErrorCode.RESOURCE_NOT_FOUND, "comparison identity mismatch")

    def report(self, report_id: UUID) -> LabReport:
        path = self._file(report_id, "report.json")
        try:
            report = LabReport.model_validate_json(path.read_bytes())
            if report.report_id == report_id:
                return report
        except (OSError, ValidationError) as error:
            raise TrafficVerseError(ErrorCode.RESOURCE_NOT_FOUND, "invalid comparison") from error
        raise TrafficVerseError(ErrorCode.RESOURCE_NOT_FOUND, "comparison identity mismatch")
