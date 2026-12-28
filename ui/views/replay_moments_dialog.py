"""Explore sampled driving episodes and jump to their recorded replay frames."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ui.api_client.replay_moments import ReplayMomentClient
from ui.localization import language
from ui.localized_widgets import (
    QDialog,
    QDoubleSpinBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
)
from ui.models.replay_moments import MomentCriteria, MomentKind, ReplayMoment, ReplayMoments
from ui.viewmodels.replay_moments import ReplayMomentViewModel
from ui.views.theme import DEFAULT_THEME, load_scene_studio_colors

_KINDS: tuple[MomentKind, ...] = ("brake", "stop", "collision")
_SERIES_INDEX = {"brake": 2, "stop": 1, "collision": 4}


def _text(zh: str, en: str) -> str:
    return en if language() == "en" else zh


def _label(kind: str) -> str:
    return {
        "brake": _text("急刹", "Hard braking"),
        "stop": _text("低速停车", "Near stop"),
        "collision": _text("碰撞标记", "Collision flag"),
        "all": _text("全部", "All"),
    }[kind]


def _button(text: str) -> QPushButton:
    button = QPushButton(text)
    button.setAutoDefault(False)
    return button


def _seconds(ms: int) -> str:
    return f"{ms / 1000:.3f} s"


def _number(default: float, maximum: float, unit: str, *, minimum: float = 0.01) -> QDoubleSpinBox:
    control = QDoubleSpinBox()
    control.setRange(minimum, maximum)
    control.setSingleStep(0.1)
    control.setValue(default)
    control.setSuffix(f" {unit}")
    control.setMinimumWidth(94)
    return control


class _Timeline(QFrame):
    """Three separate time tracks for retained episodes. Click a marker to select it."""

    selected = Signal(int)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("replaySection")
        self.setFixedHeight(132)
        self._series = load_scene_studio_colors(DEFAULT_THEME)["series"]
        self.entries: tuple[ReplayMoment, ...] = ()
        self.duration_ms = 0
        self.focus = -1

    def color(self, kind: MomentKind) -> QColor:
        color = QColor(self._series[_SERIES_INDEX[kind]])
        return color.darker(155) if self.palette().text().color().lightnessF() < 0.5 else color

    def _x(self, time_ms: int) -> float:
        return 125 + (self.width() - 154) * time_ms / max(1, self.duration_ms)

    def _point(self, item: ReplayMoment) -> QPointF:
        return QPointF(self._x(item.simulation_time_ms), 22 + _KINDS.index(item.kind) * 32)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self.entries and event.button() == Qt.MouseButton.LeftButton:
            distances = [
                (self._point(row) - event.position()).manhattanLength() for row in self.entries
            ]
            closest = min(distances)
            if closest <= 18:
                self.selected.emit(distances.index(closest))
                return
        super().mousePressEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for index, kind in enumerate(_KINDS):
            y = 22 + index * 32
            painter.setPen(self.color(kind))
            painter.drawText(16, y + 5, _label(kind))
            line = self.palette().text().color()
            line.setAlpha(44)
            painter.setPen(QPen(line, 1))
            painter.drawLine(125, y, self.width() - 29, y)
        for item in self.entries:
            point = self._point(item)
            color = self.color(item.kind)
            light = QColor(color)
            light.setAlpha(105)
            painter.setPen(QPen(light, 5))
            painter.drawLine(
                QPointF(self._x(item.start_ms), point.y()), QPointF(self._x(item.end_ms), point.y())
            )
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(point, 4, 4)
        if 0 <= self.focus < len(self.entries):
            point = self._point(self.entries[self.focus])
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(self.palette().text().color(), 2))
            painter.drawEllipse(point, 8, 8)
        painter.setPen(self.palette().text().color())
        for i in range(5):
            moment = round(self.duration_ms * i / 4)
            x = self._x(moment)
            if i == 4:
                rect = QRectF(x - 95, 100, 106, 22)
                align = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            else:
                rect = QRectF(x - 50, 100, 100, 22)
                align = Qt.AlignmentFlag.AlignCenter
            painter.drawText(rect, align, f"{moment / 1000:g} s")
        painter.end()


class ReplayMomentsDialog(QDialog):
    """One bounded scan per submitted filter. Category clicks use the local result."""

    jump_requested = Signal(int)
    decisions_requested = Signal(int)

    def __init__(self, client: ReplayMomentClient, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(_text("关键时刻", "Key moments"))
        self.resize(1060, 730)
        self._model = ReplayMomentViewModel(client, self)
        self._report: ReplayMoments | None = None
        self._tabs: dict[str, QPushButton] = {}
        self._model.loaded.connect(self._loaded)
        self._model.failed.connect(self._failed)
        self.finished.connect(self._model.close)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 16)
        layout.setSpacing(10)
        header = QHBoxLayout()
        title = QLabel(self.windowTitle())
        title.setObjectName("pageTitle")
        header.addWidget(title)
        run = QLabel(client.target.run_id)
        run.setObjectName("replayTimestamp")
        header.addWidget(run)
        header.addStretch()
        close = _button(_text("关闭", "Close"))
        close.clicked.connect(self.reject)
        header.addWidget(close)
        layout.addLayout(header)
        self.filters = self._filters()
        layout.addWidget(self.filters)
        self.timeline = _Timeline()
        self.timeline.selected.connect(self._select)
        layout.addWidget(self.timeline)
        choices = QHBoxLayout()
        group = QButtonGroup(self)
        for kind in ("all", *_KINDS):
            button = _button(_label(kind))
            button.setObjectName("replayMapModeButton")
            button.setCheckable(True)
            group.addButton(button)
            button.clicked.connect(self._list)
            self._tabs[kind] = button
            choices.addWidget(button)
        self._tabs["all"].setChecked(True)
        choices.addStretch()
        self.status = QLabel()
        choices.addWidget(self.status)
        layout.addLayout(choices)
        self.table = self._table()
        layout.addWidget(self.table, 1)
        self.notice = QLabel()
        self.notice.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.notice.setObjectName("panelTitle")
        self.notice.setWordWrap(True)
        layout.addWidget(self.notice, 1)
        footer = QHBoxLayout()
        hint = QLabel(
            _text(
                "急刹定位到制动最强帧，低速停车定位到起始帧。碰撞只取每辆车的首次标记。",
                "Seek to peak braking, near-stop onset or the first collision flag per vehicle.",
            )
        )
        hint.setWordWrap(True)
        footer.addWidget(hint, 1)
        self.isolate = _button(_text("只看此车", "Only this vehicle"))
        self.decisions = _button(_text("查此前决策", "Prior decisions"))
        self.jump = _button(_text("跳到回放  →", "Open replay  →"))
        self.jump.setProperty("role", "primaryAction")
        self.jump.clicked.connect(self._jump)
        self.decisions.clicked.connect(self._decisions)
        self.isolate.clicked.connect(self._isolate)
        for button in (self.isolate, self.decisions, self.jump):
            footer.addWidget(button)
        layout.addLayout(footer)
        self._scan()

    def _filters(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("panel")
        layout = QVBoxLayout(panel)
        search = QHBoxLayout()
        search.addWidget(QLabel(_text("车辆 ID", "Vehicle ID")))
        self.vehicle = QLineEdit()
        self.vehicle.setMaxLength(200)
        self.vehicle.setPlaceholderText(_text("留空查看全部车辆", "Leave blank for all vehicles"))
        self.vehicle.setClearButtonEnabled(True)
        self.vehicle.returnPressed.connect(self._scan)
        search.addWidget(self.vehicle, 1)
        self.apply_button = _button(_text("查找时刻", "Find moments"))
        self.apply_button.setProperty("role", "primaryAction")
        self.apply_button.clicked.connect(self._scan)
        reset = _button(_text("重置", "Reset"))
        reset.clicked.connect(self._reset)
        search.addWidget(self.apply_button)
        search.addWidget(reset)
        layout.addLayout(search)
        defaults = self._model.criteria
        self.brake = _number(defaults.brake_mps2, 50, "m/s²")
        self.brake_s = _number(defaults.brake_ms / 1000, 60, "s")
        self.stop = _number(defaults.stop_mps, 5, "m/s", minimum=0)
        self.stop_s = _number(defaults.stop_ms / 1000, 600, "s")
        limits = QHBoxLayout()
        for label, threshold, duration in (
            (_text("减速强度 ≥", "Deceleration ≥"), self.brake, self.brake_s),
            (_text("车速 ≤", "Speed ≤"), self.stop, self.stop_s),
        ):
            limits.addWidget(QLabel(label))
            limits.addWidget(threshold, 1)
            limits.addWidget(QLabel(_text("持续 ≥", "for ≥")))
            limits.addWidget(duration, 1)
            limits.addSpacing(10)
        layout.addLayout(limits)
        return panel

    def _table(self) -> QTableWidget:
        table = QTableWidget(0, 7)
        table.setHorizontalHeaderLabels(
            [
                _text("类别", "Event"),
                _text("车辆 ID", "Vehicle ID"),
                _text("定位帧", "Frame"),
                _text("仿真时间", "Sim time"),
                _text("持续时间", "Duration"),
                _text("车速", "Speed"),
                _text("加速度", "Acceleration"),
            ]
        )
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setShowGrid(False)
        table.setAlternatingRowColors(True)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(34)
        table.itemSelectionChanged.connect(self._selection)
        table.cellDoubleClicked.connect(self._jump)
        return table

    def _reset(self) -> None:
        defaults = MomentCriteria()
        self.vehicle.clear()
        self.brake.setValue(defaults.brake_mps2)
        self.stop.setValue(defaults.stop_mps)
        self.brake_s.setValue(defaults.brake_ms / 1000)
        self.stop_s.setValue(defaults.stop_ms / 1000)
        self._scan()

    def _scan(self) -> None:
        self.filters.setEnabled(False)
        self._report = None
        self.status.clear()
        self._tabs["all"].setChecked(True)
        for key, button in self._tabs.items():
            button.setEnabled(False)
            button.setText(_label(key))
        self.timeline.duration_ms = 0
        self._list()
        self.notice.setText(_text("正在分批读取历史轨迹…", "Scanning recorded motion…"))
        self._model.scan(
            MomentCriteria(
                vehicle_id=self.vehicle.text().strip() or None,
                brake_mps2=self.brake.value(),
                brake_ms=round(self.brake_s.value() * 1000),
                stop_mps=self.stop.value(),
                stop_ms=round(self.stop_s.value() * 1000),
            )
        )

    def _failed(self) -> None:
        self.filters.setEnabled(True)
        self.notice.setText(
            _text(
                "轨迹不可用或读取失败。请检查回放文件是否完整后重试。",
                "Could not read the replay. Check the recording and try again.",
            )
        )

    def _loaded(self, report: ReplayMoments) -> None:
        self._report = report
        self.filters.setEnabled(True)
        self.timeline.duration_ms = report.duration_ms
        counts = {"brake": report.brakes, "stop": report.stops, "collision": report.collisions}
        counts["all"] = sum(counts.values())
        for key, count in counts.items():
            available = key != "collision" or report.collision_data
            value = f"{count:,}" if available else "—"
            self._tabs[key].setText(f"{_label(key)}  {value}")
            self._tabs[key].setEnabled(available)
        self._tabs["collision"].setToolTip(
            ""
            if report.collision_data
            else _text("无碰撞字段", "No collision field in this recording")
        )
        self._list()

    def _list(self) -> None:
        self.timeline.ensurePolished()
        report = self._report
        key = next(k for k, b in self._tabs.items() if b.isChecked())
        available = report.items if report else ()
        rows = [item for item in available if key == "all" or item.kind == key]
        if key == "all":
            rows.sort(key=lambda i: (i.sequence, i.vehicle_id, i.kind))
        self.timeline.entries = tuple(rows)
        self.table.setRowCount(0)
        self.table.setRowCount(len(rows))
        for index, item in enumerate(rows):
            speed = f"{item.speed_mps:.2f} m/s" if item.speed_mps is not None else "—"
            accel = (
                f"{item.acceleration_mps2:+.2f} m/s²" if item.acceleration_mps2 is not None else "—"
            )
            duration = _seconds(item.end_ms - item.start_ms) if item.kind != "collision" else "—"
            values = (
                _label(item.kind),
                item.vehicle_id,
                f"#{item.sequence}",
                _seconds(item.simulation_time_ms),
                duration,
                speed,
                accel,
            )
            for col, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if col == 0:
                    cell.setForeground(self.timeline.color(item.kind))
                self.table.setItem(index, col, cell)
        self.table.setVisible(bool(rows))
        self.notice.setVisible(not rows)
        if report:
            n = report.frames
            limit = report.limit
            self.status.setText(
                _text(
                    f"已读 {n:,} 帧 · 每类最多显示 {limit} 条",
                    f"{n:,} frames · Up to {limit} per category",
                )
            )
            self.notice.setText(
                _text("轨迹中没有该车的记录。", "No recorded frames for that vehicle.")
                if report.vehicle_id and not report.matched_frames
                else _text("当前条件下没有关键时刻。", "No moments match the current filters.")
            )
        if rows:
            self._select(0)
        self._selection()

    def _select(self, row: int) -> None:
        self.table.selectRow(row)
        item = self.table.item(row, 0)
        if item is not None:
            self.table.scrollToItem(item)

    def _selection(self) -> None:
        row = self.table.currentRow()
        self.timeline.focus = row
        self.timeline.update()
        for button in (self.jump, self.decisions, self.isolate):
            button.setEnabled(0 <= row < len(self.timeline.entries))

    def _isolate(self) -> None:
        self.vehicle.setText(self.timeline.entries[self.table.currentRow()].vehicle_id)
        self._scan()

    def _jump(self) -> None:
        moment = self.timeline.entries[self.table.currentRow()]
        self.accept()
        self.jump_requested.emit(moment.simulation_time_ms)

    def _decisions(self) -> None:
        moment = self.timeline.entries[self.table.currentRow()]
        self.accept()
        # A request affecting frame N consumed an observation from at most N - 1.
        self.decisions_requested.emit(max(0, moment.sequence - 1))
