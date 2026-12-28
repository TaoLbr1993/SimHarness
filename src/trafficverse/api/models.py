"""Versioned HTTP and WebSocket gateway models."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, JsonValue, StringConstraints, model_validator

from trafficverse.agent_harness.session_models import SessionStatus
from trafficverse.domain.enums import (
    AutomationLevel,
    ComponentStatus,
    ExperimentStatus,
    LaneChangeDirection,
    SimulationRunKind,
)
from trafficverse.domain.models import (
    SimulationConfigurationDraft,
    SimulationConfigurationSnapshot,
    StrictModel,
    WebSocketEnvelope,
)
from trafficverse.domain.models.workspace import AgentApiBaseUrl

WorkspaceName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=200),
]


class ErrorDetail(StrictModel):
    path: str = ""
    reason: str = Field(min_length=1)


class ErrorBody(StrictModel):
    code: str = Field(min_length=1)
    message: str = Field(min_length=1)
    details: tuple[ErrorDetail, ...] = ()
    trace_id: str = Field(min_length=1)


class ErrorResponse(StrictModel):
    error: ErrorBody


class HealthResponse(StrictModel):
    status: Literal["ok"] = "ok"
    service: Literal["trafficverse-api"] = "trafficverse-api"


class ReadinessComponent(StrictModel):
    component: str = Field(min_length=1)
    status: ComponentStatus
    required: bool
    message: str | None = None


class ReadinessResponse(StrictModel):
    ready: bool
    components: tuple[ReadinessComponent, ...]


class GeneratedAutomationShare(StrictModel):
    """Actual departure allocation, rather than requested fractional percentages."""

    level: Literal["L0", "L1", "L2", "L3", "L4", "L5"]
    vehicle_count: int = Field(ge=0, le=20000)
    share_percent: float = Field(ge=0, le=100, allow_inf_nan=False)


class GeneratedScenarioSummary(StrictModel):
    """Declared TrafficForge scene inputs; these fields contain no simulation observations."""

    task_id: str = Field(pattern=r"^\d{8}_\d{6}_[0-9a-f]{6}$")
    description: str = Field(min_length=1, max_length=8000)
    traffic_state: Literal["free_flow", "moderate", "congested"]
    desired_density_veh_per_km_lane: float = Field(gt=0, le=120, allow_inf_nan=False)
    planned_vehicles: int = Field(ge=1, le=20000)
    duration_s: int = Field(ge=60, le=3600)
    warmup_s: int = Field(ge=0, le=3500)
    seed: int = Field(ge=0, le=2147483647)
    inflow_veh_per_hour_per_lane: float | None = Field(
        default=None, gt=0, le=10000, allow_inf_nan=False
    )
    unverified_requirements: list[Annotated[str, Field(min_length=1, max_length=8000)]] = Field(
        default_factory=list, max_length=32
    )
    simulation_mode: Literal["traffic", "autonomy"] = "traffic"
    automation_mix: list[GeneratedAutomationShare] = Field(default_factory=list, max_length=6)

    @model_validator(mode="after")
    def warmup_precedes_end(self) -> GeneratedScenarioSummary:
        if self.warmup_s >= self.duration_s:
            raise ValueError("scenario warmup must be shorter than duration")
        if self.automation_mix:
            if len({item.level for item in self.automation_mix}) != len(self.automation_mix):
                raise ValueError("scenario automation levels must be unique")
            if sum(item.vehicle_count for item in self.automation_mix) != self.planned_vehicles:
                raise ValueError("scenario automation counts must equal planned vehicles")
            if any(
                abs(item.share_percent - 100 * item.vehicle_count / self.planned_vehicles) > 1e-6
                for item in self.automation_mix
            ):
                raise ValueError("scenario automation percentages must match vehicle counts")
        return self


class MapSummary(StrictModel):
    map_id: str = Field(min_length=1)
    kind: Literal["core_run", "sumo", "highway"] = "core_run"
    display_name: str | None = Field(default=None, min_length=1)
    carla_map: str | None = Field(default=None, min_length=1)
    carla_version: str | None = Field(default=None, min_length=1)
    validated: bool
    network_schema_version: str = Field(min_length=1)
    manifest_available: bool = True
    engine_step_ms: int | None = Field(default=None, gt=0)
    engine_duration_ms: int | None = Field(default=None, gt=0)
    sumo_config_file: str | None = Field(default=None, min_length=1)
    sumo_step_ms: int | None = Field(default=None, gt=0)
    sumo_begin_time_ms: int = Field(default=0, ge=0)
    sumo_end_time_ms: int | None = Field(default=None, ge=0)
    files: tuple[str, ...] = ()
    validation_errors: tuple[str, ...] = ()
    generated_scenario: GeneratedScenarioSummary | None = None


class MapImportJob(StrictModel):
    job_id: UUID
    status: Literal["PENDING", "RUNNING", "SUCCEEDED", "FAILED"]
    map_id: str | None = None
    error_code: str | None = None
    errors: tuple[str, ...] = ()


class ExperimentCreateRequest(StrictModel):
    workspace_id: UUID
    scenario_id: UUID
    map_id: str | None = Field(default=None, min_length=1)
    configuration_id: str | None = Field(default=None, pattern=r"^\d{4}(?:-\d{2}){5}$")
    run_kind: SimulationRunKind = SimulationRunKind.SIMULATION
    external_stepping: bool = False

    @model_validator(mode="after")
    def test_run_requires_configuration(self) -> ExperimentCreateRequest:
        if self.run_kind is SimulationRunKind.TEST and self.configuration_id is None:
            raise ValueError("test runs require a saved simulation configuration")
        return self


class SimulationConfigurationSaveRequest(SimulationConfigurationDraft):
    """Named REST request for persisting a configuration-page snapshot."""


class SimulationConfigurationView(SimulationConfigurationSnapshot):
    """REST view of a saved configuration snapshot."""


class ExperimentView(StrictModel):
    experiment_id: UUID
    workspace_id: UUID
    status: ExperimentStatus
    simulation_time_ms: int = Field(ge=0)
    speed_multiplier: float = Field(gt=0.0)
    external_stepping: bool = False
    latest_sequence: int = Field(default=0, ge=0)


class ActiveExperimentView(ExperimentView):
    """Public metadata for reconnecting; never expose a session config or a run path."""

    workspace_name: str | None = None
    map_id: str | None = None
    scenario_id: UUID | None = None
    configuration_id: str | None = None
    run_kind: SimulationRunKind = SimulationRunKind.SIMULATION
    agent_status: SessionStatus = "idle"


class StopExperimentRequest(StrictModel):
    reason: str = Field(default="USER_REQUEST", min_length=1, max_length=100)


class SetSpeedRequest(StrictModel):
    multiplier: float = Field(gt=0.0, le=16.0)


class VehicleControlRequest(StrictModel):
    vehicle_id: str = Field(min_length=1)
    desired_acceleration_mps2: float | None = None
    desired_speed_mps: float | None = Field(default=None, ge=0.0)
    lane_change: LaneChangeDirection = LaneChangeDirection.NONE
    takeover_requested: bool = False
    stop_requested: bool = False

    @model_validator(mode="after")
    def requires_control_intent(self) -> VehicleControlRequest:
        if (
            self.desired_acceleration_mps2 is None
            and self.desired_speed_mps is None
            and self.lane_change is LaneChangeDirection.NONE
            and not self.takeover_requested
            and not self.stop_requested
        ):
            raise ValueError("vehicle control requires at least one intent")
        return self


class ExternalStepRequest(StrictModel):
    """Actions for exactly one step based on a particular observation."""

    expected_sequence: int = Field(ge=0)
    actions: tuple[VehicleControlRequest, ...] = ()

    @model_validator(mode="after")
    def validate_actions(self) -> ExternalStepRequest:
        ids = [action.vehicle_id for action in self.actions]
        if len(ids) != len(set(ids)):
            raise ValueError("each vehicle may have at most one action")
        if any(action.takeover_requested for action in self.actions):
            raise ValueError("takeover_requested is not a step action")
        if any(
            action.desired_speed_mps is not None and action.desired_acceleration_mps2 is not None
            for action in self.actions
        ):
            raise ValueError("choose either speed or acceleration for each vehicle")
        if any(
            action.stop_requested
            and (
                action.desired_speed_mps is not None or action.desired_acceleration_mps2 is not None
            )
            for action in self.actions
        ):
            raise ValueError("stop cannot be combined with speed or acceleration")
        return self


class ExternalLocalStepRequest(ExternalStepRequest):
    """Step once and return local observations for the selected vehicles."""

    radius_m: float = Field(gt=0, allow_inf_nan=False)
    vehicle_ids: tuple[str, ...] = ()
    automation_levels: tuple[AutomationLevel, ...] = ()
    all_vehicles: bool = False
    include_road_context: bool = False


class SubscribeRequest(StrictModel):
    topics: tuple[Literal["vehicles", "traffic_lights", "health", "events"], ...] = Field(
        min_length=1
    )
    max_hz: float = Field(default=10.0, gt=0.0, le=20.0)


class ClientCommand(WebSocketEnvelope):
    payload: dict[str, JsonValue] = Field(default_factory=dict)


class CommandOutcome(StrictModel):
    accepted: bool
    status: ExperimentStatus
    error_code: str | None = None
    message: str | None = None


class WorkspaceCreateRequest(StrictModel):
    name: WorkspaceName
    description: str = Field(default="", max_length=1000)


class WorkspaceUpdateRequest(StrictModel):
    name: WorkspaceName
    description: str = Field(default="", max_length=1000)


class WorkspaceView(StrictModel):
    workspace_id: UUID
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=1000)
    created_at: datetime
    updated_at: datetime


class AgentApiCreateRequest(StrictModel):
    name: WorkspaceName
    api_base_url: AgentApiBaseUrl
    model_id: str = Field(min_length=1, max_length=200)
    credential_env_var: str = Field(
        min_length=1,
        max_length=128,
        pattern=r"^[A-Z][A-Z0-9_]*$",
    )
    description: str = Field(default="", max_length=1000)


class AgentApiView(StrictModel):
    agent_api_id: UUID
    workspace_id: UUID
    name: str = Field(min_length=1, max_length=200)
    api_base_url: AgentApiBaseUrl
    model_id: str = Field(min_length=1, max_length=200)
    credential_env_var: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=1000)
    created_at: datetime
    updated_at: datetime
