from __future__ import annotations

import asyncio
import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from trafficverse.adapters.persistence import FileWorkspaceRepository
from trafficverse.adapters.persistence.workspaces import WorkspaceCatalog
from trafficverse.bootstrap import build_core_api
from trafficverse.domain.errors import TrafficVerseError
from trafficverse.domain.models import AgentApiWrite, WorkspaceWrite


def test_workspace_api_and_control_groups_survive_restart(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[4]

    def new_client() -> TestClient:
        return TestClient(
            build_core_api(
                root / "configs/scenarios/core-run-town04.yaml",
                repository_root=root,
                workspace_catalog_path=tmp_path / "catalog.json",
            )
        )

    group = {
        "max_parallel_groups": 3,
        "bindings": [
            {
                "name": "local driver",
                "all_vehicles": True,
                "decision_interval_ms": 1200,
                "observation_radius_m": 45,
                "kind": "local",
                "model": {"model_id": "test", "base_url": "http://localhost:9000/v1"},
            }
        ],
    }
    preset = {
        "name": "DeepSeek",
        "model_id": "model",
        "api_base_url": "https://example.org/v1",
        "credential_env_var": "TEST_AGENT_KEY",
    }
    with new_client() as client:
        workspace = client.post("/api/v1/workspaces", json={"name": "恢复测试"}).json()
        base = "/api/v1/workspaces/" + workspace["workspace_id"]
        asset = client.post(base + "/agent-assets", json=preset)
        assert asset.status_code == 201
        assert client.get(base + "/agent-config").json() is None
        saved = client.put(base + "/agent-config", json=group)
        assert saved.status_code == 200
        assert client.put(base + "/agent-config", json={"bindings": []}).status_code == 422
        unsafe = dict(preset, api_base_url="https://example.org/v1?key=unsafe")
        assert client.post(base + "/agent-assets", json=unsafe).status_code == 422
    with new_client() as client:
        assert workspace in client.get("/api/v1/workspaces").json()
        assert client.get(base + "/agent-assets").json() == [asset.json()]
        assert client.get(base + "/agent-config").json() == saved.json()
        assert client.delete(base).status_code == 204
    with new_client() as client:
        assert client.get(base + "/agent-config").status_code == 404
        assert client.get(base + "/agent-assets").status_code == 404
    assert workspace["workspace_id"] not in (tmp_path / "catalog.json").read_text("utf-8")


def _create_workspace(path: Path, name: str) -> None:
    asyncio.run(FileWorkspaceRepository(path).create_workspace(WorkspaceWrite(name=name)))


def test_concurrent_catalog_writers_keep_both_edits(tmp_path: Path) -> None:
    path = tmp_path / "catalog.json"
    with ProcessPoolExecutor(max_workers=2) as pool:
        workers = [pool.submit(_create_workspace, path, name) for name in ("First", "Second")]
        for worker in workers:
            worker.result(timeout=30)
    found = asyncio.run(FileWorkspaceRepository(path).list_workspaces())
    assert {"First", "Second"} <= {workspace.name for workspace in found}


def test_invalid_catalog_is_preserved(tmp_path: Path) -> None:
    path = tmp_path / "catalog.json"
    payload = json.dumps({"schema_version": "999"})
    path.write_text(payload, encoding="utf-8")
    repo = FileWorkspaceRepository(path)
    with pytest.raises(TrafficVerseError):
        asyncio.run(repo.create_workspace(WorkspaceWrite(name="new")))
    assert path.read_text(encoding="utf-8") == payload


def test_failed_replacement_preserves_existing_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "catalog.json"
    repo = FileWorkspaceRepository(path)
    asyncio.run(repo.list_workspaces())
    original = path.read_bytes()

    def fail_replace(source: Path, target: Path) -> None:
        raise OSError("write failed")

    monkeypatch.setattr(
        "trafficverse.adapters.persistence.file_workspaces.os.replace", fail_replace
    )
    with pytest.raises(TrafficVerseError):
        asyncio.run(repo.create_workspace(WorkspaceWrite(name="temporary change")))
    assert path.read_bytes() == original
    assert not list(tmp_path.glob("*.tmp"))


def test_legacy_import_preserves_ids_and_current_edits(tmp_path: Path) -> None:
    repo = FileWorkspaceRepository(tmp_path / "catalog.json")
    asyncio.run(repo.list_workspaces())
    backup = WorkspaceCatalog.seeded(initial=())
    archived = backup.create_workspace(WorkspaceWrite(name="Archive"))
    preset = backup.create_agent_api(
        archived.workspace_id,
        AgentApiWrite.model_validate(
            {
                "name": "Example",
                "api_base_url": "https://example.org/v1",
                "model_id": "model",
                "credential_env_var": "MY_KEY",
            }
        ),
    )
    with pytest.raises(FileExistsError):
        repo.initialize_from_backup(backup)
    repo.initialize_from_backup(backup, replace_untouched_defaults=True)
    assert asyncio.run(repo.list_workspaces()) == (archived,)
    assert asyncio.run(repo.list_agent_apis(archived.workspace_id)) == (preset,)
    with pytest.raises(FileExistsError):
        repo.initialize_from_backup(backup, replace_untouched_defaults=True)
    asyncio.run(repo.delete_agent_api(archived.workspace_id, preset.agent_api_id))
    assert repo.restore_missing_presets([preset]) == 1
    assert repo.restore_missing_presets([preset]) == 0
    assert asyncio.run(repo.list_agent_apis(archived.workspace_id)) == (preset,)
