from __future__ import annotations

from pathlib import Path
from uuid import UUID

import pytest
import yaml

from trafficverse.agent_harness.context import AgentInput
from trafficverse.agent_harness.lab_driver import load_lab_driver
from trafficverse.api.models import VehicleControlRequest
from trafficverse.domain.enums import AutomationLevel, LaneChangeDirection, VehicleAction
from trafficverse.domain.models.common import Vector3
from trafficverse.domain.models.observation import (
    DrivingContext,
    LocalObservationFrame,
    VehicleObservation,
)
from trafficverse.domain.models.vehicle import VehicleRoadContext, VehicleState

ROOT = Path(__file__).resolve().parents[3]


def _frame(sequence: int, *identifiers: str, experiment: int = 9) -> LocalObservationFrame:
    experiment_id = UUID(int=experiment)
    observations = []
    for identifier in identifiers:
        ego = VehicleState(
            experiment_id=experiment_id,
            vehicle_id=identifier,
            sequence=sequence,
            simulation_time_ms=50 * sequence,
            automation_level=AutomationLevel.HUMAN,
            position=Vector3(x=0.0, y=0.0),
            speed_mps=10.0,
            acceleration_mps2=0.0,
            heading_rad=0.0,
            lane_id="north_0",
            controller_id="engine",
            action=VehicleAction.KEEP_LANE,
            risk_score=0.0,
        )
        observations.append(
            VehicleObservation(
                ego=ego,
                radius_m=125.0,
                driving_context=DrivingContext(road=VehicleRoadContext(lane_speed_limit_mps=20.0)),
            )
        )
    return LocalObservationFrame(
        experiment_id=experiment_id,
        simulation_time_ms=50 * sequence,
        sequence=sequence,
        radius_m=125.0,
        observations=tuple(observations),
    )


def _config(path: Path, wrapper: str, count: int = 1) -> Path:
    (path / "style.md").write_text("steady", encoding="utf-8")
    config = path / "agent.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "map_id": "original-map",
                "skills_directory": ".",
                "bindings": [
                    {
                        "name": f"driver-{index}",
                        "wrapper": f"{__name__}:{wrapper}",
                        "vehicle_ids": ["original-car"],
                        "observation_radius_m": 2.0,
                        "decision_interval_ms": 1000,
                        "memory": {"enabled": True, "max_steps": 1},
                        "skills": ["style"],
                    }
                    for index in range(count)
                ],
            }
        ),
        encoding="utf-8",
    )
    return config


class ContextProbe:
    """Expose the effective radius, input scope and memory through ordinary valid actions."""

    def decide(
        self, observations: tuple[VehicleObservation, ...]
    ) -> tuple[VehicleControlRequest, ...]:
        raise AssertionError("This binding requires memory and a skill")

    def decide_with_context(
        self, inputs: tuple[AgentInput, ...]
    ) -> tuple[VehicleControlRequest, ...]:
        (item,) = inputs
        assert item.observation.ego.vehicle_id == "ego"
        assert item.observation.radius_m == 125
        assert item.memory is not None
        assert item.skills[0].content == "steady"
        if not item.memory:
            return (VehicleControlRequest(vehicle_id="ego", desired_speed_mps=8.5),)
        (record,) = item.memory
        assert record.next_state is not None
        assert record.next_sequence == record.next_state.sequence
        if record.requested_action is None:
            return (VehicleControlRequest(vehicle_id="ego", stop_requested=True),)
        assert record.requested_action.desired_speed_mps == 8.5
        return (VehicleControlRequest(vehicle_id="ego", lane_change=LaneChangeDirection.RIGHT),)


class InvalidProbe:
    def decide(
        self, observations: tuple[VehicleObservation, ...]
    ) -> tuple[VehicleControlRequest, ...]:
        sequence = observations[0].ego.sequence
        if sequence == 1:
            return (VehicleControlRequest(vehicle_id="lead", desired_speed_mps=5.0),)
        if sequence == 2:
            return (VehicleControlRequest(vehicle_id="ego", desired_speed_mps=float("inf")),)
        if sequence == 3:
            raise RuntimeError("sensitive provider text")
        return ()


def test_lab_uses_ego_only_and_respects_lab_schedule_and_radius(tmp_path: Path) -> None:
    driver = load_lab_driver(_config(tmp_path, "ContextProbe"))
    a, b, c = (_frame(sequence, "lead", "ego") for sequence in (1, 2, 3))
    assert driver.decide(_frame(0, "lead")) is None
    first = driver.decide(a)
    assert first is not None and first.desired_speed_mps == 8.5
    driver.record_transition(a, first, b)
    second = driver.decide(b)
    assert second is not None and second.lane_change == LaneChangeDirection.RIGHT
    driver.record_transition(b, None, c)
    third = driver.decide(c)
    assert third is not None and third.stop_requested
    assert driver.decide(_frame(1, "ego", experiment=22)) == first


def test_lab_drops_unassigned_and_invalid_actions_without_exposing_provider_errors(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    driver = load_lab_driver(_config(tmp_path, "InvalidProbe"))
    for sequence in (1, 2, 3, 4):
        assert driver.decide(_frame(sequence, "lead", "ego")) is None
    assert "sensitive provider text" not in caplog.text


@pytest.mark.parametrize("count", (0, 2))
def test_lab_requires_a_single_binding_before_importing_any_wrapper(
    tmp_path: Path, count: int
) -> None:
    with pytest.raises(ValueError, match="exactly one binding"):
        load_lab_driver(_config(tmp_path, "MissingAgent", count))


def test_packaged_headless_config_is_a_working_lab_driver() -> None:
    driver = load_lab_driver(ROOT / "configs/headless.rules.yaml")
    action = driver.decide(_frame(4, "ego"))
    assert action is not None and action.desired_acceleration_mps2 == pytest.approx(1.9)
    driver.record_transition(_frame(4, "ego"), action, _frame(5))


def test_configuration_errors_exclude_raw_settings(tmp_path: Path) -> None:
    config = tmp_path / "private.yaml"
    config.write_text("map_id: unknown\nprivate_field: avoid-printing-this\n", encoding="utf-8")
    with pytest.raises(ValueError, match="headless configuration") as error:
        load_lab_driver(config)
    assert "avoid-printing-this" not in str(error.value)


def test_invalid_wrapper_configuration_fails_before_the_first_frame(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="wrapper"):
        load_lab_driver(_config(tmp_path, "MissingAgent"))
