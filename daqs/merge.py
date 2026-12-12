"""Merging, coverage, and incremental quality snapshots.

The merge is a weighted mean over every committed chunk::

    out = sum(spp_i * image_i) / sum(spp_i)

Halo regions are *not* cropped: overlapping pixels simply receive more
samples, and the weight sum normalizes them automatically.  Accumulation is
float64 and happens in one deterministic order (chunk-major, then tile), so
two identical runs produce byte-identical output.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import exr
from .paths import write_json
from .spec import Spec


CHUNK_KEY_RE = re.compile(r"^f\d{4}/t\d{3}_\d{3}/s\d{5}\.json$")


class MergeError(RuntimeError):
    """State is incomplete, inconsistent, or corrupt."""


@dataclass
class ChunkRecord:
    key: str
    meta_key: str
    image_key: str
    chunk: int
    tx: int
    ty: int
    spp: int
    x0: int
    y0: int
    w: int
    h: int
    meta: dict


@dataclass
class MergeResult:
    image: np.ndarray
    weight: np.ndarray
    chunks: int
    spp: int
    coverage: dict
    tile_count: int
    session_count: int = 1
    frame: int | None = None


def load_records(
    spec: Spec, store, upto_chunk: int | None = None, frame: int | None = None
) -> list[ChunkRecord]:
    records: list[ChunkRecord] = []
    for key in store.list(""):
        if not CHUNK_KEY_RE.match(key):
            continue
        raw = store.get(key)
        if raw is None:
            continue
        try:
            meta = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise MergeError(f"{key}: corrupt chunk metadata: {exc}") from exc

        if meta.get("spec_hash") != spec.hash:
            raise MergeError(
                f"{key}: spec hash {meta.get('spec_hash')!r} does not match "
                f"{spec.hash!r}; refusing to mix chunks from different specs"
            )
        meta_frame = int(meta.get("frame"))
        if meta_frame not in spec.frame_numbers:
            raise MergeError(
                f"{key}: frame {meta_frame} is not part of this spec "
                f"({spec.frame_numbers[:3]}...)"
            )
        if frame is not None and meta_frame != frame:
            continue

        chunk = int(meta["chunk"])
        if upto_chunk is not None and chunk >= upto_chunk:
            continue

        x0, y0 = int(meta["x0"]), int(meta["y0"])
        w, h = int(meta["w"]), int(meta["h"])
        if w <= 0 or h <= 0:
            raise MergeError(f"{key}: bad chunk size {w}x{h}")
        if x0 < 0 or y0 < 0 or x0 + w > spec.width or y0 + h > spec.height:
            raise MergeError(f"{key}: chunk bounds exceed the image")

        records.append(
            ChunkRecord(
                key=key,
                meta_key=key,
                image_key=key[:-5] + ".pfm",
                chunk=chunk,
                tx=int(meta["tile"][0]),
                ty=int(meta["tile"][1]),
                spp=int(meta["spp"]),
                x0=x0,
                y0=y0,
                w=w,
                h=h,
                meta=meta,
            )
        )

    if not records:
        raise MergeError("no committed chunks found")
    records.sort(key=lambda r: (r.chunk, r.ty, r.tx))
    return records


class Accumulator:
    def __init__(self, width: int, height: int) -> None:
        self.total = np.zeros((height, width, 3), dtype=np.float64)
        self.weight = np.zeros((height, width), dtype=np.float64)
        self.chunks = 0

    def add(self, image: np.ndarray, spp: int, x0: int, y0: int) -> None:
        h, w = image.shape[:2]
        self.total[y0 : y0 + h, x0 : x0 + w] += image.astype(np.float64) * spp
        self.weight[y0 : y0 + h, x0 : x0 + w] += spp
        self.chunks += 1

    def image(self) -> np.ndarray:
        safe = np.where(self.weight > 0, self.weight, 1.0)
        return (self.total / safe[..., None]).astype(np.float32)

    def coverage(self, expected_spp: int) -> dict:
        holes = int(np.count_nonzero(self.weight == 0))
        positive = self.weight[self.weight > 0]
        return {
            "pixels": int(self.weight.size),
            "covered": int(self.weight.size - holes),
            "covered_fraction": float(1.0 - holes / self.weight.size),
            "holes": holes,
            "min_weight": float(positive.min()) if positive.size else 0.0,
            "max_weight": float(positive.max()) if positive.size else 0.0,
            "mean_weight": float(positive.mean()) if positive.size else 0.0,
            "expected_weight": int(expected_spp),
        }


def _decode(record: ChunkRecord, store) -> np.ndarray:
    data = store.get(record.image_key)
    if data is None:
        raise MergeError(f"{record.image_key}: image missing but JSON exists")
    try:
        image = exr.read_pfm_bytes(data)
    except exr.PfmError as exc:
        raise MergeError(f"{record.image_key}: {exc}") from exc
    if image.shape[:2] != (record.h, record.w):
        raise MergeError(
            f"{record.image_key}: image is {image.shape[1]}x{image.shape[0]}, "
            f"metadata says {record.w}x{record.h}"
        )
    if image.shape[2] != 3:
        raise MergeError(f"{record.image_key}: expected 3 channels")
    return image


def _compat_signature(spec: Spec) -> tuple:
    """Everything that must match for two sessions to be addable.

    ``name``, ``seed_base``/``seed_stride``, ``out`` and the state location are
    deliberately excluded: independent render sessions differ exactly there.
    """
    return (
        spec.frame,
        spec.width,
        spec.height,
        spec.tile_w,
        spec.tile_h,
        spec.halo,
        spec.spp_chunk,
        spec.chunks_per_tile,
        spec.scene,
        spec.backend,
        spec.binary,
        spec.extra_args,
        spec.frame_numbers,
    )


def check_compatible(specs: list[Spec]) -> None:
    if not specs:
        raise MergeError("no sessions to merge")
    first = _compat_signature(specs[0])
    for spec in specs[1:]:
        if _compat_signature(spec) != first:
            raise MergeError(
                "sessions are not addable: they differ in scene/resolution/tile/"
                "sampling/backend, only the seed may differ"
            )


def merge_many(
    sessions: list[tuple[Spec, object]],
    upto_chunk: int | None = None,
    require_complete: bool = False,
    frame: int | None = None,
) -> MergeResult:
    """Merge independent sessions of the same frame.

    Each session must use the same scene, resolution, tile grid, halo and
    samples-per-chunk; only the seed (and output location) may differ.  This is
    what makes "render several partial attempts, add them up" legal.
    """
    if not sessions:
        raise MergeError("no sessions to merge")
    check_compatible([spec for spec, _store in sessions])
    if upto_chunk is not None and len(sessions) != 1:
        raise MergeError("upto_chunk is only supported for a single session")
    if frame is None and any(spec.frame_count > 1 for spec, _store in sessions):
        raise MergeError("multi-frame spec: pass frame=... to merge one frame")

    # Deterministic accumulation order, independent of caller order.
    ordered = sorted(sessions, key=lambda item: (item[0].seed_base, item[0].name, item[0].hash))

    accum: Accumulator | None = None
    chunks = 0
    for spec, store in ordered:
        records = load_records(spec, store, upto_chunk=upto_chunk, frame=frame)
        per_frame = spec.tile_count * (
            spec.chunks_per_tile if upto_chunk is None else upto_chunk
        )
        expected = per_frame
        if require_complete and len(records) != expected:
            raise MergeError(
                f"session {spec.name}: {len(records)} chunks committed, "
                f"expected {expected}"
            )
        if accum is None:
            accum = Accumulator(spec.width, spec.height)
        for record in records:
            accum.add(_decode(record, store), record.spp, record.x0, record.y0)
        chunks += len(records)

    assert accum is not None
    positive = accum.weight[accum.weight > 0]
    spp = int(round(float(positive.min()))) if positive.size else 0
    return MergeResult(
        image=accum.image(),
        weight=accum.weight,
        chunks=chunks,
        spp=spp,
        coverage=accum.coverage(spp),
        tile_count=ordered[0][0].tile_count,
        session_count=len(ordered),
        frame=frame if frame is not None else ordered[0][0].frame,
    )


def merge(
    spec: Spec,
    store,
    upto_chunk: int | None = None,
    require_complete: bool = False,
    frame: int | None = None,
) -> MergeResult:
    if frame is None:
        if spec.frame_count != 1:
            raise MergeError("multi-frame spec: pass frame=... to merge one frame")
        frame = spec.frame_numbers[0]
    return merge_many(
        [(spec, store)],
        upto_chunk=upto_chunk,
        require_complete=require_complete,
        frame=frame,
    )


def write_outputs(
    spec: Spec,
    result: MergeResult,
    out_dir: str | Path,
    prefix: str = "merged",
    exposure: float | None = None,
    write_png: bool = True,
    write_exr: bool = True,
) -> dict:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    name = f"{prefix}_spp{result.spp:04d}_c{result.chunks:05d}"

    pfm_path = out_dir / f"{name}.pfm"
    pfm_path.write_bytes(exr.write_pfm_bytes(result.image))

    paths = {"pfm": str(pfm_path), "name": name}
    used_exposure = exposure
    if write_png:
        png_path = out_dir / f"{name}.png"
        used_exposure = exr.save_png(png_path, result.image, exposure=exposure)
        paths["png"] = str(png_path)
        paths["exposure"] = used_exposure
    if write_exr:
        exr_path = out_dir / f"{name}.exr"
        if exr.save_exr(exr_path, result.image):
            paths["exr"] = str(exr_path)

    cov_path = out_dir / "coverage.json"
    write_json(
        cov_path,
        {
            "spec": spec.name,
            "spec_hash": spec.hash,
            "chunks": result.chunks,
            "sessions": result.session_count,
            "frame": result.frame,
            "tiles": result.tile_count,
            "spp": result.spp,
            "coverage": result.coverage,
            "sha256": hashlib.sha256(pfm_path.read_bytes()).hexdigest(),
        },
    )
    paths["coverage"] = str(cov_path)
    return paths


def snapshot_levels(chunks_per_tile: int, count: int) -> list[int]:
    """Round counts at which to snapshot, evenly spread and unique."""
    if count <= 0 or chunks_per_tile <= 0:
        return []
    levels = {
        max(1, min(chunks_per_tile, int(round(chunks_per_tile * i / count))))
        for i in range(1, count + 1)
    }
    return sorted(levels)


def merge_incremental(
    spec: Spec,
    store,
    out_dir: str | Path,
    levels: list[int],
    exposure: float | None = None,
) -> list[dict]:
    """Write a PNG after each requested chunk round, plus error vs. final."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    records = load_records(spec, store)

    reference = merge(spec, store)
    if exposure is None:
        exposure = exr.suggest_exposure(reference.image)

    by_chunk: dict[int, list[ChunkRecord]] = {}
    for record in records:
        by_chunk.setdefault(record.chunk, []).append(record)

    accum = Accumulator(spec.width, spec.height)
    rows: list[dict] = []
    levels = sorted(set(levels))
    level_index = 0
    for chunk in sorted(by_chunk):
        group = by_chunk[chunk]
        for record in group:
            accum.add(_decode(record, store), record.spp, record.x0, record.y0)
        rounds = chunk + 1
        # Only snapshot on a *complete* round; a partially committed round
        # would be labeled with a sample count it does not have everywhere.
        if len(group) != spec.tile_count:
            continue
        while level_index < len(levels) and levels[level_index] < rounds:
            level_index += 1
        if level_index < len(levels) and levels[level_index] == rounds:
            image = accum.image()
            spp = rounds * spec.spp_chunk
            path = out_dir / f"spp{spp:04d}_c{accum.chunks:05d}.png"
            exr.save_png(path, image, exposure=exposure)
            rows.append(
                {
                    "rounds": rounds,
                    "spp": spp,
                    "chunks": accum.chunks,
                    "png": str(path),
                    "rmse": exr.rmse(image, reference.image),
                    "psnr": exr.psnr(image, reference.image),
                }
            )
            level_index += 1

    return rows
