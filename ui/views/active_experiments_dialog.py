"""Live experiment cards and explicit, targeted recovery actions."""

from uuid import UUID

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QMessageBox,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ui.localization import tr
from ui.localized_widgets import QDialog, QLabel, QPushButton
from ui.models.protocol import ActiveExperimentView, ExperimentStatus
from ui.viewmodels.active_experiments import ActiveExperimentsViewModel
from ui.views.components import empty_state

_STATUSES = {
    ExperimentStatus.PREPARING: "准备中",
    ExperimentStatus.READY: "已就绪",
    ExperimentStatus.RUNNING: "运行中",
    ExperimentStatus.PAUSED: "已暂停",
    ExperimentStatus.STOPPING: "停止中",
}
_SESSIONS = {
    "idle": "尚未接入",
    "running": "已接入",
    "pausing": "暂停中",
    "paused": "已暂停",
    "stopping": "停止中",
    "stopped": "已结束",
    "failed": "失败",
}


def _literal_label(name: str, text: str, width: int | None = None) -> QLabel:
    label = QLabel()
    label.setObjectName(name)
    label.setProperty("literalText", True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    if width:
        label.setToolTip(text)
        text = label.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, width)
    label.setText(text)
    return label


def confirm_replacement(parent: QWidget, experiment_id: UUID) -> bool:
    """Make the existing scenario-switch stop explicit, especially after reconnecting."""
    box = QMessageBox(parent)
    box.setWindowTitle(tr("切换实验"))
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(tr("结束当前实验并启动新实验？"))
    detail = tr("此操作会结束当前实验及其托管 Agent。")
    box.setInformativeText(f"{experiment_id}\n\n{detail}")
    cancel = box.addButton(tr("取消"), QMessageBox.ButtonRole.RejectRole)
    confirm = box.addButton(tr("结束并启动"), QMessageBox.ButtonRole.AcceptRole)
    box.setEscapeButton(cancel)
    box.setDefaultButton(cancel)
    box.exec()
    accepted = box.clickedButton() is confirm
    box.deleteLater()
    return accepted


