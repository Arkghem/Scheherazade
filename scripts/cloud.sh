#!/usr/bin/env bash
# Thin ssh/rsync wrapper for the single render box.
#
# Required environment:
#   SPOT_HOST   hostname or IP
# Optional:
#   SPOT_USER   default: ubuntu
#   SPOT_PORT   default: 22
#   SPOT_DIR    default: /home/$SPOT_USER/scheherazade
#   SPOT_KEY    default: .secrets/id_ed25519 if present
#   SPOT_KNOWN_HOSTS  default: .secrets/known_hosts
#
# Usage:
#   scripts/cloud.sh push                 # sync code (not runs/ or scenes/)
#   scripts/cloud.sh pull                 # sync runs/ back
#   scripts/cloud.sh run -- <command>     # run a command in SPOT_DIR
#   scripts/cloud.sh probe                # write runs/probe.json on the box
#   scripts/cloud.sh bootstrap            # install deps + build pbrt
#   scripts/cloud.sh scene pbrt-book      # sparse-checkout one scene
set -euo pipefail

: "${SPOT_HOST:?set SPOT_HOST to the render box}"
SPOT_USER="${SPOT_USER:-ubuntu}"
SPOT_PORT="${SPOT_PORT:-22}"
SPOT_DIR="${SPOT_DIR:-/home/$SPOT_USER/scheherazade}"

SPOT_KEY="${SPOT_KEY:-.secrets/id_ed25519}"
SPOT_KNOWN_HOSTS="${SPOT_KNOWN_HOSTS:-.secrets/known_hosts}"
SSH_CMD="ssh -p $SPOT_PORT -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=$SPOT_KNOWN_HOSTS"
if [ -n "$SPOT_KEY" ] && [ -f "$SPOT_KEY" ]; then
  SSH_CMD="$SSH_CMD -i $SPOT_KEY"
fi
SSH=($SSH_CMD "$SPOT_USER@$SPOT_HOST")
RSYNC=(rsync -az -e "$SSH_CMD")
REMOTE="$SPOT_USER@$SPOT_HOST:$SPOT_DIR/"

ACTION="${1:?usage: cloud.sh push|pull|run|probe|bootstrap|scene ...}"
shift || true

case "$ACTION" in
  push)
    "${RSYNC[@]}" \
      --exclude runs --exclude scenes --exclude .venv --exclude .secrets \
      --exclude __pycache__ --exclude .pytest_cache \
      ./ "$REMOTE"
    ;;
  pull)
    "${RSYNC[@]}" "$REMOTE/runs/" runs/
    ;;
  run)
    if [ "${1:-}" = "--" ]; then shift; fi
    "${SSH[@]}" "cd $SPOT_DIR && $*"
    ;;
  probe)
    "${SSH[@]}" "cd $SPOT_DIR && mkdir -p runs && ./scripts/probe_box.sh runs/probe.json"
    ;;
  bootstrap)
    "${SSH[@]}" "cd $SPOT_DIR && ./scripts/bootstrap_box.sh"
    ;;
  scene)
    "${SSH[@]}" "cd $SPOT_DIR && ./scripts/fetch_scene.sh $*"
    ;;
  *)
    echo "unknown action: $ACTION" >&2
    exit 2
    ;;
esac
