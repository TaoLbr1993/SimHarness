"""REST gateway for local, model-free comparisons and portable reports."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, status
from fastapi.responses import HTMLResponse

from trafficverse.api.dependencies import ApiDependencies
from trafficverse.application.lab_service import StrategyLab
from trafficverse.domain.enums import ErrorCode
from trafficverse.domain.errors import TrafficVerseError
from trafficverse.domain.models.strategy_lab import LabIndex, LabJob, LabReport, LabSpec


def build_lab_router(dependencies: ApiDependencies) -> APIRouter:
    router = APIRouter(tags=["strategy-lab"])

    def service() -> StrategyLab:
        if dependencies.lab is None:
            raise TrafficVerseError(ErrorCode.COMPONENT_UNAVAILABLE, "strategy lab unavailable")
        return dependencies.lab

    @router.get("/api/v1/lab", response_model=LabIndex)
    async def comparisons(limit: Annotated[int, Query(ge=1, le=50)] = 12) -> LabIndex:
        return await service().index(limit)

    @router.post("/api/v1/lab/reports", status_code=status.HTTP_202_ACCEPTED, response_model=LabJob)
    async def run_comparison(spec: LabSpec) -> LabJob:
        return await service().start(spec)

    @router.get("/api/v1/lab/reports/{report_id}/status", response_model=LabJob)
    async def comparison_status(report_id: UUID) -> LabJob:
        return await service().get(report_id)

    @router.post("/api/v1/lab/reports/{report_id}/cancel", response_model=LabJob)
    async def cancel_comparison(report_id: UUID) -> LabJob:
        return await service().cancel(report_id)

    @router.get("/api/v1/lab/reports/{report_id}", response_model=LabReport)
    async def comparison_report(report_id: UUID) -> LabReport:
        return await service().report(report_id)

    @router.get("/lab", response_class=HTMLResponse, include_in_schema=False)
    async def comparison_view(lang: Literal["zh", "en"] = "zh") -> HTMLResponse:
        return HTMLResponse(await service().page(lang), headers={"Cache-Control": "no-store"})

    @router.get("/lab/reports/{report_id}", response_class=HTMLResponse, include_in_schema=False)
    async def portable_report(report_id: UUID, lang: Literal["zh", "en"] = "zh") -> HTMLResponse:
        return HTMLResponse(await service().page(lang, report_id))

    return router