class _ExperimentCard(QFrame):
    requested = Signal(object, str)

    def __init__(
        self, row: ActiveExperimentView, *, current: bool, local: bool, retry: bool
    ) -> None:
        super().__init__()
        self.setObjectName("panelAccent" if current else "panel")
        self.row = row
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 13, 16, 13)
        layout.setSpacing(12)
        title = QHBoxLayout()
        self.status = QLabel()
        self.status.setObjectName("decisionBadge")
        title.addWidget(self.status)
        self.workspace = _literal_label(
            "panelTitle", row.workspace_name or str(row.workspace_id), 220
        )
        title.addWidget(self.workspace)
        title.addWidget(QLabel(" / "))
        title.addWidget(_literal_label("caption", row.map_id or "—", 200))
        title.addStretch(1)
        if current or not local:
            scope = QLabel("当前实验" if current else "其他工作区")
            scope.setObjectName("decisionBadge")
            scope.setProperty("tone", "active" if current else "warning")
            title.addWidget(scope)
        layout.addLayout(title)

        metrics = QGridLayout()
        metrics.setVerticalSpacing(2)
        self.frame, self.time, self.mode, self.agent = QLabel(), QLabel(), QLabel(), QLabel()
        values = (self.frame, self.time, self.mode, self.agent)
        for column, title_text in enumerate(("帧号", "仿真时间", "步进模式", "托管 Agent")):
            caption = QLabel(title_text)
            caption.setObjectName("metricLabel")
            metrics.addWidget(caption, 0, column)
            values[column].setObjectName("panelTitle")
            metrics.addWidget(values[column], 1, column)
            metrics.setColumnStretch(column, 1)
        layout.addLayout(metrics)
        actions = QHBoxLayout()
        actions.addWidget(_literal_label("caption", str(row.experiment_id)))
        actions.addStretch(1)
        self.attach = QPushButton("接回监控")
        self.pause = QPushButton("暂停")
        self.stop = QPushButton("结束实验")
        self.stop.setObjectName("dangerButton")
        self.launch = QPushButton("重试启动" if retry else "启动")
        self._start_caption = self.launch.text()
        if not local:
            self.attach.setToolTip("进入该工作区后可接回监控。")
        elif not row.map_id:
            self.attach.setToolTip("实验未提供场景标识，无法接回地图。")
        for button in (self.attach, self.pause, self.launch, self.stop):
            button.setAutoDefault(False)
            actions.addWidget(button)
        self.attach.clicked.connect(lambda: self.requested.emit(row.experiment_id, "attach"))
        self.pause.clicked.connect(lambda: self.requested.emit(row.experiment_id, "pause"))
        self.stop.clicked.connect(lambda: self.requested.emit(row.experiment_id, "stop"))
        self.launch.clicked.connect(self._launch)
        layout.addLayout(actions)

    def _launch(self) -> None:
        action = "resume" if self.row.status is ExperimentStatus.PAUSED else "start"
        self.requested.emit(self.row.experiment_id, action)

    def set_row(self, row: ActiveExperimentView, allowed: set[str]) -> None:
        self.row = row
        running = row.status is ExperimentStatus.RUNNING
        paused = row.status is ExperimentStatus.PAUSED
        self.status.setText(_STATUSES.get(row.status, row.status.value))
        self.status.setProperty("tone", "success" if running else "warning" if paused else "active")
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        self.frame.setText(f"{row.latest_sequence:,}")
        self.time.setText(f"{row.simulation_time_ms / 1000:,.2f} s")
        self.mode.setText("外部步进" if row.external_stepping else "自动步进")
        self.agent.setText(_SESSIONS[row.agent_status] if row.external_stepping else "—")
        self.attach.setEnabled("attach" in allowed)
        self.stop.setEnabled("stop" in allowed)
        self.pause.setVisible("pause" in allowed)
        self.launch.setVisible("attach" in allowed and not running)
        self.launch.setText("继续仿真" if paused else self._start_caption)
        self.launch.setEnabled(bool({"resume", "start"} & allowed))
        self.launch.setObjectName("primaryButton" if self.launch.isEnabled() else "")
        self.launch.style().unpolish(self.launch)
        self.launch.style().polish(self.launch)
        self.launch.setToolTip("" if self.launch.isEnabled() else "请先暂停或结束运行中的实验。")


