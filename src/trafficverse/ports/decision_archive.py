"""Read-only access to decision traces belonging to a formal simulation run."""

from typing import Protocol
from uuid import UUID

from trafficverse.domain.models.decision_archive import ArchiveQuery, DecisionArchiveSessions
from trafficverse.domain.models.decision_trace import DecisionPage, DecisionRecord


class DecisionArchivePort(Protocol):
    def sessions(
        self, run_id: str, workspace_id: UUID, offset: int, limit: int
    ) -> DecisionArchiveSessions: ...

    def decisions(self, run_id: str, session_id: UUID, query: ArchiveQuery) -> DecisionPage: ...

    def record(
        self, run_id: str, workspace_id: UUID, session_id: UUID, record_id: int
    ) -> DecisionRecord: ...
