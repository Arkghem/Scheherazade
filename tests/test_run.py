from __future__ import annotations

import hashlib
from pathlib import Path

from daqs.merge import merge
from daqs.run_local import _missing_tasks, main
from daqs.spec import load_spec
from daqs.state import make_store


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _merged_pfm(spec) -> Path:
    files = list((Path(spec.out) / "final").glob("merged_*.pfm"))
    return max(files, key=lambda p: int(p.name.split("spp")[1].split("_")[0]))


def test_full_run_then_noop(make_spec):
    path = make_spec("full")
    assert main(["--spec", str(path), "--snapshots", "2"]) == 0

    spec = load_spec(path)
    store = make_store(spec)
    assert _missing_tasks(spec, store) == []

    pfm = _merged_pfm(spec)
    before = _sha(pfm)
    assert main(["--spec", str(path)]) == 0
    assert _sha(pfm) == before


def test_partial_delivery_then_resume_matches_clean_run(make_spec, tmp_path):
    partial = make_spec("same", out=str(tmp_path / "partial"), workers=2)
    clean = make_spec("same", out=str(tmp_path / "clean"), workers=2)

    assert main(["--spec", str(partial), "--max-chunks", "5"]) == 2

    spec = load_spec(partial)
    store = make_store(spec)
    result = merge(spec, store)
    assert result.chunks == 5
    assert result.tile_count == 4
    assert result.spp == 4  # one full round, one extra chunk

    assert main(["--spec", str(partial)]) == 0
    assert main(["--spec", str(clean)]) == 0

    assert _sha(_merged_pfm(load_spec(partial))) == _sha(_merged_pfm(load_spec(clean)))


def test_force_wipes_state(make_spec):
    path = make_spec("forced", sampling={"chunks_per_tile": 1})
    assert main(["--spec", str(path)]) == 0
    spec = load_spec(path)
    store = make_store(spec)
    assert len(store.list("")) == 2 * spec.task_count

    assert main(["--spec", str(path), "--force"]) == 0
    assert len(store.list("")) == 2 * spec.task_count


def test_manifest_conflict_is_rejected(make_spec, tmp_path):
    first = make_spec("conflict", out=str(tmp_path / "conflict"))
    assert main(["--spec", str(first)]) == 0

    # Same out dir, different content -> must refuse rather than mix chunks.
    second = make_spec(
        "conflict",
        out=str(tmp_path / "conflict"),
        sampling={"spp_chunk": 8, "chunks_per_tile": 3},
    )
    assert main(["--spec", str(second)]) == 4
