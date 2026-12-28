"""Batch reads and snapshot seeks for sequence-ordered snapshot/delta Parquet."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq  # type: ignore[import-untyped]

from trafficverse.adapters.persistence.history_files import regular_file
from trafficverse.domain.enums import ErrorCode
from trafficverse.domain.errors import TrafficVerseError

Row = dict[str, object]
_BATCH_SIZE = 2048


def integer(row: Row, name: str) -> int:
    value = row[name]
    if not isinstance(value, int) or value < 0:
        raise ValueError("invalid replay index")
    return value


def _batches(source: Any, group: int, columns: tuple[str, ...] | None) -> Iterator[Row]:
    # Keep PyArrow's untyped boundary here. Never call read_table, even for
    # frame metadata, which may contain a large cumulative collision column.
    for batch in source.iter_batches(
        batch_size=_BATCH_SIZE,
        row_groups=[group],
        columns=list(columns) if columns is not None else None,
        use_threads=False,
    ):
        for row in batch.to_pylist():
            if not isinstance(row, dict):
                raise ValueError("invalid replay row")
            yield row


def _snapshot(source: Any, when: int) -> int:
    if when == 0:
        return 0
    # Scan backwards by row group. A file without min/max statistics remains
    # seekable, with only the three selected columns decoded into bounded batches.
    index = source.schema.names.index("simulation_time_ms")
    for group in range(source.num_row_groups - 1, -1, -1):
        bounds = source.metadata.row_group(group).column(index).statistics
        if bounds is not None and bounds.has_min_max and bounds.min > when:
            continue
        latest = None
        for row in _batches(source, group, ("sequence", "simulation_time_ms", "is_snapshot")):
            if integer(row, "simulation_time_ms") > when:
                break
            if row["is_snapshot"]:
                latest = integer(row, "sequence")
        if latest is not None:
            return latest
    return 0


def _rows(
    source: Any,
    start: int,
    columns: tuple[str, ...] | None,
    *,
    unique: bool,
) -> Iterator[Row]:
    previous = -1
    index = source.schema.names.index("sequence")
    for group in range(source.num_row_groups):
        if start > 0:
            bounds = source.metadata.row_group(group).column(index).statistics
            if bounds is not None and bounds.has_min_max and bounds.max < start:
                continue
        for row in _batches(source, group, columns):
            sequence = integer(row, "sequence")
            if sequence < previous or (unique and sequence == previous):
                raise ValueError("out-of-order replay sequence")
            previous = sequence
            if sequence >= start:
                yield row


class DeltaCursor:
    """Keep a single lookahead row so a frame can span multiple batches."""

    def __init__(self, rows: Iterator[Row]) -> None:
        self._rows = rows
        self._row = next(rows, None)

    def at(self, sequence: int) -> Iterator[Row]:
        while self._row is not None:
            current = integer(self._row, "sequence")
            if current > sequence:
                return
            if current < sequence:
                raise ValueError("orphaned replay row")
            yield self._row
            self._row = next(self._rows, None)

    def complete(self) -> bool:
        return self._row is None


@contextmanager
def replay_rows(
    path: Path,
    *,
    columns: tuple[str, ...] | None = None,
    from_time_ms: int = 0,
    start_sequence: int = 0,
    frames: bool = False,
) -> Iterator[tuple[int, Iterator[Row]]]:
    """Yield the nearest snapshot sequence and the corresponding forward stream."""
    try:
        if path.parent.resolve() != path.parent:
            raise ValueError("redirected replay directory")
        with regular_file(path) as stream, pq.ParquetFile(stream) as source:
            start = _snapshot(source, from_time_ms) if frames else start_sequence
            yield start, _rows(source, start, columns, unique=frames)
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RuntimeError):
        raise TrafficVerseError(
            ErrorCode.SCENARIO_VALIDATION_FAILED, "Invalid or incomplete replay recording"
        ) from None
