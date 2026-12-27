"""A per-project lock that the OS releases when the process exits, even after a crash."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class ProjectAlreadyOpen(RuntimeError):
    """Another `sophon-cli app` window holds the lock for this project."""


@contextmanager
def project_lock(lock_path: Path) -> Iterator[None]:
    """Hold the lock for the body. Raises ProjectAlreadyOpen if another process holds it."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as handle:
        _lock(handle)
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
        try:
            yield
        finally:
            handle.seek(0)
            _unlock(handle)


def _lock(handle) -> None:  # type: ignore[no-untyped-def]
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise ProjectAlreadyOpen from exc
        return
    import fcntl

    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        raise ProjectAlreadyOpen from exc


def _unlock(handle) -> None:  # type: ignore[no-untyped-def]
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        return
    import fcntl

    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
