from __future__ import annotations

import json

import numpy as np
import pytest

from daqs.merge import MergeError, merge
from daqs.spec import enumerate_tasks, load_spec
from daqs.state import LocalStore


def load(make_spec, **overrides):
    path = make_spec("merge", **overrides)
    spec = load_spec(path)
    return spec, LocalStore(spec.state_root_path())


def test_weighted_mean(make_spec, write_chunk):
    spec, store = load(
        make_spec,
        resolution=[32, 24],
        tile={"w": 32, "h": 24, "halo": 0},
        sampling={"spp_chunk": 4, "chunks_per_tile": 2},
    )
    tasks = list(enumerate_tasks(spec))
    write_chunk(store, spec, tasks[0], 1.0)
    write_chunk(store, spec, tasks[1], 3.0)

    result = merge(spec, store)
    np.testing.assert_allclose(result.image, 2.0, rtol=0, atol=1e-6)
    assert result.chunks == 2
    assert result.spp == 8
    assert result.coverage["holes"] == 0
    assert result.coverage["covered_fraction"] == 1.0


def test_halo_overlap_gets_more_weight(make_spec, write_chunk):
    spec, store = load(
        make_spec,
        resolution=[64, 24],
        tile={"w": 32, "h": 24, "halo": 2},
        sampling={"spp_chunk": 4, "chunks_per_tile": 1},
    )
    tasks = list(enumerate_tasks(spec))
    write_chunk(store, spec, tasks[0], 1.0)
    write_chunk(store, spec, tasks[1], 3.0)

    result = merge(spec, store)
    # x=0..29 covered once (weight 4), x=30..33 twice (weight 8)
    assert result.weight[12, 10] == 4
    assert result.weight[12, 32] == 8
    assert result.image[12, 32, 0] == pytest.approx(2.0)


def test_partial_state_reports_complete_rounds(make_spec, write_chunk):
    spec, store = load(
        make_spec,
        resolution=[32, 24],
        tile={"w": 32, "h": 24, "halo": 0},
        sampling={"spp_chunk": 4, "chunks_per_tile": 2},
    )
    tasks = list(enumerate_tasks(spec))
    write_chunk(store, spec, tasks[0], 1.0)

    result = merge(spec, store)
    assert result.chunks == 1
    assert result.spp == 4
    with pytest.raises(MergeError):
        merge(spec, store, require_complete=True)


def test_missing_image_is_an_error(make_spec, write_chunk):
    spec, store = load(
        make_spec,
        resolution=[32, 24],
        tile={"w": 32, "h": 24, "halo": 0},
        sampling={"spp_chunk": 4, "chunks_per_tile": 1},
    )
    task = next(iter(enumerate_tasks(spec)))
    write_chunk(store, spec, task, 1.0)
    store.put(task.image_key, b"")  # empty/truncated image
    with pytest.raises(MergeError):
        merge(spec, store)


def test_spec_hash_mismatch_is_an_error(make_spec, write_chunk):
    spec, store = load(
        make_spec,
        resolution=[32, 24],
        tile={"w": 32, "h": 24, "halo": 0},
        sampling={"spp_chunk": 4, "chunks_per_tile": 1},
    )
    task = next(iter(enumerate_tasks(spec)))
    write_chunk(store, spec, task, 1.0)
    meta = json.loads(store.get(task.meta_key))
    meta["spec_hash"] = "deadbeef"
    store.put(task.meta_key, json.dumps(meta).encode())
    with pytest.raises(MergeError, match="spec hash"):
        merge(spec, store)


def test_merge_is_order_independent(make_spec, write_chunk):
    spec, store = load(
        make_spec,
        resolution=[64, 48],
        tile={"w": 32, "h": 24, "halo": 2},
        sampling={"spp_chunk": 4, "chunks_per_tile": 2},
    )
    tasks = list(enumerate_tasks(spec))
    for task in tasks:
        write_chunk(store, spec, task, 1.0 + task.chunk * 0.5)
    first = merge(spec, store).image.copy()

    # Re-commit in reverse order: values are overwritten, order must not matter.
    for task in reversed(tasks):
        write_chunk(store, spec, task, 1.0 + task.chunk * 0.5)
    second = merge(spec, store).image
    np.testing.assert_array_equal(first, second)
