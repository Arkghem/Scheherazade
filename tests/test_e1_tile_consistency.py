"""E1: does a pbrt tile match the same pixels of a larger crop?

This is the assumption the whole design rests on.  It is an integration test
because it needs a real pbrt binary and a real scene::

    PBRT_BIN=/path/to/pbrt SCENE_PATH=/scenes/pbrt-book/pbrt-book.pbrt \
        pytest -q -m pbrt tests/test_e1_tile_consistency.py

If it fails by a tiny amount, print the error distribution before touching
the design; if it fails by a lot, the sampler is not pixel-absolute and the
tiling scheme needs rethinking.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import numpy as np
import pytest

from daqs import exr

PBRT = os.environ.get("PBRT_BIN", "pbrt")
SCENE = os.environ.get("SCENE_PATH", "")
EXTRA_ARGS = os.environ.get("PBRT_EXTRA_ARGS", "").split()


def _render(scene: Path, outfile: Path, bounds: str, spp: int = 16, seed: int = 1) -> np.ndarray:
    subprocess.run(
        [
            PBRT, str(scene),
            *EXTRA_ARGS,
            "--spp", str(spp),
            "--seed", str(seed),
            "--pixelbounds", bounds,
            "--outfile", str(outfile),
            "--quiet",
        ],
        cwd=scene.parent,
        check=True,
        capture_output=True,
        text=True,
    )
    return exr.read_pfm(outfile)


@pytest.mark.pbrt
def test_tile_matches_reference_crop(tmp_path):
    if not SCENE or not Path(SCENE).is_file():
        pytest.skip("set SCENE_PATH to a pbrt scene")
    scene = Path(SCENE)

    # Reference is itself a crop (cheap), tile is a sub-crop of it.
    ref = _render(scene, tmp_path / "ref.pfm", "0,512,0,288")
    tile = _render(scene, tmp_path / "tile.pfm", "128,256,72,144")

    expected = ref[72:144, 128:256]
    assert tile.shape == expected.shape
    equal = np.array_equal(tile, expected)
    if not equal:
        diff = np.abs(tile.astype(np.float64) - expected.astype(np.float64))
        pytest.fail(
            "tile != reference crop: "
            f"max={diff.max():.6g} mean={diff.mean():.6g} "
            f"n_diff={int(np.count_nonzero(diff))}/{diff.size}"
        )


@pytest.mark.pbrt
def test_same_seed_is_reproducible(tmp_path):
    if not SCENE or not Path(SCENE).is_file():
        pytest.skip("set SCENE_PATH to a pbrt scene")
    scene = Path(SCENE)
    first = _render(scene, tmp_path / "a.pfm", "0,128,0,72", spp=4)
    second = _render(scene, tmp_path / "b.pfm", "0,128,0,72", spp=4)
    np.testing.assert_array_equal(first, second)
