"""Discover live experiments and recover a blocked launch without creating a new one."""

from uuid import UUID, uuid4

from pydantic import TypeAdapter, ValidationError
from PySide6.QtCore import QObject, QTimer, Signal

from ui.api_client import RestApiClient
from ui.models.protocol import ActiveExperimentView, ExperimentStatus, ExperimentView

CAPACITY_MESSAGE = "maximum concurrently running experiments reached"
_ROWS = TypeAdapter(tuple[ActiveExperimentView, ...])
_CONTROLLABLE = {ExperimentStatus.READY, ExperimentStatus.RUNNING, ExperimentStatus.PAUSED}


class ActiveExperimentsViewModel(QObject):
    rows_changed = Signal(object)
    message_changed = Signal(str, str)
    busy_changed = Signal(bool)
    updated = Signal(object)
    attached = Signal(object)

    def __init__(self, rest: RestApiClient, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._rest = rest
        self._workspace_id: UUID | None = None
        self._rows: dict[UUID, ActiveExperimentView] = {}
        self._list_operation: str | None = None
        self._pending: tuple[str, str, ActiveExperimentView] | None = None
        self._attach_on_success = False
        self._list_error = False
        self._timer = QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self.refresh)
        rest.request_succeeded.connect(self._success)
        rest.request_failed.connect(self._failure)

    def open(self, workspace_id: UUID) -> None:
        self._workspace_id = workspace_id
        self._list_error = False
        self.busy_changed.emit(self._pending is not None)
        self._timer.start()
        self.refresh()

    def close(self) -> None:
        self._timer.stop()
        self._workspace_id = None
        self._list_operation = None
        self._rows.clear()
        self._attach_on_success = False
        # A mutating command may already be executing. Keep it serialized across reopen.
        if self._pending and self._pending[1] == "attach":
            self._pending = None

    def refresh(self) -> None:
        if self._workspace_id is None or self._list_operation or self._pending:
            return
        self._list_operation = f"active:list:{uuid4()}"
        self._rest.list_active_experiments(self._list_operation)

    def available_actions(self, row: ActiveExperimentView) -> set[str]:
        if row.status not in _CONTROLLABLE or self._list_error:
            return set()
        allowed = {"stop"}
        if row.status is ExperimentStatus.RUNNING:
            allowed.add("pause")
        if row.workspace_id == self._workspace_id and row.map_id:
            allowed.add("attach")
            if not any(item.status is ExperimentStatus.RUNNING for item in self._rows.values()):
                if row.status is ExperimentStatus.READY:
                    allowed.add("start")
                elif row.status is ExperimentStatus.PAUSED:
                    allowed.add("resume")
        return allowed

    def request(self, experiment_id: UUID, action: str) -> None:
        row = self._rows.get(experiment_id)
        if self._pending or row is None or action not in self.available_actions(row):
            return
        self._list_operation = None  # Discard any older poll that completes during this action.
        operation = f"active:{action}:{uuid4()}"
        self._pending = operation, action, row
        self._attach_on_success = action in {"attach", "start", "resume"}
        self.busy_changed.emit(True)
        self.message_changed.emit("info", "正在等待后端确认……")
        if action == "attach":
            self._rest.get_experiment(experiment_id, operation=operation)
        else:
            self._rest.experiment_command(experiment_id, action, operation=operation)

    def _success(self, operation: str, payload: object) -> None:
        if operation == self._list_operation:
            try:
                rows = _ROWS.validate_python(payload)
            except ValidationError:
                self._failure(operation, "无法读取实验列表，请检查后端版本。")
                return
            self._list_operation = None
            if self._list_error:
                self.message_changed.emit("info", "")
            self._list_error = False
            self._rows = {row.experiment_id: row for row in rows}
            self.rows_changed.emit(rows)
            return
        if self._pending is None or operation != self._pending[0]:
            return
        _, action, previous = self._pending
        try:
            current = ExperimentView.model_validate(payload)
        except ValidationError:
            self._failure(operation, "无法读取实验状态，请刷新后重试。")
            return
        if (
            current.experiment_id != previous.experiment_id
            or current.workspace_id != previous.workspace_id
        ):
            self._failure(operation, "实验信息已变化，请刷新后重试。")
            return
        self._pending = None
        self.busy_changed.emit(False)
        if self._attach_on_success and current.workspace_id == self._workspace_id:
            if current.status in _CONTROLLABLE:
                self.attached.emit(previous.model_copy(update=current.model_dump()))
                return
            self.message_changed.emit("warning", "该实验已结束，请选择其他实验。")
        elif action != "attach":
            self.updated.emit(current)
            if current.status is ExperimentStatus.COMPLETED:
                self.message_changed.emit("success", "实验已结束，仿真资源已释放。")
            elif current.status is ExperimentStatus.PAUSED:
                self.message_changed.emit("success", "实验已暂停，进度已保留。")
        self._rows.pop(current.experiment_id, None)
        self.refresh()

    def _failure(self, operation: str, message: str) -> None:
        if operation == self._list_operation:
            self._list_operation = None
            self._list_error = True
            self._rows.clear()
            self.rows_changed.emit(None)
        elif self._pending and operation == self._pending[0]:
            self._pending = None
            self.busy_changed.emit(False)
            self.refresh()
        else:
            return
        if message == CAPACITY_MESSAGE:
            message = "仿真名额已被占用，请先暂停或结束运行中的实验。"
        self.message_changed.emit("error", message)
