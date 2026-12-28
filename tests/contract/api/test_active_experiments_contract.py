"""Active experiment REST contract and targeted shutdown across workspaces."""

import asyncio
import threading
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from tests.unit.api.test_app import FakeManager, _dependencies
from tests.unit.application.test_agent_harness import Agent
from tests.unit.application.test_agent_sessions import SteppingRuntime, config
from ui.models.protocol import ActiveExperimentView as DesktopExperiment

from trafficverse.agent_harness.sessions import AgentSessionService
from trafficverse.api.app import create_app
from trafficverse.api.command_bus import ExperimentCommandBus
from trafficverse.api.dependencies import RuntimeDirectory
from trafficverse.api.models import VehicleControlRequest
from trafficverse.domain.enums import ExperimentStatus
from trafficverse.domain.models import SimulationRunInput
from trafficverse.domain.models.observation import VehicleObservation

BASE = "/api/v1/experiments"


def test_directory_only_lists_live_resources_and_never_resurrects_disk_history(
    tmp_path: Path,
) -> None:
    async def factory(
        experiment_id: UUID,
        scenario_id: UUID,
        map_id: str | None,
        run_input: SimulationRunInput | None,
    ) -> FakeManager:
        return FakeManager(experiment_id)

    runtimes = RuntimeDirectory(factory)
    deps = replace(
        _dependencies(tmp_path, FakeManager(uuid4())),
        runtimes=runtimes,
        commands=ExperimentCommandBus(runtimes),
    )
    with TestClient(create_app(deps)) as client:
        assert client.get(f"{BASE}/active").json() == []
        items = []
        for name in ("left", "right"):
            workspace = client.post("/api/v1/workspaces", json={"name": name}).json()
            payload = {
                "workspace_id": workspace["workspace_id"],
                "scenario_id": str(uuid4()),
                "map_id": f"{name}-map",
                "external_stepping": name == "left",
            }
            exp_id = client.post(BASE, json=payload).json()["experiment_id"]
            items.append(exp_id)
            assert client.post(f"{BASE}/{exp_id}/prepare").is_success
        first, second = items
        assert client.post(f"{BASE}/{first}/start").is_success
        for status in (ExperimentStatus.COMPLETED, ExperimentStatus.FAILED):
            stale = FakeManager(uuid4(), status)
            runtimes.register(stale.experiment_id, stale)
        rows = [
            DesktopExperiment.model_validate(item) for item in client.get(f"{BASE}/active").json()
        ]
        assert [row.workspace_name for row in rows] == ["left", "right"]
        assert rows[0].map_id == "left-map" and rows[0].external_stepping
        assert rows[0].agent_status == "idle" and rows[1].status.value == "READY"
        assert client.post(f"{BASE}/{first}/pause").is_success
        assert client.post(f"{BASE}/{first}/stop", json={}).is_success
        assert [row["experiment_id"] for row in client.get(f"{BASE}/active").json()] == [second]
        assert client.get(f"{BASE}/{first}").json()["status"] == "COMPLETED"
        assert client.post(f"{BASE}/{uuid4()}/stop", json={}).status_code == 404

    empty = RuntimeDirectory()
    restarted = replace(deps, runtimes=empty, commands=ExperimentCommandBus(empty))
    with TestClient(create_app(restarted)) as client:
        assert client.get("/api/v1/workspaces").json()
        assert client.get(f"{BASE}/active").json() == []


def test_experiment_stop_releases_paused_session_and_list_excludes_credentials(
    tmp_path: Path,
) -> None:
    runtime = SteppingRuntime()
    deps = _dependencies(tmp_path, runtime)
    sessions = AgentSessionService(deps.runtimes, model_loader=lambda _binding: Agent())
    exp_id = runtime.experiment_id
    with TestClient(create_app(replace(deps, agent_sessions=sessions))) as client:
        path = f"{BASE}/{exp_id}/agent-session"
        assert client.post(f"{path}/start", json=config().model_dump(mode="json")).is_success
        for _ in range(50):
            item = client.get(f"{BASE}/active").json()[0]
            if item["agent_status"] == "paused":
                break
        assert "config" not in item and "vehicle_ids" not in item and "bindings" not in item
        row = DesktopExperiment.model_validate(item)
        assert row.agent_status == "paused" and row.latest_sequence == 2
        assert deps.runtimes.control_owner(exp_id) is not None
        assert client.post(f"{BASE}/{exp_id}/stop", json={}).is_success
        assert deps.runtimes.control_owner(exp_id) is None
        assert client.get(path).json()["status"] == "stopped"
        assert client.get(f"{BASE}/active").json() == []


def test_stop_does_not_wait_for_model_or_allow_late_action() -> None:
    async def exercise() -> None:
        entered = asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()

        class BlockingAgent(Agent):
            def decide(
                self, observations: tuple[VehicleObservation, ...]
            ) -> tuple[VehicleControlRequest, ...]:
                loop.call_soon_threadsafe(entered.set)
                assert release.wait(5)
                return super().decide(observations)

        runtime = SteppingRuntime()
        exp_id = runtime.experiment_id
        runtimes = RuntimeDirectory()
        runtimes.register(exp_id, runtime)
        sessions = AgentSessionService(runtimes, model_loader=lambda _binding: BlockingAgent())
        bus = ExperimentCommandBus(runtimes)
        try:
            await sessions.start(exp_id, config())
            await asyncio.wait_for(entered.wait(), 2)
            outcome = await asyncio.wait_for(bus.execute(exp_id, "experiment.stop", {}), 2)
            assert outcome.accepted and outcome.status is ExperimentStatus.COMPLETED
            assert exp_id not in bus._workers and exp_id not in bus._queues
            assert runtimes.control_owner(exp_id) is None
            assert (await sessions.view(exp_id)).status == "stopped"
            release.set()
            task = sessions._sessions[exp_id].task
            assert task is not None
            await asyncio.wait_for(task, 2)
            assert not runtime.batches
        finally:
            release.set()
            await sessions.close()
            await bus.close()

    asyncio.run(exercise())
