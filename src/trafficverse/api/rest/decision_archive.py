"""Read-only, run-scoped API for historical Agent sessions and their decisions."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Path, Query, Response

from trafficverse.api.dependencies import ApiDependencies
from trafficverse.application.decision_archive import DecisionArchiveService
from trafficverse.domain.enums import ErrorCode
from trafficverse.domain.errors import TrafficVerseError
from trafficverse.domain.models.decision_archive import ArchiveQuery, DecisionArchiveSessions
from trafficverse.domain.models.decision_trace import DecisionPage, DecisionRecord


def build_decision_archive_router(dependencies: ApiDependencies) -> APIRouter:
    router = APIRouter(
        prefix="/api/v1/simulations/{run_id}/agent-sessions",
        tags=["decision-archive"],
    )

    def service(response: Response) -> DecisionArchiveService:
        response.headers["Cache-Control"] = "no-store"
        archive = dependencies.decision_archive
        if archive is None:
            raise TrafficVerseError(ErrorCode.COMPONENT_UNAVAILABLE, "Decision archive unavailable")
        return archive

    @router.get("", response_model=DecisionArchiveSessions)
    async def archived_agent_sessions(
        response: Response,
        run_id: str,
        workspace_id: UUID,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=50)] = 20,
    ) -> DecisionArchiveSessions:
        return await service(response).sessions(run_id, workspace_id, offset, limit)

    @router.get("/{session_id}/decisions", response_model=DecisionPage)
    async def archived_agent_decisions(
        response: Response,
        run_id: str,
        session_id: UUID,
        query: Annotated[ArchiveQuery, Query()],
    ) -> DecisionPage:
        return await service(response).decisions(run_id, session_id, query)

    @router.get("/{session_id}/decisions/{record_id}", response_model=DecisionRecord)
    async def archived_agent_decision(
        response: Response,
        run_id: str,
        session_id: UUID,
        record_id: Annotated[int, Path(ge=1, le=2_147_483_647)],
        workspace_id: UUID,
    ) -> DecisionRecord:
        return await service(response).record(run_id, workspace_id, session_id, record_id)

    return router
