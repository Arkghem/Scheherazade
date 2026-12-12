#!/usr/bin/env python3
"""Three validation experiments on a 100-frame sequence.

The sequence spec uses ``frames: {start: 0, end: 99}`` and a scene pattern;
the instance scheduler then interleaves frames naturally (chunk round is the
outer loop).  Each frame is rendered as full-frame chunks so any partial
result is a complete image.

Tests:
  separable   random kills of a sequence render; contact sheets of completed
              frames at increasing spp.
  additive    32->64->... spp by merging chunks, compared with a 64 spp GT.
  recoverable several sessions killed at random; resume one, merge the others.

Denoising: Intel OIDN is invoked on the merged final frames (and GT contact
sheets) to emulate the usual "low spp + denoise" farm workflow.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from daqs import exr  # noqa: E402
from daqs.merge import MergeError, merge, merge_many  # noqa: E402
from daqs.spec import Spec, spec_from_dict  # noqa: E402
from daqs.state import LocalStore  # noqa: E402


class SequenceExperiment:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.root = Path(args.root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.rng = random.Random(args.seed)
        self.oidn = Path(args.oidn)

    # ---- spec / processes -------------------------------------------
    def make_spec(self, name: str, out: Path, seed: int, chunks: int) -> Spec:
        data = {
            "name": name,
            "backend": "pbrt",
            "out": str(out),
            "resolution": [self.args.width, self.args.height],
            "tile": {"w": self.args.width, "h": self.args.height, "halo": 0},
            "sampling": {
                "spp_chunk": self.args.spp,
                "chunks_per_tile": chunks,
                "seed_base": seed,
                "seed_stride": 1000,
            },
            "scene": self.args.scene_pattern,
            "frames": {"start": 0, "end": self.args.frames - 1},
            "render": {
                "binary": "pbrt",
                "nthreads": self.args.nthreads,
                "timeout_s": 1200,
                "extra_args": ["--gpu"],
            },
            "workers": 1,
            "state": {"kind": "local", "root": str(out / "state")},
        }
        out.mkdir(parents=True, exist_ok=True)
        (out / "spec.json").write_text(json.dumps(data, indent=2) + "\n")
        return spec_from_dict(data)

    def spawn(self, out: Path, machine_id: str) -> subprocess.Popen:
        log_dir = out / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log = (log_dir / f"{machine_id}-{time.time():.0f}.log").open("w")
        proc = subprocess.Popen(
            [
                sys.executable, "-m", "daqs.instance",
                "--spec", str(out / "spec.json"),
                "--ttl", "180",
                "--machine-id", machine_id,
                "--quiet",
            ],
            cwd=REPO_ROOT,
            env=os.environ.copy(),
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        log.close()
        return proc

    @staticmethod
    def kill(proc: subprocess.Popen) -> None:
        if proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
        proc.wait()

    # ---- merging -----------------------------------------------------
    def merge_sequence(
        self, spec: Spec, store, upto_chunk: int | None = None
    ) -> list[tuple[int, object]]:
        results = []
        for frame in spec.frame_numbers:
            try:
                result = merge(spec, store, upto_chunk=upto_chunk, frame=frame)
            except MergeError:
                continue
            results.append((frame, result))
        return results

    def save_sequence(
        self,
        spec: Spec,
        results: list[tuple[int, object]],
        directory: Path,
        denoise: bool = False,
        pngs: bool = True,
    ) -> dict[int, Path]:
        directory.mkdir(parents=True, exist_ok=True)
        out: dict[int, Path] = {}
        for frame, result in results:
            pfm = directory / f"f{frame:04d}.pfm"
            pfm.write_bytes(exr.write_pfm_bytes(result.image))
            src = pfm
            if denoise:
                dn = directory / f"f{frame:04d}_denoised.pfm"
                subprocess.run(
                    [
                        str(self.oidn), "--hdr", str(pfm), "-o", str(dn),
                        "--threads", str(self.args.oidn_threads),
                    ],
                    check=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                src = dn
            if pngs:
                png = directory / f"f{frame:04d}.png"
                exr.save_png(png, exr.read_pfm(src))
                out[frame] = png
        return out

    @staticmethod
    def _label(tile: Image.Image, text: str) -> Image.Image:
        draw = ImageDraw.Draw(tile)
        draw.rectangle([0, 0, tile.width, 18], fill=(0, 0, 0))
        draw.text((4, 3), text, fill=(255, 255, 255))
        return tile

    def contact_sheet(
        self, pngs: dict[int, Path], out: Path, cols: int = 4, width: int = 360
    ) -> None:
        frames = sorted(pngs)
        if not frames:
            return
        picks = frames[:: max(1, len(frames) // 12)][:12]
        tiles = []
        for frame in picks:
            im = Image.open(pngs[frame]).convert("RGB")
            im = im.resize((width, int(width * im.height / im.width)), Image.LANCZOS)
            tiles.append(self._label(im, f"f{frame:04d}"))
        rows = math.ceil(len(tiles) / cols)
        cell_h = max(t.height for t in tiles)
        canvas = Image.new("RGB", (cols * width, rows * cell_h), (0, 0, 0))
        for i, tile in enumerate(tiles):
            canvas.paste(tile, ((i % cols) * width, (i // cols) * cell_h))
        out.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(out)

    # ---- metrics -----------------------------------------------------
    def load_gt(self) -> dict[int, np.ndarray]:
        gt_dir = Path(self.args.gt_dir)
        gts = {}
        for frame in range(self.args.frames):
            path = gt_dir / f"f{frame:04d}.pfm"
            if path.is_file():
                gts[frame] = exr.read_pfm(path).astype(np.float64)
        if not gts:
            raise SystemExit(f"no GT frames in {gt_dir}")
        return gts

    @staticmethod
    def _psnr8(image: np.ndarray, gt: np.ndarray, exposure: float) -> tuple[float, float]:
        a = np.clip(np.round(exr.tonemap(image, exposure=exposure) * 255), 0, 255)
        g = np.clip(np.round(exr.tonemap(gt, exposure=exposure) * 255), 0, 255)
        d = a - g
        mse = float(np.mean(d * d))
        return (float(20 * math.log10(255 / math.sqrt(mse))) if mse > 0 else 999.0,
                float(np.abs(d).mean()))

    def metrics(self, results: list[tuple[int, object]], gts: dict[int, np.ndarray]) -> dict:
        # One exposure per sequence, based on the first GT frame.
        first = gts[min(gts)]
        exposure = exr.suggest_exposure(first)
        psnrs, maes = [], []
        for frame, result in results:
            if frame not in gts:
                continue
            p, mae = self._psnr8(result.image, gts[frame], exposure)
            psnrs.append(p)
            maes.append(mae)
        return {
            "frames": len(psnrs),
            "psnr8_mean": float(np.mean(psnrs)) if psnrs else float("nan"),
            "psnr8_min": float(np.min(psnrs)) if psnrs else float("nan"),
            "psnr8_max": float(np.max(psnrs)) if psnrs else float("nan"),
            "mae8_mean": float(np.mean(maes)) if maes else float("nan"),
            "spp": results[0][1].spp if results else 0,
        }

    # ---- GT render ---------------------------------------------------
    def render_gt(self) -> None:
        out = self.root / "gt"
        if (out / "done").exists():
            print("GT already present")
            return
        spec = self.make_spec("seq_gt", out, seed=self.args.gt_seed, chunks=self.args.gt_chunks)
        store = LocalStore(spec.state_root_path())
        procs = [self.spawn(out, f"gt-{i}") for i in range(self.args.workers)]
        for proc in procs:
            proc.wait()
        results = self.merge_sequence(spec, store)
        missing = len(spec.frame_numbers) - len(results)
        print(f"GT frames={len(results)} missing={missing} spp={results[0][1].spp if results else 0}")
        self.save_sequence(spec, results, out / "frames", denoise=False, pngs=False)
        (out / "done").write_text("ok\n")

    # ---- tests -------------------------------------------------------
    def test_separable(self) -> None:
        print("== sequence: separable ==")
        out = self.root / "1_separable"
        spec = self.make_spec("seq_sep", out, seed=101, chunks=self.args.chunks)
        store = LocalStore(spec.state_root_path())
        procs = [self.spawn(out, f"sep-{i}") for i in range(self.args.workers)]
        rows = []
        for round_no in range(self.args.kills):
            delay = self.rng.uniform(self.args.kill_min, self.args.kill_max)
            time.sleep(delay)
            victim = self.rng.randrange(len(procs))
            self.kill(procs[victim])
            results = self.merge_sequence(spec, store)
            pngs = self.save_sequence(spec, results, out / f"snap{round_no}", denoise=False)
            self.contact_sheet(pngs, out / f"contact_{round_no}.png")
            row = {"round": round_no, "delay": delay, "frames": len(results),
                   "spp": results[0][1].spp if results else 0}
            rows.append(row)
            print(row)
            procs[victim] = self.spawn(out, f"sep-{victim}")
        for proc in procs:
            proc.wait()
        results = self.merge_sequence(spec, store)
        pngs = self.save_sequence(spec, results, out / "final", denoise=True)
        self.contact_sheet(pngs, out / "contact_final.png")
        gt = self.load_gt()
        (out / "metrics.json").write_text(json.dumps(
            {"snapshots": rows, "final": self.metrics(results, gt)}, indent=2) + "\n")
        print("final", self.metrics(results, gt))

    def test_additive(self) -> None:
        print("== sequence: additive ==")
        out = self.root / "2_additive"
        spec = self.make_spec("seq_add", out, seed=101, chunks=self.args.chunks)
        store = LocalStore(spec.state_root_path())
        # Reuse the separable final state if present.
        sep_state = self.root / "1_separable" / "state"
        if sep_state.exists():
            store = LocalStore(sep_state)
            spec = spec_from_dict(json.loads((self.root / "1_separable" / "spec.json").read_text()))
        gt = self.load_gt()
        rows = []
        for k in range(1, self.args.chunks + 1):
            results = self.merge_sequence(spec, store, upto_chunk=k)
            pngs = self.save_sequence(spec, results, out / f"k{k}", denoise=False)
            self.contact_sheet(pngs, out / f"contact_k{k}.png")
            row = self.metrics(results, gt)
            row["chunks"] = k
            rows.append(row)
            print(row)
        (out / "metrics.json").write_text(json.dumps(rows, indent=2) + "\n")

    def test_recoverable(self) -> None:
        print("== sequence: recoverable ==")
        out = self.root / "3_recoverable"
        sessions = []
        for i, seed in enumerate(self.args.session_seeds):
            sdir = out / f"session{i}"
            spec = self.make_spec(f"seq_rec{i}", sdir, seed=seed, chunks=self.args.chunks)
            store = LocalStore(spec.state_root_path())
            results = []
            delay = 0.0
            for _attempt in range(2):
                procs = [self.spawn(sdir, f"rec{i}-{j}") for j in range(self.args.workers)]
                delay = self.rng.uniform(self.args.kill_min, self.args.kill_max)
                time.sleep(delay)
                for proc in procs:
                    self.kill(proc)
                results = self.merge_sequence(spec, store)
                if len(results) >= self.args.frames:
                    break
            pngs = self.save_sequence(spec, results, sdir / "partial", denoise=False)
            self.contact_sheet(pngs, sdir / "contact_partial.png")
            print(f"session {i}: frames={len(results)} spp={results[0][1].spp if results else 0}")
            sessions.append((spec, store, results))

        # Resume session 0 to completion.
        spec0, store0, _ = sessions[0]
        procs = [self.spawn(Path(spec0.out), f"resume-{j}") for j in range(self.args.workers)]
        for proc in procs:
            proc.wait()
        resumed = self.merge_sequence(spec0, store0)
        pngs = self.save_sequence(spec0, resumed, out / "resumed", denoise=True)
        self.contact_sheet(pngs, out / "contact_resumed.png")

        # Merge the other partial sessions per frame.
        partial_specs = [(spec, store) for spec, store, _ in sessions[1:]]
        merged = []
        for frame in spec0.frame_numbers:
            try:
                merged.append((frame, merge_many(partial_specs, frame=frame)))
            except MergeError:
                continue
        pngs = self.save_sequence(spec0, merged, out / "merged_partials", denoise=True)
        self.contact_sheet(pngs, out / "contact_merged_partials.png")

        gt = self.load_gt()
        report = {
            "partials": [
                {"session": i, "frames": len(res),
                 "spp": res[0][1].spp if res else 0,
                 "metrics": self.metrics(res, gt)}
                for i, (_spec, _store, res) in enumerate(sessions)
            ],
            "resumed": self.metrics(resumed, gt),
            "merged_partials": self.metrics(merged, gt),
        }
        (out / "metrics.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps(report, indent=2))

    def run(self, which: str) -> None:
        if which in ("all", "gt"):
            self.render_gt()
        if which in ("all", "separable"):
            self.test_separable()
        if which in ("all", "additive"):
            self.test_additive()
        if which in ("all", "recoverable"):
            self.test_recoverable()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("test", choices=["all", "gt", "separable", "additive", "recoverable"])
    parser.add_argument("--scene-pattern", required=True,
                        help="e.g. /root/scenes_industrial/sportscar/frame{frame:03d}.pbrt")
    parser.add_argument("--root", default="/root/validation_sequence")
    parser.add_argument("--frames", type=int, default=100)
    parser.add_argument("--width", type=int, default=480)
    parser.add_argument("--height", type=int, default=270)
    parser.add_argument("--spp", type=int, default=8)
    parser.add_argument("--chunks", type=int, default=4)
    parser.add_argument("--gt-chunks", type=int, default=8)
    parser.add_argument("--gt-seed", type=int, default=999)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--nthreads", type=int, default=4)
    parser.add_argument("--kills", type=int, default=2)
    parser.add_argument("--kill-min", type=float, default=60.0)
    parser.add_argument("--kill-max", type=float, default=90.0)
    parser.add_argument("--session-seeds", type=int, nargs=3, default=[100001, 200001, 300001])
    parser.add_argument("--oidn", default="/opt/oidn/bin/oidnDenoise")
    parser.add_argument("--oidn-threads", type=int, default=8)
    parser.add_argument("--gt-dir", default=None)
    parser.add_argument("--seed", type=int, default=7)
    args = parser.parse_args(argv)
    if args.gt_dir is None:
        args.gt_dir = str(Path(args.root) / "gt" / "frames")
    SequenceExperiment(args).run(args.test)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
