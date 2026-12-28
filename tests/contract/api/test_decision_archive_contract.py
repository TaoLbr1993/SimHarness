"""Verify offline decision resources through a fresh, entirely idle backend."""

import json
from pathlib import Path
from uuid import UUID

from fastapi.testclient import TestClient
from ui.models.agent_decision import DecisionPage, DecisionRecord
from ui.models.decision_archive import DecisionArchiveSessions

from trafficverse.agent_harness.config import Binding
from trafficverse.agent_harness.tracing import DecisionHistory
from trafficverse.bootstrap import build_core_api
from trafficverse.domain.models.observation import LocalObservationFrame

ROOT = Path(__file__).resolve().parents[3]
RUN = "2026-10-28-19-40-18"
WORKSPACE = UUID(int=101)
EXPERIMENT = UUID(int=102)
SESSION = UUID(int=103)


def _client(tmp_path: Path) -> TestClient:
    directory = tmp_path / "simulations" / RUN
    directory.mkdir(parents=True)
    (directory / "run.json").write_text(
        json.dumps({"run_id": RUN, "experiment_id": str(EXPERIMENT), "run_kind": "simulation"}),
        encoding="utf-8",
    )
    (directory / "configuration.json").write_text(
        json.dumps({"workspace_id": str(WORKSPACE)}), encoding="utf-8"
    )
    history = DecisionHistory(SESSION, tmp_path / "agent-sessions" / str(EXPERIMENT) / str(SESSION))
    for sequence in (17, 18, 19):
        frame = LocalObservationFrame(
            experiment_id=EXPERIMENT,
            simulation_time_ms=50 * sequence,
            sequence=sequence,
            radius_m=100,
        )
        group = "even" if sequence % 2 == 0 else "odd"
        capture = history.begin(
            Binding(name=group, wrapper="test:Spy", all_vehicles=True), frame, ()
        )
        history.append_text(capture.record_id, "output_text", f"raw text at {sequence}")
        capture.finish(())
        history.settle(sequence, "submitted")
    app = build_core_api(
        ROOT / "configs/scenarios/core-run-town04.yaml",
        repository_root=ROOT,
        artifact_root=tmp_path / "maps",
        sumo_artifact_root=tmp_path / "sumo",
        configuration_root=tmp_path / "config",
        simulation_artifact_root=tmp_path / "simulations",
        test_artifact_root=tmp_path / "tests",
        ephemeral_workspaces=True,
    )
    return TestClient(app)


def test_archived_trace_can_be_reopened_on_a_fresh_backend(tmp_path: Path) -> None:
    path = f"/api/v1/simulations/{RUN}/agent-sessions"
    params = {"workspace_id": str(WORKSPACE)}
    with _client(tmp_path) as client:
        index = client.get(path, params=params)
        assert index.status_code == 200 and index.headers["cache-control"] == "no-store"
        sessions = DecisionArchiveSessions.model_validate(index.json())
        assert sessions.experiment_id == EXPERIMENT and sessions.workspace_id == WORKSPACE
        assert sessions.items[0].session_id == SESSION and sessions.items[0].record_count == 3
        records = f"{path}/{SESSION}/decisions"
        response = client.get(records, params={**params, "at_ms": 920, "group_name": "odd"})
        assert response.status_code == 200, response.text
        page = DecisionPage.model_validate(response.json())
        assert len(page.items) == 1 and page.items[0].sequence == 17
        assert "raw text" not in response.text and "output_text" not in response.text
        by_frame = client.get(records, params={**params, "at_sequence": 18, "limit": 1})
        assert DecisionPage.model_validate(by_frame.json()).items[0].sequence == 18
        detail = client.get(records + "/2", params=params)
        assert detail.status_code == 200 and detail.headers["cache-control"] == "no-store"
        record = DecisionRecord.model_validate(detail.json())
        assert record.output_text == "raw text at 18" and record.outcome == "submitted"
        assert client.get(records + "/2", params={"workspace_id": str(SESSION)}).status_code == 404
        assert client.get(records + "/99", params=params).status_code == 404
        assert client.get(records + "/0", params=params).status_code == 422
        assert client.get(records).status_code == 422
        for invalid in ({"limit": 51}, {"at_sequence": -1}, {"before_id": 0}):
            assert client.get(records, params={**params, **invalid}).status_code == 422
        assert client.get(path, params={**params, "limit": 51}).status_code == 422
        assert client.post(records, params=params).status_code == 405
