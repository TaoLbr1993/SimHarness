"""Use the real API, fresh engines and restored reports. No remote model credentials."""

import json
import os
import shutil
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from trafficverse.bootstrap import build_core_api
from trafficverse.domain.models.strategy_lab import LabJob, LabReport

ROOT = Path(__file__).resolve().parents[3]
API = "/api/v1/lab/reports"
pytestmark = [pytest.mark.integration, pytest.mark.traffic]


def _server(path: Path) -> TestClient:
    return TestClient(
        build_core_api(
            ROOT / "configs/scenarios/core-run-town04.yaml",
            repository_root=ROOT,
            simulation_artifact_root=path / "simulations",
            artifact_root=path / "maps",
            test_artifact_root=path / "tests",
            configuration_root=path / "settings",
            ephemeral_workspaces=True,
        )
    )


def _run(client: TestClient, spec: dict[str, object]) -> LabReport:
    response = client.post(API, json=spec)
    assert response.status_code == 202, response.text
    job = LabJob.model_validate(response.json())
    url = f"{API}/{job.report_id}"
    deadline = time.monotonic() + 80
    while job.state in {"running", "saving"}:
        assert time.monotonic() < deadline, job
        time.sleep(0.1)
        updated = LabJob.model_validate(client.get(url + "/status").json())
        assert updated.progress >= job.progress or updated.state == "failed"
        assert job.completed_metrics.items() <= updated.completed_metrics.items()
        job = updated
    assert job.state == "completed", job
    report = LabReport.model_validate(client.get(url).json())
    assert report.report_id == job.report_id and report.prefix_matches
    assert job.completed_metrics == {ep.driver: ep.metrics for ep in report.episodes}
    assert report.network["features"] and all(len(ep.samples) == 40 for ep in report.episodes)
    assert client.get("/api/v1/experiments/active").json() == []
    return report


ENGINES = [
    "highway",
    pytest.param(
        "sumo",
        marks=pytest.mark.skipif(
            os.getenv("TRAFFICVERSE_SUMO_PACKAGE_INTEGRATION") != "1" or not shutil.which("sumo"),
            reason="requires SUMO",
        ),
    ),
]


@pytest.mark.parametrize("engine", ENGINES)
def test_merge_assist_reacts_only_with_a_visible_converging_car(
    tmp_path: Path, engine: str
) -> None:
    settings: dict[str, object] = {
        "scene": "lab-merge",
        "engine": engine,
        "drivers": ["native", "balanced", "merge_assist"],
        "duration_ms": 2000,
        "branch_ms": 0,
        "radius_m": 100,
        "decision_ms": 50,
    }
    with _server(tmp_path) as api:
        visible = _run(api, settings)
        clipped = _run(api, {**settings, "radius_m": 15})
    _, base, assist = visible.episodes
    assert assist.metrics.rejected == 0
    assert assist.metrics.distance_m < base.metrics.distance_m
    responses = [s for s in assist.samples if s.decision.reason == "make_space"]
    assert responses and {s.decision.influence_id for s in responses} == {"ramp"}
    assert all(s.decision.leader_id != "ramp" for s in responses)
    assert [e.time_ms for e in assist.events if e.kind == "make_space"] == [responses[0].time_ms]
    assert assist.metrics.rms_jerk_mps3 is not None and assist.metrics.rms_jerk_mps3 < 10
    _, normal, hidden = clipped.episodes
    assert not any(e.kind == "make_space" for e in hidden.events)
    assert [s.decision for s in hidden.samples] == [s.decision for s in normal.samples]
    assert [s.vehicles for s in hidden.samples] == [s.vehicles for s in normal.samples]


@pytest.mark.parametrize("engine", ENGINES)
def test_restore_and_replay_a_non_native_prefix_on_an_idle_server(
    tmp_path: Path, engine: str
) -> None:
    settings: dict[str, object] = {
        "scene": "lab-signal",
        "engine": engine,
        "drivers": ["native", "eco"],
        "duration_ms": 2000,
        "branch_ms": 200,
        "radius_m": 80,
        "decision_ms": 50,
    }
    with _server(tmp_path) as first:
        parent = _run(first, settings)
        assert parent.episodes[0].samples[25].vehicles != parent.episodes[1].samples[25].vehicles
    with _server(tmp_path) as second:
        index = second.get("/api/v1/lab").json()
        assert index["recent"][0]["report_id"] == str(parent.report_id)
        result = _run(
            second,
            {
                **settings,
                "branch_ms": 1400,
                "radius_m": 10,
                "drivers": ["native", "balanced"],
                "origin": {"report_id": str(parent.report_id), "driver": "eco"},
            },
        )
        assert parent.reference is None
        assert result.reference is not None and result.reference.driver == "eco"
        assert result.reference.metrics == parent.episodes[1].metrics
        assert [p.gap_m for p in result.reference.samples] == [
            s.gap_m for s in parent.episodes[1].samples
        ]
        for ep in result.episodes:
            assert [s.vehicles for s in ep.samples[:28]] == [
                s.vehicles for s in parent.episodes[1].samples[:28]
            ]
        assert result.episodes[0].samples[28].decision.reason == "native"
        assert result.episodes[1].samples[28].decision.reason not in {"native", "waiting"}
        html = second.get(f"/lab/reports/{result.report_id}?lang=en").text
        embedded = html.split('id="reportJSON">', 1)[1].split("</script>", 1)[0]
        assert LabReport.model_validate(json.loads(embedded)) == result
        assert (
            second.post(
                API,
                json={
                    **settings,
                    "scene": "lab-merge",
                    "origin": {"report_id": str(parent.report_id), "driver": "native"},
                },
            ).status_code
            == 422
        )
    assert not (tmp_path / "simulations").exists()
    assert not (tmp_path / "settings").exists()
