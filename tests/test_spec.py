from __future__ import annotations

import pytest

from daqs.spec import (
    SpecError,
    enumerate_tasks,
    render_bounds,
    spec_from_dict,
    tiles_for,
)


def base(**overrides):
    data = {
        "name": "t",
        "backend": "fake",
        "out": "/tmp/does-not-matter",
        "resolution": [64, 48],
        "tile": {"w": 32, "h": 24, "halo": 2},
        "sampling": {"spp_chunk": 4, "chunks_per_tile": 3, "seed_base": 1, "seed_stride": 1000},
        "workers": 2,
    }
    data.update(overrides)
    return data


def test_tiles_cover_image_without_gaps():
    tiles = tiles_for((64, 48), 32, 24)
    assert [(t.tx, t.ty, t.x0, t.y0, t.w, t.h) for t in tiles] == [
        (0, 0, 0, 0, 32, 24),
        (1, 0, 32, 0, 32, 24),
        (0, 1, 0, 24, 32, 24),
        (1, 1, 32, 24, 32, 24),
    ]


def test_edge_tiles_are_clamped():
    tiles = tiles_for((70, 50), 32, 24)
    assert len(tiles) == 3 * 3
    assert tiles[-1].w == 70 - 64
    assert tiles[-1].h == 50 - 48
    covered = sum(t.w * t.h for t in tiles)
    assert covered == 70 * 50


def test_s_major_enumeration():
    tasks = list(enumerate_tasks(spec_from_dict(base())))
    assert len(tasks) == 4 * 3
    # chunk round is the outer loop: the first four tasks all have chunk 0
    assert [t.chunk for t in tasks[:4]] == [0, 0, 0, 0]
    assert [(t.tile.tx, t.tile.ty) for t in tasks[:4]] == [(0, 0), (1, 0), (0, 1), (1, 1)]
    assert [t.chunk for t in tasks[4:8]] == [1, 1, 1, 1]


def test_seed_changes_per_chunk_and_is_shared_by_tiles():
    tasks = list(enumerate_tasks(spec_from_dict(base())))
    assert {t.seed for t in tasks if t.chunk == 0} == {1}
    assert {t.seed for t in tasks if t.chunk == 1} == {1001}
    assert len({t.seed for t in tasks}) == 3


def test_render_bounds_includes_halo_and_clamps():
    tiles = tiles_for((64, 48), 32, 24)
    assert render_bounds(tiles[0], 2, (64, 48)) == (0, 0, 34, 26)
    assert render_bounds(tiles[1], 2, (64, 48)) == (30, 0, 34, 26)
    assert render_bounds(tiles[3], 2, (64, 48)) == (30, 22, 34, 26)
    assert render_bounds(tiles[3], 10, (64, 48)) == (22, 14, 42, 34)


def test_keys_are_deterministic_and_unique():
    tasks = list(enumerate_tasks(spec_from_dict(base())))
    keys = [t.key for t in tasks]
    assert len(set(keys)) == len(keys)
    assert keys[0] == "f0001/t000_000/s00000"
    assert tasks[0].image_key == "f0001/t000_000/s00000.pfm"


def test_content_hash_ignores_runtime_settings():
    a = spec_from_dict(base(workers=1))
    b = spec_from_dict(base(workers=8))
    assert a.hash == b.hash

    c = spec_from_dict(base(sampling={"spp_chunk": 8}))
    assert c.hash != a.hash


def test_invalid_specs_are_rejected():
    with pytest.raises(SpecError):
        spec_from_dict(base(backend="mystery"))
    with pytest.raises(SpecError):
        spec_from_dict(base(resolution=[0, 10]))
    with pytest.raises(SpecError):
        spec_from_dict(base(sampling={"spp_chunk": 0}))
    with pytest.raises(SpecError):
        spec_from_dict(base(tile={"w": 32, "h": 24, "halo": -1}))
    with pytest.raises(SpecError):
        spec_from_dict(base(render={"extra_args": ["--spp", "1"]}))


def test_pbrt_requires_scene():
    with pytest.raises(SpecError):
        spec_from_dict(base(backend="pbrt"))


def test_relative_scene_needs_root(monkeypatch):
    monkeypatch.delenv("SCENE_ROOT", raising=False)
    spec = spec_from_dict(
        base(backend="pbrt", scene={"path": "book/scene.pbrt", "root_env": "SCENE_ROOT"})
    )
    with pytest.raises(SpecError):
        spec.resolve_scene()
    monkeypatch.setenv("SCENE_ROOT", "/scenes")
    assert str(spec.resolve_scene()) == "/scenes/book/scene.pbrt"
