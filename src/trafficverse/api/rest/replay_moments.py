"""Bounded read-only highlights for a completed replay recording."""

from typing import Annotated

from fastapi import APIRouter, Query, Response

from trafficverse.api.dependencies import ApiDependencies
from trafficverse.domain.enums import ErrorCode
from trafficverse.domain.errors import TrafficVerseError
from trafficverse.domain.models.replay_moments import MomentQuery, ReplayMoments


def build_replay_moments_router(dependencies: ApiDependencies) -> APIRouter:
    router = APIRouter(prefix="/api/v1/simulations", tags=["replay"])

    @router.get("/{run_id}/moments", response_model=ReplayMoments)
    async def get_replay_moments(
        response: Response, run_id: str, query: Annotated[MomentQuery, Query()]
    ) -> ReplayMoments:
        response.headers["Cache-Control"] = "no-store"
        if dependencies.replay_moments is None:
            raise TrafficVerseError(ErrorCode.COMPONENT_UNAVAILABLE, "Replay moments unavailable")
        return await dependencies.replay_moments.moments(run_id, query)

    return router
