"""Desktop recovery from a busy backend without creating more experiments."""

from uuid import UUID, uuid4

from tests.unit.ui.test_run_viewmodel import (
    EXPERIMENT_ID,
    SCENARIO_ID,
    WORKSPACE_ID,
    FakeRest,
    _app,
    _enter_workspace,
    _envelope,
    _viewmodel,
)
from ui.localization import language, set_language
from ui.models.protocol import ActiveExperimentView, ExperimentStatus, ExperimentView
from ui.viewmodels.active_experiments import ActiveExperimentsViewModel
from ui.views.active_experiments_dialog import ActiveExperimentsDialog

OTHER = UUID(int=4444)


class ActiveRest(FakeRest):
    def list_active_experiments(self, operation: str) -> None:
        self.calls.append(("list", operation))

    def get_experiment(self, experiment_id: UUID, *, operation: str) -> None:
        self.calls.append((f"get:{experiment_id}", operation))

    def experiment_command(
        self,
        experiment_id: UUID,
        command: str,
        payload: dict[str, object] | None = None,
        *,
        operation: str,
    ) -> None:
        self.calls.append((f"{command}:{experiment_id}", operation))

    def reply(self, payload: object) -> None:
        self.request_succeeded.emit(self.calls[-1][1], payload)


def _row(
    status: str, *, experiment_id: UUID = EXPERIMENT_ID, workspace_id: UUID = WORKSPACE_ID
) -> dict[str, object]:
    return {
        "experiment_id": str(experiment_id),
        "workspace_id": str(workspace_id),
        "workspace_name": "地图",
        "scenario_id": str(SCENARIO_ID),
        "map_id": "left-map",
        "status": status,
        "simulation_time_ms": 700,
        "latest_sequence": 14,
        "speed_multiplier": 1.0,
        "external_stepping": True,
        "agent_status": "paused",
    }


def _view(status: str, **kwargs: UUID) -> dict[str, object]:
    return {
        key: value
        for key, value in _row(status, **kwargs).items()
        if key in ExperimentView.model_fields
    }


def _model() -> tuple[ActiveExperimentsViewModel, ActiveRest]:
    _app()
    rest = ActiveRest()
    model = ActiveExperimentsViewModel(rest)  # type: ignore[arg-type]
    model.open(WORKSPACE_ID)
    return model, rest


def test_capacity_rejection_opens_recovery_without_launching_or_stopping() -> None:
    vm, rest, realtime = _viewmodel()
    _enter_workspace(vm)
    vm.handle_rest_success("experiment.create", _view("READY"))
    conflicts: list[bool] = []
    vm.capacity_conflict.connect(lambda: conflicts.append(True))
    payload = {
        "accepted": False,
        "status": "READY",
        "error_code": "RESOURCE_CONFLICT",
        "message": "maximum concurrently running experiments reached",
    }
    vm.handle_envelope(_envelope("command.rejected", 0, payload))
    vm.handle_envelope(_envelope("command.rejected", 1, {**payload, "message": "queue full"}))
    assert conflicts == [True]
    assert vm.status is ExperimentStatus.READY
    assert not realtime.sent and not any(op == "create" for op, _ in rest.calls)


def test_cross_workspace_pause_then_retry_same_id_without_duplicate_requests() -> None:
    vm, rest = _model()
    foreign_id = uuid4()
    rows = [_row("RUNNING", experiment_id=foreign_id, workspace_id=OTHER), _row("READY")]
    attached: list[ActiveExperimentView] = []
    updates: list[ExperimentView] = []
    vm.attached.connect(attached.append)
    vm.updated.connect(updates.append)
    rest.reply(rows)
    vm.request(foreign_id, "attach")
    vm.request(EXPERIMENT_ID, "start")
    assert len(rest.calls) == 1
    vm.refresh()
    obsolete = rest.calls[-1][1]
    vm.request(foreign_id, "pause")
    vm.request(foreign_id, "stop")
    assert rest.calls[-1][0] == f"pause:{foreign_id}"
    rest.reply(_view("PAUSED", experiment_id=foreign_id, workspace_id=OTHER))
    assert updates[-1].experiment_id == foreign_id and rest.calls[-1][0] == "list"
    rest.reply([_row("READY"), _row("PAUSED", experiment_id=foreign_id, workspace_id=OTHER)])
    rest.request_succeeded.emit(obsolete, rows)
    vm.request(EXPERIMENT_ID, "start")
    assert rest.calls[-1][0] == f"start:{EXPERIMENT_ID}"
    rest.reply(_view("RUNNING"))
    assert attached[0].map_id == "left-map" and attached[0].experiment_id == EXPERIMENT_ID
    vm.close()


