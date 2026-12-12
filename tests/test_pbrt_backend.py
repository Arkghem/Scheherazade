from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import numpy as np
import pytest

from daqs.backends import BackendError, PbrtBackend
from daqs.spec import enumerate_tasks, spec_from_dict

STUB = '''#!{python}
import json, os, sys, time
import numpy as np

args = sys.argv[1:]
scene = args[0]

def opt(name):
    return args[args.index(name) + 1]

if os.environ.get("STUB_FAIL"):
    sys.exit(2)
time.sleep(float(os.environ.get("STUB_SLEEP", "0")))

if os.getcwd() != os.path.dirname(os.path.abspath(scene)):
    sys.exit(9)

x0, x1, y0, y1 = map(int, opt("--pixelbounds").split(","))
spp, seed = int(opt("--spp")), int(opt("--seed"))
w, h = x1 - x0, y1 - y0
if os.environ.get("STUB_SHRINK"):
    w -= 1

log = os.environ.get("STUB_LOG")
if log:
    with open(log, "a") as f:
        f.write(json.dumps({{"scene": scene, "bounds": [x0, x1, y0, y1],
                             "spp": spp, "seed": seed, "cwd": os.getcwd()}}) + "\\n")

img = np.full((h, w, 3), 0.25, dtype=np.float32)
out = opt("--outfile")
with open(out, "wb") as f:
    f.write(b"PF\\n%d %d\\n-1.000000\\n" % (w, h))
    f.write(np.ascontiguousarray(img[::-1], dtype="<f4").tobytes())
'''


@pytest.fixture
def stub_pbrt(tmp_path, monkeypatch):
    path = tmp_path / "pbrt"
    path.write_text(STUB.format(python=sys.executable), encoding="utf-8")
    path.chmod(0o755)
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("STUB_LOG", str(log))
    return path, log


def make_spec(tmp_path, binary, **overrides):
    scene = tmp_path / "scene" / "book.pbrt"
    scene.parent.mkdir(parents=True, exist_ok=True)
    scene.write_text("# empty scene\n", encoding="utf-8")
    data = {
        "name": "stub",
        "backend": "pbrt",
        "out": str(tmp_path / "run"),
        "resolution": [64, 48],
        "tile": {"w": 32, "h": 24, "halo": 2},
        "sampling": {"spp_chunk": 8, "chunks_per_tile": 2, "seed_base": 3, "seed_stride": 100},
        "scene": str(scene),
        "render": {"binary": str(binary), "nthreads": 2, "timeout_s": 5},
        "workers": 1,
    }
    for key, value in overrides.items():
        if isinstance(value, dict):
            data.setdefault(key, {}).update(value)
        else:
            data[key] = value
    return spec_from_dict(data)


def test_command_line_and_cwd(tmp_path, stub_pbrt):
    binary, log = stub_pbrt
    spec = make_spec(tmp_path, binary)
    task = next(iter(enumerate_tasks(spec)))
    result = PbrtBackend(spec).render(task)

    assert (result.width, result.height) == (task.w, task.h)
    assert result.backend == "pbrt"
    assert result.wall_ms >= 0
    call = json.loads(log.read_text())
    # pbrt takes x0,x1,y0,y1 (max exclusive), not x0,y0,x1,y1
    assert call["bounds"] == [
        task.x0, task.x0 + task.w, task.y0, task.y0 + task.h
    ]
    assert call["spp"] == 8
    assert call["seed"] == 3
    assert Path(call["cwd"]) == spec.resolve_scene().parent


def test_nonzero_exit_is_an_error(tmp_path, stub_pbrt, monkeypatch):
    binary, _ = stub_pbrt
    monkeypatch.setenv("STUB_FAIL", "1")
    spec = make_spec(tmp_path, binary)
    task = next(iter(enumerate_tasks(spec)))
    with pytest.raises(BackendError, match="exited 2"):
        PbrtBackend(spec).render(task)


def test_wrong_size_is_an_error(tmp_path, stub_pbrt, monkeypatch):
    binary, _ = stub_pbrt
    monkeypatch.setenv("STUB_SHRINK", "1")
    spec = make_spec(tmp_path, binary)
    task = next(iter(enumerate_tasks(spec)))
    with pytest.raises(BackendError, match="expected"):
        PbrtBackend(spec).render(task)


def test_timeout_is_an_error(tmp_path, stub_pbrt, monkeypatch):
    binary, _ = stub_pbrt
    monkeypatch.setenv("STUB_SLEEP", "2")
    spec = make_spec(tmp_path, binary, render={"binary": str(binary), "timeout_s": 0.2})
    task = next(iter(enumerate_tasks(spec)))
    with pytest.raises(BackendError, match="timed out"):
        PbrtBackend(spec).render(task)


def test_missing_scene_is_rejected(tmp_path, stub_pbrt):
    binary, _ = stub_pbrt
    spec = make_spec(tmp_path, binary)
    (tmp_path / "scene" / "book.pbrt").unlink()
    task = next(iter(enumerate_tasks(spec)))
    with pytest.raises(BackendError, match="scene not found"):
        PbrtBackend(spec).render(task)
