"""A long-running render instance.

``run_local`` is a batch command: "render these missing chunks, then merge".
This module is the *instance* form: a worker that claims chunks from the
shared state, renders them, commits atomically, and can be stopped at any
moment.

Guarantees
----------
* **Committed state is never lost.** A chunk is a PFM written to a temp file,
  fsynced, renamed, and only then followed by its ``.json`` commit marker.
* **Kill -9 loses at most the chunk in flight.** Everything already committed
  is durable; the claim left behind is detected as dead (same host) or
  expires (``--ttl``), and another instance picks the chunk up.
* **Chunks are additive.** Any instance, any order, any retry; the merge is
  ``sum(spp * image) / sum(spp)``.
* **No coordinator.** Claims are conditional creates in the state store
  (``O_EXCL`` locally, ``If-None-Match: *`` on S3); there is no queue server.

Usage::

    python3 -m daqs.instance --spec specs/pbrt_book_gpu.json --ttl 600
    python3 -m daqs.instance --spec ... --once          # render one chunk
    python3 -m daqs.instance --spec ... --serve         # keep polling

The instance does not merge; run ``run_local --merge-only`` afterwards (or
from any other process).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import signal
import socket
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from .backends import BackendError, make_backend
from .paths import write_json
from .run_local import _render_one
from .spec import Spec, SpecError, Task, enumerate_tasks, load_spec
from .state import make_store

LOG = logging.getLogger("daqs.instance")

CLAIM_PREFIX = ".claims/"
CLAIM_SUFFIX = ".json"
CHUNK_RE = re.compile(r"^f\d{4}/t\d{3}_\d{3}/s\d{5}\.json$")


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


def claim_key(task: Task) -> str:
    return f"{CLAIM_PREFIX}{task.key}{CLAIM_SUFFIX}"


@dataclass
class InstanceStats:
    rendered: int = 0
    failed: int = 0
    wall_s: float = 0.0


class Instance:
    def __init__(
        self,
        spec: Spec,
        store,
        backend,
        owner: str | None = None,
        machine_id: str | None = None,
        ttl: float = 900.0,
        poll_s: float = 2.0,
        max_chunks: int | None = None,
        exit_when_done: bool = True,
        heartbeat_s: float = 5.0,
    ) -> None:
        self.spec = spec
        self.store = store
        self.backend = backend
        self.ttl = ttl
        self.poll_s = poll_s
        self.max_chunks = max_chunks
        self.exit_when_done = exit_when_done
        self.heartbeat_s = heartbeat_s
        self.owner = owner or f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        # Simulated machine identity.  With several processes on one box this
        # makes them look like separate hosts to the claim logic: a dead
        # worker is only reclaimed when its lease expires, not because its
        # pid happens to be gone on the same OS.
        self.machine_id = machine_id or socket.gethostname()
        self.stop = threading.Event()
        self.stats = InstanceStats()
        self._current: Task | None = None
        self._committed_cache: set[str] | None = None
        self._committed_at = 0.0
        self._heartbeat_thread: threading.Thread | None = None
        self._heartbeat_stop = threading.Event()

    # ---- claims ------------------------------------------------------
    def _claim_payload(self, task: Task) -> bytes:
        now = time.time()
        return json.dumps(
            {
                "owner": self.owner,
                "host": self.machine_id,
                "pid": os.getpid(),
                "task": task.key,
                "claimed_at": now,
                "expires_at": now + self.ttl,
            },
            sort_keys=True,
        ).encode()

    def _claim_is_stale(self, raw: bytes) -> bool:
        try:
            meta = json.loads(raw)
        except json.JSONDecodeError:
            return True
        if float(meta.get("expires_at", 0)) < time.time():
            return True
        if meta.get("host") == self.machine_id and not _pid_alive(
            int(meta.get("pid", -1))
        ):
            return True
        return False

    def claim(self, task: Task) -> bool:
        key = claim_key(task)
        if self.store.put_if_absent(key, self._claim_payload(task)):
            return True
        raw = self.store.get(key)
        if raw is not None and self._claim_is_stale(raw):
            self.store.delete(key)
            return self.store.put_if_absent(key, self._claim_payload(task))
        return False

    def release(self, task: Task) -> None:
        raw = self.store.get(claim_key(task))
        if raw is None:
            return
        try:
            meta = json.loads(raw)
        except json.JSONDecodeError:
            meta = {}
        if meta.get("owner") == self.owner:
            self.store.delete(claim_key(task))

    # ---- work discovery ---------------------------------------------
    def _committed(self, max_age: float = 2.0) -> set[str]:
        """Cached view of committed chunk keys; refreshed every few seconds."""
        now = time.time()
        if (
            self._committed_cache is not None
            and now - self._committed_at < max_age
        ):
            return self._committed_cache
        keys = self.store.list("")
        self._committed_cache = {
            key[: -len(CLAIM_SUFFIX)]
            for key in keys
            if CHUNK_RE.match(key)
        }
        self._committed_at = now
        return self._committed_cache

    def _mark_committed(self, task: Task) -> None:
        if self._committed_cache is None:
            self._committed_cache = set()
        self._committed_cache.add(task.key)
        self._committed_at = time.time()

    def pending_tasks(self) -> list[Task]:
        committed = self._committed()
        return [task for task in enumerate_tasks(self.spec) if task.key not in committed]

    def next_task(self) -> Task | None:
        for task in self.pending_tasks():
            if self.stop.is_set():
                return None
            # Another worker may have committed this between our scan and now.
            if self.store.exists(task.meta_key):
                self._mark_committed(task)
                continue
            if self.claim(task):
                return task
        return None

    # ---- heartbeat ---------------------------------------------------
    def _heartbeat_path(self) -> Path:
        return Path(self.spec.out) / "instances" / f"{self.owner}.json"

    def _heartbeat_loop(self) -> None:
        while not self._heartbeat_stop.wait(self.heartbeat_s):
            try:
                write_json(
                    self._heartbeat_path(),
                    {
                        "owner": self.owner,
                        "machine": self.machine_id,
                        "host": socket.gethostname(),
                        "pid": os.getpid(),
                        "state": "rendering" if self._current else "idle",
                        "current": self._current.key if self._current else None,
                        "rendered": self.stats.rendered,
                        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                    },
                )
            except OSError:
                pass

    def _start_heartbeat(self) -> None:
        self._heartbeat_thread = threading.Thread(
            target=self._heartbeat_loop, name="heartbeat", daemon=True
        )
        self._heartbeat_thread.start()

    def _stop_heartbeat(self) -> None:
        self._heartbeat_stop.set()
        if self._heartbeat_thread is not None:
            self._heartbeat_thread.join(timeout=2)

    # ---- main loop ---------------------------------------------------
    def run(self) -> InstanceStats:
        started = time.perf_counter()
        self._start_heartbeat()
        try:
            while not self.stop.is_set():
                if self.max_chunks is not None and self.stats.rendered >= self.max_chunks:
                    break
                task = self.next_task()
                if task is None:
                    if self.exit_when_done:
                        break
                    self.stop.wait(self.poll_s)
                    continue
                self._current = task
                try:
                    _render_one(self.spec, self.store, self.backend, task)
                    self._mark_committed(task)
                    self.stats.rendered += 1
                    LOG.info(
                        "committed %s (%d done)", task.key, self.stats.rendered
                    )
                except Exception as exc:  # noqa: BLE001 - reported and retried by caller
                    self.stats.failed += 1
                    LOG.error("chunk %s failed: %s", task.key, exc)
                finally:
                    self.release(task)
                    self._current = None
        finally:
            self._stop_heartbeat()
            self.stats.wall_s = time.perf_counter() - started
            write_json(
                self._heartbeat_path(),
                {
                    "owner": self.owner,
                    "machine": self.machine_id,
                    "host": socket.gethostname(),
                    "pid": os.getpid(),
                    "state": "stopped",
                    "rendered": self.stats.rendered,
                    "failed": self.stats.failed,
                    "wall_s": self.stats.wall_s,
                    "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                },
            )
        return self.stats

    def request_stop(self) -> None:
        self.stop.set()


def _install_signal_handlers(instance: Instance) -> None:
    def handler(signum, _frame):
        LOG.warning("signal %s: finishing current chunk, then exiting", signum)
        instance.request_stop()

    signal.signal(signal.SIGTERM, handler)
    signal.signal(signal.SIGINT, handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Long-running render instance")
    parser.add_argument("--spec", required=True)
    parser.add_argument("--ttl", type=float, default=900.0, help="claim lease seconds")
    parser.add_argument("--poll", type=float, default=2.0, help="idle poll seconds")
    parser.add_argument("--max-chunks", type=int, default=None)
    parser.add_argument("--once", action="store_true", help="render one chunk and exit")
    parser.add_argument("--serve", action="store_true", help="keep polling when idle")
    parser.add_argument("--id", default=None, help="instance id (default host-pid-rand)")
    parser.add_argument(
        "--machine-id",
        default=None,
        help="simulated machine name; claims from other machines rely on TTL",
    )
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.WARNING if args.quiet else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )

    try:
        spec = load_spec(args.spec)
    except SpecError as exc:
        LOG.error("%s", exc)
        return 4

    store = make_store(spec)
    backend = make_backend(spec)
    instance = Instance(
        spec,
        store,
        backend,
        owner=args.id,
        machine_id=args.machine_id,
        ttl=args.ttl,
        poll_s=args.poll,
        max_chunks=1 if args.once else args.max_chunks,
        exit_when_done=not args.serve,
    )
    _install_signal_handlers(instance)

    try:
        stats = instance.run()
    finally:
        backend.close()

    print(json.dumps({
        "owner": instance.owner,
        "rendered": stats.rendered,
        "failed": stats.failed,
        "wall_s": round(stats.wall_s, 3),
    }))
    return 0


if __name__ == "__main__":
    sys.exit(main())
