"""Read desktop decision traces from formal runs without opening live sessions."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from heapq import nlargest
from itertools import islice
from pathlib import Path
from uuid import UUID

from trafficverse.adapters.persistence.history_files import formal_run, read_artifact
from trafficverse.domain.enums import ErrorCode
from trafficverse.domain.errors import TrafficVerseError
from trafficverse.domain.models.decision_archive import (
    ArchivedSession,
    ArchiveQuery,
    DecisionArchiveSessions,
)
from trafficverse.domain.models.decision_trace import DecisionPage, DecisionRecord, DecisionSummary

_RECORD = re.compile(r"([0-9]{8,10})\.json")
_MAX_RECORD_BYTES = 4 * 1024 * 1024
_MAX_ID = 2_147_483_647
_READ_ERRORS = (OSError, ValueError, RecursionError, OverflowError)


def _missing() -> TrafficVerseError:
    # Do not distinguish a wrong workspace from a missing resource or expose paths.
    return TrafficVerseError(ErrorCode.RESOURCE_NOT_FOUND, "Archived Agent decisions unavailable")


def _directory(parent: Path, name: str) -> Path:
    candidate = parent / name
    if not candidate.is_dir() or candidate.is_symlink() or candidate.resolve() != candidate:
        raise _missing()
    return candidate


def _record(path: Path, record_id: int) -> DecisionRecord:
    record = DecisionRecord.model_validate_json(read_artifact(path, _MAX_RECORD_BYTES))
    if (
        record.record_id != record_id
        or not 1 <= record_id <= _MAX_ID
        or record.sequence < 0
        or record.simulation_time_ms < 0
        or not 1 <= len(record.group_name) <= 80
        or len(record.model_id) > 1024
        or len(record.message) > 2048
    ):
        raise ValueError("invalid decision identity")
    return record


def _summary(path: Path, record_id: int, modified_ns: int, size: int) -> DecisionSummary | None:
    # The cache key changes on writes. Only the public summary survives this call.
    del modified_ns, size
    try:
        record = _record(path, record_id)
        return DecisionSummary.model_validate(
            record.model_dump(include=set(DecisionSummary.model_fields))
        )
    except _READ_ERRORS:
        return None


class FileDecisionArchiveStore:
    """Resolve the experiment ID from validated run metadata on every read."""

    def __init__(self, simulations_root: Path, sessions_root: Path) -> None:
        self._runs = simulations_root.resolve()
        self._sessions = sessions_root.resolve()
        self._summary = lru_cache(maxsize=8192)(_summary)

    def _experiment(self, run_id: str, workspace_id: UUID) -> UUID | None:
        try:
            return formal_run(self._runs, run_id, workspace_id)[1]
        except _READ_ERRORS:
            raise _missing() from None

    def _session(self, run_id: str, workspace_id: UUID, session_id: UUID) -> Path:
        experiment_id = self._experiment(run_id, workspace_id)
        if experiment_id is None:
            raise _missing()
        try:
            experiment = _directory(self._sessions, str(experiment_id))
            return _directory(experiment, str(session_id))
        except _READ_ERRORS:
            raise _missing() from None

    def _entry(self, entry: os.DirEntry[str]) -> DecisionSummary | None:
        try:
            number = int(entry.name.removesuffix(".json"))
            if entry.name != f"{number:08d}.json" or not entry.is_file(follow_symlinks=False):
                return None
            info = entry.stat(follow_symlinks=False)
            return self._summary(Path(entry.path), number, info.st_mtime_ns, info.st_size)
        except OSError:
            return None

    def _entries(self, directory: Path) -> Iterator[DecisionSummary | None]:
        # Cold opens of many per-round files are expensive on Windows. Submit
        # at most one small batch at a time, keeping both memory and I/O bounded.
        try:
            with (
                os.scandir(directory) as entries,
                ThreadPoolExecutor(max_workers=6, thread_name_prefix="archive") as pool,
            ):
                records = (entry for entry in entries if _RECORD.fullmatch(entry.name))
                while batch := tuple(islice(records, 64)):
                    if len(batch) < 6:
                        yield from map(self._entry, batch)
                    else:
                        yield from pool.map(self._entry, batch)
        except OSError:
            yield None

    def _describe(self, session_id: UUID, directory: Path) -> ArchivedSession:
        first: DecisionSummary | None = None
        last: DecisionSummary | None = None
        groups: set[str] = set()
        count = damaged = 0
        for item in self._entries(directory):
            if item is None:
                damaged += 1
                continue
            count += 1
            if len(groups) < 128:
                groups.add(item.group_name)
            if first is None or item.record_id < first.record_id:
                first = item
            if last is None or item.record_id > last.record_id:
                last = item
        return ArchivedSession(
            session_id=session_id,
            started_at=first.started_at if first else None,
            record_count=count,
            unreadable_count=damaged,
            group_names=tuple(sorted(groups)),
            first_time_ms=first.simulation_time_ms if first else None,
            last_time_ms=last.simulation_time_ms if last else None,
            first_sequence=first.sequence if first else None,
            last_sequence=last.sequence if last else None,
        )

    def sessions(
        self, run_id: str, workspace_id: UUID, offset: int, limit: int
    ) -> DecisionArchiveSessions:
        if offset < 0 or not 1 <= limit <= 50:
            raise ValueError("invalid session page")
        experiment_id = self._experiment(run_id, workspace_id)
        index = DecisionArchiveSessions(
            run_id=run_id, workspace_id=workspace_id, experiment_id=experiment_id
        )
        if experiment_id is None or not (self._sessions / str(experiment_id)).exists():
            return index
        paths: list[tuple[int, UUID, Path]] = []
        warning = False
        try:
            experiment = _directory(self._sessions, str(experiment_id))
            for entry in experiment.iterdir():
                try:
                    identifier = UUID(entry.name)
                    if entry.name != str(identifier):
                        continue
                    directory = _directory(experiment, entry.name)
                    paths.append((directory.stat().st_mtime_ns, identifier, directory))
                except (ValueError, OSError, TrafficVerseError):
                    warning = True
        except OSError:
            raise _missing() from None
        paths.sort(reverse=True)
        items = tuple(
            self._describe(session, path) for _, session, path in paths[offset : offset + limit]
        )
        return index.model_copy(
            update={
                "items": items,
                "total": len(paths),
                "next_offset": offset + limit if offset + limit < len(paths) else None,
                "storage_warning": warning or any(item.unreadable_count for item in items),
            }
        )

    def decisions(self, run_id: str, session_id: UUID, query: ArchiveQuery) -> DecisionPage:
        directory = self._session(run_id, query.workspace_id, session_id)
        total = 0
        damaged = False

        def matches() -> Iterator[DecisionSummary]:
            nonlocal total, damaged
            for item in self._entries(directory):
                if item is None:
                    damaged = True
                    continue
                if query.group_name is not None and item.group_name != query.group_name:
                    continue
                if query.at_ms is not None and item.simulation_time_ms > query.at_ms:
                    continue
                if query.at_sequence is not None and item.sequence > query.at_sequence:
                    continue
                total += 1
                if query.before_id is None or item.record_id < query.before_id:
                    yield item

        rows = nlargest(query.limit + 1, matches(), key=lambda item: item.record_id)
        items = tuple(rows[: query.limit])
        return DecisionPage(
            session_id=session_id,
            total=total,
            items=items,
            next_before_id=items[-1].record_id if len(rows) > query.limit else None,
            storage_warning=damaged,
        )

    def record(
        self, run_id: str, workspace_id: UUID, session_id: UUID, record_id: int
    ) -> DecisionRecord:
        directory = self._session(run_id, workspace_id, session_id)
        if not 1 <= record_id <= _MAX_ID:
            raise _missing()
        try:
            return _record(directory / f"{record_id:08d}.json", record_id)
        except _READ_ERRORS:
            raise _missing() from None
