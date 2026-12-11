#!/usr/bin/env bash
# One-command migration / health check for the cloud box.
#
# Requires: SPOT_HOST (+ SPOT_USER / SPOT_PORT / SPOT_KEY / SPOT_DIR as in cloud.sh)
#
# What it does:
#   1. rsync the working tree (without runs/, scenes/, .secrets/);
#   2. install pytest on the box if missing;
#   3. fetch the pbrt-book scene if missing;
#   4. run the unit tests (fake backend);
#   5. run E1 on the GPU build (tile must be bit-identical to the reference crop).
#
# It does NOT rebuild pbrt.  If the GPU binary is missing, run:
#   scripts/cloud.sh run -- env PBRT_GPU=1 PBRT_GPU_SHADER_MODEL=sm_89 ./scripts/bootstrap_box.sh
set -euo pipefail

cd "$(dirname "$0")/.."
: "${SPOT_HOST:?set SPOT_HOST}"

SPOT_USER="${SPOT_USER:-ubuntu}"
SPOT_PORT="${SPOT_PORT:-22}"
SPOT_DIR="${SPOT_DIR:-/root/scheherazade}"
SPOT_KEY="${SPOT_KEY:-.secrets/id_ed25519}"
SPOT_KNOWN_HOSTS="${SPOT_KNOWN_HOSTS:-.secrets/known_hosts}"
PBRT_DIR="${PBRT_DIR:-/root/pbrt-v4}"
SCENES_DIR="${SCENES_DIR:-/root/scenes}"

echo "== push code =="
scripts/cloud.sh push

SSH_OPTS=(-p "$SPOT_PORT" -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile="$SPOT_KNOWN_HOSTS")
if [ -n "$SPOT_KEY" ] && [ -f "$SPOT_KEY" ]; then
  SSH_OPTS+=(-i "$SPOT_KEY")
fi

echo "== remote setup + tests =="
ssh "${SSH_OPTS[@]}" "$SPOT_USER@$SPOT_HOST" "
set -euo pipefail
cd '$SPOT_DIR'
git config --global --add safe.directory '$SPOT_DIR' 2>/dev/null || true

if [ ! -f '$SCENES_DIR/pbrt-book/book.pbrt' ]; then
  echo '== fetching pbrt-book =='
  ./scripts/fetch_scene.sh pbrt-book
fi

if [ ! -x '$PBRT_DIR/build-gpu/pbrt' ]; then
  echo \"missing GPU pbrt at $PBRT_DIR/build-gpu/pbrt\" >&2
  echo 'run: PBRT_GPU=1 PBRT_GPU_SHADER_MODEL=sm_89 ./scripts/bootstrap_box.sh' >&2
  exit 1
fi

if ! python3 -m pytest --version >/dev/null 2>&1; then
  echo '== installing pytest =='
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-pytest
fi

echo '== unit tests =='
python3 -m pytest -q

echo '== E1 on GPU =='
PBRT_BIN='$PBRT_DIR/build-gpu/pbrt' \
PBRT_EXTRA_ARGS=--gpu \
SCENE_PATH='$SCENES_DIR/pbrt-book/book.pbrt' \
  python3 -m pytest -q -m pbrt tests/test_e1_tile_consistency.py

echo
echo 'cloud is ready:'
echo \"  PBRT_BIN=$PBRT_DIR/build-gpu/pbrt\"
echo \"  SCENE_ROOT=$SCENES_DIR\"
echo \"  example: python3 -m daqs.instance --spec specs/pbrt_book_gpu.json --ttl 600\"
"
