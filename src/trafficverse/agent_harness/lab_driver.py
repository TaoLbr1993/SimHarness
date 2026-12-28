"""Adapt one explicitly selected local Agent binding to an ego-only lab run."""

from __future__ import annotations

import logging
from math import isfinite
from pathlib import Path
from uuid import UUID

import yaml

from trafficverse.api.models import VehicleControlRequest
from trafficverse.domain.models.observation import LocalObservationFrame
from trafficverse.domain.models.vehicle import ControlCommand
from trafficverse.ports.strategy_lab import LabAgentPort

from .client import HttpSimulationClient
from .config import Binding, HarnessConfig
from .headless import load_headless_config
from .loader import load_agent
from .manager import AgentManager
from .models.base import VehicleAgent

logger = logging.getLogger(__name__)


class _LabDriver:
    def __init__(
        self, binding: Binding, model: VehicleAgent, skills_directory: Path | None
    ) -> None:
        self._binding = binding
        self._model = model
        self._skills_directory = skills_directory
        self._experiment_id: UUID | None = None
        self._manager: AgentManager | None = None

    def _manager_for(self, frame: LocalObservationFrame) -> AgentManager:
        if self._manager is None or self._experiment_id != frame.experiment_id:
            config = HarnessConfig(
                experiment_id=frame.experiment_id,
                observation_radius_m=frame.radius_m,
                skills_directory=self._skills_directory,
                bindings=(self._binding,),
            )
            # Only actions_for and record_transition are used. The lab owns all
            # simulation steps, so the manager's HTTP transport is never invoked.
            self._manager = AgentManager(
                config,
                HttpSimulationClient(config.api_url, config.request_timeout_s),
                {self._binding.name: self._model},
            )
            self._experiment_id = frame.experiment_id
        return self._manager

    def decide(self, frame: LocalObservationFrame) -> ControlCommand | None:
        """Only one observed ego is eligible, even if a caller provides more vehicles."""
        if sum(o.ego.vehicle_id == "ego" for o in frame.observations) != 1:
            return None
        actions = self._manager_for(frame).actions_for(frame)
        if not actions:
            return None
        (action,) = actions
        numbers = (action.desired_speed_mps, action.desired_acceleration_mps2)
        if any(value is not None and not isfinite(value) for value in numbers):
            logger.warning("lab.non_finite_action sequence=%s", frame.sequence)
            return None
        return ControlCommand(
            desired_speed_mps=action.desired_speed_mps,
            desired_acceleration_mps2=action.desired_acceleration_mps2,
            lane_change=action.lane_change,
            stop_requested=action.stop_requested,
        )

    def record_transition(
        self,
        before: LocalObservationFrame,
        command: ControlCommand | None,
        after: LocalObservationFrame,
    ) -> None:
        """Record the submitted action and its next frame, including an engine fallback."""
        if self._manager is None or self._experiment_id != before.experiment_id:
            return
        actions: tuple[VehicleControlRequest, ...] = ()
        if command is not None:
            actions = (
                VehicleControlRequest(
                    vehicle_id="ego",
                    desired_speed_mps=command.desired_speed_mps,
                    desired_acceleration_mps2=command.desired_acceleration_mps2,
                    lane_change=command.lane_change,
                    stop_requested=command.stop_requested,
                ),
            )
        self._manager.record_transition(before, actions, after)


def load_lab_driver(config_path: Path) -> LabAgentPort:
    """Load one trusted headless wrapper. The lab supplies the scenario and schedule."""
    try:
        config = load_headless_config(config_path)
    except (OSError, ValueError, yaml.YAMLError):
        # A validation exception may include the user's entire model configuration.
        raise ValueError("Cannot read the lab agent's headless configuration") from None
    if len(config.bindings) != 1:
        raise ValueError("Lab agent configuration requires exactly one binding")
    binding = config.bindings[0].model_copy(
        update={
            "vehicle_ids": ("ego",),
            "automation_levels": (),
            "all_vehicles": False,
            "observation_radius_m": None,
            "decision_interval_ms": 0,
        }
    )
    try:
        model = load_agent(binding)
    except Exception:
        raise ValueError(
            "Cannot load the lab agent wrapper. Check wrapper and model settings"
        ) from None
    return _LabDriver(binding, model, config.skills_directory)
