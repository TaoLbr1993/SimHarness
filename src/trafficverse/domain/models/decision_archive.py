"""Bounded queries and session summaries for saved Agent decisions."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from trafficverse.domain.models.common import StrictModel


class ArchivedSession(StrictModel):
    session_id: UUID
    started_at: datetime | None = None
    record_count: int = Field(ge=0)
    unreadable_count: int = Field(default=0, ge=0)
    group_names: tuple[str, ...] = ()
    first_time_ms: int | None = Field(default=None, ge=0)
    last_time_ms: int | None = Field(default=None, ge=0)
    first_sequence: int | None = Field(default=None, ge=0)
    last_sequence: int | None = Field(default=None, ge=0)


class DecisionArchiveSessions(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    run_id: str = Field(pattern=r"^[0-9]{4}(?:-[0-9]{2}){5}$")
    workspace_id: UUID
    experiment_id: UUID | None = None
    items: tuple[ArchivedSession, ...] = ()
    total: int = Field(default=0, ge=0)
    next_offset: int | None = Field(default=None, ge=1)
    storage_warning: bool = False


class ArchiveQuery(StrictModel):
    """Seek backward from inclusive simulation time and/or sequence bounds."""

    workspace_id: UUID
    group_name: str | None = Field(default=None, min_length=1, max_length=80)
    at_ms: int | None = Field(default=None, ge=0)
    at_sequence: int | None = Field(default=None, ge=0)
    before_id: int | None = Field(default=None, ge=1)
    limit: int = Field(default=20, ge=1, le=50)
