#!/usr/bin/env bash
# Record what the render box actually is.  Run this before trusting any
# throughput or startup-cost number.
set -euo pipefail

OUT="${1:-runs/probe.json}"
mkdir -p "$(dirname "$OUT")"

python3 - "$OUT" <<'PY'
import json
import os
import platform
import shutil
import subprocess
import sys


def sh(cmd: str) -> str:
    try:
        return subprocess.run(
            cmd, shell=True, capture_output=True, text=True, timeout=30
        ).stdout.strip()
    except Exception:
        return ""


def first_line(text: str) -> str:
    return text.splitlines()[0] if text else ""


mem_kb = 0
try:
    with open("/proc/meminfo", encoding="utf-8") as f:
        for line in f:
            if line.startswith("MemTotal:"):
                mem_kb = int(line.split()[1])
                break
except OSError:
    pass

disk = shutil.disk_usage("/")
probe = {
    "host": platform.node(),
    "os": platform.platform(),
    "kernel": platform.release(),
    "cpu_count": os.cpu_count(),
    "cpu_model": first_line(sh("lscpu | grep -m1 'Model name'")),
    "mem_total_gib": round(mem_kb / 1024 / 1024, 1),
    "disk_total_gib": round(disk.total / 1024**3, 1),
    "disk_free_gib": round(disk.free / 1024**3, 1),
    "python": platform.python_version(),
    "gpu": sh(
        "nvidia-smi --query-gpu=name,memory.total,driver_version "
        "--format=csv,noheader"
    ),
    "cuda": first_line(sh("nvcc --version")),
    "optix": os.environ.get("PBRT_OPTIX_PATH", ""),
    "pbrt": shutil.which("pbrt") or "",
    "pbrt_version": first_line(sh("pbrt --help 2>&1")),
    "imgtool": shutil.which("imgtool") or "",
    "oidn": shutil.which("oidnDenoise") or "",
}

with open(sys.argv[1], "w", encoding="utf-8") as f:
    json.dump(probe, f, indent=2)
    f.write("\n")
print(json.dumps(probe, indent=2))
PY
