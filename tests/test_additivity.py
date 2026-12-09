from __future__ import annotations

import numpy as np

from daqs.merge import merge
from daqs.spec import enumerate_tasks, load_spec
from daqs.state import LocalStore


def _setup(make_spec, **overrides):
    path = make_spec("additive", **overrides)
    spec = load_spec(path)
    return spec, LocalStore(spec.state_root_path())


def test_two_128spp_chunks_merge_to_256spp(make_spec, write_chunk):
    spec, store = _setup(
        make_spec,
        resolution=[32, 24],
        tile={"w": 32, "h": 24, "halo": 0},
        sampling={"spp_chunk": 128, "chunks_per_tile": 2},
    )
    tasks = list(enumerate_tasks(spec))
    assert [t.spp for t in tasks] == [128, 128]

    write_chunk(store, spec, tasks[0], 0.25)
    write_chunk(store, spec, tasks[1], 0.75)

    result = merge(spec, store)
    assert result.chunks == 2
    assert result.spp == 256
    assert result.coverage["holes"] == 0
    np.testing.assert_allclose(result.image, 0.5, rtol=0, atol=1e-7)


def test_identical_split_is_exactly_the_single_chunk(make_spec, write_chunk, tmp_path):
    """(128*v + 128*v) / 256 == v exactly, bit for bit in float32."""
    split_spec, split_store = _setup(
        make_spec,
        resolution=[32, 24],
        out=str(tmp_path / "split"),
        tile={"w": 32, "h": 24, "halo": 0},
        sampling={"spp_chunk": 128, "chunks_per_tile": 2},
    )
    split_tasks = list(enumerate_tasks(split_spec))
    value = np.float32(0.375)
    for task in split_tasks:
        write_chunk(split_store, split_spec, task, float(value))
    split = merge(split_spec, split_store)

    whole_spec, whole_store = _setup(
        make_spec,
        resolution=[32, 24],
        out=str(tmp_path / "whole"),
        tile={"w": 32, "h": 24, "halo": 0},
        sampling={"spp_chunk": 256, "chunks_per_tile": 1},
    )
    whole_task = next(iter(enumerate_tasks(whole_spec)))
    write_chunk(whole_store, whole_spec, whole_task, float(value))
    whole = merge(whole_spec, whole_store)

    assert split.spp == whole.spp == 256
    np.testing.assert_array_equal(split.image, whole.image)


def test_merge_is_order_independent_for_additivity(make_spec, write_chunk):
    spec, store = _setup(
        make_spec,
        resolution=[32, 24],
        tile={"w": 32, "h": 24, "halo": 0},
        sampling={"spp_chunk": 128, "chunks_per_tile": 2},
    )
    tasks = list(enumerate_tasks(spec))
    for task in reversed(tasks):
        write_chunk(store, spec, task, 1.0 + task.chunk)
    first = merge(spec, store).image.copy()

    for task in tasks:
        write_chunk(store, spec, task, 1.0 + task.chunk)
    second = merge(spec, store).image
    np.testing.assert_array_equal(first, second)
    assert merge(spec, store).spp == 256


def test_unequal_spp_is_weighted_correctly(make_spec, write_chunk):
    """Additivity must weight by spp, not by chunk count."""
    spec, store = _setup(
        make_spec,
        resolution=[32, 24],
        tile={"w": 32, "h": 24, "halo": 0},
        sampling={"spp_chunk": 128, "chunks_per_tile": 2},
    )
    tasks = list(enumerate_tasks(spec))
    write_chunk(store, spec, tasks[0], 0.0, spp=64)
    write_chunk(store, spec, tasks[1], 0.75, spp=192)

    result = merge(spec, store)
    assert result.chunks == 2
    # (0*64 + 0.75*192) / 256
    np.testing.assert_allclose(result.image, 0.5625, rtol=0, atol=1e-7)
    assert result.spp == 256
