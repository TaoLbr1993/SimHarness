"""Lazy desktop host for the same-origin comparison viewer."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QStandardPaths, QUrl, QUrlQuery, Slot
from PySide6.QtGui import QIcon, QShowEvent
from PySide6.QtWebEngineCore import QWebEngineDownloadRequest
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication, QFileDialog, QVBoxLayout, QWidget

from ui.localization import language, set_language, tr
from ui.localized_widgets import QPushButton
from ui.scene_language import Language


class StrategyLabPage(QWidget):
    """The web page owns comparison state. Returning to it preserves the replay cursor."""

    def __init__(self, api_url: str, *, enabled: bool = True) -> None:
        super().__init__()
        self.setObjectName("strategyLabPage")
        self._url = QUrl(api_url.rstrip("/") + "/lab")
        query = QUrlQuery()
        query.addQueryItem("lang", language())
        self._url.setQuery(query)
        self._enabled = enabled
        self._browser: QWebEngineView | None = None
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._retry = QPushButton("策略实验室未加载，请检查本地服务并重试")
        self._retry.clicked.connect(self._load)
        self._retry.hide()
        self._layout.addWidget(self._retry)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self._enabled and self._browser is None:
            self._browser = QWebEngineView(self)
            self._browser.setObjectName("strategyLabBrowser")
            self._browser.loadFinished.connect(self._on_loaded)
            self._browser.page().profile().downloadRequested.connect(self._save_report)
            self._layout.addWidget(self._browser)
            self._load()

    @Slot()
    def _load(self) -> None:
        self._retry.hide()
        if self._browser is not None:
            self._browser.load(self._url)

    @Slot(bool)
    def _on_loaded(self, ok: bool) -> None:
        self._retry.setVisible(not ok)

    @Slot(QWebEngineDownloadRequest)
    def _save_report(self, request: QWebEngineDownloadRequest) -> None:
        if self._browser is None or request.page() is not self._browser.page():
            return
        name = Path(request.suggestedFileName()).name
        if request.url().scheme() != "blob" or Path(name).suffix not in {".json", ".csv", ".html"}:
            request.cancel()
            return
        folder = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation)
        destination, _ = QFileDialog.getSaveFileName(
            self, tr("导出策略对比"), str(Path(folder) / name)
        )
        if not destination:
            request.cancel()
            return
        path = Path(destination)
        request.setDownloadDirectory(str(path.parent))
        request.setDownloadFileName(path.name)
        request.accept()


def open_lab_window(api_url: str, locale: Language) -> int:
    """Open directly into the lab, without creating or changing a workspace."""
    app = QApplication.instance() or QApplication(["SimHarness"])
    app.setApplicationName("SimHarness")
    set_language(locale)
    window = StrategyLabPage(api_url)
    window.setWindowTitle("SimHarness · " + tr("策略实验室"))
    window.setWindowIcon(QIcon(str(Path(__file__).resolve().parents[1] / "assets/icons/logo.svg")))
    window.resize(1440, 900)
    window.show()
    return app.exec()
