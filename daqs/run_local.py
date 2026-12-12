"""Entry point: plan -> diff state -> render missing -> merge -> export.

Exit codes
----------
0   frame complete (coverage 100%)
2   stopped early (``--max-chunks`` or partial state), merged what exists
3   render failures above the tolerated threshold
4   spec/state conflict (manifest hash mismatch, locked output dir)
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path

from .backends import BackendError, chunk_meta, encode_meta, make_backend
from .merge import MergeError, merge, merge_incremental, snapshot_levels, write_outputs
from .paths import LockError, RunLock, cleanup_temp_files, read_json, write_json
from .spec import Spec, SpecError, load_spec
from .state import make_store

LOG = logging.getLogger("daqs")

MAX_ATTEMPTS = 3
EXIT_OK = 0
EXIT_PARTIAL = 2
EXIT_FAILED = 3
EXIT_CONFLICT = 4


class RunError(RuntimeError):
    def __init__(self, message: str, code: int = EXIT_FAILED) -> None:
        super().__init__(message)
        self.code = code


def _setup_logging(quiet: bool, verbose: bool) -> None:
    level = logging.WARNING if quiet else (logging.DEBUG if verbose else logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )


def _manifest_payload(spec: Spec) -> dict:
    return {
        "spec_name": spec.name,
        "spec_hash": spec.hash,
        "content_hash": spec.content_hash,
        "backend": spec.backend,
        "scene": spec.scene,
        "resolution": list(spec.resolution),
        "tile": {"w": spec.tile_w, "h": spec.tile_h, "halo": spec.halo},
        "sampling": {
            "spp_chunk": spec.spp_chunk,
            "chunks_per_tile": spec.chunks_per_tile,
            "seed_base": spec.seed_base,
            "seed_stride": spec.seed_stride,
        },
        "spp_total": spec.spp_total,
        "tasks": spec.task_count,
        "host": socket.gethostname(),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "pbrt_commit": os.environ.get("PBRT_COMMIT", "unknown"),
    }


def _ensure_manifest(spec: Spec, out: Path, force: bool) -> dict:
    path = out / "manifest.json"
    payload = _manifest_payload(spec)
    if path.exists() and not force:
        current = read_json(path)
        if current.get("spec_hash") != spec.hash:
            raise RunError(
                f"{out} was created by a different spec "
                f"(found {current.get('spec_hash')}, expected {spec.hash}). "
                "Use a new out directory, or --force to wipe state and start over.",
                code=EXIT_CONFLICT,
            )
        return current
    write_json(path, payload)
    return payload


def _missing_tasks(spec: Spec, store, verify: bool = False) -> list:
    keys = set(store.list(""))
    missing = []
    for task in enumerate_cached(spec):
        if task.meta_key not in keys or task.image_key not in keys:
            missing.append(task)
            continue
        if not verify:
            continue
        raw = store.get(task.meta_key)
        try:
            meta = json.loads(raw) if raw is not None else {}
        except json.JSONDecodeError:
            meta = {}
        if (
            meta.get("spec_hash") != spec.hash
            or meta.get("spp") != task.spp
            or (meta.get("w"), meta.get("h")) != (task.w, task.h)
        ):
            missing.append(task)
    return missing


_ENUMERATION_CACHE: dict[str, list] = {}


def enumerate_cached(spec: Spec) -> list:
    from .spec import enumerate_tasks

    if spec.content_hash not in _ENUMERATION_CACHE:
        _ENUMERATION_CACHE[spec.content_hash] = list(enumerate_tasks(spec))
    return _ENUMERATION_CACHE[spec.content_hash]


def _render_one(spec: Spec, store, backend, task) -> dict:
    last_error: Exception | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            result = backend.render(task)
            meta = chunk_meta(spec, task, result)
            # Image first, sidecar JSON last: JSON is the commit marker.
            store.put(task.image_key, result.data)
            store.put(task.meta_key, encode_meta(meta))
            return meta
        except Exception as exc:  # noqa: BLE001 - retried, then re-raised
            last_error = exc
            if attempt < MAX_ATTEMPTS:
                LOG.warning(
                    "chunk %s failed (attempt %d/%d): %s",
                    task.key, attempt, MAX_ATTEMPTS, exc,
                )
                time.sleep(0.5 * attempt)
    raise BackendError(f"{task.key}: {last_error}") from last_error


def _render_all(spec: Spec, store, backend, tasks: list) -> dict:
    total = len(tasks)
    if total == 0:
        return {"done": 0, "failed": 0, "wall_s": 0.0}
    done = failed = 0
    started = time.perf_counter()
    max_failures = max(3, total // 10)
    progress_step = max(1, total // 10)

    with ThreadPoolExecutor(max_workers=spec.workers) as pool:
        futures = {
            pool.submit(_render_one, spec, store, backend, task): task for task in tasks
        }
        try:
            for future in as_completed(futures):
                task = futures[future]
                try:
                    future.result()
                    done += 1
                except Exception as exc:  # noqa: BLE001 - reported, counted
                    failed += 1
                    LOG.error("giving up on %s: %s", task.key, exc)
                    if failed >= max_failures:
                        for pending in futures:
                            pending.cancel()
                        raise RunError(
                            f"{failed}/{total} chunks failed; aborting", code=EXIT_FAILED
                        )
                if (done + failed) % progress_step == 0:
                    elapsed = max(time.perf_counter() - started, 1e-6)
                    LOG.info(
                        "progress %d/%d (%.0f%%), %.2f chunk/s",
                        done + failed,
                        total,
                        100.0 * (done + failed) / total,
                        done / elapsed,
                    )
        except KeyboardInterrupt:
            for pending in futures:
                pending.cancel()
            raise

    wall = time.perf_counter() - started
    LOG.info("rendered %d chunks in %.1fs (%.2f chunk/s)", done, wall, done / max(wall, 1e-6))
    return {"done": done, "failed": failed, "wall_s": wall}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run_local",
        description="Render the missing chunks of a frame and merge them.",
    )
    parser.add_argument("--spec", required=True, help="path to spec JSON")
    parser.add_argument("--workers", type=int, default=None, help="override worker count")
    parser.add_argument(
        "--max-chunks", type=int, default=None,
        help="stop after committing at most N new chunks (partial delivery)",
    )
    parser.add_argument("--merge-only", action="store_true", help="never render")
    parser.add_argument(
        "--snapshots", type=int, default=0,
        help="write N incremental quality snapshots",
    )
    parser.add_argument("--force", action="store_true", help="wipe state and re-render all")
    parser.add_argument("--verify", action="store_true", help="re-read every chunk sidecar")
    parser.add_argument("--dry-run", action="store_true", help="only report pending work")
    parser.add_argument("--no-lock", action="store_true", help="skip the run lock")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    _setup_logging(args.quiet, args.verbose)

    try:
        spec = load_spec(args.spec)
        if args.workers:
            spec = replace(spec, workers=max(1, args.workers))
        LOG.info(spec.summary())
        for warning in spec.warnings:
            LOG.warning("%s", warning)

        out = Path(spec.out)
        store = make_store(spec)

        if args.dry_run:
            missing = _missing_tasks(spec, store, verify=args.verify)
            print(f"tasks={spec.task_count} missing={len(missing)}")
            for task in missing[:10]:
                print(f"  {task.describe()}")
            if len(missing) > 10:
                print(f"  ... {len(missing) - 10} more")
            return EXIT_OK

        out.mkdir(parents=True, exist_ok=True)
        lock = RunLock(out / ".lock")
        if not args.no_lock:
            lock.acquire()
        try:
            if args.force:
                LOG.warning("--force: wiping existing state under %s", spec.out)
                store.clear()
            _ensure_manifest(spec, out, force=args.force)
            removed = cleanup_temp_files(store.root) if spec.state_kind == "local" else 0
            if removed:
                LOG.info("cleaned %d stale temp files", removed)

            tasks = enumerate_cached(spec)
            if args.merge_only:
                scheduled = []
                missing = _missing_tasks(spec, store, verify=args.verify)
            else:
                missing = _missing_tasks(spec, store, verify=args.verify)
                scheduled = missing
                if args.max_chunks is not None:
                    scheduled = missing[: max(0, args.max_chunks)]

            if scheduled:
                backend = make_backend(spec)
                try:
                    _render_all(spec, store, backend, scheduled)
                finally:
                    backend.close()

            frames = spec.frame_numbers
            merged_frames = []
            if len(frames) == 1:
                result = merge(spec, store)
                paths = write_outputs(spec, result, out / "final")
                merged_frames.append(paths)
                coverage = result.coverage
                LOG.info(
                    "merged %d chunks, %d spp, coverage %.2f%% (holes=%d)",
                    result.chunks, result.spp,
                    100 * coverage["covered_fraction"], coverage["holes"],
                )
                print(paths["pfm"])
            else:
                for frame in frames:
                    result = merge(spec, store, frame=frame)
                    paths = write_outputs(
                        spec, result, out / "final" / f"f{frame:04d}"
                    )
                    merged_frames.append(paths)
                    coverage = result.coverage
                    LOG.info(
                        "frame %04d: merged %d chunks, %d spp, coverage %.2f%%",
                        frame, result.chunks, result.spp,
                        100 * coverage["covered_fraction"],
                    )
                print(out / "final")

            if args.snapshots > 0 and len(frames) == 1:
                levels = snapshot_levels(spec.chunks_per_tile, args.snapshots)
                rows = merge_incremental(
                    spec, store, out / "incremental", levels,
                    exposure=paths.get("exposure"),
                )
                write_json(
                    out / "incremental" / "metrics.json",
                    {"levels": rows, "exposure": paths.get("exposure")},
                )
                for row in rows:
                    LOG.info(
                        "snapshot %d spp: psnr=%.2f dB rmse=%.5f -> %s",
                        row["spp"], row["psnr"], row["rmse"], row["png"],
                    )
            elif args.snapshots > 0:
                LOG.warning("--snapshots is only supported for single-frame specs")

            remaining = _missing_tasks(spec, store, verify=False)
            if remaining:
                LOG.warning("frame incomplete: %d/%d chunks missing", len(remaining), spec.task_count)
                return EXIT_PARTIAL
            return EXIT_OK
        finally:
            lock.release()
    except SpecError as exc:
        LOG.error("spec error: %s", exc)
        return EXIT_CONFLICT
    except LockError as exc:
        LOG.error("%s", exc)
        return EXIT_CONFLICT
    except RunError as exc:
        LOG.error("%s", exc)
        return exc.code
    except BackendError as exc:
        LOG.error("backend error: %s", exc)
        return EXIT_FAILED
    except MergeError as exc:
        LOG.error("state error: %s", exc)
        return EXIT_FAILED
    except OSError as exc:
        LOG.error("i/o error: %s", exc)
        return EXIT_FAILED
    except KeyboardInterrupt:
        LOG.warning("interrupted; committed chunks are safe")
        return 130


if __name__ == "__main__":
    sys.exit(main())