class ActiveExperimentsDialog(QDialog):
    """Keep the live list independent of saved simulations and the navigation stack."""

    def __init__(self, model: ActiveExperimentsViewModel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._model = model
        self._workspace_id: UUID | None = None
        self._current_id: UUID | None = None
        self._conflict = False
        self.cards: dict[UUID, _ExperimentCard] = {}
        self.confirmation: QMessageBox | None = None
        self.setWindowTitle("活动实验")
        self.resize(800, 536)
        self.setMinimumSize(740, 410)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(12)
        heading = QHBoxLayout()
        title = QLabel("活动实验")
        title.setObjectName("dialogTitle")
        heading.addWidget(title)
        self.capacity = QLabel()
        self.capacity.setObjectName("decisionBadge")
        heading.addWidget(self.capacity)
        heading.addStretch(1)
        self.refresh = QPushButton("刷新")
        self.refresh.setAutoDefault(False)
        self.refresh.clicked.connect(model.refresh)
        heading.addWidget(self.refresh)
        layout.addLayout(heading)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        self.message = QLabel()
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setObjectName("notice")
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.body = QWidget()
        self._list = QVBoxLayout(self.body)
        self._list.setContentsMargins(0, 0, 4, 0)
        self._list.setSpacing(10)
        self._list.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll.setWidget(self.body)
        layout.addWidget(scroll, 1)
        self.empty = empty_state("当前没有活动实验", "可以返回仿真配置启动新实验。", "✓")
        layout.addWidget(self.empty, 1)
        self.empty.hide()
        self._scroll = scroll
        footer = QHBoxLayout()
        caption = QLabel("当前后端的所有工作区 · 每 2 秒刷新")
        caption.setObjectName("caption")
        footer.addWidget(caption)
        footer.addStretch(1)
        close = QPushButton("关闭")
        close.clicked.connect(self.reject)
        footer.addWidget(close)
        layout.addLayout(footer)
        model.rows_changed.connect(self._set_rows)
        model.message_changed.connect(self._set_message)
        model.busy_changed.connect(self.body.setDisabled)
        model.busy_changed.connect(self.refresh.setDisabled)
        model.attached.connect(self.accept)
        self.finished.connect(model.close)

    def present(
        self, workspace_id: UUID, current_id: UUID | None, *, conflict: bool = False
    ) -> None:
        if self.isVisible():
            return
        self._workspace_id = workspace_id
        self._current_id = current_id
        self._conflict = conflict
        self._set_rows(None)
        self._set_message("info", "")
        self.capacity.setText("正在刷新……")
        self.open()
        self._model.open(workspace_id)

    def _set_message(self, level: str, message: str) -> None:
        self.message.setProperty("level", level)
        self.message.setText(message)
        self.message.style().unpolish(self.message)
        self.message.style().polish(self.message)
        self.message.setVisible(bool(message))

    def _set_rows(self, value: object) -> None:
        rows = value if isinstance(value, tuple) else ()
        occupied = any(row.status is ExperimentStatus.RUNNING for row in rows)
        self.capacity.setText("名额已占用" if occupied else "名额可用")
        self.capacity.setProperty("tone", "warning" if occupied else "success")
        if value is None:
            self.capacity.setText("状态未知")
            self.capacity.setProperty("tone", "active")
        self.capacity.style().unpolish(self.capacity)
        self.capacity.style().polish(self.capacity)
        if self._conflict and occupied:
            self.hint.setText(
                "已有实验正在运行。请先暂停或结束该实验再重试。如果它属于当前工作区，也可直接接回监控。"
            )
        elif self._conflict and any(row.experiment_id == self._current_id for row in rows):
            self.hint.setText("名额可用。可直接重试当前实验，无需重新创建。")
        else:
            self.hint.setText("只有运行中的实验占用名额。暂停可保留进度，结束会释放资源。")
        self.empty.setVisible(not rows and value is not None)
        self._scroll.setVisible(bool(rows) or value is None)
        ids = {row.experiment_id for row in rows}
        for stale in set(self.cards) - ids:
            old = self.cards.pop(stale)
            self._list.removeWidget(old)
            old.hide()
            old.deleteLater()
        for position, row in enumerate(rows):
            card = self.cards.get(row.experiment_id)
            if card is None:
                current = row.experiment_id == self._current_id
                card = _ExperimentCard(
                    row,
                    current=current,
                    local=row.workspace_id == self._workspace_id,
                    retry=current and self._conflict,
                )
                card.requested.connect(self._request)
                self.cards[row.experiment_id] = card
            if self._list.indexOf(card) != position:
                self._list.insertWidget(position, card)
            card.set_row(row, self._model.available_actions(row))

    def _request(self, experiment_id: UUID, action: str) -> None:
        if action not in {"pause", "stop"}:
            self._model.request(experiment_id, action)
            return
        if self.confirmation is not None:
            return
        row = self.cards[experiment_id].row
        stopping = action == "stop"
        box = QMessageBox(self)
        box.setWindowTitle(tr("结束实验" if stopping else "暂停实验"))
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setIcon(QMessageBox.Icon.Warning if stopping else QMessageBox.Icon.Question)
        box.setText(tr("确定结束这个实验？" if stopping else "确定暂停这个实验？"))
        scope = tr("其他工作区" if row.workspace_id != self._workspace_id else "当前工作区")
        label = row.workspace_name or str(row.workspace_id)
        detail = tr(
            "将结束此实验及其托管 Agent，并释放仿真资源。此操作无法撤销。"
            if stopping
            else "将暂停此实验并保留进度，其他实验可使用运行名额。"
        )
        box.setInformativeText(
            f"{scope} · {label}\n{row.map_id or '—'}\n{experiment_id}\n\n{detail}"
        )
        cancel = box.addButton(tr("取消"), QMessageBox.ButtonRole.RejectRole)
        confirm = box.addButton(box.windowTitle(), QMessageBox.ButtonRole.AcceptRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)

        def finish() -> None:
            self.confirmation = None
            if box.clickedButton() is confirm:
                self._model.request(experiment_id, action)
            box.deleteLater()

        box.finished.connect(finish)
        self.confirmation = box
        box.open()
