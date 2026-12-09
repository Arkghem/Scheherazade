#!/usr/bin/env bash
# Fetch one scene directory from pbrt-v4-scenes without cloning all of them.
set -euo pipefail

SCENE="${1:?usage: fetch_scene.sh <scene-dir> [dest-dir]}"
DEST="${2:-${SCENES_DIR:-$HOME/scenes}}"

if [ ! -d "$DEST/.git" ]; then
  git clone --filter=blob:none --sparse \
    https://github.com/mmp/pbrt-v4-scenes.git "$DEST"
fi

git -C "$DEST" sparse-checkout add "$SCENE"
echo
echo "scene: $DEST/$SCENE"
du -sh "$DEST/$SCENE"