def test_reconnect_revalidates_current_identity_and_ignores_late_responses() -> None:
    vm, rest = _model()
    attached: list[ActiveExperimentView] = []
    vm.attached.connect(attached.append)
    rest.reply([_row("RUNNING")])
    vm.request(EXPERIMENT_ID, "attach")
    assert rest.calls[-1][0] == f"get:{EXPERIMENT_ID}"
    rest.reply(_view("RUNNING", workspace_id=OTHER))
    assert not attached
    rest.reply([_row("RUNNING")])
    vm.request(EXPERIMENT_ID, "attach")
    stale = rest.calls[-1][1]
    vm.close()
    vm.open(OTHER)
    rest.request_succeeded.emit(stale, _view("RUNNING"))
    assert not attached
    vm.close()


def test_reconnect_restores_map_session_and_clock_without_changing_scene_preview() -> None:
    run, rest, realtime = _viewmodel()
    _enter_workspace(run)
    vm, active_rest = _model()
    vm.attached.connect(run.attach_experiment)
    active_rest.reply([_row("RUNNING")])
    monitors: list[bool] = []
    clocks: list[int] = []
    live: list[object] = []
    preview: list[object] = []
    run.monitor_requested.connect(lambda: monitors.append(True))
    run.simulation_time_changed.connect(clocks.append)
    run.live_network_changed.connect(live.append)
    run.network_changed.connect(preview.append)
    vm.request(EXPERIMENT_ID, "attach")
    active_rest.reply(_view("RUNNING"))
    assert realtime.connected == EXPERIMENT_ID and not realtime.sent
    assert monitors == [True] and clocks[-1] == 700
    run.handle_rest_success("map.network:left-map", {"network": "left-map"})
    assert live == [{"network": "left-map"}] and not preview
    assert all(call[0] != "create" for call in rest.calls)
    run.apply_experiment_update(ExperimentView.model_validate(_view("COMPLETED")))
    assert run.status is ExperimentStatus.COMPLETED
    run.restart()
    assert ("external-stepping", True) in rest.calls
    assert ("create", (WORKSPACE_ID, SCENARIO_ID, "left-map")) in rest.calls
    vm.close()


def test_dialog_keeps_names_literal_and_requires_confirmation_for_cross_workspace_stop() -> None:
    app = _app()
    previous = language()
    set_language("en")
    try:
        rest = ActiveRest()
        model = ActiveExperimentsViewModel(rest)  # type: ignore[arg-type]
        dialog = ActiveExperimentsDialog(model)
        dialog.present(WORKSPACE_ID, EXPERIMENT_ID, conflict=True)
        foreign_id = uuid4()
        rest.reply([_row("RUNNING", experiment_id=foreign_id, workspace_id=OTHER), _row("READY")])
        app.processEvents()
        assert dialog.windowTitle() == "Active experiments"
        card = dialog.cards[foreign_id]
        assert card.workspace.text() == "地图"
        assert not card.attach.isEnabled()
        assert not dialog.cards[EXPERIMENT_ID].launch.isEnabled()
        assert card.stop.text() == "End experiment"
        card.stop.click()
        assert dialog.confirmation is not None
        assert str(foreign_id) in dialog.confirmation.informativeText()
        assert "地图" in dialog.confirmation.informativeText()
        dialog.confirmation.reject()
        assert len(rest.calls) == 1
        card.stop.click()
        assert dialog.confirmation is not None
        dialog.confirmation.defaultButton().click()
        assert len(rest.calls) == 1
        card.stop.click()
        assert dialog.confirmation is not None
        next(
            button for button in dialog.confirmation.buttons() if button.text() == "End experiment"
        ).click()
        assert rest.calls[-1][0] == f"stop:{foreign_id}"
        rest.reply(_view("COMPLETED", experiment_id=foreign_id, workspace_id=OTHER))
        rest.reply([_row("READY")])
        assert dialog.cards[EXPERIMENT_ID].launch.isEnabled()
        dialog.reject()
    finally:
        set_language(previous)
