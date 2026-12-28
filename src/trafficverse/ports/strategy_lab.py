"""Boundaries between the comparison service, simulators and local artifacts."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractAsyncContextManager
from typing import Protocol
from uuid import UUID

from trafficverse.domain.models.observation import LocalObservationFrame
from trafficverse.domain.models.simulation import SimulationFrame
from trafficverse.domain.models.strategy_lab import LabJob, LabReport, LabSpec
from trafficverse.domain.models.vehicle import ControlCommand


class LabAgentPort(Protocol):
    """User-provided agents are explicitly attached by the CLI, never by web requests."""

    def decide(self, frame: LocalObservationFrame) -> ControlCommand | None: ...

    def record_transition(
        self,
        before: LocalObservationFrame,
        command: ControlCommand | None,
        after: LocalObservationFrame,
    ) -> None: ...


class LabStepPort(Protocol):
    @property
    def step_ms(self) -> int: ...

    async def step_external(
        self, expected_sequence: int, commands: Mapping[str, ControlCommand]
    ) -> SimulationFrame: ...


class LabRuntimePort(Protocol):
    """Each context owns a fresh externally stepped manager and handles all cleanup."""

    def network(self, spec: LabSpec) -> dict[str, object]: ...

    def open(
        self, spec: LabSpec, experiment_id: UUID
    ) -> AbstractAsyncContextManager[LabStepPort]: ...


class LabStorePort(Protocol):
    def save(self, report: LabReport) -> None: ...

    def recent(self, limit: int) -> tuple[LabJob, ...]: ...

    def job(self, report_id: UUID) -> LabJob: ...

    def report(self, report_id: UUID) -> LabReport: ...


class LabPagePort(Protocol):
    def render(self, defaults: LabSpec, report: LabReport | None, language: str) -> str: ...
