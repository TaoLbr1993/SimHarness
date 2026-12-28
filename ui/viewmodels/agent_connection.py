"""Nonblocking session lifecycle and stale-response filtering for the desktop."""

from uuid import UUID, uuid4

from pydantic import ValidationError
from PySide6.QtCore import QObject, QTimer, Signal

from ui.api_client import RestApiClient
from ui.models.agent_session import AgentSessionCheck, AgentSessionConfig, AgentSessionView


class AgentConnectionViewModel(QObject):
    view_changed = Signal(object)
    config_loaded = Signal(object)
    message_changed = Signal(str)
    busy_changed = Signal(bool)
    workspace_state_changed = Signal(bool, bool)

    def __init__(self, rest: RestApiClient, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._rest = rest
        self._experiment_id: UUID | None = None
        self._workspace_id: UUID | None = None
        self._preset_operation: str | None = None
        self._session_has_config = False
        self._pending = False
        self._visible = False
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self.refresh)
        rest.request_succeeded.connect(self._success)
        rest.request_failed.connect(self._failure)

    def bind_experiment(self, value: str) -> None:
        experiment_id = UUID(value) if value else None
        if self._experiment_id == experiment_id:
            return
        self._experiment_id = experiment_id
        self._pending = False
        self._session_has_config = False
        self.busy_changed.emit(False)
        self.view_changed.emit(None)
        if self._visible:
            self.refresh()

    def bind_workspace(self, workspace_id: UUID | None) -> None:
        if workspace_id == self._workspace_id:
            return
        self._workspace_id = workspace_id
        self._preset_operation = None
        self._session_has_config = False
        self.config_loaded.emit(None)
        if workspace_id is not None:
            self._request_preset(workspace_id)
        else:
            self.workspace_state_changed.emit(False, False)

    def _request_preset(self, workspace_id: UUID, config: AgentSessionConfig | None = None) -> None:
        method = "save" if config is not None else "load"
        operation = f"agent-config:{method}:{workspace_id}:{uuid4()}"
        self._preset_operation = operation
        self.workspace_state_changed.emit(True, True)
        self._rest.workspace_agent_config(workspace_id, operation, config)

    def set_visible(self, visible: bool) -> None:
        self._visible = visible
        if visible:
            self._timer.start()
            self.refresh()
        else:
            self._timer.stop()

    def refresh(self) -> None:
        if self._experiment_id is not None and not self._pending:
            self._pending = True
            self._rest.get_agent_session(self._experiment_id)

    def command(self, action: str, config: AgentSessionConfig | None = None) -> None:
        if action == "save":
            if self._workspace_id and config is not None and self._preset_operation is None:
                self._request_preset(self._workspace_id, config)
            return
        if self._experiment_id is None:
            self.message_changed.emit("请先开始等待外部 Agent 控制的仿真")
            return
        if self._pending:
            self.message_changed.emit("请求处理中，请稍后重试")
            return
        self._pending = True
        self.busy_changed.emit(True)
        self._rest.agent_session_command(self._experiment_id, action, config)

    def _matches(self, operation: str) -> bool:
        return bool(
            operation.startswith("agent-session:")
            and self._experiment_id
            and operation.endswith(f":{self._experiment_id}")
        )

    def _success(self, operation: str, payload: object) -> None:
        if operation == self._preset_operation:
            self._preset_operation = None
            self.workspace_state_changed.emit(True, False)
            try:
                if operation.startswith("agent-config:save:"):
                    self.message_changed.emit("控制组配置已保存到工作区")
                elif payload is not None and not self._session_has_config:
                    self.config_loaded.emit(AgentSessionConfig.model_validate(payload))
            except ValidationError:
                self.message_changed.emit("工作区控制组配置格式不正确")
            return
        if not self._matches(operation):
            return
        self._pending = False
        self.busy_changed.emit(False)
        try:
            if operation.startswith("agent-session:check:"):
                result = AgentSessionCheck.model_validate(payload)
                message = "配置检查通过；未调用模型" if result.ready else "；".join(result.issues)
                if result.warnings:
                    message += "；" + "；".join(result.warnings)
                self.message_changed.emit(message)
                return
            view = AgentSessionView.model_validate(payload)
            if view.config is not None and not self._session_has_config:
                self._session_has_config = True
                self.config_loaded.emit(view.config)
            self.view_changed.emit(view)
        except ValidationError:
            self.message_changed.emit("Agent 接入响应格式不正确，请检查前后端版本")

    def _failure(self, operation: str, message: str) -> None:
        if operation == self._preset_operation:
            self._preset_operation = None
            self.workspace_state_changed.emit(True, False)
            self.message_changed.emit(message)
            return
        if not self._matches(operation):
            return
        self._pending = False
        self.busy_changed.emit(False)
        self.message_changed.emit(message)
