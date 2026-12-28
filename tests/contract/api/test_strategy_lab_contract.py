"""The web gateway only accepts bounded experiments and server-known identities."""

import json
from pathlib import Path
from typing import get_args
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from trafficverse.bootstrap import build_core_api
from trafficverse.config.lab import load_lab_spec
from trafficverse.domain.models.driving_policy import PolicyName
from trafficverse.domain.models.strategy_lab import LabIndex, LabSpec

ROOT = Path(__file__).resolve().parents[3]


def test_lab_entry_points_reject_arbitrary_agents_paths_and_unknown_sources(tmp_path: Path) -> None:
    defaults = load_lab_spec(ROOT / "configs/lab.yaml")
    api = build_core_api(
        ROOT / "configs/scenarios/core-run-town04.yaml",
        repository_root=ROOT,
        simulation_artifact_root=tmp_path / "simulations",
        artifact_root=tmp_path / "maps",
        ephemeral_workspaces=True,
    )
    with TestClient(api) as client:
        for locale, name in (("en", "en"), ("zh", "zh-CN")):
            page = client.get("/lab", params={"lang": locale})
            assert page.status_code == 200
            assert '<html lang="' + name + '">' in page.text
            assert 'id="reportJSON">null</script>' in page.text
            catalog = json.loads(
                page.text.split('id="policiesJSON">', 1)[1].split("</script>", 1)[0]
            )
            assert catalog["choices"] == list(get_args(PolicyName))
            assert (
                catalog["limit"] == LabSpec.model_json_schema()["properties"]["drivers"]["maxItems"]
            )
            assert "https://" not in page.text
        assert client.get("/lab?lang=fr").status_code == 422
        root = "/api/v1/lab"
        initial = LabIndex.model_validate(client.get(root).json())
        assert initial.defaults == defaults and initial.active is None and not initial.recent
        assert client.get(root + "?limit=99999").status_code == 422
        reports = root + "/reports"
        invalid: list[dict[str, object]] = [
            {"scene": "../other-package"},
            {"drivers": ["native", "agent"]},
            {"drivers": ["native", "unknown"]},
            {"drivers": ["native", "idm", "idm"]},
            {"drivers": ["native", "idm", "smooth", "queue", "preview", "defensive", "swift"]},
            {"duration_ms": 999999},
            {"endpoint": "http://example.invalid/"},
            {"agent_config": "secrets.yaml"},
        ]
        for override in invalid:
            response = client.post(reports, json={**defaults.model_dump(mode="json"), **override})
            assert response.status_code == 422
            assert response.json()["error"]["code"] == "SCENARIO_VALIDATION_FAILED"
        missing = str(uuid4())
        assert client.get(reports + "/" + missing).status_code == 404
        assert client.post(reports + "/" + missing + "/cancel").status_code == 404
        assert client.get("/lab/reports/" + missing).status_code == 404
        assert client.get(reports + "/not-a-uuid/status").status_code == 422
        assert (
            client.post(
                reports,
                json={
                    **defaults.model_dump(mode="json"),
                    "origin": {"report_id": missing, "driver": "balanced"},
                },
            ).status_code
            == 404
        )
        assert client.get("/api/v1/experiments/active").json() == []
    assert not (tmp_path / "lab").exists()
    assert not (tmp_path / "simulations").exists()


def test_cli_exposes_invalid_config_errors_without_running_a_simulator(tmp_path: Path) -> None:
    from trafficverse.cli import main

    path = tmp_path / "broken.yaml"
    path.write_text("scene: [", encoding="utf-8")
    with pytest.raises(SystemExit) as failure:
        main(["lab", "--config", str(path), "--output", str(tmp_path / "lab")])
    assert failure.value.code == 2
    assert not (tmp_path / "lab").exists()
