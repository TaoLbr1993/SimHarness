"""Verify formal run identity and open immutable local artifact files."""

import json
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO
from uuid import UUID

_RUN_ID = re.compile(r"[0-9]{4}(?:-[0-9]{2}){5}")
_MAX_METADATA_BYTES = 1024 * 1024


@contextmanager
def regular_file(path: Path) -> Iterator[BinaryIO]:
    # Refuse redirected or shared files and verify identity again after opening.
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError("invalid artifact")
    with path.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError("changed artifact")
        yield stream


def read_artifact(path: Path, maximum: int) -> bytes:
    with regular_file(path) as stream:
        size = os.fstat(stream.fileno()).st_size
        if size > maximum:
            raise ValueError("oversized artifact")
        data = stream.read(size + 1)
    if len(data) != size:
        raise ValueError("changed artifact")
    return data


def metadata(directory: Path, name: str) -> dict[str, object]:
    data = json.loads(read_artifact(directory / name, _MAX_METADATA_BYTES))
    if not isinstance(data, dict):
        raise ValueError("invalid metadata")
    return data


def formal_run(root: Path, run_id: str, workspace_id: UUID) -> tuple[Path, UUID | None]:
    if not _RUN_ID.fullmatch(run_id):
        raise ValueError("invalid run")
    directory = root / run_id
    if not directory.is_dir() or directory.is_symlink() or directory.resolve() != directory:
        raise ValueError("invalid directory")
    run = metadata(directory, "run.json")
    config = metadata(directory, "configuration.json")
    if (
        run.get("run_id", run_id) != run_id
        or run.get("run_kind", "simulation") != "simulation"
        or run.get("configuration_id", config.get("configuration_id"))
        != config.get("configuration_id")
        or UUID(str(config.get("workspace_id"))) != workspace_id
    ):
        raise ValueError("incorrect run scope")
    value = run.get("experiment_id")
    return directory, UUID(str(value)) if value else None
