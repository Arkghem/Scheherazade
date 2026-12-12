from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from daqs.merge import MergeError, merge
from daqs.run_local import main
from daqs.spec import enumerate_tasks, load_spec, spec_from_dict
from daqs.state import LocalStore


def sequence_spec(make_spec, name="seq", **overrides):
    data = dict(
        scene=str(Path("/tmp") / "frame{frame:02d}.pbrt"),
        frames={"start": 1, "end": 3},
    )
    data.update(overrides)
    path = make_spec(name, **data)
    return load_spec(path)


def test_sequence_enumeration_is_frame_major_within_round(make_spec):
    spec = sequence_spec(make_spec, sampling={"spp_chunk": 4, "chunks_per_tile": 2})
    tasks = list(enumerate_tasks(spec))
    assert len(tasks) == 3 * 4 * 2
    assert [t.frame for t in tasks[:4]] == [1, 1, 1, 1]
    assert [t.frame for t in tasks[4:8]] == [2, 2, 2, 2]
    assert {t.chunk for t in tasks[:12]} == {0}
    assert len({t.key for t in tasks}) == len(tasks)


def test_scene_pattern_resolves_per_frame(make_spec):
    spec = sequence_spec(make_spec)
    assert str(spec.scene_for_frame(2)) == "/tmp/frame02.pbrt"
    assert list(spec.frame_numbers) == [1, 2, 3]


def test_merge_requires_frame_for_sequence(make_spec, write_chunk):
    spec = sequence_spec(make_spec, sampling={"spp_chunk": 4, "chunks_per_tile": 1})
    store = LocalStore(spec.state_root_path())
    for task in enumerate_tasks(spec):
        write_chunk(store, spec, task, 1.0)
    with pytest.raises(MergeError, match="frame"):
        merge(spec, store)
    frame2 = merge(spec, store, frame=2)
    assert frame2.frame == 2
    assert frame2.chunks == 4
    assert frame2.spp == 4


def test_run_local_renders_and_merges_every_frame(make_spec):
    spec_path = make_spec(
        "seqrun",
        scene="/tmp/frame{frame:02d}.pbrt",
        frames={"start": 1, "end": 3},
        sampling={"spp_chunk": 4, "chunks_per_tile": 2},
        backend_options={"delay_ms": 1},
    )
    assert main(["--spec", str(spec_path), "--quiet"]) == 0
    spec = load_spec(spec_path)
    finals = sorted((Path(spec.out) / "final").glob("f*/merged_*.pfm"))
    assert len(finals) == 3
    assert [p.parent.name for p in finals] == ["f0001", "f0002", "f0003"]
    for frame in (1, 2, 3):
        assert merge(spec, LocalStore(spec.state_root_path()), frame=frame).spp == 8


def test_sequence_scene_pattern_is_required(make_spec):
    with pytest.raises(Exception):
        spec_from_dict(
            {
                "name": "bad",
                "backend": "fake",
                "out": "/tmp/bad",
                "resolution": [32, 24],
                "tile": {"w": 32, "h": 24, "halo": 0},
                "sampling": {"spp_chunk": 4, "chunks_per_tile": 1},
                "frames": {"start": 1, "end": 2},
                "scene": "no_frame_placeholder.pbrt",
            }
        )
