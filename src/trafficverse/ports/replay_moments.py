"""Stream motion changes from a formal, workspace-scoped recording."""

from typing import Protocol
from uuid import UUID

from trafficverse.domain.models.replay_moments import MotionTrace


class ReplayMomentPort(Protocol):
    def trace(self, run_id: str, workspace_id: UUID, vehicle_id: str | None) -> MotionTrace: ...
