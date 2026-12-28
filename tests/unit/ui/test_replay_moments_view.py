"""Verify offline moment filtering and seeking without active simulation services."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

import pytest
from PySide6.QtWidgets import QApplication
from ui.api_client import RealtimeClient, RestApiClient
from ui.api_client.decision_archive import DecisionArchiveClient
from ui.api_client.replay_moments import ReplayMomentClient
from ui.localization import language, set_language
from ui.models.decision_archive import ArchivedSession, ArchiveTarget, DecisionArchiveSessions
from ui.models.protocol import ExperimentStatus
from ui.models.replay import ReplayFrame, ReplayRecord, ReplayWindow
from ui.models.replay_moments import ReplayMoment, ReplayMoments
from ui.scene_language import Language
from ui.viewmodels import ReplayPlaybackViewModel, RunViewModel
from ui.views.data_replay_page import DataReplayPage
from ui.views.main_window import MainWindow
from ui.views.replay_moments_dialog import ReplayMomentsDialog

URL = "http://localhost:8000"
TARGET = ArchiveTarget(
    run_id="2026-11-20-10-15-52", workspace_id=UUID(int=75), experiment_id=UUID(int=76)
)


def _record() -> ReplayRecord:
    return ReplayRecord(
        **TARGET.model_dump(),
        status=ExperimentStatus.COMPLETED,
        created_at=datetime.now(timezone.utc),
        scene_name="Test",
        map_id="ramp",
        map_name="Ramp",
        configured_duration_ms=12000,
        simulation_time_ms=11000,
        replay_available=True,
        export_available=True,
        metrics=(),
        trends=(),
        road_results=(),
    )


def _summary() -> ReplayMoments:
    return ReplayMoments(
        schema_version="1.0",
        **TARGET.model_dump(),
        frames=220,
        matched_frames=210,
        duration_ms=11000,
        collision_data=True,
        brakes=1,
        stops=1,
        collisions=1,
        limit=20,
        items=(
            ReplayMoment(
                kind="brake",
                vehicle_id="car+7",
                sequence=48,
                simulation_time_ms=2400,
                start_ms=2150,
                end_ms=2700,
                speed_mps=9.4,
                acceleration_mps2=-5.4,
            ),
            ReplayMoment(
                kind="stop",
                vehicle_id="car+7",
                sequence=96,
                simulation_time_ms=4800,
                start_ms=4800,
                end_ms=8900,
                speed_mps=0.1,
                acceleration_mps2=0,
            ),
            ReplayMoment(
                kind="collision",
                vehicle_id="truck.12",
                sequence=166,
                simulation_time_ms=8300,
                start_ms=8300,
                end_ms=8300,
            ),
        ),
    )


class _Client(ReplayMomentClient):
    def __init__(self) -> None:
        super().__init__(URL, TARGET)
        self.calls: list[tuple[str, str]] = []

    def _fetch(self, operation: str, url: str) -> None:
        self.calls.append((operation, url))

    def receive(self, data: ReplayMoments) -> None:
        self.request_succeeded.emit(self.calls[-1][0], data.model_dump(mode="json"))


@pytest.mark.parametrize("locale", ["zh", "en"])
def test_filters_are_local_until_new_criteria_and_delayed_results_are_discarded(
    locale: Language,
) -> None:
    app = QApplication.instance() or QApplication([])
    previous = language()
    set_language(locale)
    client = _Client()
    dialog = ReplayMomentsDialog(client)
    try:
        dialog.show()
        app.processEvents()
        assert ("Key moments" if locale == "en" else "关键时刻") in dialog.windowTitle()
        first = client.calls[0][0]
        client.receive(_summary())
        app.processEvents()
        assert dialog.table.rowCount() == 3 and dialog.timeline.focus == 0
        dialog._tabs["stop"].click()
        assert dialog.table.rowCount() == 1 and len(client.calls) == 1
        dialog.isolate.click()
        assert len(client.calls) == 2 and "vehicle_id=car%2B7" in client.calls[-1][1]
        client.request_succeeded.emit(first, _summary().model_dump(mode="json"))
        assert not dialog.jump.isEnabled() and dialog.table.rowCount() == 0
        client.receive(_summary())
        assert not dialog.jump.isEnabled() and dialog.filters.isEnabled()
        dialog._reset()
        client.receive(_summary())
        jumps: list[int] = []
        dialog.jump_requested.connect(jumps.append)
        dialog.timeline.selected.emit(1)
        dialog.jump.click()
        assert jumps == [4800]
    finally:
        dialog.close()
        set_language(previous)


def test_decision_link_binds_to_prior_frame_and_skips_future_sessions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = QApplication.instance() or QApplication([])
    client = _Client()
    operations: list[tuple[str, str]] = []
    monkeypatch.setattr("ui.views.data_replay_page.ReplayMomentClient", lambda *args: client)
    monkeypatch.setattr(
        DecisionArchiveClient,
        "_fetch",
        lambda self, operation, url: operations.append((operation, url)),
    )
    page = DataReplayPage(_record(), api_url=URL)
    page.moments_button.click()
    assert page._moments is not None
    client.receive(_summary())
    page._moments.decisions.click()
    archive = page._archive
    assert archive is not None and len(operations) == 1
    index = DecisionArchiveSessions(
        **TARGET.model_dump(),
        total=2,
        items=(
            ArchivedSession(
                session_id=UUID(int=1), record_count=90, first_sequence=50, last_sequence=140
            ),
            ArchivedSession(
                session_id=UUID(int=2), record_count=50, first_sequence=1, last_sequence=50
            ),
        ),
    )
    archive._model._client.request_succeeded.emit(operations[0][0], index.model_dump(mode="json"))
    assert archive.mode.currentIndex() == 2 and archive.sequence.value() == 47
    assert "at_sequence=47" in operations[-1][1] and str(UUID(int=2)) in operations[-1][1]
    page.set_record(_record().model_copy(update={"workspace_id": None}))
    assert page._archive is None and not page.moments_button.isEnabled()
    page.close()
    app.processEvents()


class _ReplayClient(RestApiClient):
    def __init__(self) -> None:
        super().__init__(URL)
        self.times: list[int] = []

    def get_simulation_replay(self, run_id: str, from_time_ms: int = 0) -> None:
        self.times.append(from_time_ms)

    def receive(self, at_ms: int) -> None:
        window = ReplayWindow(
            run_id=TARGET.run_id,
            frames=(ReplayFrame(sequence=at_ms // 50, simulation_time_ms=at_ms),),
        )
        self.request_succeeded.emit(
            f"simulation.replay:{TARGET.run_id}:{at_ms}", window.model_dump(mode="json")
        )


def test_initial_and_repeated_seeks_show_the_requested_paused_frame_and_ignore_stale_pages() -> (
    None
):
    app = QApplication.instance() or QApplication([])
    client = _ReplayClient()
    vm = RunViewModel(client, RealtimeClient(URL), UUID(int=42))
    window = MainWindow(vm, load_web_map=False, traffic_mode=True)
    try:
        window._set_history((_record(),))
        window._set_replay_record(_record())
        for at_ms in (2400, 4800, 2400):
            window.replay_page.moment_requested.emit(TARGET.run_id, at_ms)
            assert client.times[-1] == at_ms
            client.receive(at_ms)
            assert (
                window.live_page.time_label.text() == f"00:00:0{at_ms // 1000}.{at_ms % 1000:03d}"
            )
            assert window.page_stack.currentWidget() == window.live_page
        window._stop_live_or_replay()
        window.replay_page.moment_requested.emit(TARGET.run_id, 4800)
        window.replay_page.moment_requested.emit(TARGET.run_id, 8300)
        client.receive(4800)
        assert window.page_stack.currentWidget() == window.replay_page
        client.receive(8300)
        assert window.live_page.time_label.text() == "00:00:08.300"
        window._stop_live_or_replay()
        client.receive(8300)
        assert not window._replay_viewmodel.active
    finally:
        window.close()
        app.processEvents()


def test_playback_buffer_discards_consumed_windows_and_restarts_at_seek_origin() -> None:
    app = QApplication.instance() or QApplication([])
    player = ReplayPlaybackViewModel()
    seen: list[int] = []
    player.frame_changed.connect(lambda f: seen.append(f.sequence))
    for start in range(500, 2500, 100):
        player.load_window(
            ReplayWindow(
                run_id=TARGET.run_id,
                frames=tuple(
                    ReplayFrame(sequence=i, simulation_time_ms=i * 50)
                    for i in range(start, start + 100)
                ),
                next_time_ms=(start + 100) * 50,
            )
        )
        player.start()
        for _ in range(99 if start == 500 else 100):
            player._advance()
        assert len(player._frames) <= 101
    assert seen == list(range(500, 2500))
    player.restart()
    assert seen[-1] == 500
    player.exit()
    app.processEvents()
