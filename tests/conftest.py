from __future__ import annotations

import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def _deep_update(base: dict, overrides: dict) -> dict:
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_update(base[key], value)
        else:
            base[key] = value
    return base


@pytest.fixture
def make_spec(tmp_path):
    """Write a fake-backend spec to disk and return its path."""

    def make(name: str = "run", **overrides):
        data = {
            "name": name,
            "backend": "fake",
            "out": str(tmp_path / name),
            "resolution": [64, 48],
            "tile": {"w": 32, "h": 24, "halo": 2},
            "sampling": {
                "spp_chunk": 4,
                "chunks_per_tile": 3,
                "seed_base": 7,
                "seed_stride": 1000,
            },
            "workers": 2,
            "backend_options": {"delay_ms": 1},
        }
        import uuid

        path = tmp_path / f"{name}-{uuid.uuid4().hex[:8]}.json"
        path.write_text(json.dumps(_deep_update(data, overrides)), encoding="utf-8")
        return path

    return make


@pytest.fixture
def write_chunk():
    """Commit a constant-valued chunk straight into a store."""

    def write(store, spec, task, value: float, spp: int | None = None) -> None:
        import numpy as np

        from daqs import exr

        spp = task.spp if spp is None else spp
        image = np.full((task.h, task.w, 3), value, dtype=np.float32)
        store.put(task.image_key, exr.write_pfm_bytes(image))
        meta = {
            "frame": task.frame,
            "tile": [task.tile.tx, task.tile.ty],
            "chunk": task.chunk,
            "spp": spp,
            "halo": task.halo,
            "x0": task.x0,
            "y0": task.y0,
            "w": task.w,
            "h": task.h,
            "seed": task.seed,
            "wall_ms": 1,
            "spec_hash": spec.hash,
            "image": "s%05d.pfm" % task.chunk,
        }
        store.put(task.meta_key, json.dumps(meta).encode("utf-8"))

    return write
