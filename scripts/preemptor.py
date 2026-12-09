"""Synthetic spot preemption driver.

Runs ``daqs.run_local`` in its own process group and kills the whole group
with SIGKILL at exponentially distributed intervals.  This is how the
recovery story is tested without waiting for a real cloud provider to
reclaim the box, and how the granularity cost ``R(k)`` is measured: run the
same frame with and without kills, compare wall-clock time.

Example::

    python3 scripts/preemptor.py --spec specs/pbrt_book.json --mttf 120 \\
        --max-kills 20 --workers 8

The per-attempt log and a summary JSON are written next to ``--log``.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import signal
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _spawn(spec: Path, extra: list[str]) -> subprocess.Popen:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.Popen(
        [sys.executable, "-m", "daqs.run_local", "--spec", str(spec), *extra],
        cwd=REPO_ROOT,
        env=env,
        start_new_session=True,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--spec", required=True, type=Path)
    parser.add_argument("--mttf", type=float, default=300.0, help="seconds")
    parser.add_argument("--max-kills", type=int, default=100)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--log", type=Path, default=None)
    parser.add_argument(
        "--no-kill", action="store_true", help="clean baseline, no preemption"
    )
    parser.add_argument(
        "--quiet", action="store_true", help="only print the summary (and quiet children)"
    )
    parser.add_argument("args", nargs=argparse.REMAINDER, help="extra run_local args")
    args = parser.parse_args(argv)

    extra = [a for a in args.args if a != "--"]
    if args.quiet and "--quiet" not in extra:
        extra.append("--quiet")
    if not args.no_kill and args.mttf <= 0:
        parser.error("--mttf must be positive (or use --no-kill)")

    log_path = args.log or (
        REPO_ROOT
        / "runs"
        / "preemptions"
        / f"{args.spec.stem}-mttf{args.mttf:g}-seed{args.seed}.jsonl"
    )
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_file = log_path.open("w", encoding="utf-8")

    def record(event: dict) -> None:
        log_file.write(json.dumps(event, sort_keys=True) + "\n")
        log_file.flush()

    rng = random.Random(args.seed)
    kills = 0
    attempts = 0
    started = time.monotonic()
    final_code: int | None = None
    current: subprocess.Popen | None = None

    record(
        {
            "event": "begin",
            "spec": str(args.spec),
            "mttf": args.mttf,
            "seed": args.seed,
            "no_kill": args.no_kill,
        }
    )

    try:
        while True:
            attempts += 1
            current = _spawn(args.spec, extra)
            attempt_started = time.monotonic()
            record({"event": "start", "attempt": attempts})

            if args.no_kill or kills >= args.max_kills:
                code = current.wait()
                record(
                    {
                        "event": "exit",
                        "attempt": attempts,
                        "code": code,
                        "uptime_s": time.monotonic() - attempt_started,
                        "last_attempt": True,
                    }
                )
                final_code = code
                break

            draw = rng.expovariate(1.0 / args.mttf)
            while True:
                if current.poll() is not None:
                    break
                if time.monotonic() - attempt_started >= draw:
                    break
                time.sleep(0.02)

            if current.poll() is None:
                try:
                    os.killpg(os.getpgid(current.pid), signal.SIGKILL)
                except ProcessLookupError:
                    pass
                current.wait()
                kills += 1
                record(
                    {
                        "event": "kill",
                        "attempt": attempts,
                        "uptime_s": time.monotonic() - attempt_started,
                        "draw_s": draw,
                    }
                )
                if not args.quiet:
                    print(
                        f"kill {kills} after {time.monotonic() - attempt_started:.2f}s "
                        f"(draw {draw:.2f}s)",
                        file=sys.stderr,
                    )
                continue

            code = current.returncode
            record(
                {
                    "event": "exit",
                    "attempt": attempts,
                    "code": code,
                    "uptime_s": time.monotonic() - attempt_started,
                }
            )
            if code == 0:
                final_code = 0
                break
            if code in (3, 4):
                final_code = code
                break

        total = time.monotonic() - started
        summary = {
            "spec": str(args.spec),
            "mttf": args.mttf,
            "seed": args.seed,
            "no_kill": args.no_kill,
            "attempts": attempts,
            "kills": kills,
            "wall_s": total,
            "exit_code": final_code,
            "completed": final_code == 0,
            "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
        record({"event": "summary", **summary})
        summary_path = log_path.with_suffix(".summary.json")
        summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

        print(json.dumps(summary, indent=2))
        print(f"log: {log_path}")
        print(f"summary: {summary_path}")
        return 0 if final_code == 0 else 1
    except KeyboardInterrupt:
        if current is not None and current.poll() is None:
            try:
                os.killpg(os.getpgid(current.pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
        raise
    finally:
        log_file.close()


if __name__ == "__main__":
    raise SystemExit(main())
