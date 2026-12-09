#!/usr/bin/env bash
# Build pbrt-v4 (and imgtool) from source on Ubuntu.
#
# CPU build:  ./scripts/bootstrap_box.sh
# GPU build:  PBRT_GPU=1 PBRT_OPTIX_PATH=/opt/optix ./scripts/bootstrap_box.sh
set -euo pipefail

PBRT_DIR="${PBRT_DIR:-$HOME/pbrt-v4}"
JOBS="${JOBS:-$(nproc)}"
if [ "$(id -u)" -eq 0 ]; then SUDO=""; else SUDO="sudo"; fi

$SUDO apt-get update
$SUDO apt-get install -y \
  build-essential cmake ninja-build pkg-config libpng-dev zlib1g-dev git curl rsync \
  python3-numpy python3-pil \
  libgl1-mesa-dev libglu1-mesa-dev \
  libx11-dev libxrandr-dev libxinerama-dev libxcursor-dev libxi-dev libxxf86vm-dev \
  libwayland-dev libwayland-bin wayland-protocols libxkbcommon-dev

if [ ! -d "$PBRT_DIR/.git" ]; then
  git clone --depth 1 --recursive --shallow-submodules \
    https://github.com/mmp/pbrt-v4.git "$PBRT_DIR"
else
  git -C "$PBRT_DIR" submodule update --init --recursive --depth 1
fi

# Ubuntu 22.04 ships OpenEXR 2.x, below pbrt's 3.1.1 requirement, so pbrt
# builds the bundled OpenEXR.  That needs an installed Imath >= 3.1 with a
# CMake config; otherwise the configure step fails on a missing Imath::Imath.
IMATH_INSTALL="${IMATH_INSTALL:-$HOME/imath}"
IMATH_VERSION="${IMATH_VERSION:-3.1.9}"
if [ ! -f "$IMATH_INSTALL/lib/cmake/Imath/ImathConfig.cmake" ]; then
  curl -fsSL -o /tmp/imath.tar.gz \
    "https://github.com/AcademySoftwareFoundation/Imath/archive/refs/tags/v${IMATH_VERSION}.tar.gz"
  rm -rf "/tmp/Imath-${IMATH_VERSION}" /tmp/imath-build
  tar -C /tmp -xzf /tmp/imath.tar.gz
  cmake -S "/tmp/Imath-${IMATH_VERSION}" -B /tmp/imath-build -G Ninja \
    -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$IMATH_INSTALL" \
    -DBUILD_TESTING=OFF -DBUILD_SHARED_LIBS=OFF
  ninja -C /tmp/imath-build install
fi

GPU_FLAGS=()
if [ "${PBRT_GPU:-0}" = "1" ]; then
  if [ ! -x /usr/local/cuda/bin/nvcc ] && ! command -v nvcc >/dev/null; then
    echo "CUDA toolkit not found; install it before PBRT_GPU=1" >&2
    exit 1
  fi
  # pbrt only needs OptiX headers; the runtime comes from the driver.
  OPTIX_PATH="${PBRT_OPTIX_PATH:-$HOME/optix-sdk}"
  if [ ! -f "$OPTIX_PATH/include/optix.h" ]; then
    git clone --depth 1 --branch v8.0.0 \
      https://github.com/NVIDIA/optix-sdk.git "$OPTIX_PATH"
  fi
  GPU_FLAGS=(
    -DPBRT_BUILD_GPU_RENDERER=ON
    "-DPBRT_OPTIX_PATH=$OPTIX_PATH"
  )
  if [ -n "${PBRT_GPU_SHADER_MODEL:-}" ]; then
    GPU_FLAGS+=("-DPBRT_GPU_SHADER_MODEL=$PBRT_GPU_SHADER_MODEL")
  fi
fi

cmake -S "$PBRT_DIR" -B "$PBRT_DIR/build" -G Ninja \
  -DCMAKE_BUILD_TYPE=Release \
  -DImath_DIR="$IMATH_INSTALL/lib/cmake/Imath" \
  -DCMAKE_PREFIX_PATH="$IMATH_INSTALL" \
  "${GPU_FLAGS[@]}"
ninja -C "$PBRT_DIR/build" -j"$JOBS" pbrt imgtool

echo
echo "pbrt:    $PBRT_DIR/build/pbrt"
echo "imgtool: $PBRT_DIR/build/imgtool"
echo "commit:  $(git -C "$PBRT_DIR" rev-parse --short HEAD 2>/dev/null || echo unknown)"
"$PBRT_DIR/build/pbrt" --help 2>&1 | head -3
