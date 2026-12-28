"""Replay annotations derived from recorded motion and explicit collision signals."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from pydantic import Field

from trafficverse.domain.models.common import StrictModel

MomentKind = Literal["brake", "stop", "collision"]


class MomentQuery(StrictModel):
    workspace_id: UUID
    vehicle_id: str | None = Field(default=None, min_length=1, max_length=200)
    brake_mps2: float = Field(default=3.0, gt=0, le=50, allow_inf_nan=False)
    brake_ms: int = Field(default=200, ge=1, le=60_000)
    stop_mps: float = Field(default=0.3, ge=0, le=5, allow_inf_nan=False)
    stop_ms: int = Field(default=1000, ge=1, le=600_000)
    limit: int = Field(default=20, ge=1, le=100, description="Maximum returned per kind")


class ReplayMoment(StrictModel):
    kind: MomentKind
    vehicle_id: str = Field(min_length=1, max_length=200)
    sequence: int = Field(ge=0)
    simulation_time_ms: int = Field(ge=0)
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    speed_mps: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    acceleration_mps2: float | None = Field(default=None, allow_inf_nan=False)


class ReplayMoments(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    run_id: str = Field(pattern=r"^[0-9]{4}(?:-[0-9]{2}){5}$")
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
    items: tuple[ReplayMoment, ...] = ()


@dataclass(frozen=True, slots=True)
class Motion:
    vehicle_id: str
    speed_mps: float
    acceleration_mps2: float


@dataclass(frozen=True, slots=True)
class MotionDelta:
    sequence: int
    simulation_time_ms: int
    snapshot: bool
    changes: tuple[Motion, ...]
    removed: tuple[str, ...]
    collision_ids: tuple[str, ...] | None


@dataclass(frozen=True, slots=True)
class MotionTrace:
    experiment_id: UUID
    sample_interval_ms: int
    frames: Iterator[MotionDelta]
