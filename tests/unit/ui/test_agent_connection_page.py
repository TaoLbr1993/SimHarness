from uuid import UUID

import pytest
from PySide6.QtWidgets import QApplication
from ui.api_client import RestApiClient
from ui.models.agent_session import AgentSessionConfig, AgentSessionView
from ui.viewmodels.agent_connection import AgentConnectionViewModel
from ui.views.agent_connection_page import AgentConnectionPage


def test_group_configuration_context_and_overlap() -> None:
    app = QApplication.instance() or QApplication([])
    page = AgentConnectionPage()
    group = page.groups()[0]
    assert not group.memory.isChecked()
    assert all(not box.isChecked() for box in group.skills.values())
    group.url.setText("http://localhost:8002/v1")
    group.model_id.setText("test-model")
    group.vehicle_ids.setText("a, b")
    group.memory.setChecked(True)
    group.skills["human_normal"].setChecked(True)
    config = page.configuration()
    assert config.bindings[0].skills == ("human_normal",)
    assert config.bindings[0].memory.enabled
    assert group.skill_status.text() == "已选 1 项"
    page.add_group()
    other = page.groups()[1]
    other.url.setText("http://localhost:8002/v1")
    other.model_id.setText("other")
    other.vehicle_ids.setText("a")
    with pytest.raises(ValueError, match="多个"):
        page.configuration()
    page.remove_group(1)
    group.selector.setCurrentIndex(1)
    assert not page.add_button.isEnabled()
    assert page.configuration().bindings[0].all_vehicles
    page.close()
    assert app


def test_session_state_locks_configuration_but_not_pause() -> None:
    app = QApplication.instance() or QApplication([])
    page = AgentConnectionPage()
    view = AgentSessionView(
        experiment_id=UUID(int=1),
        status="running",
        experiment_status="RUNNING",
        external_stepping=True,
        vehicle_ids=("new-car",),
    )
    page.set_view(view)
    assert not page.groups()[0].isEnabled()
    assert page.start_button.text() == "暂停接入" and page.start_button.isEnabled()
    assert page.groups()[0].vehicle_list.count() == 1
    page.set_view(view.model_copy(update={"status": "paused"}))
    assert page.groups()[0].isEnabled()
    assert page.start_button.text() == "继续接入"
    page.set_view(view.model_copy(update={"external_stepping": False}))
    assert not page.start_button.isEnabled()
    page.close()
    assert app


def test_stale_experiment_response_cannot_change_current_page() -> None:
    app = QApplication.instance() or QApplication([])
    model = AgentConnectionViewModel(RestApiClient("http://localhost:8000"))
    views: list[AgentSessionView | None] = []
    model.view_changed.connect(views.append)
    model.bind_experiment(str(UUID(int=1)))
    model.bind_experiment(str(UUID(int=2)))
    views.clear()
    model._success(f"agent-session:view:{UUID(int=1)}", {})
    assert not views
    model.deleteLater()
    assert app


def test_actions_remain_visible_when_configuration_needs_scrolling() -> None:
    app = QApplication.instance() or QApplication([])
    page = AgentConnectionPage()
    page.resize(980, 650)
    page.show()
    app.processEvents()
    for button in (page.save_button, page.check_button, page.start_button, page.stop_button):
        position = button.mapTo(page, button.rect().bottomRight())
        assert page.rect().contains(position)
        assert button.isVisible()
    page.close()


def test_workspace_restores_groups_and_can_save_before_experiment() -> None:
    app = QApplication.instance() or QApplication([])
    page = AgentConnectionPage()
    config = AgentSessionConfig.model_validate(
        {
            "observation_radius_m": 120000,
            "step_delay_s": 0.0125,
            "max_parallel_groups": 2,
            "bindings": [
                {
                    "name": name,
                    "kind": "local",
                    "vehicle_ids": [name],
                    "model": {
                        "base_url": "http://localhost:8002/v1",
                        "model_id": name,
                        "timeout_s": 0.125,
                    },
                    **schedule,
                }
                for name, schedule in (
                    ("fast", {}),
                    ("slow", {"observation_radius_m": 60.125, "decision_interval_ms": 1000}),
                )
            ],
        }
    )
    commands = []
    page.command_requested.connect(lambda action, value: commands.append((action, value)))
    page.set_workspace_state(True, False)
    page.set_configuration(config)
    page.save_button.click()
    assert commands == [("save", config)]
    assert not page.start_button.isEnabled()
    page.set_configuration(None)
    assert page.parallel_groups.value() == 1 and page.radius.value() == 100
    assert len(page.groups()) == 1 and page.groups()[0].decision_interval.value() == 0
    page.close()
    assert app


def test_workspace_switch_and_running_session_win_over_late_responses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = QApplication.instance() or QApplication([])
    rest = RestApiClient("http://localhost:8000")
    requests = []
    monkeypatch.setattr(rest, "workspace_agent_config", lambda *args: requests.append(args))
    vm = AgentConnectionViewModel(rest)
    loaded: list[AgentSessionConfig | None] = []
    vm.config_loaded.connect(loaded.append)
    vm.bind_workspace(UUID(int=1))
    vm.bind_workspace(UUID(int=2))
    vm.bind_workspace(UUID(int=1))
    config = {
        "bindings": [{"name": "current", "model": {"base_url": "http://test", "model_id": "test"}}]
    }
    rest.request_succeeded.emit(requests[0][1], config)
    assert loaded == [None, None, None]
    experiment_id = UUID(int=3)
    vm.bind_experiment(str(experiment_id))
    view = AgentSessionView(
        experiment_id=experiment_id, experiment_status="RUNNING", external_stepping=True
    )
    op = f"agent-session:view:{experiment_id}"
    rest.request_succeeded.emit(op, view.model_dump())
    rest.request_succeeded.emit(op, {**view.model_dump(), "config": config, "status": "running"})
    rest.request_succeeded.emit(requests[2][1], {**config, "max_parallel_groups": 2})
    assert loaded == [None, None, None, AgentSessionConfig.model_validate(config)]
    vm.deleteLater()
    assert app
