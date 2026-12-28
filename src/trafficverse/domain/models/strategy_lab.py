"""Versioned contracts for reproducible, isolated driving comparisons."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, JsonValue, model_validator

from trafficverse.domain.models.common import StrictModel
from trafficverse.domain.models.driving_policy import DecisionReason, PolicyName, PolicyResponse

LabScene = Literal["lab-brake-wave", "lab-merge", "lab-signal"]
MAX_LAB_DRIVERS = 6
LabDriver = Literal["native", PolicyName, "yield_merge", "agent"]
LabState = Literal["running", "saving", "cancelling", "cancelled", "completed", "failed"]
LabReason = Literal["native", DecisionReason, "waiting", "agent", "yield_merge"]
LabEventType = Literal[
    "handoff",
    "pulse_start",
    "pulse_end",
    "hard_brake",
    "closest",
    "min_ttc",
    "slowest",
    "control_rejected",
    "opposite_acceleration",
    "leader_change",
    "departed",
    "peak_braking",
    "collision",
    "wave_min",
    "merged",
    "crossed",
    "green",
    PolicyResponse,
]


class BrakePulse(StrictModel):
    """Apply a speed request to lead during [start_ms, end_ms), then release it."""

    start_ms: int = Field(ge=50, multiple_of=50)
    end_ms: int = Field(gt=50, multiple_of=50)
    speed_mps: float = Field(ge=0, le=35, allow_inf_nan=False)

    @model_validator(mode="after")
    def ordered(self) -> BrakePulse:
        if self.end_ms <= self.start_ms:
            raise ValueError("the pulse must end after it starts")
        return self


class LabOrigin(StrictModel):
    """Reference a prior episode by identity. No paths or arbitrary command arrays."""

    report_id: UUID
    driver: LabDriver


class LabSpec(StrictModel):
    """Run the same demand for each driver. Only the ego receives policy commands."""

    schema_version: Literal["1.0"] = "1.0"
    scene: LabScene
    engine: Literal["sumo", "highway"]
    drivers: tuple[LabDriver, ...] = Field(min_length=2, max_length=MAX_LAB_DRIVERS)
    duration_ms: int = Field(ge=1000, le=40000, multiple_of=50)
    branch_ms: int = Field(ge=0, multiple_of=50)
    radius_m: float = Field(ge=5, le=300, allow_inf_nan=False)
    decision_ms: int = Field(ge=50, le=2000, multiple_of=50)
    pulse: BrakePulse | None = None
    origin: LabOrigin | None = None

    @model_validator(mode="after")
    def consistent(self) -> LabSpec:
        if len(set(self.drivers)) != len(self.drivers) or self.drivers[0] != "native":
            raise ValueError("choose native first and at least one other distinct driver")
        if "yield_merge" in self.drivers and self.scene != "lab-merge":
            raise ValueError("yield_merge requires the on-ramp scene")
        if self.branch_ms >= self.duration_ms - 50:
            raise ValueError("leave at least two ticks after the branch")
        if self.origin is not None and self.branch_ms == 0:
            raise ValueError("a saved branch requires an observed frame")
        if self.pulse is not None and self.pulse.end_ms > self.duration_ms:
            raise ValueError("the brake pulse must finish within the run")
        return self


class LabVehicle(StrictModel):
    """A display pose from the traffic engine, in the same XY space as the lane geometry."""

    vehicle_id: str
    x_m: float
    y_m: float
    heading_rad: float
    length_m: float
    speed_mps: float
    lane_id: str


class LabDecision(StrictModel):
    """Decision from the preceding observation, applied on the transition into this frame."""

    reason: LabReason
    observed_ms: int
    acceleration_mps2: float | None = None
    speed_mps: float | None = None
    target_speed_mps: float | None = None
    desired_gap_m: float | None = None
    leader_id: str | None = None
    influence_id: str | None = Field(
        default=None, description="Observed vehicle prompting anticipation or a merge response."
    )
    observed_gap_m: float | None = None
    lane_change: Literal["LEFT", "RIGHT"] | None = None
    stop_requested: bool = False
    rejected: bool = False


class LabSample(StrictModel):
    time_ms: int
    sequence: int
    vehicles: tuple[LabVehicle, ...]
    signals: dict[str, str]
    speed_mps: float | None
    acceleration_mps2: float | None
    distance_m: float
    leader_id: str | None
    gap_m: float | None
    ttc_s: float | None
    observed_ids: tuple[str, ...]
    radius_m: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    lead_speed_request_mps: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    lead_rejected: bool = False
    opposite_acceleration: bool = False
    collision: bool = False
    decision: LabDecision


class LabEvent(StrictModel):
    kind: LabEventType
    time_ms: int
    vehicle_id: str | None = None
    speed_mps: float | None = None


class LabMetrics(StrictModel):
    """Gap and TTC use the same-lane reference leader regardless of policy sensing range."""

    observed_ms: int
    distance_m: float
    mean_speed_mps: float
    peak_braking_mps2: float
    hard_brakes: int
    collisions: int = Field(ge=0, le=1, description="Whether ego was reported in a collision (0/1)")
    stopped_ms: int
    min_gap_m: float | None
    min_ttc_s: float | None
    risk_ms: int
    decisions: int
    controls: int
    rejected: int
    rms_jerk_mps3: float | None = Field(
        default=None,
        ge=0,
        allow_inf_nan=False,
        description="RMS rate of change of actual acceleration on consecutive post-handoff ticks.",
    )


class LabEpisode(StrictModel):
    driver: LabDriver
    experiment_id: UUID
    metrics: LabMetrics
    events: tuple[LabEvent, ...]
    samples: tuple[LabSample, ...]


class LabDifference(StrictModel):
    """Largest absolute paired speed difference at an observed post-handoff time."""

    driver: LabDriver
    time_ms: int
    native_speed_mps: float
    driver_speed_mps: float
    delta_mps: float


class LabReferencePoint(StrictModel):
    """Only chart values from a parent, excluding its own history and the wider scene."""

    time_ms: int
    speed_mps: float | None
    acceleration_mps2: float | None
    gap_m: float | None
    ttc_s: float | None


class LabReference(StrictModel):
    driver: LabDriver
    duration_ms: int
    radius_m: float
    decision_ms: int
    metrics: LabMetrics
    samples: tuple[LabReferencePoint, ...]


class LabReport(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    report_id: UUID
    created_at: AwareDatetime
    spec: LabSpec
    step_ms: int
    prefix_matches: bool
    network: dict[str, JsonValue]
    episodes: tuple[LabEpisode, ...]
    differences: tuple[LabDifference, ...] = ()
    reference: LabReference | None = None


class LabJob(StrictModel):
    report_id: UUID
    created_at: AwareDatetime
    spec: LabSpec
    state: LabState
    progress: float = Field(ge=0, le=1)
    driver: LabDriver | None = None
    completed_metrics: dict[LabDriver, LabMetrics] = Field(default_factory=dict)
    error_code: str | None = None


class LabIndex(StrictModel):
    defaults: LabSpec
    active: LabJob | None
    recent: tuple[LabJob, ...]
