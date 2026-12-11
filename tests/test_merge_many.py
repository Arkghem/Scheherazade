from __future__ import annotations

import numpy as np
import pytest

from daqs.merge import MergeError, merge, merge_many
from daqs.spec import enumerate_tasks, load_spec
from daqs.state import LocalStore


def _session(make_spec, tmp_path, name, seed_base, value, **overrides):
    sampling = {"spp_chunk": 128, "chunks_per_tile": 1, "seed_base": seed_base}
    sampling.update(overrides.pop("sampling", {}))
    tile = overrides.pop("tile", {"w": 32, "h": 24, "halo": 0})
    path = make_spec(
        name,
        out=str(tmp_path / name),
        resolution=[32, 24],
        tile=tile,
        sampling=sampling,
        **overrides,
    )
    spec = load_spec(path)
    store = LocalStore(spec.state_root_path())
    task = next(iter(enumerate_tasks(spec)))
    from daqs import exr

    image = np.full((task.h, task.w, 3), value, dtype=np.float32)
    store.put(task.image_key, exr.write_pfm_bytes(image))
    meta = {
        "frame": task.frame,
        "tile": [task.tile.tx, task.tile.ty],
        "chunk": task.chunk,
        "spp": task.spp,
        "halo": task.halo,
        "x0": task.x0,
        "y0": task.y0,
        "w": task.w,
        "h": task.h,
        "seed": task.seed,
        "wall_ms": 1,
        "spec_hash": spec.hash,
        "image": "s00000.pfm",
    }
    import json

    store.put(task.meta_key, json.dumps(meta).encode())
    return spec, store


def test_two_sessions_add_to_double_spp(make_spec, tmp_path):
    first = _session(make_spec, tmp_path, "s1", 1, 0.25)
    second = _session(make_spec, tmp_path, "s2", 1001, 0.75)

    result = merge_many([first, second])
    assert result.chunks == 2
    assert result.spp == 256
    assert result.session_count == 2
    assert result.coverage["holes"] == 0
    np.testing.assert_allclose(result.image, 0.5, rtol=0, atol=1e-7)


def test_sessions_must_share_tile_geometry(make_spec, tmp_path):
    first = _session(make_spec, tmp_path, "a", 1, 0.25)
    other = _session(
        make_spec,
        tmp_path,
        "b",
        1001,
        0.5,
        tile={"w": 16, "h": 24, "halo": 0},
    )
    with pytest.raises(MergeError, match="not addable"):
        merge_many([first, other])


def test_session_order_does_not_change_bytes(make_spec, tmp_path):
    sessions = [
        _session(make_spec, tmp_path, "x", 1, 0.1),
        _session(make_spec, tmp_path, "y", 1001, 0.4),
        _session(make_spec, tmp_path, "z", 2001, 0.9),
    ]
    forward = merge_many(sessions).image.copy()
    backward = merge_many(list(reversed(sessions))).image
    np.testing.assert_array_equal(forward, backward)


def test_single_session_matches_merge(make_spec, tmp_path):
    session = _session(make_spec, tmp_path, "one", 1, 0.375)
    spec, store = session
    single = merge(spec, store)
    many = merge_many([session])
    np.testing.assert_array_equal(single.image, many.image)
    assert single.spp == many.spp == 128
    assert many.session_count == 1


def test_require_complete_checks_each_session(make_spec, tmp_path):
    # chunks_per_tile=2 but we only commit chunk 0.
    sampling = {"spp_chunk": 64, "chunks_per_tile": 2}
    first = _session(make_spec, tmp_path, "partial", 1, 0.5, sampling=sampling)
    with pytest.raises(MergeError, match="expected"):
        merge_many([first], require_complete=True)
