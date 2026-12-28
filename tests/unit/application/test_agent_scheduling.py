"""Fixed simulation-time schedules, frame barriers, and per-group observation isolation."""

import asyncio
import threading
from contextvars import ContextVar
from itertools import pairwise
from uuid import UUID

import pytest
from pydantic import ValidationError
from tests.unit.application.test_agent_harness import Agent, _config, _frame
from tests.unit.application.test_agent_memory_skills import EXPERIMENT, FakeClient, RecordingModel
from tests.unit.application.test_agent_sessions import config, setup_service

from trafficverse.agent_harness.config import Binding, MemoryConfig
from trafficverse.agent_harness.manager import AgentManager
from trafficverse.agent_harness.session_models import SessionConfig
from trafficverse.agent_harness.tracing import DecisionHistory, record_response
from trafficverse.api.models import VehicleControlRequest
from trafficverse.application.vehicle_observation import local_observations
from trafficverse.domain.models import Vector3
from trafficverse.domain.models.observation import VehicleObservation


def test_groups_on_different_clocks_use_simulation_time_without_replaying_actions() -> None:
    async def run() -> None:
        service, _, runtime = setup_service()
        a = config().bindings[0].model_copy(update={"decision_interval_ms": 75})
        b = a.model_copy(update={"name": "fast", "vehicle_ids": ("b",), "decision_interval_ms": 0})
        settings = config(max_steps=7).model_copy(update={"bindings": (a, b)})
        await service.start(EXPERIMENT, settings)
        task = service._sessions[EXPERIMENT].task
        assert task is not None
        await task
        # 50 ms engine frames. A 75 ms decision period retains its original phase.
        assert [list(batch) for batch in runtime.batches] == [
            ["a", "b"],
            ["b"],
            ["a", "b"],
            ["a", "b"],
            ["b"],
            ["a", "b"],
            ["a", "b"],
        ]
        await service.close()

    asyncio.run(run())


def test_radius_overrides_apply_to_observations_memory_and_trace() -> None:
    original = _frame()
    a, b = original.traffic.vehicles
    b = b.model_copy(update={"position": Vector3(x=30, y=0)})
    frame = original.model_copy(
        update={"traffic": original.traffic.model_copy(update={"vehicles": (a, b)})}
    )
    observations = local_observations(frame, radius_m=100, all_vehicles=True)
    # Group b inherits the session radius, group a has a narrower field of view.
    config_a = Binding(
        name="near",
        vehicle_ids=("a",),
        wrapper="x:Y",
        observation_radius_m=10,
        memory=MemoryConfig(enabled=True),
    )
    config_b = Binding(name="wide", vehicle_ids=("b",), wrapper="x:Y")
    manager = AgentManager(
        _config((config_a, config_b)), FakeClient(), {"near": Agent(), "wide": Agent()}
    )
    assert manager._step_request(0, ()).radius_m == 100
    assert manager._step_request(0, ()).include_road_context
    history = DecisionHistory(UUID(int=10))
    actions = manager.actions_for(observations, history=history)
    near = history.get(1).input_preview
    wide = history.get(2).input_preview
    assert near is not None and near.vehicles[0].nearby_count == 0
    assert wide is not None and wide.vehicles[0].nearby_count == 1
    manager.record_transition(observations, actions, observations)
    # A context-aware model must receive the same narrower field for previous steps.
    store = manager._driving_agents["near"]._memory
    assert store is not None
    memory = store.read(observations.experiment_id, "a")
    assert memory[0].observation.radius_m == 10
    assert memory[0].observation.nearby_vehicles == ()


def test_parallel_calls_share_frame_return_in_binding_order_and_keep_traces_separate() -> None:
    gate = threading.Barrier(2)
    second_finished = threading.Event()
    trace_id = ContextVar("request_id", default="missing")

    class ParallelAgent(Agent):
        def decide(
            self, observations: tuple[VehicleObservation, ...]
        ) -> tuple[VehicleControlRequest, ...]:
            vehicle = observations[0].ego.vehicle_id
            assert trace_id.get() == "frame-1"
            gate.wait(3)
            if vehicle == "a":
                assert second_finished.wait(3)
            else:
                second_finished.set()
            record_response(f"only {vehicle}")
            return super().decide(observations)

    bindings = tuple(Binding(name=v, wrapper="x:Y", vehicle_ids=(v,)) for v in ("a", "b"))
    settings = _config(bindings).model_copy(update={"max_parallel_groups": 2})
    manager = AgentManager(settings, FakeClient(), {"a": ParallelAgent(), "b": ParallelAgent()})
    history = DecisionHistory(EXPERIMENT)
    token = trace_id.set("frame-1")
    try:
        actions = manager.actions_for(
            local_observations(_frame(), radius_m=50, all_vehicles=True), history=history
        )
    finally:
        trace_id.reset(token)
    assert [action.vehicle_id for action in actions] == ["a", "b"]
    for item in history.page().items:
        assert history.get(item.record_id).output_text == "only " + item.group_name


