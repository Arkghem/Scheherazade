from __future__ import annotations

import json
import socket
import threading
import time
from collections import Counter
from pathlib import Path

from daqs.backends import FakeBackend
from daqs.instance import Instance, claim_key
from daqs.run_local import main
from daqs.spec import enumerate_tasks, load_spec
from daqs.state import LocalStore


def _setup(make_spec, name="inst", **overrides):
    path = make_spec(name, **overrides)
    spec = load_spec(path)
    return spec, LocalStore(spec.state_root_path())


def _sha(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def _merged(spec) -> Path:
    return next((Path(spec.out) / "final").glob("merged_*.pfm"))


def test_claim_is_exclusive_and_releasable(make_spec):
    spec, store = _setup(make_spec)
    task = next(iter(enumerate_tasks(spec)))
    first = Instance(spec, store, FakeBackend(spec), owner="a", ttl=60)
    second = Instance(spec, store, FakeBackend(spec), owner="b", ttl=60)

    assert first.claim(task)
    assert not second.claim(task)
    first.release(task)
    assert second.claim(task)


def test_dead_owner_claim_is_stolen(make_spec):
    spec, store = _setup(make_spec)
    task = next(iter(enumerate_tasks(spec)))
    dead = Instance(spec, store, FakeBackend(spec), owner="dead", ttl=3600)
    alive = Instance(spec, store, FakeBackend(spec), owner="alive", ttl=3600)
    assert dead.claim(task)

    payload = json.loads(store.get(claim_key(task)))
    payload["pid"] = 999_999_999
    payload["host"] = socket.gethostname()
    store.put(claim_key(task), json.dumps(payload).encode())

    assert alive.claim(task)


def test_foreign_machine_claim_waits_for_ttl(make_spec):
    """Simulated machines cannot check each other's pid; they wait for the lease."""
    spec, store = _setup(make_spec)
    task = next(iter(enumerate_tasks(spec)))
    first = Instance(
        spec, store, FakeBackend(spec), owner="a", machine_id="sim-a", ttl=0.05
    )
    second = Instance(
        spec, store, FakeBackend(spec), owner="b", machine_id="sim-b", ttl=60
    )
    assert first.claim(task)
    assert not second.claim(task)
    time.sleep(0.08)
    assert second.claim(task)


def test_expired_claim_is_stolen(make_spec):
    spec, store = _setup(make_spec)
    task = next(iter(enumerate_tasks(spec)))
    owner = Instance(spec, store, FakeBackend(spec), owner="old", ttl=0.01)
    assert owner.claim(task)
    import time

    time.sleep(0.05)
    newcomer = Instance(spec, store, FakeBackend(spec), owner="new", ttl=60)
    assert newcomer.claim(task)


def test_instance_renders_everything(make_spec):
    spec, store = _setup(
        make_spec,
        sampling={"spp_chunk": 4, "chunks_per_tile": 2},
        backend_options={"delay_ms": 1},
    )
    instance = Instance(spec, store, FakeBackend(spec), ttl=60)
    stats = instance.run()

    assert stats.rendered == spec.task_count == 8
    committed = [
        p for p in (Path(spec.out) / "state").rglob("*.json") if "instances" not in p.parts
    ]
    assert len(committed) == spec.task_count
    assert (Path(spec.out) / "instances" / f"{instance.owner}.json").is_file()


def test_partial_instance_then_resume_matches_batch_run(make_spec, tmp_path):
    common = dict(
        sampling={"spp_chunk": 4, "chunks_per_tile": 2},
        backend_options={"delay_ms": 1},
    )
    incremental = make_spec("same", out=str(tmp_path / "incremental"), **common)
    clean = make_spec("same", out=str(tmp_path / "clean"), **common)

    spec_a = load_spec(incremental)
    store_a = LocalStore(spec_a.state_root_path())
    first = Instance(spec_a, store_a, FakeBackend(spec_a), owner="a", ttl=60, max_chunks=3)
    assert first.run().rendered == 3

    second = Instance(spec_a, store_a, FakeBackend(spec_a), owner="b", ttl=60)
    assert second.run().rendered == spec_a.task_count - 3

    assert main(["--spec", str(clean), "--quiet"]) == 0
    assert main(["--spec", str(incremental), "--merge-only", "--quiet"]) == 0
    assert _sha(_merged(load_spec(incremental))) == _sha(_merged(load_spec(clean)))


class _CountingBackend:
    def __init__(self, spec):
        self.inner = FakeBackend(spec)
        self.counts: Counter = Counter()
        self.lock = threading.Lock()

    def render(self, task):
        with self.lock:
            self.counts[task.key] += 1
        return self.inner.render(task)

    def close(self):
        pass


def test_two_instances_do_not_duplicate_chunks(make_spec):
    spec, store = _setup(
        make_spec,
        sampling={"spp_chunk": 4, "chunks_per_tile": 2},
        backend_options={"delay_ms": 10},
    )
    backends = [_CountingBackend(spec) for _ in range(2)]
    instances = [
        Instance(spec, store, backend, owner=f"w{i}", ttl=60)
        for i, backend in enumerate(backends)
    ]
    threads = [threading.Thread(target=instance.run) for instance in instances]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    total = sum(sum(b.counts.values()) for b in backends)
    assert total == spec.task_count
    for key in {k for b in backends for k in b.counts}:
        assert sum(b.counts[key] for b in backends) == 1, key


def test_stopped_instance_renders_nothing(make_spec):
    spec, store = _setup(make_spec)
    instance = Instance(spec, store, FakeBackend(spec), ttl=60)
    instance.request_stop()
    assert instance.run().rendered == 0
