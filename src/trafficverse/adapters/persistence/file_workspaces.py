"""Atomic, process-safe workspace settings for the local desktop backend."""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TypeVar

from pydantic import ValidationError

from trafficverse.adapters.persistence.workspaces import WorkspaceCatalog, WorkspaceRepository
from trafficverse.domain.enums import ErrorCode
from trafficverse.domain.errors import TrafficVerseError
from trafficverse.domain.models import AgentApiRecord

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

T = TypeVar("T")


@contextmanager
def _exclusive_lock(path: Path) -> Iterator[None]:
    # The lock stays on a separate inode when the catalog itself is replaced.
    with path.open("a+b") as stream:
        stream.seek(0)
        if sys.platform == "win32":
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        # Closing the handle also releases the OS lock on exceptions or process exit.
        yield


class FileWorkspaceRepository(WorkspaceRepository):
    def __init__(self, path: Path) -> None:
        self._path = path

    async def _apply(self, operation: Callable[[WorkspaceCatalog], T], *, write: bool) -> T:
        return await asyncio.to_thread(self._transaction, operation, write)

    def _transaction(self, operation: Callable[[WorkspaceCatalog], T], write: bool) -> T:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with _exclusive_lock(self._path.with_suffix(".lock")):
                missing = not self._path.exists()
                catalog = (
                    WorkspaceCatalog.seeded()
                    if missing
                    else WorkspaceCatalog.model_validate_json(self._path.read_bytes())
                )
                result = operation(catalog)
                if write or missing:
                    self._write(catalog)
                return result
        except (OSError, ValidationError) as error:
            raise TrafficVerseError(
                ErrorCode.COMPONENT_UNAVAILABLE,
                "Cannot read or save workspace settings. Check the catalog and its permissions.",
            ) from error

    def initialize_from_backup(
        self, catalog: WorkspaceCatalog, *, replace_untouched_defaults: bool = False
    ) -> None:
        """Install a backup into an empty destination or explicitly approved, pristine defaults."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with _exclusive_lock(self._path.with_suffix(".lock")):
            if self._path.exists():
                if not replace_untouched_defaults:
                    raise FileExistsError("Destination catalog already exists.")
                existing = WorkspaceCatalog.model_validate_json(self._path.read_bytes())
                if not existing.is_untouched_seed():
                    raise FileExistsError("Destination catalog contains changes. Import cancelled.")
            self._write(catalog)

    def restore_missing_presets(self, records: Iterable[AgentApiRecord]) -> int:
        """Add explicitly selected backup records, preserving current settings on conflict."""

        def restore(catalog: WorkspaceCatalog) -> int:
            present = {
                (api.workspace_id, api.name.casefold()) for api in catalog.agent_apis.values()
            }
            count = 0
            for record in records:
                catalog.get_workspace(record.workspace_id)
                key = record.workspace_id, record.name.casefold()
                if record.agent_api_id in catalog.agent_apis or key in present:
                    continue
                catalog.agent_apis[record.agent_api_id] = record
                present.add(key)
                count += 1
            return count

        if not self._path.is_file():
            raise FileNotFoundError("Initialize the destination catalog before adding presets.")
        return self._transaction(restore, write=True)

    def _write(self, catalog: WorkspaceCatalog) -> None:
        pending: Path | None = None
        try:
            with NamedTemporaryFile(
                dir=self._path.parent, prefix=".catalog-", suffix=".tmp", delete=False
            ) as stream:
                pending = Path(stream.name)
                stream.write(catalog.model_dump_json(indent=2).encode("utf-8"))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(pending, self._path)
        finally:
            if pending is not None:
                pending.unlink(missing_ok=True)
