"""Workspace catalog operations shared by the in-memory and filesystem adapters."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from typing import Literal, TypeVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from trafficverse.agent_harness.session_models import SessionConfig
from trafficverse.domain.enums import ErrorCode
from trafficverse.domain.errors import TrafficVerseError
from trafficverse.domain.models import (
    AgentApiRecord,
    AgentApiWrite,
    WorkspaceRecord,
    WorkspaceWrite,
)

T = TypeVar("T")

_DEFAULT_WORKSPACES = (
    (
        UUID("10000000-0000-0000-0000-000000000001"),
        WorkspaceWrite(
            name="北京亦庄",
            description="覆盖亦庄核心路网，面向复杂十字路口与全天候自动驾驶仿真。",
        ),
    ),
    (
        UUID("10000000-0000-0000-0000-000000000002"),
        WorkspaceWrite(
            name="北京亦庄核心区",
            description="聚焦核心区高密度交通流与信号协同。",
        ),
    ),
    (
        UUID("10000000-0000-0000-0000-000000000003"),
        WorkspaceWrite(
            name="上海浦东金桥区",
            description="面向产业园区通勤与混合交通场景。",
        ),
    ),
)


class WorkspaceCatalog(BaseModel):
    """Versioned local desktop configuration. Each edit commits one catalog."""

    model_config = ConfigDict(extra="forbid")
    schema_version: Literal[1]
    workspaces: dict[UUID, WorkspaceRecord]
    agent_apis: dict[UUID, AgentApiRecord]
    agent_configs: dict[UUID, SessionConfig] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_references(self) -> WorkspaceCatalog:
        if len({w.name.casefold() for w in self.workspaces.values()}) != len(self.workspaces):
            raise ValueError("duplicate workspace name")
        preset_names = {(a.workspace_id, a.name.casefold()) for a in self.agent_apis.values()}
        if len(preset_names) != len(self.agent_apis):
            raise ValueError("duplicate agent API name in workspace")
        for key, workspace in self.workspaces.items():
            if key != workspace.workspace_id:
                raise ValueError("workspace key differs from its ID")
        for key, api in self.agent_apis.items():
            if key != api.agent_api_id or api.workspace_id not in self.workspaces:
                raise ValueError("invalid agent API reference")
        if self.agent_configs.keys() - self.workspaces.keys():
            raise ValueError("invalid control group workspace")
        return self

    @classmethod
    def seeded(
        cls, initial: Sequence[tuple[UUID, WorkspaceWrite]] | None = None
    ) -> WorkspaceCatalog:
        values = _DEFAULT_WORKSPACES if initial is None else initial
        now = datetime.now(timezone.utc)
        return cls(
            schema_version=1,
            agent_apis={},
            workspaces={
                key: WorkspaceRecord(
                    workspace_id=key,
                    name=w.name,
                    description=w.description,
                    created_at=now,
                    updated_at=now,
                )
                for key, w in values
            },
        )

    def get_agent_config(self, workspace_id: UUID) -> dict[str, JsonValue] | None:
        self._require(workspace_id)
        config = self.agent_configs.get(workspace_id)
        return config.model_dump(mode="json") if config is not None else None

    def is_untouched_seed(self) -> bool:
        if self.agent_apis or self.agent_configs:
            return False
        if len(self.workspaces) != len(_DEFAULT_WORKSPACES):
            return False
        timestamps = {w.created_at for w in self.workspaces.values()}
        return len(timestamps) == 1 and all(
            (record := self.workspaces.get(key)) is not None
            and record.name == default.name
            and record.description == default.description
            and record.created_at == record.updated_at
            for key, default in _DEFAULT_WORKSPACES
        )

    def save_agent_config(self, workspace_id: UUID, config: dict[str, JsonValue]) -> None:
        self._require(workspace_id)
        self.agent_configs[workspace_id] = SessionConfig.model_validate(config)

    def create_workspace(self, write: WorkspaceWrite) -> WorkspaceRecord:
        self._ensure_unique_name(write.name)
        now = datetime.now(timezone.utc)
        record = WorkspaceRecord(
            workspace_id=uuid4(),
            name=write.name,
            description=write.description,
            created_at=now,
            updated_at=now,
        )
        self.workspaces[record.workspace_id] = record
        return record

    def get_workspace(self, workspace_id: UUID) -> WorkspaceRecord:
        return self._require(workspace_id)

    def list_workspaces(self, query: str | None = None) -> tuple[WorkspaceRecord, ...]:
        normalized = (query or "").strip().casefold()
        records = tuple(self.workspaces.values())
        if normalized:
            records = tuple(
                record
                for record in records
                if normalized in record.name.casefold()
                or normalized in record.description.casefold()
            )
        return tuple(sorted(records, key=lambda record: (record.created_at, record.name)))

    def update_workspace(
        self,
        workspace_id: UUID,
        write: WorkspaceWrite,
    ) -> WorkspaceRecord:
        current = self._require(workspace_id)
        self._ensure_unique_name(write.name, excluding=workspace_id)
        updated = current.model_copy(
            update={
                "name": write.name,
                "description": write.description,
                "updated_at": datetime.now(timezone.utc),
            }
        )
        self.workspaces[workspace_id] = updated
        return updated

    def delete_workspace(self, workspace_id: UUID) -> None:
        self._require(workspace_id)
        del self.workspaces[workspace_id]
        self.agent_configs.pop(workspace_id, None)
        self.agent_apis = {
            agent_api_id: record
            for agent_api_id, record in self.agent_apis.items()
            if record.workspace_id != workspace_id
        }

    def create_agent_api(
        self,
        workspace_id: UUID,
        write: AgentApiWrite,
    ) -> AgentApiRecord:
        self._require(workspace_id)
        normalized_name = write.name.casefold()
        if any(
            record.workspace_id == workspace_id and record.name.casefold() == normalized_name
            for record in self.agent_apis.values()
        ):
            raise TrafficVerseError(
                ErrorCode.RESOURCE_CONFLICT,
                f"agent API name already exists in workspace: {write.name}",
            )
        now = datetime.now(timezone.utc)
        record = AgentApiRecord(
            agent_api_id=uuid4(),
            workspace_id=workspace_id,
            name=write.name,
            api_base_url=write.api_base_url,
            model_id=write.model_id,
            credential_env_var=write.credential_env_var,
            description=write.description,
            created_at=now,
            updated_at=now,
        )
        self.agent_apis[record.agent_api_id] = record
        return record

    def list_agent_apis(self, workspace_id: UUID) -> tuple[AgentApiRecord, ...]:
        self._require(workspace_id)
        records = (
            record for record in self.agent_apis.values() if record.workspace_id == workspace_id
        )
        return tuple(sorted(records, key=lambda record: (record.created_at, record.name)))

    def delete_agent_api(self, workspace_id: UUID, agent_api_id: UUID) -> None:
        self._require(workspace_id)
        record = self.agent_apis.get(agent_api_id)
        if record is None or record.workspace_id != workspace_id:
            raise TrafficVerseError(
                ErrorCode.RESOURCE_NOT_FOUND,
                f"agent API does not exist: {agent_api_id}",
            )
        del self.agent_apis[agent_api_id]

    def _require(self, workspace_id: UUID) -> WorkspaceRecord:
        try:
            return self.workspaces[workspace_id]
        except KeyError as error:
            raise TrafficVerseError(
                ErrorCode.RESOURCE_NOT_FOUND,
                f"workspace does not exist: {workspace_id}",
            ) from error

    def _ensure_unique_name(self, name: str, *, excluding: UUID | None = None) -> None:
        normalized = name.strip().casefold()
        if any(
            record.workspace_id != excluding and record.name.casefold() == normalized
            for record in self.workspaces.values()
        ):
            raise TrafficVerseError(
                ErrorCode.RESOURCE_CONFLICT,
                f"workspace name already exists: {name}",
            )


class WorkspaceRepository:
    """Apply each public operation to a consistent catalog snapshot."""

    async def _apply(self, operation: Callable[[WorkspaceCatalog], T], *, write: bool) -> T:
        raise NotImplementedError

    async def create_workspace(self, write: WorkspaceWrite) -> WorkspaceRecord:
        return await self._apply(lambda c: c.create_workspace(write), write=True)

    async def get_workspace(self, workspace_id: UUID) -> WorkspaceRecord:
        return await self._apply(lambda c: c.get_workspace(workspace_id), write=False)

    async def list_workspaces(self, query: str | None = None) -> tuple[WorkspaceRecord, ...]:
        return await self._apply(lambda c: c.list_workspaces(query), write=False)

    async def update_workspace(self, workspace_id: UUID, write: WorkspaceWrite) -> WorkspaceRecord:
        return await self._apply(lambda c: c.update_workspace(workspace_id, write), write=True)

    async def delete_workspace(self, workspace_id: UUID) -> None:
        await self._apply(lambda c: c.delete_workspace(workspace_id), write=True)

    async def create_agent_api(self, workspace_id: UUID, write: AgentApiWrite) -> AgentApiRecord:
        return await self._apply(lambda c: c.create_agent_api(workspace_id, write), write=True)

    async def list_agent_apis(self, workspace_id: UUID) -> tuple[AgentApiRecord, ...]:
        return await self._apply(lambda c: c.list_agent_apis(workspace_id), write=False)

    async def delete_agent_api(self, workspace_id: UUID, agent_api_id: UUID) -> None:
        await self._apply(lambda c: c.delete_agent_api(workspace_id, agent_api_id), write=True)

    async def get_agent_config(self, workspace_id: UUID) -> dict[str, JsonValue] | None:
        return await self._apply(lambda c: c.get_agent_config(workspace_id), write=False)

    async def save_agent_config(self, workspace_id: UUID, config: dict[str, JsonValue]) -> None:
        await self._apply(lambda c: c.save_agent_config(workspace_id, config), write=True)


class InMemoryWorkspaceRepository(WorkspaceRepository):
    """In-process workspace repository for ephemeral headless runs and tests."""

    def __init__(self, initial: Sequence[tuple[UUID, WorkspaceWrite]] | None = None) -> None:
        self._catalog = WorkspaceCatalog.seeded(initial)

    async def _apply(self, operation: Callable[[WorkspaceCatalog], T], *, write: bool) -> T:
        return operation(self._catalog)
