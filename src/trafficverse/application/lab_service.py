"""One cancellable comparison worker per server, independent of the interactive workspace."""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from datetime import datetime, timezone
from threading import Event, Lock
from uuid import UUID, uuid4

from trafficverse.application.lab_experiment import LabCancelled, branch_source, compare
from trafficverse.domain.enums import ErrorCode
from trafficverse.domain.errors import TrafficVerseError
from trafficverse.domain.models.strategy_lab import (
    LabDriver,
    LabIndex,
    LabJob,
    LabMetrics,
    LabReport,
    LabSpec,
)
from trafficverse.ports.strategy_lab import LabPagePort, LabRuntimePort, LabStorePort

logger = logging.getLogger(__name__)


class StrategyLab:
    """A bounded queue of size one. Progress and cancellation are safe across worker threads."""

    def __init__(
        self,
        defaults: LabSpec,
        runtime: LabRuntimePort,
        store: LabStorePort,
        page: LabPagePort,
    ) -> None:
        self._defaults = defaults
        self._runtime = runtime
        self._store = store
        self._page = page
        self._current: LabJob | None = None
        self._recent: deque[LabJob] = deque(maxlen=32)
        self._lock = Lock()
        self._cancel = Event()
        self._task: asyncio.Task[None] | None = None
        self._closed = False

    async def index(self, limit: int) -> LabIndex:
        saved = await asyncio.to_thread(self._store.recent, limit)
        with self._lock:
            return LabIndex(defaults=self._defaults, active=self._current, recent=saved)

    async def start(self, spec: LabSpec) -> LabJob:
        if "agent" in spec.drivers:
            raise TrafficVerseError(
                ErrorCode.SCENARIO_VALIDATION_FAILED,
                "custom agents require lab --agent-config",
            )
        parent = await self.report(spec.origin.report_id) if spec.origin else None
        branch_source(spec, parent)
        with self._lock:
            if self._closed or self._current is not None:
                raise TrafficVerseError(
                    ErrorCode.RESOURCE_CONFLICT,
                    "a comparison is running or the lab is closing",
                )
            job = LabJob(
                report_id=uuid4(),
                created_at=datetime.now(timezone.utc),
                spec=spec,
                state="running",
                progress=0,
            )
            self._cancel.clear()
            self._current = job
            self._task = asyncio.create_task(asyncio.to_thread(self._work, job, parent))
            return job

    def _work(self, job: LabJob, parent: LabReport | None) -> None:
        results: dict[LabDriver, LabMetrics] = {}

        def finish_arm(driver: LabDriver, metrics: LabMetrics) -> None:
            results[driver] = metrics

        def update(driver: LabDriver, fraction: float) -> None:
            with self._lock:
                if self._cancel.is_set():
                    raise LabCancelled
                self._current = job.model_copy(
                    update={
                        "driver": driver,
                        "progress": fraction,
                        "completed_metrics": dict(results),
                    }
                )

        try:
            report = asyncio.run(
                compare(
                    self._runtime,
                    job.spec,
                    job.report_id,
                    job.created_at,
                    update,
                    parent=parent,
                    on_result=finish_arm,
                )
            )
            with self._lock:
                if self._cancel.is_set():
                    raise LabCancelled
                self._current = job.model_copy(
                    update={"state": "saving", "progress": 1.0, "completed_metrics": results}
                )
            self._store.save(report)
            completed = job.model_copy(
                update={"state": "completed", "progress": 1.0, "completed_metrics": results}
            )
        except LabCancelled:
            completed = job.model_copy(update={"state": "cancelled"})
        except Exception as error:
            code = (
                error.code
                if isinstance(error, TrafficVerseError)
                else ErrorCode.COMPONENT_UNAVAILABLE
            )
            logger.exception(
                "lab.comparison_failed report_id=%s code=%s", job.report_id, code.value
            )
            completed = job.model_copy(update={"state": "failed", "error_code": code.value})
        with self._lock:
            self._recent.append(completed)
            self._current = None

    async def get(self, report_id: UUID) -> LabJob:
        with self._lock:
            if self._current and self._current.report_id == report_id:
                return self._current
            for job in self._recent:
                if job.report_id == report_id:
                    return job
        return await asyncio.to_thread(self._store.job, report_id)

    async def cancel(self, report_id: UUID) -> LabJob:
        with self._lock:
            if self._current and self._current.report_id == report_id:
                if self._current.state == "running":
                    self._cancel.set()
                    self._current = self._current.model_copy(update={"state": "cancelling"})
                return self._current
        return await self.get(report_id)

    async def report(self, report_id: UUID) -> LabReport:
        job = await self.get(report_id)
        if job.state != "completed":
            raise TrafficVerseError(ErrorCode.RESOURCE_CONFLICT, "comparison is not complete")
        return await asyncio.to_thread(self._store.report, report_id)

    async def page(self, language: str, report_id: UUID | None = None) -> str:
        report = await self.report(report_id) if report_id else None
        return await asyncio.to_thread(self._page.render, self._defaults, report, language)

    async def close(self) -> None:
        with self._lock:
            self._closed = True
            self._cancel.set()
            task = self._task
        if task:
            await asyncio.shield(task)
