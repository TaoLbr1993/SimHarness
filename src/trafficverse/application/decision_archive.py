"""Read historical Agent decisions without coupling them to a live experiment."""

import asyncio
from uuid import UUID

from trafficverse.domain.models.decision_archive import ArchiveQuery, DecisionArchiveSessions
from trafficverse.domain.models.decision_trace import DecisionPage, DecisionRecord
from trafficverse.ports.decision_archive import DecisionArchivePort


class DecisionArchiveService:
    """Keep filesystem queries off the event loop, with bounded parallel scans."""

    def __init__(self, store: DecisionArchivePort) -> None:
        self._store = store
        self._scans = asyncio.Semaphore(2)

    async def sessions(
        self, run_id: str, workspace_id: UUID, offset: int, limit: int
    ) -> DecisionArchiveSessions:
        async with self._scans:
            return await asyncio.to_thread(
                self._store.sessions, run_id, workspace_id, offset, limit
            )

    async def decisions(self, run_id: str, session_id: UUID, query: ArchiveQuery) -> DecisionPage:
        async with self._scans:
            return await asyncio.to_thread(self._store.decisions, run_id, session_id, query)

    async def record(
        self, run_id: str, workspace_id: UUID, session_id: UUID, record_id: int
    ) -> DecisionRecord:
        return await asyncio.to_thread(
            self._store.record, run_id, workspace_id, session_id, record_id
        )
