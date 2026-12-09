"""Filesystem layout, crash-safe writes, and the per-run lock.

Every state file is written to a unique ``.tmp.<pid>.<rand>`` sibling,
fsynced, then atomically renamed.  A writer that is killed at any point
therefore leaves either the old file or the new file -- never a half-written
one.  Readers additionally reject truncated PFM files, which covers the case
where a *rename* survived but the data did not (not possible on a local fs,
but cheap to check).
"""

from __future__ import annotations

import json
import os
import socket
import time
import uuid
from pathlib import Path
from typing import Any


class LockError(RuntimeError):
    """Another live run already owns this output directory."""


def run_root(spec) -> Path:
    return Path(spec.out)


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_write_bytes(path: str | os.PathLike[str], data: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        _fsync_dir(path.parent)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def atomic_write_text(path: str | os.PathLike[str], text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def write_json(path: str | os.PathLike[str], obj: Any) -> None:
    payload = json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True)
    atomic_write_text(path, payload + "\n")


def read_json(path: str | os.PathLike[str]) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def cleanup_temp_files(root: str | os.PathLike[str]) -> int:
    """Remove leftovers from killed writers.  Returns the number removed."""
    root = Path(root)
    if not root.exists():
        return 0
    removed = 0
    for path in root.rglob("*.tmp.*"):
        try:
            path.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class RunLock:
    """A best-effort single-writer lock.

    Idempotent writes make two concurrent runs harmless in principle, but a
    lock keeps "restart after kill" honest and gives a clear error instead of
    silently doubling the CPU load.
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self.held = False

    def _payload(self) -> dict[str, Any]:
        return {
            "pid": os.getpid(),
            "host": socket.gethostname(),
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }

    def _read_holder(self) -> dict[str, Any] | None:
        try:
            return read_json(self.path)
        except (OSError, json.JSONDecodeError):
            return None

    def _is_stale(self) -> bool:
        holder = self._read_holder()
        if not holder:
            return True
        if holder.get("host") != socket.gethostname():
            # Another machine may still be running; do not steal the lock.
            return False
        return not _pid_alive(int(holder.get("pid", -1)))

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            except FileExistsError:
                if self._is_stale():
                    self.path.unlink(missing_ok=True)
                    continue
                holder = self._read_holder() or {}
                raise LockError(
                    f"{self.path.parent} is locked by pid {holder.get('pid')} "
                    f"on {holder.get('host')}"
                )
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self._payload(), f)
            self.held = True
            return
        raise LockError(f"could not acquire lock {self.path}")

    def release(self) -> None:
        if not self.held:
            return
        holder = self._read_holder() or {}
        if holder.get("pid") == os.getpid():
            self.path.unlink(missing_ok=True)
        self.held = False

    def __enter__(self) -> "RunLock":
        self.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()
