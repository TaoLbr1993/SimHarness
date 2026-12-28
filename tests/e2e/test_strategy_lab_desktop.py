"""Opt-in real desktop, Qt WebEngine, HTTP and SUMO exercise. No hosted model."""

from __future__ import annotations

import json
import os
import shutil
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from uuid import uuid4

import pytest
import uvicorn
from PySide6.QtCore import QCoreApplication, QEvent, QUrl
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QApplication
from ui.api_client import RealtimeClient, RestApiClient
from ui.localization import language, set_language
from ui.viewmodels import RunViewModel
from ui.views import MainWindow

from trafficverse.bootstrap import build_core_api

ROOT = Path(__file__).resolve().parents[2]
pytestmark = [
    pytest.mark.e2e,
    pytest.mark.traffic,
    pytest.mark.skipif(
        os.getenv("SIMHARNESS_LAB_DESKTOP_E2E") != "1" or shutil.which("sumo") is None,
        reason="set SIMHARNESS_LAB_DESKTOP_E2E=1 with Qt WebEngine and real SUMO available",
    ),
]


def _wait(condition: Callable[[], bool], label: str, *, timeout: float = 25) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if condition():
            return
        # Let the independent server and WebEngine processes advance.
        time.sleep(0.02)
    raise AssertionError(f"Timed out waiting for {label}")


@contextmanager
def _backend(directory: Path) -> Iterator[str]:
    backend = build_core_api(
        ROOT / "configs/scenarios/core-run-town04.yaml",
        repository_root=ROOT,
        artifact_root=directory / "maps",
        sumo_artifact_root=directory / "sumo",
        configuration_root=directory / "configs",
        simulation_artifact_root=directory / "simulations",
        test_artifact_root=directory / "tests",
        ephemeral_workspaces=True,
    )
    server = uvicorn.Server(uvicorn.Config(backend, log_level="error", access_log=False))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        worker = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            _wait(lambda: server.started, "local backend")
            yield f"http://127.0.0.1:{listener.getsockname()[1]}"
        finally:
            server.should_exit = True
            worker.join(timeout=30)
            assert not worker.is_alive()


class _Lab:
    """Exercise the rendered document through its visible controls and DOM."""

    def __init__(self, browser: QWebEngineView) -> None:
        self.browser = browser

    def evaluate(self, expression: str) -> object:
        result: list[object] = []
        self.browser.page().runJavaScript(f"JSON.stringify(({expression}))", 0, result.append)
        _wait(lambda: bool(result), f"WebEngine response for {expression}")
        return json.loads(result[0]) if isinstance(result[0], str) and result[0] else None

    def until(self, expression: str, *, timeout: float = 25) -> None:
        _wait(lambda: bool(self.evaluate(expression)), expression, timeout=timeout)

    def click(self, selector: str) -> None:
        control = f"document.querySelector({json.dumps(selector)})"
        assert self.evaluate(f"{control} && !{control}.disabled && !!{control}.offsetWidth")
        self.evaluate(f"{control}.click()")

    def submit(self) -> None:
        self.click("#config button[type=submit]")
        self.until("!document.getElementById('status').hidden")

    def report(self, scene: str, policies: int) -> None:
        condition = (
            "document.getElementById('status').hidden && "
            f"document.getElementById('scene').textContent === {json.dumps(scene)}"
        )
        self.until(condition, timeout=150)
        assert self.evaluate("document.getElementById('alert').hidden")
        assert self.evaluate("document.querySelectorAll('#leaderboard button').length") == policies
        for canvas in ("road", "chart"):
            assert self.evaluate(f"document.getElementById('{canvas}').width > 100")


