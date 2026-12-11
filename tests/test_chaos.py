from __future__ import annotations

import hashlib
import os
import random
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from daqs.run_local import main
from daqs.spec import load_spec

REPO_ROOT = Path(__file__).resolve().parents[1]


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _merged(spec) -> Path:
    files = list((Path(spec.out) / "final").glob("merged_*.pfm"))
    return max(files, key=lambda p: int(p.name.split("spp")[1].split("_")[0]))


def _spawn(spec_path: Path) -> subprocess.Popen:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.Popen(
        [sys.executable, "-m", "daqs.run_local", "--spec", str(spec_path), "--quiet"],
        cwd=REPO_ROOT,
        env=env,
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


@pytest.mark.slow
def test_sigkill_resume_is_bit_identical(make_spec, tmp_path):
    overrides = dict(
        workers=4,
        backend_options={"delay_ms": 30},
        sampling={"spp_chunk": 4, "chunks_per_tile": 6},
    )
    clean_spec = make_spec("chaos", out=str(tmp_path / "clean"), **overrides)
    assert main(["--spec", str(clean_spec), "--quiet"]) == 0
    clean_sha = _sha(_merged(load_spec(clean_spec)))

    killed_spec = make_spec("chaos", out=str(tmp_path / "killed"), **overrides)
    rng = random.Random(2026)
    kills = 0
    for _ in range(6):
        proc = _spawn(killed_spec)
        time.sleep(rng.uniform(0.05, 0.25))
        if proc.poll() is None:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            kills += 1
        proc.wait()

    assert kills >= 1, "the renderer finished too fast to be interrupted"
    assert main(["--spec", str(killed_spec), "--quiet"]) == 0

    killed_sha = _sha(_merged(load_spec(killed_spec)))
    assert killed_sha == clean_sha

    # No half-written files may survive the kills.
    state = Path(load_spec(killed_spec).out) / "state"
    assert list(state.rglob("*.tmp.*")) == []
