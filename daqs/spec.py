"""Render specs: load, validate, hash, and enumerate tasks.

A spec is the single source of truth for *what work exists*.  Everything
downstream is derived from it deterministically: the tile grid, the task
keys, the seed of every chunk.  Same spec -> same task set, always.

The spec also fixes the *content* hash that guards against mixing chunks
from two different configurations in one run directory.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator


class SpecError(ValueError):
    """Malformed or internally inconsistent render spec."""


@dataclass(frozen=True)
class Tile:
    tx: int
    ty: int
    x0: int
    y0: int
    w: int
    h: int

    @property
    def name(self) -> str:
        return f"t{self.tx:03d}_{self.ty:03d}"

    @property
    def x1(self) -> int:
        return self.x0 + self.w

    @property
    def y1(self) -> int:
        return self.y0 + self.h

    @property
    def bounds(self) -> tuple[int, int, int, int]:
        return (self.x0, self.y0, self.x1, self.y1)


@dataclass(frozen=True)
class Task:
    """One chunk of one tile: the unit of work, commit, and recovery."""

    frame: int
    tile: Tile
    chunk: int
    seed: int
    spp: int
    halo: int
    x0: int
    y0: int
    w: int
    h: int

    @property
    def key(self) -> str:
        return f"f{self.frame:04d}/{self.tile.name}/s{self.chunk:05d}"

    @property
    def image_key(self) -> str:
        return self.key + ".pfm"

    @property
    def meta_key(self) -> str:
        return self.key + ".json"

    @property
    def bounds(self) -> tuple[int, int, int, int]:
        """Render bounds, halo included, clamped to the image."""
        return (self.x0, self.y0, self.x0 + self.w, self.y0 + self.h)

    def describe(self) -> str:
        return f"{self.key} seed={self.seed} spp={self.spp} bounds={self.bounds}"


def _section(data: dict[str, Any], key: str) -> dict[str, Any]:
    value = data.get(key, {})
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise SpecError(f'"{key}" must be an object, got {type(value).__name__}')
    return value


def _positive_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SpecError(f'"{name}" must be an integer, got {value!r}')
    if value <= 0:
        raise SpecError(f'"{name}" must be positive, got {value}')
    return value


def _non_negative_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SpecError(f'"{name}" must be an integer, got {value!r}')
    if value < 0:
        raise SpecError(f'"{name}" must be >= 0, got {value}')
    return value


@dataclass(frozen=True)
class Spec:
    name: str
    backend: str
    out: str
    resolution: tuple[int, int]
    tile_w: int
    tile_h: int
    halo: int
    spp_chunk: int
    chunks_per_tile: int
    seed_base: int
    seed_stride: int
    workers: int
    frame: int
    frames: tuple[int, ...]
    scene: str | None
    scene_pattern: str | None
    scene_root: str | None
    binary: str
    nthreads: int
    timeout_s: float
    extra_args: tuple[str, ...]
    state_kind: str
    state_root: str | None
    s3_bucket: str | None
    s3_prefix: str | None
    backend_options: dict[str, Any]
    warnings: tuple[str, ...]
    raw: dict[str, Any]

    # ---- derived -----------------------------------------------------
    @property
    def width(self) -> int:
        return self.resolution[0]

    @property
    def height(self) -> int:
        return self.resolution[1]

    @property
    def spp_total(self) -> int:
        return self.spp_chunk * self.chunks_per_tile

    @property
    def tiles(self) -> list[Tile]:
        return tiles_for(self.resolution, self.tile_w, self.tile_h)

    @property
    def tile_count(self) -> int:
        return len(self.tiles)

    @property
    def frame_numbers(self) -> tuple[int, ...]:
        return self.frames or (self.frame,)

    @property
    def frame_count(self) -> int:
        return len(self.frame_numbers)

    @property
    def task_count(self) -> int:
        return self.tile_count * self.chunks_per_tile * self.frame_count

    @property
    def content_hash(self) -> str:
        payload = json.dumps(self._content(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @property
    def hash(self) -> str:
        """Short content hash used in state files and manifests."""
        return self.content_hash[:16]

    def _content(self) -> dict[str, Any]:
        # Only things that change pixel values (or the task grid) belong
        # here.  Worker counts, timeouts and paths do not.
        return {
            "name": self.name,
            "backend": self.backend,
            "frame": self.frame,
            "frames": list(self.frames),
            "scene_pattern": self.scene_pattern,
            "resolution": list(self.resolution),
            "tile": {"w": self.tile_w, "h": self.tile_h, "halo": self.halo},
            "sampling": {
                "spp_chunk": self.spp_chunk,
                "chunks_per_tile": self.chunks_per_tile,
                "seed_base": self.seed_base,
                "seed_stride": self.seed_stride,
            },
            "scene": self.scene,
            "render": {"extra_args": list(self.extra_args)},
        }

    # ---- paths -------------------------------------------------------
    def resolve_scene(self, frame: int | None = None) -> Path:
        pattern = self.scene_pattern or self.scene
        if not pattern:
            raise SpecError("spec has no scene path")
        target = pattern
        if "{frame" in pattern:
            target = pattern.format(frame=self.frame if frame is None else frame)
        path = Path(target)
        if path.is_absolute():
            return path
        root = self.scene_root or os.environ.get("SCENE_ROOT")
        if not root:
            raise SpecError(
                f"scene path {self.scene!r} is relative but SCENE_ROOT is not set"
            )
        return Path(root) / path

    def scene_for_frame(self, frame: int) -> Path:
        return self.resolve_scene(frame)

    def state_root_path(self) -> Path:
        if self.state_kind == "local":
            return Path(self.state_root or (Path(self.out) / "state"))
        raise SpecError("state root is not a local path (state store is S3)")

    def summary(self) -> str:
        return (
            f"{self.name}: {self.width}x{self.height}, "
            f"{self.frame_count} frames x {self.tile_count} tiles x "
            f"{self.chunks_per_tile} chunks = {self.task_count} tasks, "
            f"{self.spp_total} spp total"
        )


def tiles_for(
    resolution: tuple[int, int], tile_w: int, tile_h: int
) -> list[Tile]:
    """Cover ``resolution`` with a row-major grid; edge tiles may be smaller."""
    width, height = resolution
    cols = math.ceil(width / tile_w)
    rows = math.ceil(height / tile_h)
    tiles: list[Tile] = []
    for ty in range(rows):
        for tx in range(cols):
            x0 = tx * tile_w
            y0 = ty * tile_h
            w = min(tile_w, width - x0)
            h = min(tile_h, height - y0)
            tiles.append(Tile(tx=tx, ty=ty, x0=x0, y0=y0, w=w, h=h))
    return tiles


def render_bounds(
    tile: Tile, halo: int, resolution: tuple[int, int]
) -> tuple[int, int, int, int]:
    """``(x0, y0, w, h)`` of a tile's render region, halo included, clamped."""
    width, height = resolution
    x0 = max(0, tile.x0 - halo)
    y0 = max(0, tile.y0 - halo)
    x1 = min(width, tile.x1 + halo)
    y1 = min(height, tile.y1 + halo)
    return (x0, y0, x1 - x0, y1 - y0)


