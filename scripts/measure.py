"""Measurements for the cost model.

Subcommands
-----------
load     fit ``wall = s + c * spp`` on one chunk to get startup cost ``s``
         and per-sample cost ``c`` (``s`` includes process spawn, scene
         parse, texture load and BVH build -- exactly the term the model
         charges once per chunk).
commit   time atomic commits of a representative chunk image.
throughput  run the whole frame at several worker counts and time it.

All timings are wall-clock seconds.  Use the same binary, scene and machine
for numbers that will be compared.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from daqs.backends import make_backend
from daqs.spec import Spec, enumerate_tasks, load_spec
from daqs.state import LocalStore

REPO_ROOT = Path(__file__).resolve().parents[1]


def _write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _fit_line(xs: list[float], ys: list[float]) -> tuple[float, float, float]:
    slope, intercept = np.polyfit(xs, ys, 1)
    predicted = slope * np.asarray(xs) + intercept
    residual = np.sum((np.asarray(ys) - predicted) ** 2)
    total = np.sum((np.asarray(ys) - np.mean(ys)) ** 2)
    r2 = 1.0 - residual / total if total > 0 else 1.0
    return float(intercept), float(slope), float(r2)


def cmd_load(args: argparse.Namespace) -> int:
    spec = load_spec(args.spec)
    backend = make_backend(spec)
    task = next(iter(enumerate_tasks(spec)))
    rows: list[dict] = []
    try:
        for spp in args.spp:
            samples = []
            for _ in range(args.repeat):
                result = backend.render(replace(task, spp=spp))
                samples.append(result.wall_ms / 1000.0)
            rows.append(
                {
                    "spp": spp,
                    "mean_s": statistics.mean(samples),
                    "min_s": min(samples),
                    "samples": samples,
                }
            )
    finally:
        backend.close()

    s, c, r2 = _fit_line([r["spp"] for r in rows], [r["mean_s"] for r in rows])
    payload = {
        "kind": "load",
        "spec": args.spec,
        "scene": spec.scene,
        "task": task.key,
        "resolution": list(spec.resolution),
        "tile": [spec.tile_w, spec.tile_h],
        "spp_points": args.spp,
        "repeat": args.repeat,
        "startup_s": s,
        "per_spp_s": c,
        "r2": r2,
        "rows": rows,
        "measured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    out = args.out or Path("results/measurements") / f"load-{spec.name}.json"
    _write(out, payload)

    print(f"startup s = {s * 1000:.1f} ms   per-spp c = {c * 1000:.1f} ms   R^2 = {r2:.4f}")
    for row in rows:
        print(f"  spp={row['spp']:4d}  {row['mean_s'] * 1000:8.1f} ms")
    print(f"wrote {out}")
    return 0


def cmd_commit(args: argparse.Namespace) -> int:
    spec = load_spec(args.spec)
    width = spec.tile_w + 2 * spec.halo
    height = spec.tile_h + 2 * spec.halo
    size = width * height * 3 * 4
    payload = os.urandom(size)

    tmp = Path(tempfile.mkdtemp(prefix="scheherazade-commit-"))
    try:
        store = LocalStore(tmp / "state")
        times = []
        for i in range(args.n):
            started = time.perf_counter()
            store.put(f"bench/s{i:05d}.pfm", payload)
            times.append((time.perf_counter() - started) * 1000.0)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    times.sort()
    result = {
        "kind": "commit",
        "spec": spec.name,
        "chunk_bytes": size,
        "n": args.n,
        "median_ms": statistics.median(times),
        "p95_ms": times[min(len(times) - 1, int(0.95 * len(times)))],
        "mean_ms": statistics.mean(times),
        "measured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "note": "local filesystem; object-store V must be measured separately",
    }
    out = args.out or Path("results/measurements") / f"commit-{spec.name}.json"
    _write(out, result)
    print(
        f"commit {size / 1024:.0f} KiB: median {result['median_ms']:.2f} ms, "
        f"p95 {result['p95_ms']:.2f} ms"
    )
    print(f"wrote {out}")
    return 0


def cmd_throughput(args: argparse.Namespace) -> int:
    spec = load_spec(args.spec)
    rows = []
    for workers in args.workers:
        started = time.perf_counter()
        completed = subprocess.run(
            [
                sys.executable, "-m", "daqs.run_local",
                "--spec", args.spec,
                "--force",
                "--workers", str(workers),
                "--quiet",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        wall = time.perf_counter() - started
        if completed.returncode not in (0, 2):
            print(completed.stderr[-2000:], file=sys.stderr)
            return 1
        rows.append(
            {
                "workers": workers,
                "wall_s": wall,
                "chunks_per_s": spec.task_count / wall,
                "exit_code": completed.returncode,
            }
        )
        print(f"workers={workers:2d}  wall={wall:7.1f}s  {spec.task_count / wall:6.2f} chunk/s")

    out = args.out or Path("results/measurements") / f"throughput-{spec.name}.json"
    _write(out, {"kind": "throughput", "spec": args.spec, "rows": rows})
    print(f"wrote {out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    load = sub.add_parser("load", help="fit per-invocation startup cost")
    load.add_argument("--spec", required=True)
    load.add_argument("--spp", type=int, nargs="+", default=[1, 2, 4, 8])
    load.add_argument("--repeat", type=int, default=3)
    load.add_argument("--out", type=Path, default=None)
    load.set_defaults(func=cmd_load)

    commit = sub.add_parser("commit", help="time chunk commits")
    commit.add_argument("--spec", required=True)
    commit.add_argument("--n", type=int, default=50)
    commit.add_argument("--out", type=Path, default=None)
    commit.set_defaults(func=cmd_commit)

    throughput = sub.add_parser("throughput", help="frame wall time vs worker count")
    throughput.add_argument("--spec", required=True)
    throughput.add_argument("--workers", type=int, nargs="+", default=[1, 2, 4, 8])
    throughput.add_argument("--out", type=Path, default=None)
    throughput.set_defaults(func=cmd_throughput)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
