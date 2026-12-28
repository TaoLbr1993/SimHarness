"""Desktop mirror of run-scoped Agent session metadata."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from ui.models.protocol import ProtocolModel


class ArchiveTarget(ProtocolModel):
    run_id: str = Field(pattern=r"^[0-9]{4}(?:-[0-9]{2}){5}$")
    workspace_id: UUID
    experiment_id: UUID


class ArchivedSession(ProtocolModel):
    session_id: UUID
    started_at: datetime | None = None
    record_count: int = Field(ge=0)
    unreadable_count: int = Field(default=0, ge=0)
    group_names: tuple[str, ...] = ()
    first_time_ms: int | None = None
    last_time_ms: int | None = None
    first_sequence: int | None = None
    last_sequence: int | None = None


class DecisionArchiveSessions(ProtocolModel):
    schema_version: Literal["1.0"] = "1.0"
    run_id: str
    workspace_id: UUID
    experiment_id: UUID | None = None
    items: tuple[ArchivedSession, ...] = ()
    total: int = Field(default=0, ge=0)
    next_offset: int | None = Field(default=None, ge=1)
    storage_warning: bool = False


@dataclass(frozen=True, slots=True)
class ArchiveFilters:
    group_name: str | None = None
    at_ms: int | None = None
    at_sequence: int | None = None
