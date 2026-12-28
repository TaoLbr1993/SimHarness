from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

import pytest
from PySide6.QtWidgets import QApplication
from ui.api_client.decision_archive import DecisionArchiveClient
from ui.localization import language, set_language
from ui.models.agent_decision import DecisionPage, DecisionRecord, DecisionSummary
from ui.models.decision_archive import ArchivedSession, ArchiveTarget, DecisionArchiveSessions
from ui.models.protocol import ExperimentStatus
from ui.models.replay import ReplayRecord
from ui.scene_language import Language
from ui.views.data_replay_page import DataReplayPage
from ui.views.decision_archive_dialog import DecisionArchiveDialog

TARGET = ArchiveTarget(
    run_id="2026-10-28-19-40-18", workspace_id=UUID(int=1), experiment_id=UUID(int=2)
)
ONE = UUID(int=3)
TWO = UUID(int=4)


class ArchiveProbe(DecisionArchiveClient):
    def __init__(self) -> None:
        super().__init__("http://localhost:8000", TARGET)
        self.requests: list[tuple[str, str]] = []

    def _fetch(self, operation: str, url: str) -> None:
        self.requests.append((operation, url))

    def reply(self, payload: object) -> None:
        self.request_succeeded.emit(self.requests[-1][0], payload)


def _index() -> DecisionArchiveSessions:
    return DecisionArchiveSessions(
        **TARGET.model_dump(),
        total=2,
        items=tuple(
            ArchivedSession(
                session_id=session,
                record_count=3,
                group_names=("A+B", "east"),
                first_time_ms=50,
                last_time_ms=2500,
                first_sequence=1,
                last_sequence=50,
            )
            for session in (ONE, TWO)
        ),
    )


def _summary(number: int) -> DecisionSummary:
    return DecisionSummary(
        record_id=number,
        sequence=number,
        simulation_time_ms=number * 50,
        group_name="A+B",
        model_id="model",
        started_at=datetime.now(timezone.utc),
        state="completed",
        outcome="submitted",
    )


def _page(session: UUID) -> DecisionPage:
    return DecisionPage(
        session_id=session, total=3, items=(_summary(3), _summary(2)), next_before_id=2
    )


def test_archive_reuses_cards_and_raw_output_and_ignores_stale_details() -> None:
    app = QApplication.instance() or QApplication([])
    client = ArchiveProbe()
    dialog = DecisionArchiveDialog(client)
    assert f"/simulations/{TARGET.run_id}/agent-sessions?" in client.requests[-1][1]
    client.reply(_index().model_dump(mode="json"))
    assert f"/agent-sessions/{ONE}/decisions?" in client.requests[-1][1]
    client.reply(_page(ONE).model_dump(mode="json"))
    assert "/decisions/3?" in client.requests[-1][1]
    stale = client.requests[-1][0]
    dialog.session.setCurrentIndex(1)
    client.reply(_page(TWO).model_dump(mode="json"))
    detail = DecisionRecord(**_summary(3).model_dump(), output_text="first session")
    client.request_succeeded.emit(stale, detail.model_dump(mode="json"))
    assert not dialog.decisions.editors["output_text"].toPlainText()
    detail = detail.model_copy(update={"output_text": "second session"})
    client.reply(detail.model_dump(mode="json"))
    assert dialog.decisions.cards.rounds.count() == 2
    assert not dialog.decisions.follow.isChecked() and dialog.decisions.follow.isHidden()
    assert dialog.decisions.editors["output_text"].toPlainText() == "second session"
    dialog.decisions.older.click()
    assert "before_id=2" in client.requests[-1][1]
    dialog.close()
    assert app


def test_seeking_preserves_group_name_and_limits_results_to_selected_session() -> None:
    app = QApplication.instance() or QApplication([])
    client = ArchiveProbe()
    dialog = DecisionArchiveDialog(client)
    client.reply(_index().model_dump(mode="json"))
    client.reply(_page(ONE).model_dump(mode="json"))
    dialog.group.setCurrentIndex(1)
    dialog.mode.setCurrentIndex(1)
    dialog.time_s.setValue(1.235)
    dialog.apply_button.click()
    url = client.requests[-1][1]
    assert "at_ms=1235" in url and "group_name=A%2BB" in url and "at_sequence" not in url
    assert f"workspace_id={TARGET.workspace_id}" in url
    dialog.mode.setCurrentIndex(2)
    dialog.sequence.setValue(8)
    dialog.apply_button.click()
    url = client.requests[-1][1]
    assert "at_sequence=8" in url and "at_ms" not in url
    dialog.reset_button.click()
    assert "group_name" not in client.requests[-1][1] and "at_" not in client.requests[-1][1]
    dialog.close()
    assert app


@pytest.mark.parametrize(("locale", "term"), [("en", "Agent"), ("zh", "决策")])
def test_empty_and_mismatched_archives_never_open_live_sessions(
    locale: Language, term: str
) -> None:
    app = QApplication.instance() or QApplication([])
    original = language()
    try:
        set_language(locale)
        client = ArchiveProbe()
        dialog = DecisionArchiveDialog(client)
        assert term in dialog.windowTitle()
        bad = _index().model_copy(update={"experiment_id": UUID(int=5)})
        client.reply(bad.model_dump(mode="json"))
        assert len(client.requests) == 1
        assert dialog.decisions.isHidden()
        dialog.refresh_button.click()
        client.reply(DecisionArchiveSessions(**TARGET.model_dump()).model_dump(mode="json"))
        assert len(client.requests) == 2 and dialog.decisions.isHidden()
        assert not any("/experiments/" in url for _, url in client.requests)
        assert dialog.notice.text()
        dialog.close()
    finally:
        set_language(original)
    assert app


def test_replay_button_uses_stored_identity_even_when_trajectory_replay_is_missing() -> None:
    app = QApplication.instance() or QApplication([])
    record = ReplayRecord(
        **TARGET.model_dump(),
        status=ExperimentStatus.COMPLETED,
        created_at=datetime.now(timezone.utc),
        scene_name="Test scene",
        map_id="test",
        map_name="Test map",
        configured_duration_ms=1000,
        simulation_time_ms=1000,
        replay_available=False,
        export_available=False,
        metrics=(),
        trends=(),
        road_results=(),
    )
    page = DataReplayPage(record, api_url="http://localhost:8000")
    assert page.decisions_button.isEnabled() and not page.playback_button.isEnabled()
    page.set_record(record.model_copy(update={"experiment_id": None}))
    assert not page.decisions_button.isEnabled()
    page.set_record(record.model_copy(update={"workspace_id": None}))
    assert not page.decisions_button.isEnabled()
    page.close()
    assert app
