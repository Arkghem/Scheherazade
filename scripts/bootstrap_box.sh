#!/usr/bin/env bash
# Build pbrt-v4 (and imgtool) from source on Ubuntu.
#
# CPU build:  ./scripts/bootstrap_box.sh
# GPU build:  PBRT_GPU=1 PBRT_OPTIX_PATH=/opt/optix ./scripts/bootstrap_box.sh
set -euo pipefail

PBRT_DIR="${PBRT_DIR:-$HOME/pbrt-v4}"
JOBS="${JOBS:-$(nproc)}"

sudo apt-get update
sudo apt-get install -y build-essential cmake ninja-build libpng-dev zlib1g-dev git curl

if [ ! -d "$PBRT_DIR/.git" ]; then
  git clone --recursive https://github.com/mmp/pbrt-v4.git "$PBRT_DIR"
else
  git -C "$PBRT_DIR" submodule update --init --recursive
fi

GPU_FLAGS=()
if [ "${PBRT_GPU:-0}" = "1" ]; then
  : "${PBRT_OPTIX_PATH:?set PBRT_OPTIX_PATH to an OptiX 7.1+ SDK}"
  GPU_FLAGS=(
    -DPBRT_BUILD_GPU_RENDERER=ON
    "-DPBRT_OPTIX_PATH=$PBRT_OPTIX_PATH"
  )
  if [ -n "${PBRT_GPU_SHADER_MODEL:-}" ]; then
    GPU_FLAGS+=("-DPBRT_GPU_SHADER_MODEL=$PBRT_GPU_SHADER_MODEL")
  fi
fi

cmake -S "$PBRT_DIR" -B "$PBRT_DIR/build" -G Ninja \
  -DCMAKE_BUILD_TYPE=Release "${GPU_FLAGS[@]}"
ninja -C "$PBRT_DIR/build" -j"$JOBS" pbrt imgtool

echo
echo "pbrt:    $PBRT_DIR/build/pbrt"
echo "imgtool: $PBRT_DIR/build/imgtool"
echo "commit:  $(git -C "$PBRT_DIR" rev-parse --short HEAD 2>/dev/null || echo unknown)"
"$PBRT_DIR/build/pbrt" --help 2>&1 | head -3
