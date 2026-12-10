#!/usr/bin/env bash
set -euo pipefail

repo=${SEAWEEDFS_CSD_REPO:-}
if [[ -z "$repo" ]]; then
    repo=$(git rev-parse --show-toplevel 2>/dev/null || true)
fi
if [[ -z "$repo" || ! -x "$repo/csd-experiments/scripts/deploy_mixed_cluster.sh" ]]; then
    printf 'set SEAWEEDFS_CSD_REPO to the seaweedfs_csdsdk checkout\n' >&2
    exit 2
fi

exec "$repo/csd-experiments/scripts/deploy_mixed_cluster.sh" "$@"
