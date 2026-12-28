"""Explore stored input frames and model decisions from the results page."""

from uuid import UUID

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ui.api_client.decision_archive import DecisionArchiveClient
from ui.localization import language
from ui.localized_widgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QLabel,
    QPushButton,
    QSpinBox,
)
from ui.models.agent_decision import DecisionPage, DecisionRecord
from ui.models.decision_archive import ArchivedSession, ArchiveFilters, DecisionArchiveSessions
from ui.viewmodels.decision_archive import DecisionArchiveViewModel
from ui.widgets.agent_decisions import AgentDecisionsWidget


def _text(zh: str, en: str) -> str:
    return en if language() == "en" else zh


def _button(text: str) -> QPushButton:
    button = QPushButton(text)
    button.setAutoDefault(False)
    return button


class DecisionArchiveDialog(QDialog):
    """Read-only session picker and timeline filters around the live decision renderer."""

    def __init__(
        self,
        client: DecisionArchiveClient,
        parent: QWidget | None = None,
        *,
        at_sequence: int | None = None,
    ) -> None:
        super().__init__(parent)
        self._anchor = at_sequence
        self.setObjectName("decisionArchive")
        self.setWindowTitle(_text("智能体决策回看", "Agent decision history"))
        self.resize(1170, 800)
        self._model = DecisionArchiveViewModel(client, self)
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 16)
        root.setSpacing(10)
        header = QHBoxLayout()
        title = QLabel(self.windowTitle())
        title.setObjectName("pageTitle")
        header.addWidget(title)
        run = QLabel(client.target.run_id)
        run.setObjectName("replayTimestamp")
        run.setToolTip(str(client.target.experiment_id))
        header.addWidget(run)
        header.addStretch()
        self.refresh_button = _button(_text("刷新", "Refresh"))
        self.refresh_button.clicked.connect(lambda: self._model.refresh())
        close = _button(_text("关闭", "Close"))
        close.clicked.connect(self.reject)
        header.addWidget(self.refresh_button)
        header.addWidget(close)
        root.addLayout(header)
        self.filters = self._toolbar()
        root.addWidget(self.filters)
        self.stack = QStackedWidget()
        self.notice = QLabel()
        self.notice.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.notice.setObjectName("panelTitle")
        self.notice.setWordWrap(True)
        self.stack.addWidget(self.notice)
        self.decisions = AgentDecisionsWidget()
        self.decisions.follow.hide()
        self.decisions.detail_note.setTextFormat(Qt.TextFormat.PlainText)
        # Multi-line previews must expand the scroll content instead of being
        # squeezed into a single line by the parent dialog's available height.
        cards = self.decisions.cards
        for label in (
            cards.observation,
            cards.action,
            cards.memory,
            cards.skill,
            cards.batch_actions,
        ):
            label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        self.stack.addWidget(self.decisions)
        root.addWidget(self.stack, 1)
        self.decisions.page_requested.connect(self._model.load_page)
        self.decisions.detail_requested.connect(self._model.load_detail)
        self._model.sessions_changed.connect(self._set_sessions)
        self._model.page_changed.connect(self._set_page)
        self._model.detail_changed.connect(self._set_detail)
        self._model.loading.connect(self._loading)
        self._model.error.connect(self._error)
        self.finished.connect(self._model.close)
        self._model.refresh()

    def _toolbar(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("panel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(14, 10, 14, 10)
        sessions = QHBoxLayout()
        sessions.addWidget(QLabel(_text("接入会话", "Session")))
        self.session = QComboBox()
        self.session.setProperty("literalItems", True)
        self.session.setMinimumWidth(280)
        self.session.currentIndexChanged.connect(self._session_changed)
        sessions.addWidget(self.session, 1)
        self.previous = _button(_text("上一页", "Previous"))
        self.next_page = _button(_text("下一页", "Next"))
        self.previous.clicked.connect(lambda: self._model.refresh(max(0, self._model.offset - 20)))
        self.next_page.clicked.connect(lambda: self._model.refresh(self._model.offset + 20))
        sessions.addWidget(self.previous)
        sessions.addWidget(self.next_page)
        self.coverage = QLabel()
        self.coverage.setObjectName("decisionCaption")
        sessions.addWidget(self.coverage)
        layout.addLayout(sessions)
        selection = QHBoxLayout()
        selection.addWidget(QLabel(_text("控制组", "Group")))
        self.group = QComboBox()
        self.group.setProperty("literalItems", True)
        self.group.setMinimumWidth(120)
        selection.addWidget(self.group, 1)
        self.mode = QComboBox()
        self.mode.addItems(
            [
                _text("最新决策", "Latest"),
                _text("截至仿真时间", "Through time"),
                _text("截至输入帧", "Through frame"),
            ]
        )
        self.time_s = QDoubleSpinBox()
        self.time_s.setDecimals(3)
        self.time_s.setSuffix(" s")
        self.time_s.setSingleStep(0.05)
        self.sequence = QSpinBox()
        self.sequence.setPrefix("# ")
        self.mode.currentIndexChanged.connect(self._show_bound)
        self._show_bound(0)
        self.apply_button = _button(_text("定位", "Find"))
        self.apply_button.setProperty("role", "primaryAction")
        self.apply_button.setDefault(True)
        self.apply_button.clicked.connect(self._apply)
        self.reset_button = _button(_text("重置", "Reset"))
        self.reset_button.clicked.connect(self._reset)
        for control in (
            self.mode,
            self.time_s,
            self.sequence,
            self.apply_button,
            self.reset_button,
        ):
            selection.addWidget(control)
        layout.addLayout(selection)
        return panel

    def _show_bound(self, index: int) -> None:
        self.time_s.setVisible(index == 1)
        self.sequence.setVisible(index == 2)

    def _set_sessions(self, index: DecisionArchiveSessions) -> None:
        with QSignalBlocker(self.session):
            self.session.clear()
            for number, item in enumerate(index.items, start=self._model.offset + 1):
                start = (
                    item.started_at.astimezone().strftime("%H:%M:%S") if item.started_at else "—"
                )
                self.session.addItem(
                    f"{number} / {index.total}   ·   {start}   ·   {str(item.session_id)[:8]}", item
                )
        self.previous.setVisible(self._model.offset > 0)
        self.next_page.setVisible(index.next_offset is not None)
        if not index.items:
            if index.storage_warning:
                self._error("sessions")
            else:
                self._message(
                    _text(
                        "这次仿真没有保存智能体决策。可以关闭窗口查看仿真结果。",
                        "This run has no saved Agent decisions. Close to return to the results.",
                    )
                )
            return
        self.filters.show()
        selected = 0
        if self._anchor is not None:
            preceding = [
                (min(item.last_sequence or 0, self._anchor), -i)
                for i, item in enumerate(index.items)
                if item.first_sequence is not None and item.first_sequence <= self._anchor
            ]
            if preceding:
                selected = -max(preceding)[1]
        with QSignalBlocker(self.session):
            self.session.setCurrentIndex(selected)
        self._session_changed(selected)

    def _session_changed(self, index: int) -> None:
        session = self.session.itemData(index)
        if not isinstance(session, ArchivedSession):
            return
        self.session.setToolTip(str(session.session_id))
        self.group.clear()
        self.group.addItem(_text("全部控制组", "All groups"))
        self.group.addItems(session.group_names)
        self.mode.setCurrentIndex(2 if self._anchor is not None else 0)
        self.time_s.setMaximum((session.last_time_ms or 0) / 1000)
        self.time_s.setValue(self.time_s.maximum())
        self.sequence.setMaximum(min(session.last_sequence or 0, 2_147_483_647))
        bound = self._anchor if self._anchor is not None else self.sequence.maximum()
        self.sequence.setValue(min(bound, self.sequence.maximum()))
        duration = (
            f"{(session.first_time_ms or 0) / 1000:g} – {(session.last_time_ms or 0) / 1000:g} s"
        )
        count = session.record_count
        text = _text(f"{count} 条决策", f"{count} decisions")
        if session.unreadable_count:
            n = session.unreadable_count
            text += _text(f" · {n} 条损坏", f" · {n} unreadable")
        self.coverage.setText(f"{duration}   ·   {text}")
        filters = (
            ArchiveFilters(at_sequence=self.sequence.value()) if self._anchor is not None else None
        )
        self._model.select_session(session.session_id, filters)

    def _apply(self) -> None:
        mode = self.mode.currentIndex()
        self._model.apply(
            ArchiveFilters(
                group_name=self.group.currentText() if self.group.currentIndex() > 0 else None,
                at_ms=round(self.time_s.value() * 1000) if mode == 1 else None,
                at_sequence=self.sequence.value() if mode == 2 else None,
            )
        )

    def _reset(self) -> None:
        self._anchor = None
        self.group.setCurrentIndex(0)
        self.mode.setCurrentIndex(0)
        self._apply()

    def _message(self, text: str) -> None:
        self.stack.setCurrentWidget(self.notice)
        self.notice.setText(text)

    def _loading(self, kind: str) -> None:
        if kind == "sessions":
            self.filters.hide()
            self.decisions.clear()
            self._message(_text("正在查找接入会话…", "Finding saved sessions…"))
        elif kind == "page":
            self._message(_text("正在读取决策记录…", "Loading decisions…"))

    def _set_page(self, page: DecisionPage | None) -> None:
        if page is None:
            self.decisions.clear()
            return
        if not page.items:
            self._message(
                _text(
                    "没有符合条件的可读决策。请调整筛选条件或切换会话。",
                    "No readable decisions match. Change the filters or select another session.",
                )
            )
            return
        self.stack.setCurrentWidget(self.decisions)
        self.decisions.set_page(page)
        with QSignalBlocker(self.decisions.follow):
            self.decisions.follow.setChecked(False)
        self.decisions.summary.setText(
            _text(f"匹配 {page.total} 条决策 · 从新到旧", f"{page.total} matches · Newest first")
        )

    def _set_detail(self, session_id: UUID, record: DecisionRecord) -> None:
        self.decisions.set_detail(session_id, record)

    def _error(self, kind: str) -> None:
        if kind == "detail":
            self.decisions.detail_note.setText(
                _text("无法读取这条记录，请选择其他帧。", "Record unavailable. Pick another frame.")
            )
            self.decisions.cards.clear(self.decisions.detail_note.text())
        elif kind == "scope":
            self._message(
                _text(
                    "记录与当前仿真不匹配。请关闭窗口并重新打开历史结果。",
                    "This record belongs to a different run. Reopen the simulation results.",
                )
            )
        else:
            self._message(
                _text(
                    "无法读取决策文件。请确认后端可用后点击刷新。",
                    "Could not read the archive. Check the backend and select Refresh.",
                )
            )
