"""Simulate a multi-machine farm on one box.

Each worker is a separate process with its own ``out`` directory (heartbeats,
logs, scratch).  The only thing they share is a *bucket* directory that plays
the role of an object store: chunks and lease claims live there, and
``LocalStore``'s ``O_EXCL`` create gives us the same conditional-put semantics
the S3 store gets from ``If-None-Match: *``.

Workers are given distinct ``--machine-id`` values, so the claim logic cannot
use "pid is dead on this host" as a shortcut: it must wait for the lease to
expire, exactly like a different machine would.

The script kills one worker mid-flight, waits for its lease, starts a
replacement, merges, and optionally compares the result hash.

Usage::

    python3 scripts/simulate_farm.py \
        --spec specs/pbrt_book_gpu.json --root /tmp/farm \
        --workers 4 --ttl 10 --kill-after 12
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _variant(base: dict, out: Path, bucket: Path) -> dict:
    spec = json.loads(json.dumps(base))
    spec["out"] = str(out)
    spec["state"] = {"kind": "local", "root": str(bucket)}
    return spec


def _last_json_line(path: Path) -> dict:
    try:
        lines = [line for line in path.read_text().splitlines() if line.strip()]
    except OSError:
        return {}
    for line in reversed(lines):
        try:
            return json.loads(line)
        except json.JSONDecodeError:
            continue
    return {}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Single-box multi-process farm demo")
    parser.add_argument("--spec", required=True)
    parser.add_argument("--root", default="/tmp/scheherazade-farm")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--ttl", type=float, default=30.0)
    parser.add_argument("--kill-after", type=float, default=12.0)
    parser.add_argument("--expected-sha", default=None)
    parser.add_argument("--keep", action="store_true", help="reuse existing root")
    args = parser.parse_args(argv)

    spec_path = Path(args.spec)
    base = json.loads(spec_path.read_text())
    root = Path(args.root)
    bucket = root / "bucket"
    if not args.keep and root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True, exist_ok=True)

    control_path = root / "control.json"
    control_path.write_text(json.dumps(_variant(base, root / "control", bucket), indent=2))

    workers: list[tuple[int, subprocess.Popen, Path]] = []
    for i in range(args.workers):
        spec_path_i = root / f"worker{i}.json"
        spec_path_i.write_text(json.dumps(_variant(base, root / f"worker{i}", bucket), indent=2))
        log_path = root / f"worker{i}.log"
        log = log_path.open("w")
        proc = subprocess.Popen(
            [
                sys.executable, "-m", "daqs.instance",
                "--spec", str(spec_path_i),
                "--ttl", str(args.ttl),
                "--machine-id", f"sim-{i}",
                "--quiet",
            ],
            cwd=REPO_ROOT,
            env=os.environ.copy(),
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        log.close()
        workers.append((i, proc, log_path))

    print(f"{len(workers)} workers started; bucket={bucket}")
    time.sleep(args.kill_after)

    victim = workers[0]
    if victim[1].poll() is None:
        print(f"killing simulated machine sim-{victim[0]} (pid {victim[1].pid})")
        try:
            os.killpg(os.getpgid(victim[1].pid), signal.SIGKILL)
        except ProcessLookupError:
            pass
    victim[1].wait()

    for i, proc, _log in workers[1:]:
        proc.wait()
        print(f"sim-{i} exited {proc.returncode}")

    # A different machine cannot see that pid is gone; it waits for the lease.
    print(f"waiting {args.ttl:.1f}s for the dead machine's lease to expire")
    time.sleep(args.ttl + 0.5)

    replacement_spec = root / "recovery.json"
    replacement_spec.write_text(json.dumps(_variant(base, root / "recovery", bucket), indent=2))
    replacement_log = root / "recovery.log"
    with replacement_log.open("w") as log:
        rc = subprocess.run(
            [
                sys.executable, "-m", "daqs.instance",
                "--spec", str(replacement_spec),
                "--ttl", str(args.ttl),
                "--machine-id", "sim-recovery",
                "--quiet",
            ],
            cwd=REPO_ROOT,
            env=os.environ.copy(),
            stdout=log,
            stderr=subprocess.STDOUT,
        ).returncode
    print(f"recovery exited {rc}")

    merge = subprocess.run(
        [
            sys.executable, "-m", "daqs.run_local",
            "--spec", str(control_path),
            "--merge-only",
            "--quiet",
        ],
        cwd=REPO_ROOT,
        env=os.environ.copy(),
        capture_output=True,
        text=True,
    )
    if merge.returncode != 0:
        print(merge.stdout[-2000:], file=sys.stderr)
        print(merge.stderr[-2000:], file=sys.stderr)
        return 1

    final = next((root / "control" / "final").glob("merged_*.pfm"))
    import hashlib

    digest = hashlib.sha256(final.read_bytes()).hexdigest()
    coverage = json.loads(
        (root / "control" / "final" / "coverage.json").read_text()
    )["coverage"]

    summary = {
        "workers": args.workers,
        "ttl": args.ttl,
        "killed": "sim-0",
        "rendered": {
            f"sim-{i}": _last_json_line(log_path).get("rendered")
            for i, _proc, log_path in workers
        },
        "recovery_rendered": _last_json_line(replacement_log).get("rendered"),
        "final": str(final),
        "sha256": digest,
        "coverage": coverage,
        "expected_sha": args.expected_sha,
        "matches_expected": (args.expected_sha is None or args.expected_sha == digest),
    }
    (root / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    return 0 if summary["matches_expected"] and coverage.get("holes") == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