def spec_from_dict(data: dict[str, Any]) -> Spec:
    if not isinstance(data, dict):
        raise SpecError("spec must be a JSON object")

    warnings: list[str] = []

    name = str(data.get("name") or "unnamed")
    backend = str(data.get("backend") or "pbrt")
    if backend not in ("pbrt", "fake"):
        raise SpecError(f'unknown backend {backend!r} (expected "pbrt" or "fake")')

    out = data.get("out")
    if not out or not isinstance(out, str):
        raise SpecError('"out" is required and must be a string')

    resolution = data.get("resolution")
    if (
        not isinstance(resolution, (list, tuple))
        or len(resolution) != 2
        or not all(isinstance(v, int) and not isinstance(v, bool) for v in resolution)
    ):
        raise SpecError('"resolution" must be [width, height] with integers')
    width, height = int(resolution[0]), int(resolution[1])
    if width <= 0 or height <= 0:
        raise SpecError(f"resolution must be positive, got {width}x{height}")

    tile = _section(data, "tile")
    tile_w = _positive_int(tile.get("w", width), "tile.w")
    tile_h = _positive_int(tile.get("h", height), "tile.h")
    halo = _non_negative_int(tile.get("halo", 0), "tile.halo")

    sampling = _section(data, "sampling")
    spp_chunk = _positive_int(sampling.get("spp_chunk", 16), "sampling.spp_chunk")
    chunks_per_tile = _positive_int(
        sampling.get("chunks_per_tile", 1), "sampling.chunks_per_tile"
    )
    seed_base = int(sampling.get("seed_base", 1))
    seed_stride = _positive_int(
        sampling.get("seed_stride", 1000), "sampling.seed_stride"
    )

    frame = _positive_int(data.get("frame", 1), "frame")

    frames_raw = data.get("frames")
    frames: tuple[int, ...] = ()
    if frames_raw is None:
        frames = ()
    elif isinstance(frames_raw, (list, tuple)):
        if not all(
            isinstance(f, int) and not isinstance(f, bool) and f >= 0
            for f in frames_raw
        ):
            raise SpecError('"frames" list must contain non-negative integers')
        frames = tuple(sorted(set(int(f) for f in frames_raw)))
    elif isinstance(frames_raw, dict):
        start = _non_negative_int(frames_raw.get("start", 0), "frames.start")
        end = _non_negative_int(frames_raw.get("end", start), "frames.end")
        step = _positive_int(frames_raw.get("step", 1), "frames.step")
        if end < start:
            raise SpecError('"frames.end" must be >= "frames.start"')
        frames = tuple(range(start, end + 1, step))
    else:
        raise SpecError('"frames" must be a list or {"start","end","step"}')
    if frames and len(frames) < 1:
        raise SpecError('"frames" must not be empty')

    scene_pattern = data.get("scene_pattern")
    if scene_pattern is not None and not isinstance(scene_pattern, str):
        raise SpecError('"scene_pattern" must be a string')

    workers = _positive_int(data.get("workers", 1), "workers")

    scene_raw = data.get("scene")
    scene: str | None = None
    scene_root: str | None = None
    if isinstance(scene_raw, str):
        scene = scene_raw
    elif isinstance(scene_raw, dict):
        scene = scene_raw.get("path")
        if scene is not None and not isinstance(scene, str):
            raise SpecError('"scene.path" must be a string')
        if scene_raw.get("root"):
            scene_root = str(scene_raw["root"])
        elif scene_raw.get("root_env"):
            env_name = str(scene_raw["root_env"])
            scene_root = os.environ.get(env_name)
            if scene_root is None and scene:
                warnings.append(
                    f"scene root env var {env_name} is not set; "
                    "absolute scene paths still work"
                )
    elif scene_raw is not None:
        raise SpecError('"scene" must be a string or an object')

    if backend == "pbrt" and not scene and not scene_pattern:
        raise SpecError('backend "pbrt" requires a scene path')
    if frames and "{frame" not in (scene_pattern or scene or ""):
        raise SpecError(
            "multi-frame specs need a scene path containing {frame} "
            "(or an explicit scene_pattern)"
        )

    render = _section(data, "render")
    binary = str(render.get("binary", "pbrt"))
    nthreads = _positive_int(render.get("nthreads", 1), "render.nthreads")
    timeout_s = float(render.get("timeout_s", 900.0))
    if timeout_s <= 0:
        raise SpecError('"render.timeout_s" must be positive')
    extra_args = tuple(str(a) for a in (render.get("extra_args") or []))
    if "--pixelbounds" in extra_args or "--outfile" in extra_args or "--spp" in extra_args:
        raise SpecError(
            "render.extra_args must not override --pixelbounds/--outfile/--spp; "
            "these are owned by the task scheduler"
        )

    state = _section(data, "state")
    state_kind = str(state.get("kind", "local"))
    if state_kind not in ("local", "s3"):
        raise SpecError(f'unknown state kind {state_kind!r} (expected "local" or "s3")')
    state_root = state.get("root")
    s3_bucket = state.get("bucket")
    s3_prefix = state.get("prefix")
    if state_kind == "s3" and not s3_bucket:
        raise SpecError('state kind "s3" requires "bucket"')

    backend_options = data.get("backend_options") or {}
    if not isinstance(backend_options, dict):
        raise SpecError('"backend_options" must be an object')

    # ---- soft checks: expensive surprises, not hard errors -----------
    if width % tile_w or height % tile_h:
        warnings.append(
            f"resolution {width}x{height} is not divisible by tile "
            f"{tile_w}x{tile_h}; edge tiles will be smaller"
        )
    if halo == 0:
        warnings.append(
            "tile.halo is 0; valid only if this pbrt scene/integrator never "
            "splats across pixel boundaries"
        )
    if nthreads > 1 and workers > 1:
        warnings.append(
            f"workers={workers} x nthreads={nthreads} may oversubscribe the CPU"
        )

    return Spec(
        name=name,
        backend=backend,
        out=out,
        resolution=(width, height),
        tile_w=tile_w,
        tile_h=tile_h,
        halo=halo,
        spp_chunk=spp_chunk,
        chunks_per_tile=chunks_per_tile,
        seed_base=seed_base,
        seed_stride=seed_stride,
        workers=workers,
        frame=frame,
        frames=frames,
        scene=scene,
        scene_pattern=scene_pattern,
        scene_root=scene_root,
        binary=binary,
        nthreads=nthreads,
        timeout_s=timeout_s,
        extra_args=extra_args,
        state_kind=state_kind,
        state_root=state_root,
        s3_bucket=s3_bucket,
        s3_prefix=s3_prefix,
        backend_options=dict(backend_options),
        warnings=tuple(warnings),
        raw=dict(data),
    )


