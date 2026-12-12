"""Render backends.

``fake`` produces a deterministic analytic image plus seeded noise, so the
whole protocol (commit, kill, resume, merge, incremental quality) can be
tested on a laptop with no pbrt and no GPU.

``pbrt`` shells out once per chunk:

    pbrt scene.pbrt --spp N --seed S --pixelbounds x0,x1,y0,y1 \
         --outfile chunk.pfm --nthreads 1 --quiet

``--pixelbounds`` takes integer pixel coordinates in the same
``x0,x1,y0,y1`` order as ``--cropwindow`` and, unlike it, has no ceil()
rounding.  The scene cwd matters: pbrt resolves textures relative to the
process working directory.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import numpy as np

from . import exr
from .spec import Spec, Task


class BackendError(RuntimeError):
    """A chunk could not be rendered."""


@dataclass
class RenderResult:
    data: bytes          # PFM bytes, exactly as committed
    width: int
    height: int
    wall_ms: int
    backend: str


class Backend(Protocol):
    def render(self, task: Task) -> RenderResult: ...

    def close(self) -> None: ...


def _rng_seed(task: Task) -> int:
    """Decouple tiles within a chunk while staying deterministic."""
    mixed = (
        task.seed * 1_000_003
        + task.tile.ty * 1_009
        + task.tile.tx * 97
        + task.chunk
    )
    return mixed & 0xFFFFFFFF


def _fake_truth(spec: Spec, task: Task) -> np.ndarray:
    """Analytic, resolution-global image: tiles agree on overlap by construction."""
    ys = np.arange(task.y0, task.y0 + task.h, dtype=np.float64)
    xs = np.arange(task.x0, task.x0 + task.w, dtype=np.float64)
    grid_x, grid_y = np.meshgrid(xs, ys)

    cx, cy = 0.5 * spec.width, 0.5 * spec.height
    sigma = 0.28 * min(spec.width, spec.height)
    glow = np.exp(-(((grid_x - cx) ** 2 + (grid_y - cy) ** 2) / (2 * sigma**2)))

    base = (
        0.55
        + 0.18 * np.sin(grid_x / 37.0) * np.cos(grid_y / 29.0)
        + 0.45 * glow
    )
    red = base
    green = 0.82 * base + 0.06 * np.sin(grid_x / 11.0)
    blue = 0.68 * base + 0.10 * np.cos(grid_y / 9.0)
    return np.stack([red, green, blue], axis=-1)


class FakeBackend:
    def __init__(self, spec: Spec) -> None:
        self.spec = spec
        self.delay_s = float(spec.backend_options.get("delay_ms", 0)) / 1000.0

    def render(self, task: Task) -> RenderResult:
        started = time.perf_counter()
        if self.delay_s > 0:
            time.sleep(self.delay_s)

        image = _fake_truth(self.spec, task)
        rng = np.random.default_rng(_rng_seed(task))
        noise = rng.normal(0.0, 0.5, image.shape) / np.sqrt(task.spp)
        image = np.clip(image + noise, 0.0, None).astype(np.float32)

        data = exr.write_pfm_bytes(image)
        wall_ms = int((time.perf_counter() - started) * 1000)
        return RenderResult(data=data, width=task.w, height=task.h,
                            wall_ms=wall_ms, backend="fake")

    def close(self) -> None:
        pass


class PbrtBackend:
    def __init__(self, spec: Spec) -> None:
        self.spec = spec
        resolved = shutil.which(spec.binary)
        if resolved is None and not Path(spec.binary).exists():
            raise BackendError(
                f"pbrt binary not found: {spec.binary!r} (set render.binary)"
            )
        self.binary = resolved or spec.binary
        self._scratch = tempfile.TemporaryDirectory(prefix="scheherazade-")

    def render(self, task: Task) -> RenderResult:
        started = time.perf_counter()
        scene = self.spec.resolve_scene(task.frame)
        if not scene.is_file():
            raise BackendError(f"scene not found for frame {task.frame}: {scene}")
        cwd = scene.parent
        x0, y0, x1, y1 = task.bounds

        fd, tmp_name = tempfile.mkstemp(
            suffix=".pfm", dir=self._scratch.name
        )
        os.close(fd)
        tmp = Path(tmp_name)

        cmd = [
            self.binary,
            str(scene),
            "--spp", str(task.spp),
            "--seed", str(task.seed),
            "--pixelbounds", f"{x0},{x1},{y0},{y1}",
            "--outfile", str(tmp),
            "--nthreads", str(self.spec.nthreads),
            "--quiet",
            *self.spec.extra_args,
        ]
        try:
            completed = subprocess.run(
                cmd,
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=self.spec.timeout_s,
            )
        except subprocess.TimeoutExpired as exc:
            tmp.unlink(missing_ok=True)
            raise BackendError(
                f"pbrt timed out after {self.spec.timeout_s}s on {task.key}"
            ) from exc

        if completed.returncode != 0:
            stderr = (completed.stderr or "").strip().splitlines()
            tail = "\n".join(stderr[-8:])
            tmp.unlink(missing_ok=True)
            raise BackendError(
                f"pbrt exited {completed.returncode} on {task.key}: {tail}"
            )

        try:
            data = tmp.read_bytes()
        finally:
            tmp.unlink(missing_ok=True)

        width, height = exr.pfm_size(data)
        if (width, height) != (task.w, task.h):
            raise BackendError(
                f"pbrt wrote {width}x{height} for {task.key}, "
                f"expected {task.w}x{task.h}"
            )

        wall_ms = int((time.perf_counter() - started) * 1000)
        return RenderResult(data=data, width=width, height=height,
                            wall_ms=wall_ms, backend="pbrt")

    def close(self) -> None:
        self._scratch.cleanup()


def make_backend(spec: Spec) -> Backend:
    if spec.backend == "fake":
        return FakeBackend(spec)
    if spec.backend == "pbrt":
        return PbrtBackend(spec)
    raise BackendError(f"unknown backend {spec.backend!r}")


def chunk_meta(spec: Spec, task: Task, result: RenderResult) -> dict:
    """The sidecar JSON.  Written last; its existence is the commit marker."""
    return {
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
        "wall_ms": result.wall_ms,
        "backend": result.backend,
        "spec_hash": spec.hash,
        "image": "s%05d.pfm" % task.chunk,
        "committed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


def encode_meta(meta: dict) -> bytes:
    return (json.dumps(meta, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
