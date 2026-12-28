"""Desktop mirror of bounded replay moment queries and responses."""

from typing import Literal
from uuid import UUID

from pydantic import Field

from ui.models.protocol import ProtocolModel

MomentKind = Literal["brake", "stop", "collision"]


class MomentCriteria(ProtocolModel):
    vehicle_id: str | None = Field(default=None, min_length=1, max_length=200)
    brake_mps2: float = Field(default=3.0, gt=0, le=50)
    brake_ms: int = Field(default=200, ge=1, le=60_000)
    stop_mps: float = Field(default=0.3, ge=0, le=5)
    stop_ms: int = Field(default=1000, ge=1, le=600_000)


class ReplayMoment(ProtocolModel):
    kind: MomentKind
    vehicle_id: str = Field(min_length=1, max_length=200)
    sequence: int = Field(ge=0)
    simulation_time_ms: int = Field(ge=0)
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    speed_mps: float | None = None
    acceleration_mps2: float | None = None


class ReplayMoments(ProtocolModel):
    schema_version: Literal["1.0"]
    run_id: str
    experiment_id: UUID
    workspace_id: UUID
    vehicle_id: str | None = None
    frames: int = Field(ge=0)
    matched_frames: int = Field(ge=0)
    duration_ms: int = Field(ge=0)
    collision_data: bool
    brakes: int = Field(ge=0)
    stops: int = Field(ge=0)
    collisions: int = Field(ge=0)
    limit: int = Field(ge=1, le=100)
    items: tuple[ReplayMoment, ...] = Field(max_length=300)
