import json
from pathlib import Path
from uuid import UUID

import pytest

from trafficverse.adapters.persistence.decision_archive import FileDecisionArchiveStore
from trafficverse.domain.enums import ErrorCode
from trafficverse.domain.errors import TrafficVerseError
from trafficverse.domain.models.decision_archive import ArchiveQuery

RUN = "2026-08-06-11-22-33"
WORKSPACE = UUID(int=1)
EXPERIMENT = UUID(int=2)
SESSION = UUID(int=3)


@pytest.fixture
def store(tmp_path: Path) -> FileDecisionArchiveStore:
    directory = tmp_path / "simulations" / RUN
    directory.mkdir(parents=True)
    (directory / "run.json").write_text(
        json.dumps({"run_id": RUN, "experiment_id": str(EXPERIMENT), "run_kind": "simulation"}),
        encoding="utf-8",
    )
    (directory / "configuration.json").write_text(
        json.dumps({"workspace_id": str(WORKSPACE)}), encoding="utf-8"
    )
    return FileDecisionArchiveStore(directory.parent, tmp_path / "agent-sessions")


def _session(root: Path, identifier: UUID = SESSION) -> Path:
    path = root / "agent-sessions" / str(EXPERIMENT) / str(identifier)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write(directory: Path, number: int, group: str = "city", **overrides: object) -> Path:
    path = directory / f"{number:08d}.json"
    data = {
        "record_id": number,
        "sequence": number * 2,
        "simulation_time_ms": 100 * number,
        "group_name": group,
        "model_id": "test",
        "started_at": "2026-01-03T11:22:30Z",
        "state": "completed",
        "outcome": "submitted",
        "input_text": f"observation {number}",
        "output_text": "private output",
        "actions_text": "[]",
        **overrides,
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_archive_scope_and_session_pagination(
    store: FileDecisionArchiveStore, tmp_path: Path
) -> None:
    _write(_session(tmp_path), 1)
    second = _session(tmp_path, UUID(int=4))
    _write(second, 1)
    _write(second, 3, "rural")
    first = store.sessions(RUN, WORKSPACE, 0, 1)
    rest = store.sessions(RUN, WORKSPACE, 1, 1)
    assert first.total == 2 and first.next_offset == 1
    assert rest.next_offset is None
    assert first.experiment_id == EXPERIMENT and first.workspace_id == WORKSPACE
    sessions = {s.session_id: s for s in (*first.items, *rest.items)}
    assert sessions[SESSION].record_count == 1
    summary = sessions[UUID(int=4)]
    assert summary.record_count == 2 and summary.group_names == ("city", "rural")
    assert (summary.first_time_ms, summary.last_time_ms) == (100, 300)
    assert (summary.first_sequence, summary.last_sequence) == (2, 6)


def test_seek_is_inclusive_then_pages_back_without_duplicate_records(
    store: FileDecisionArchiveStore, tmp_path: Path
) -> None:
    session = _session(tmp_path)
    for number in range(1, 8):
        _write(session, number, "city" if number % 2 else "rural")
    query = ArchiveQuery(workspace_id=WORKSPACE, at_ms=500, group_name="city", limit=2)
    page = store.decisions(RUN, SESSION, query)
    assert page.total == 3 and page.next_before_id == 3
    assert [item.record_id for item in page.items] == [5, 3]
    assert "private output" not in page.model_dump_json()
    older = store.decisions(RUN, SESSION, query.model_copy(update={"before_id": 3}))
    assert [item.record_id for item in older.items] == [1]
    assert older.next_before_id is None and older.total == 3
    by_frame = store.decisions(RUN, SESSION, ArchiveQuery(workspace_id=WORKSPACE, at_sequence=4))
    assert [item.record_id for item in by_frame.items] == [2, 1]
    assert store.record(RUN, WORKSPACE, SESSION, 1).output_text == "private output"


def test_damaged_and_incomplete_records_are_isolated_and_never_rewritten(
    store: FileDecisionArchiveStore, tmp_path: Path
) -> None:
    session = _session(tmp_path)
    _write(session, 1)
    _write(session, 2, record_id=100)
    broken = _write(session, 3)
    broken.write_bytes(b"{broken")
    (session / "00000004.tmp").write_text("pending", encoding="utf-8")
    (session / "misc.json").write_text("unrelated", encoding="utf-8")
    (session / "00000005.json").write_bytes(b"x" * (5 * 1024 * 1024))
    _write(session, 6)
    summary = store.sessions(RUN, WORKSPACE, 0, 10)
    assert summary.storage_warning and summary.items[0].unreadable_count == 3
    page = store.decisions(RUN, SESSION, ArchiveQuery(workspace_id=WORKSPACE))
    assert page.storage_warning and [item.record_id for item in page.items] == [6, 1]
    with pytest.raises(TrafficVerseError) as error:
        store.record(RUN, WORKSPACE, SESSION, 3)
    assert error.value.code == ErrorCode.RESOURCE_NOT_FOUND
    assert broken.read_bytes() == b"{broken"
    _write(session, 3)
    assert store.sessions(RUN, WORKSPACE, 0, 10).items[0].record_count == 3


def test_wrong_run_or_workspace_cannot_access_decisions(
    store: FileDecisionArchiveStore, tmp_path: Path
) -> None:
    _write(_session(tmp_path), 1)
    other = UUID(int=42)
    for run in ("../" + RUN, "other", "1980-01-01-00-00-00"):
        with pytest.raises(TrafficVerseError):
            store.record(run, WORKSPACE, SESSION, 1)
    with pytest.raises(TrafficVerseError):
        store.sessions(RUN, other, 0, 10)
    with pytest.raises(TrafficVerseError):
        store.decisions(RUN, SESSION, ArchiveQuery(workspace_id=other))
    with pytest.raises(TrafficVerseError):
        store.record(RUN, other, SESSION, 1)
    with pytest.raises(TrafficVerseError):
        store.record(RUN, WORKSPACE, other, 1)
    metadata = tmp_path / "simulations" / RUN / "run.json"
    for bad in ({"run_kind": "test"}, {"run_id": "another-run"}, {"experiment_id": str(other)}):
        metadata.write_text(json.dumps({"experiment_id": str(EXPERIMENT), **bad}), encoding="utf-8")
        with pytest.raises(TrafficVerseError):
            store.record(RUN, WORKSPACE, SESSION, 1)


def test_old_run_without_experiment_or_session_has_an_empty_index(
    store: FileDecisionArchiveStore, tmp_path: Path
) -> None:
    assert store.sessions(RUN, WORKSPACE, 0, 10).items == ()
    assert not (tmp_path / "agent-sessions").exists()
    (tmp_path / "simulations" / RUN / "run.json").write_text("{}", encoding="utf-8")
    index = store.sessions(RUN, WORKSPACE, 0, 10)
    assert index.experiment_id is None and not index.items


def test_old_record_without_preview_still_opens(
    store: FileDecisionArchiveStore, tmp_path: Path
) -> None:
    saved = _write(_session(tmp_path), 1)
    record = store.record(RUN, WORKSPACE, SESSION, 1)
    assert record.input_preview is None and record.input_text == "observation 1"
    saved.unlink()
    with pytest.raises(TrafficVerseError):
        store.record(RUN, WORKSPACE, SESSION, 1)


def test_linked_record_in_another_session_cannot_be_exposed(
    store: FileDecisionArchiveStore, tmp_path: Path
) -> None:
    source = _write(_session(tmp_path), 1)
    other = UUID(int=444)
    linked = _session(tmp_path, other) / source.name
    linked.hardlink_to(source)
    page = store.decisions(RUN, other, ArchiveQuery(workspace_id=WORKSPACE))
    assert not page.items and page.storage_warning
    with pytest.raises(TrafficVerseError):
        store.record(RUN, WORKSPACE, other, 1)


def test_large_session_paginates_across_batches_in_reverse_order(
    store: FileDecisionArchiveStore, tmp_path: Path
) -> None:
    directory = _session(tmp_path)
    for number in range(1, 72):
        _write(directory, number)
    query = ArchiveQuery(workspace_id=WORKSPACE, limit=50)
    first = store.decisions(RUN, SESSION, query)
    assert first.total == 71 and first.next_before_id == 22
    older = store.decisions(RUN, SESSION, query.model_copy(update={"before_id": 22}))
    assert older.next_before_id is None
    assert [item.record_id for item in (*first.items, *older.items)] == list(range(71, 0, -1))
