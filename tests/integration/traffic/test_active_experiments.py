"""Reproduce the two-desktop capacity conflict on isolated SUMO instances."""

import os
import shutil
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from trafficverse.bootstrap import build_core_api

ROOT = Path(__file__).resolve().parents[3]
BASE = "/api/v1/experiments"
pytestmark = [pytest.mark.integration, pytest.mark.traffic]


@pytest.mark.skipif(
    os.getenv("TRAFFICVERSE_SUMO_PACKAGE_INTEGRATION") != "1" or shutil.which("sumo") is None,
    reason="set TRAFFICVERSE_SUMO_PACKAGE_INTEGRATION=1 with host SUMO available",
)
def test_pause_retry_resume_and_cancel_ready_across_real_sumo_workspaces(tmp_path: Path) -> None:
    app = build_core_api(
        ROOT / "configs/scenarios/core-run-town04.yaml",
        repository_root=ROOT,
        artifact_root=tmp_path / "maps",
        sumo_artifact_root=tmp_path / "sumo",
        configuration_root=tmp_path / "configs",
        simulation_artifact_root=tmp_path / "runs",
        test_artifact_root=tmp_path / "tests",
        ephemeral_workspaces=True,
    )
    with TestClient(app) as client:

        def prepare(workspace: str) -> str:
            owner = client.post("/api/v1/workspaces", json={"name": workspace}).json()
            payload = {
                "workspace_id": owner["workspace_id"],
                "scenario_id": str(uuid4()),
                "map_id": "image2road",
                "external_stepping": True,
            }
            response = client.post(BASE, json=payload)
            assert response.status_code == 202, response.text
            path = f"{BASE}/{response.json()['experiment_id']}"
            prepared = client.post(f"{path}/prepare")
            assert prepared.status_code == 200, prepared.text
            return path

        one = prepare("first")
        assert client.post(f"{one}/start").is_success
        assert client.post(f"{one}/step", json={"expected_sequence": 0}).is_success
        two = prepare("second")
        assert client.post(f"{two}/start").status_code == 409
        rows = client.get(f"{BASE}/active").json()
        assert [(row["workspace_name"], row["status"], row["latest_sequence"]) for row in rows] == [
            ("first", "RUNNING", 1),
            ("second", "READY", 0),
        ]
        assert client.post(f"{one}/pause").is_success
        assert client.post(f"{two}/start").is_success
        assert client.post(f"{two}/step", json={"expected_sequence": 0}).is_success
        assert client.post(f"{one}/resume").status_code == 409
        assert client.post(f"{two}/stop", json={}).is_success
        assert client.post(f"{one}/resume").is_success
        assert client.post(f"{one}/step", json={"expected_sequence": 1}).is_success
        three = prepare("third")
        assert client.post(f"{three}/start").status_code == 409
        assert client.post(f"{three}/stop", json={}).is_success
        rows = client.get(f"{BASE}/active").json()
        assert len(rows) == 1 and rows[0]["latest_sequence"] == 2
        assert client.post(f"{one}/stop", json={}).is_success
        assert client.get(f"{BASE}/active").json() == []
