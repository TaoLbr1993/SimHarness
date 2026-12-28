"""Scope the local moment list to the selected run and latest applied criteria."""

from __future__ import annotations

from uuid import uuid4

from pydantic import ValidationError
from PySide6.QtCore import QObject, Signal

from ui.api_client.replay_moments import ReplayMomentClient
from ui.models.replay_moments import MomentCriteria, ReplayMoments


class ReplayMomentViewModel(QObject):
    loaded = Signal(object)
    failed = Signal()

    def __init__(self, client: ReplayMomentClient, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._client = client
        client.setParent(self)
        self._pending: str | None = None
        self.criteria = MomentCriteria()
        client.request_failed.connect(self._error)
        client.request_succeeded.connect(self._received)

    def scan(self, criteria: MomentCriteria) -> None:
        self._pending = f"moments:{uuid4()}"
        self.criteria = criteria
        self._client.scan(self._pending, criteria)

    def close(self) -> None:
        self._pending = None
        self._client.cancel()

    def _received(self, operation: str, payload: object) -> None:
        if operation != self._pending:
            return
        self._pending = None
        target = self._client.target
        try:
            report = ReplayMoments.model_validate(payload)
        except ValidationError:
            self.failed.emit()
            return
        if (
            target.run_id != report.run_id
            or target.workspace_id != report.workspace_id
            or target.experiment_id != report.experiment_id
            or self.criteria.vehicle_id != report.vehicle_id
            or any(
                item.simulation_time_ms > 2_147_483_647
                or item.sequence > 2_147_483_647
                or not item.start_ms <= item.simulation_time_ms <= item.end_ms <= report.duration_ms
                or (report.vehicle_id is not None and report.vehicle_id != item.vehicle_id)
                for item in report.items
            )
        ):
            self.failed.emit()
            return
        self.loaded.emit(report)

    def _error(self, operation: str, message: str) -> None:
        if operation == self._pending:
            self._pending = None
            self.failed.emit()
