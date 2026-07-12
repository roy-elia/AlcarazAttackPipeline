"""Private SQLite checkpoint construction with strict LangGraph serialization."""

from __future__ import annotations

import os
import stat
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

import aiosqlite
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver


@asynccontextmanager
async def private_sqlite_checkpointer(path: Path) -> AsyncIterator[Any]:
    """Open a privately owned checkpoint DB without callable deserialization."""

    checkpoint_path = _prepare_checkpoint_path(path)
    previous_umask = os.umask(0o077)
    try:
        connection = await aiosqlite.connect(str(checkpoint_path))
    finally:
        os.umask(previous_umask)

    serializer = JsonPlusSerializer(
        pickle_fallback=False,
        allowed_json_modules=None,
        allowed_msgpack_modules=None,
    )
    checkpointer = AsyncSqliteSaver(connection, serde=serializer)
    try:
        _secure_checkpoint_files(checkpoint_path)
        yield checkpointer
    finally:
        await connection.close()
        _secure_checkpoint_files(checkpoint_path)


def _prepare_checkpoint_path(path: Path) -> Path:
    expanded = path.expanduser()
    if expanded.is_symlink():
        raise ValueError("checkpoint database must not be a symlink")
    if expanded.parent.is_symlink():
        raise ValueError("checkpoint parent directory must not be a symlink")
    parent = expanded.parent.resolve()
    parent.mkdir(parents=True, exist_ok=True)
    parent.chmod(0o700)

    checkpoint_path = parent / expanded.name
    if checkpoint_path.is_symlink():
        raise ValueError("checkpoint database must not be a symlink")
    if checkpoint_path.exists():
        metadata = checkpoint_path.stat()
        if not stat.S_ISREG(metadata.st_mode):
            raise ValueError("checkpoint database must be a regular file")
        if metadata.st_uid != os.getuid():
            raise PermissionError("checkpoint database must be owned by the current user")
        if stat.S_IMODE(metadata.st_mode) & 0o077:
            raise PermissionError("checkpoint database permissions must be 0600")
    return checkpoint_path


def _secure_checkpoint_files(path: Path) -> None:
    for candidate in (path, Path(f"{path}-wal"), Path(f"{path}-shm")):
        if candidate.exists() and not candidate.is_symlink():
            candidate.chmod(0o600)