def load_spec(path: str | os.PathLike[str]) -> Spec:
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SpecError(f"spec not found: {p}") from exc
    except json.JSONDecodeError as exc:
        raise SpecError(f"{p}: invalid JSON: {exc}") from exc
    return spec_from_dict(data)


def enumerate_tasks(spec: Spec, upto_chunk: int | None = None) -> Iterator[Task]:
    """Yield tasks in **s-major** order.

    Chunk round is the outer loop, tiles the inner one.  This is what makes
    partial delivery useful: after one round every tile has one chunk, so the
    frame is complete (just noisy) instead of a few sharp tiles on black.
    """
    tiles = spec.tiles
    limit = spec.chunks_per_tile if upto_chunk is None else min(upto_chunk, spec.chunks_per_tile)
    for chunk in range(limit):
        seed = spec.seed_base + chunk * spec.seed_stride
        for frame in spec.frame_numbers:
            for tile in tiles:
                x0, y0, w, h = render_bounds(tile, spec.halo, spec.resolution)
                yield Task(
                    frame=frame,
                    tile=tile,
                    chunk=chunk,
                    seed=seed,
                    spp=spec.spp_chunk,
                    halo=spec.halo,
                    x0=x0,
                    y0=y0,
                    w=w,
                    h=h,
                )