def test_timeout_in_one_group_preserves_other_groups_actions() -> None:
    class TimedOutAgent(Agent):
        def decide(
            self, observations: tuple[VehicleObservation, ...]
        ) -> tuple[VehicleControlRequest, ...]:
            raise TimeoutError("private response")

    bindings = tuple(Binding(name=v, wrapper="x:Y", vehicle_ids=(v,)) for v in ("a", "b"))
    settings = _config(bindings).model_copy(update={"max_parallel_groups": 2})
    manager = AgentManager(settings, FakeClient(), {"a": TimedOutAgent(), "b": Agent()})
    history = DecisionHistory(EXPERIMENT)
    actions = manager.actions_for(
        local_observations(_frame(), radius_m=50, all_vehicles=True), history=history
    )
    assert [action.vehicle_id for action in actions] == ["b"]
    history.settle(1, "submitted")
    by_name = {record.group_name: record for record in history.page().items}
    assert by_name["a"].state == "failed" and by_name["b"].state == "completed"
    assert by_name["a"].outcome == "failed" and by_name["b"].outcome == "submitted"
    assert "private response" not in history.get(by_name["a"].record_id).model_dump_json()


def test_new_arrival_starts_its_clock_and_memory_only_records_decision_frames() -> None:
    driver = RecordingModel()
    binding = Binding(
        name="driver",
        wrapper="x:Y",
        vehicle_ids=("a",),
        decision_interval_ms=90,
        memory=MemoryConfig(enabled=True),
    )
    manager = AgentManager(_config((binding,)), FakeClient(), {"driver": driver})
    history = DecisionHistory(EXPERIMENT)
    base = local_observations(_frame(), radius_m=100, all_vehicles=True)
    frames = [
        base.model_copy(
            update={
                "sequence": i,
                "simulation_time_ms": t,
                "observations": base.observations if i > 1 else (),
            }
        )
        for i, t in enumerate([1000, 1040, 1080, 1120, 1160, 1200], start=1)
    ]
    for previous, current in pairwise(frames):
        actions = manager.actions_for(previous, history=history)
        manager.record_transition(previous, actions, current)
    assert [(r.sequence, r.simulation_time_ms) for r in history.page().items] == [
        (5, 1160),
        (2, 1040),
    ]
    assert len(driver.calls) == 2
    history_at_second_call = driver.calls[1][0].memory
    assert history_at_second_call is not None
    assert [record.next_sequence for record in history_at_second_call] == [3]


def test_pause_discards_parallel_frame_and_resume_retries_same_deadline() -> None:
    async def run() -> None:
        service, _, runtime = setup_service()
        fast_finished = asyncio.Event()
        slow_started = asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()

        class ControlledAgent(Agent):
            def decide(
                self, observations: tuple[VehicleObservation, ...]
            ) -> tuple[VehicleControlRequest, ...]:
                if observations[0].ego.vehicle_id == "b":
                    loop.call_soon_threadsafe(fast_finished.set)
                else:
                    loop.call_soon_threadsafe(slow_started.set)
                    assert release.wait(5)
                return super().decide(observations)

        service._load_model = lambda _: ControlledAgent()
        first = config().bindings[0].model_copy(update={"decision_interval_ms": 500})
        second = first.model_copy(update={"name": "second", "vehicle_ids": ("b",)})
        settings = config().model_copy(
            update={"bindings": (first, second), "max_parallel_groups": 2}
        )
        try:
            await service.start(EXPERIMENT, settings)
            await asyncio.wait_for(asyncio.gather(fast_finished.wait(), slow_started.wait()), 3)
            await service.pause(EXPERIMENT)
            release.set()
            task = service._sessions[EXPERIMENT].task
            assert task is not None
            await task
            assert runtime.batches == []
            assert [r.outcome for r in (await service.decisions(EXPERIMENT)).items] == [
                "discarded"
            ] * 2
            await service.start(EXPERIMENT, settings)
            task = service._sessions[EXPERIMENT].task
            assert task is not None
            await task
            assert [list(batch) for batch in runtime.batches] == [["a", "b"]]
        finally:
            release.set()
            await service.close()

    asyncio.run(run())


def test_invalid_group_radius_interval_and_parallel_limit_are_rejected() -> None:
    valid_binding = {"name": "driver", "all_vehicles": True, "wrapper": "x:Y"}
    for bad_value in (
        {"decision_interval_ms": -1},
        {"observation_radius_m": 0},
        {"observation_radius_m": float("nan")},
    ):
        with pytest.raises(ValidationError):
            Binding.model_validate({**valid_binding, **bad_value})
    for limit in (0, 17):
        with pytest.raises(ValidationError):
            SessionConfig.model_validate({**config().model_dump(), "max_parallel_groups": limit})
