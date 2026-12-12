#!/usr/bin/env python3
"""Three validation experiments for the render pipeline.

1. ``separable``: tile the 2048x2048 frame, keep killing one worker at random,
   merge what is committed, keep going.  Shows intermediate images and that
   every committed chunk survives.
2. ``additive``: render 8 full-frame chunks at 512 spp, merge 1/2/4/8 of them,
   compare each result with the 4096 spp ground truth.
3. ``recoverable``: four independent sessions (different seed bases) of the
   same frame, each killed at a random point; resume one to completion, and
   merge the partial results of the others.

Run on the GPU box from the repo root, with the GPU pbrt on PATH:

    export PATH=/root/pbrt-v4/build-gpu:$PATH
    python3 scripts/validation_experiments.py all \
        --gt /root/groundtruth/killeroo_2048_spp4096.pfm \
        --root /root/validation --seed 7

Only PNG/JSON/CSV are written; big PFMs stay on the box.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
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
from daqs.merge import MergeError, MergeResult, merge, merge_many  # noqa: E402
from daqs.spec import Spec, spec_from_dict  # noqa: E402
from daqs.state import LocalStore  # noqa: E402

CHUNK_JSON = re.compile(r"^f\d{4}/t\d{3}_\d{3}/s\d{5}\.json$")


class Experiment:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.root = Path(args.root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.width = args.width or args.resolution
        self.height = args.height or args.resolution
        self.scene = Path(args.scene).resolve()
        self.gt = exr.read_pfm(args.gt).astype(np.float64)
        self.exposure = exr.suggest_exposure(self.gt)
        self.rng = random.Random(args.seed)
        self.results: dict[str, list[dict]] = {}

    # ---- specs / processes -------------------------------------------
    def make_spec(
        self,
        name: str,
        out: Path,
        *,
        tile: tuple[int, int],
        halo: int,
        spp_chunk: int,
        chunks: int,
        seed_base: int,
    ) -> Spec:
        state_root = out / "state"
        extra_args = ["--gpu"] if self.args.backend == "pbrt" else []
        data = {
            "name": name,
            "backend": self.args.backend,
            "out": str(out),
            "resolution": [self.width, self.height],
            "tile": {"w": tile[0], "h": tile[1], "halo": halo},
            "sampling": {
                "spp_chunk": spp_chunk,
                "chunks_per_tile": chunks,
                "seed_base": seed_base,
                "seed_stride": 1000,
            },
            "scene": str(self.scene),
            "render": {
                "binary": "pbrt",
                "nthreads": self.args.nthreads,
                "timeout_s": 3600,
                "extra_args": extra_args,
            },
            "workers": 1,
            "state": {"kind": "local", "root": str(state_root)},
        }
        if self.args.backend == "fake":
            data["backend_options"] = {"delay_ms": 50}
        out.mkdir(parents=True, exist_ok=True)
        (out / "spec.json").write_text(json.dumps(data, indent=2) + "\n")
        return spec_from_dict(data)

    def delay(self, lo: float, hi: float) -> float:
        if self.args.backend == "fake":
            return self.rng.uniform(0.15, 0.4)
        return self.rng.uniform(lo, hi)

    def spawn(self, out: Path, machine_id: str) -> subprocess.Popen:
        log_dir = out / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log = (log_dir / f"{machine_id}-{time.time():.0f}.log").open("w")
        proc = subprocess.Popen(
            [
                sys.executable, "-m", "daqs.instance",
                "--spec", str(out / "spec.json"),
                "--ttl", "120",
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

    @staticmethod
    def committed(store: LocalStore) -> int:
        return sum(1 for key in store.list("") if CHUNK_JSON.match(key))

    # ---- images / metrics --------------------------------------------
    def _srgb(self, image: np.ndarray) -> np.ndarray:
        return np.clip(
            np.round(exr.tonemap(image, exposure=self.exposure) * 255), 0, 255
        ).astype(np.uint8)

    def save_png(self, path: Path, image: np.ndarray, max_size: int | None = None) -> None:
        pil = Image.fromarray(self._srgb(image), "RGB")
        if max_size and max(pil.size) > max_size:
            pil = pil.resize(
                (max_size, int(max_size * pil.height / pil.width)), Image.LANCZOS
            )
        path.parent.mkdir(parents=True, exist_ok=True)
        pil.save(path)

    def _gt_like(self, shape: tuple[int, ...]) -> np.ndarray:
        if self.gt.shape == shape:
            return self.gt
        # Only used by the local fake-backend dry run; nearest sampling.
        h, w = shape[:2]
        ys = np.linspace(0, self.gt.shape[0] - 1, h).astype(int)
        xs = np.linspace(0, self.gt.shape[1] - 1, w).astype(int)
        return self.gt[ys][:, xs]

    def metrics(self, result: MergeResult) -> dict:
        mask = result.weight > 0
        gt = self._gt_like(result.image.shape)
        diff = (result.image.astype(np.float64) - gt)[mask]
        rmse = float(np.sqrt(np.mean(diff * diff))) if diff.size else float("nan")
        psnr = float(20 * math.log10(1.0 / rmse)) if rmse > 0 else float("inf")
        covered = int(mask.sum())
        return {
            "spp": result.spp,
            "chunks": result.chunks,
            "sessions": result.session_count,
            "coverage": result.coverage,
            "covered_pixels": covered,
            "rmse_masked": rmse,
            "psnr_masked": psnr,
        }

    def record(self, test: str, label: str, result: MergeResult, png: Path) -> dict:
        row = {"label": label, "png": str(png)}
        row.update(self.metrics(result))
        self.results.setdefault(test, []).append(row)
        print(
            f"[{test}] {label}: chunks={result.chunks} spp={result.spp} "
            f"cover={100 * result.coverage['covered_fraction']:.1f}% "
            f"psnr={row['psnr_masked']:.2f} dB"
        )
        return row

    def montage(self, items: list[tuple[str, Path]], out: Path, width: int = 480) -> None:
        if not items:
            return
        tiles = []
        for label, path in items:
            pil = Image.open(path).convert("RGB")
            ratio = width / pil.width
            pil = pil.resize((width, int(pil.height * ratio)), Image.LANCZOS)
            draw = ImageDraw.Draw(pil)
            draw.rectangle([0, 0, width, 22], fill=(0, 0, 0))
            draw.text((6, 5), label, fill=(255, 255, 255))
            tiles.append(pil)
        cols = min(3, len(tiles))
        rows = math.ceil(len(tiles) / cols)
        cell_h = max(t.height for t in tiles)
        canvas = Image.new("RGB", (cols * width, rows * cell_h), (0, 0, 0))
        for i, tile in enumerate(tiles):
            canvas.paste(tile, ((i % cols) * width, (i // cols) * cell_h))
        out.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(out)

    def write_results(self) -> None:
        (self.root / "metrics.json").write_text(
            json.dumps(self.results, indent=2) + "\n"
        )

    # ---- experiments --------------------------------------------------
    def run_separable(self) -> None:
        print("== 1. separable ==")
        test = "1_separable"
        out = self.root / test / "run"
        if self.args.fullframe:
            tile, halo = (self.width, self.height), 0
        else:
            tile, halo = (self.args.tile, self.args.tile), 2
        spec = self.make_spec(
            "val_separable", out,
            tile=tile, halo=halo,
            spp_chunk=self.args.spp, chunks=self.args.chunks, seed_base=101,
        )
        store = LocalStore(spec.state_root_path())
        workers = self.args.separable_workers
        procs = [self.spawn(out, f"sim-{i}") for i in range(workers)]

        for round_no in range(self.args.kills):
            delay = self.delay(self.args.kill_min, self.args.kill_max)
            time.sleep(delay)
            victim = self.rng.randrange(workers)
            before = self.committed(store)
            self.kill(procs[victim])
            after = self.committed(store)
            try:
                result = merge(spec, store)
            except MergeError as exc:
                print(f"  round {round_no}: no state yet ({exc})")
                result = None
            if result is not None:
                png = self.root / test / "snapshots" / (
                    f"snap_{round_no:02d}_c{result.chunks:03d}_spp{result.spp:04d}.png"
                )
                self.save_png(png, result.image, max_size=1024)
                self.record(test, f"snap_round{round_no}", result, png)
            print(
                f"  killed sim-{victim} after {delay:.1f}s: committed {before} -> {after}"
            )
            procs[victim] = self.spawn(out, f"sim-{victim}")

        for proc in procs:
            proc.wait()
        final = merge(spec, store, require_complete=True)
        png = self.root / test / f"final_spp{final.spp:04d}.png"
        self.save_png(png, final.image)
        self.record(test, "final", final, png)
        self.montage(
            [(row["label"], Path(row["png"])) for row in self.results[test]],
            self.root / test / "montage.png",
        )

    def run_additive(self) -> None:
        print("== 2. additive ==")
        test = "2_additive"
        out = self.root / test / "run"
        spec = self.make_spec(
            "val_additive", out,
            tile=(self.width, self.height), halo=0,
            spp_chunk=self.args.spp, chunks=self.args.chunks, seed_base=101,
        )
        store = LocalStore(spec.state_root_path())
        procs = [
            self.spawn(out, f"add-{i}") for i in range(self.args.additive_workers)
        ]
        for proc in procs:
            proc.wait()
        assert self.committed(store) == spec.chunks_per_tile

        for k in (1, 2, 4, 8):
            result = merge(spec, store, upto_chunk=k)
            png = self.root / test / f"merged_spp{result.spp:04d}_c{k:02d}.png"
            self.save_png(png, result.image)
            self.record(test, f"merge_{k}_chunks", result, png)

        self.montage(
            [(row["label"], Path(row["png"])) for row in self.results[test]],
            self.root / test / "montage.png",
        )

    def run_recoverable(self) -> bool:
        print("== 3. recoverable ==")
        test = "3_recoverable"
        seeds = [101, 100101, 200101, 300101]
        sessions = []
        for i, seed in enumerate(seeds):
            out = self.root / test / f"session{i}"
            spec = self.make_spec(
                f"val_recover_s{i}", out,
                tile=(self.width, self.height), halo=0,
                spp_chunk=self.args.spp, chunks=self.args.chunks, seed_base=seed,
            )
            store = LocalStore(spec.state_root_path())
            result = None
            delay = 0.0
            for attempt in range(2):
                # One worker per session: a 2048^2 / 512 spp chunk takes ~18 s
                # on the GPU, so killing at 35-55 s guarantees partial state.
                procs = [self.spawn(out, f"s{i}-w0")]
                delay = self.delay(self.args.recover_kill_min, self.args.recover_kill_max)
                time.sleep(delay)
                for proc in procs:
                    self.kill(proc)
                try:
                    result = merge(spec, store)
                    break
                except MergeError as exc:
                    print(f"  session {i} attempt {attempt}: no chunks ({exc})")
            if result is None:
                return False
            png = self.root / test / f"session{i}_partial_spp{result.spp:04d}.png"
            self.save_png(png, result.image, max_size=1024)
            self.record(test, f"session{i}_partial", result, png)
            sessions.append((spec, store, png))
            print(f"  session {i}: killed after {delay:.1f}s at {result.spp} spp")

        # Resume session 0 to completion.
        spec0, store0, _ = sessions[0]
        out0 = Path(spec0.out)
        # Same machine ids as the killed session: the dead pids let the claims
        # be reclaimed immediately instead of waiting for the lease TTL.
        procs = [self.spawn(out0, f"s0-w{j}") for j in range(2)]  # one old claim + one fresh
        for proc in procs:
            proc.wait()
        resumed = merge(spec0, store0, require_complete=True)
        png = self.root / test / f"resumed_session0_spp{resumed.spp:04d}.png"
        self.save_png(png, resumed.image)
        self.record(test, "resumed_session0", resumed, png)

        # Merge the other partial sessions.
        partials = [(spec, store) for spec, store, _ in sessions[1:]]
        merged = merge_many(partials)
        png = self.root / test / "merged_partials_sessions1to3.png"
        self.save_png(png, merged.image)
        self.record(test, "merged_partials_1to3", merged, png)

        self.montage(
            [(row["label"], Path(row["png"])) for row in self.results[test]],
            self.root / test / "montage.png",
        )
        return True

    def run(self, which: str) -> None:
        started = time.time()
        ok = True
        if which in ("all", "separable"):
            self.run_separable()
        if which in ("all", "additive"):
            self.run_additive()
        if which in ("all", "recoverable"):
            ok = self.run_recoverable() and ok
        self.write_results()
        print(f"done in {time.time() - started:.1f}s; results in {self.root}")
        if not ok:
            raise SystemExit(1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("test", choices=["all", "separable", "additive", "recoverable"])
    parser.add_argument("--gt", required=True, help="ground-truth PFM")
    parser.add_argument("--scene", default=str(REPO_ROOT / "assets/killeroos/killeroo-gt-2048.pbrt"))
    parser.add_argument("--root", default="/root/validation")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--resolution", type=int, default=2048,
                        help="square resolution when --width/--height are not given")
    parser.add_argument("--width", type=int, default=None)
    parser.add_argument("--height", type=int, default=None)
    parser.add_argument("--fullframe", action="store_true",
                        help="separable test uses full-frame chunks instead of tiles")
    parser.add_argument("--tile", type=int, default=512)
    parser.add_argument("--spp", type=int, default=512)
    parser.add_argument("--backend", choices=["pbrt", "fake"], default="pbrt")
    parser.add_argument("--chunks", type=int, default=8)
    parser.add_argument("--kills", type=int, default=5)
    parser.add_argument("--nthreads", type=int, default=1,
                        help="pbrt CPU threads for scene load/BVH per chunk")
    parser.add_argument("--separable-workers", type=int, default=4)
    parser.add_argument("--additive-workers", type=int, default=4)
    parser.add_argument("--recover-kill-min", type=float, default=35.0)
    parser.add_argument("--recover-kill-max", type=float, default=55.0)
    parser.add_argument("--kill-min", type=float, default=8.0)
    parser.add_argument("--kill-max", type=float, default=20.0)
    args = parser.parse_args(argv)

    Experiment(args).run(args.test)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