@pytest.mark.parametrize("locale", ["zh", "en"])
def test_desktop_lab_cancel_run_switch_and_reopen(
    tmp_path: Path, locale: Literal["zh", "en"]
) -> None:
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    previous = language()
    set_language(locale)
    with _backend(tmp_path) as url:
        realtime = RealtimeClient(url)
        vm = RunViewModel(RestApiClient(url), realtime, uuid4())
        window = MainWindow(vm, load_web_map=True, traffic_mode=True, scene_language=locale)
        window.resize(1560, 960)
        window.show()
        nav = window.navigation._buttons
        title = "策略实验室" if locale == "zh" else "Strategy Lab"
        brake = "弯道制动波" if locale == "zh" else "Braking on a bend"
        merge = "匝道汇入" if locale == "zh" else "On-ramp merge"

        def capture(name: str) -> None:
            # Keep diagnostics in pytest's private temporary directory.
            # Offscreen Chromium throttles background compositor updates to one per second.
            settle = time.monotonic() + 1.25
            _wait(lambda: time.monotonic() >= settle, "paint")
            assert window.grab().save(str(tmp_path / f"{locale}-{name}.png"))

        try:
            vm.initialize()
            _wait(lambda: bool(vm._workspaces), "temporary workspaces")
            vm.enter_selected_workspace()
            assert nav["lab"].text() == title
            nav["lab"].click()
            browser = window.lab_page.findChild(QWebEngineView, "strategyLabBrowser")
            assert isinstance(browser, QWebEngineView)
            lab = _Lab(browser)
            lab.until(
                "document.querySelectorAll('#presets button').length === 3 && "
                "!document.getElementById('empty').hidden"
            )
            header = "document.querySelector('.brand span:last-child').textContent"
            assert lab.evaluate(header) == title
            capture("start")
            lab.click("#presets button:first-child")
            scene = "document.querySelector('#config [name=scene]').value"
            assert lab.evaluate(scene) == "lab-brake-wave"
            capture("setup")
            lab.submit()
            lab.until("!document.getElementById('cancel').disabled")
            lab.click("#cancel")
            lab.until(
                "document.getElementById('status').hidden && "
                "!document.getElementById('alert').hidden"
            )
            capture("cancel")
            lab.click("#new")
            lab.submit()
            lab.until("document.getElementById('progress').value > 0", timeout=60)
            assert lab.evaluate("document.querySelectorAll('#armProgress .arm').length") == 4
            capture("progress")
            lab.report(brake, 4)
            assert lab.evaluate("document.getElementById('armProgress').hidden")
            capture("brake")
            lab.click("#insights")
            lab.until("document.querySelectorAll('#modalBody .deltaRow').length === 3")
            assert lab.evaluate("document.getElementById('heat').width > 0")
            capture("heatmap")
            lab.click("#modalBody [data-policy=eco]")
            assert lab.evaluate("document.getElementById('dialog').open") is False
            assert (
                lab.evaluate(
                    "document.querySelector('#leaderboard [data-driver=eco]')"
                    ".getAttribute('aria-pressed')"
                )
                == "true"
            )
            window.resize(1180, 720)
            capture("compact")
            assert lab.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            window.resize(1560, 960)
            lab.click("[data-camera=compare]")
            lab.click("#leaderboard [data-driver=eco]")
            lab.click("#next")
            stamp = lab.evaluate("document.getElementById('time').textContent")
            capture("compare")
            lab.click("#fork")
            assert lab.evaluate(
                "Number(document.querySelector('#config [name=branch]').value) === "
                "Number(document.getElementById('seek').value) / 1000"
            )
            lab.click("#close")
            nav["scene"].click()
            assert window.page_stack.currentWidget() is window.scene_page
            nav["lab"].click()
            assert window.page_stack.currentWidget() is window.lab_page
            assert lab.evaluate("document.getElementById('time').textContent") == stamp
            lab.click("#language")
            assert lab.evaluate(header) != title
            assert nav["lab"].text() == title
            lab.click("#language")
            lab.click("#new")
            lab.evaluate(
                "(() => {const scene = document.querySelector('#config [name=scene]');"
                "scene.value='lab-merge';scene.dispatchEvent(new Event('change'));})()"
            )
            assert lab.evaluate("document.querySelector('#config [value=yield_merge]').checked")
            assert not lab.evaluate("document.querySelector('#config [name=pulse]').checked")
            lab.click("#recommended")
            assert lab.evaluate("document.querySelector('#config [value=merge_assist]').checked")
            lab.click("#checks [value=smooth]")
            assert lab.evaluate("document.querySelector('#checks [value=queue]').disabled")
            lab.click("#checks [value=smooth]")
            assert not lab.evaluate("document.querySelector('#checks [value=queue]').disabled")
            assert lab.evaluate(
                "document.getElementById('dialog').scrollWidth <= window.innerWidth"
            )
            capture("policies")
            lab.submit()
            nav["scene"].click()
            nav["lab"].click()
            lab.report(merge, 5)
            lab.click("#leaderboard [data-driver=merge_assist]")
            lab.click("#jumps [data-reason=make_space]")
            assert lab.evaluate("document.getElementById('explain').textContent.includes('ramp')")
            capture("merge")
            lab.click("#history")
            lab.until("document.querySelectorAll('.historyItem').length === 2")
            capture("history")
            lab.click(".historyItem:last-child")
            lab.report(brake, 4)
            # A shared portable report can deep-link to a policy and a specific engine tick.
            report_id = lab.evaluate("state.report.report_id")
            browser.setUrl(
                QUrl(
                    f"{url}/lab/reports/{report_id}?lang={locale}"
                    "#driver=balanced&ms=8050&metric=acceleration_mps2&camera=compare"
                )
            )
            lab.until(
                "document.body?.classList.contains('offline') && "
                "document.getElementById('time')?.textContent === '8.05s'"
            )
            assert (
                lab.evaluate(
                    "document.querySelector('[data-metric=acceleration_mps2]')"
                    ".getAttribute('aria-pressed')"
                )
                == "true"
            )
            assert lab.evaluate("document.getElementById('new').offsetWidth") == 0
            assert lab.evaluate("document.querySelector('.traceKey:not([hidden])') !== null")
            lab.evaluate("location.hash = 'ms=12002&driver=eco&metric=gap_m&camera=follow'")
            lab.until(
                "document.getElementById('seek').value === '12000' && "
                "document.querySelector('#leaderboard [data-driver=eco]')"
                ".getAttribute('aria-pressed') === 'true'"
            )
            capture("bookmark")
        finally:
            capture("last")
            realtime.close()
            window.close()
            window.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()
            set_language(previous)
