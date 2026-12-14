#!/usr/bin/env bash
# Compatibility CPU-Script path for CIFAR-10 image retrieval.
#
# SeaweedFS creates a temporary file for each chunk and forwards q/k/rec/base_off
# through SEAWEED_COMPUTE_PARAM_* variables. The C++ helper computes local hits;
# base_off makes chunk-local indices globally comparable before filer merging.
set -euo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
QUERY_FILE=$(mktemp "${TMPDIR:-/tmp}/real-image-query-XXXXXX")
trap 'rm -f "$QUERY_FILE"' EXIT

python3 - "$SEAWEED_COMPUTE_PARAM_Q" "$QUERY_FILE" <<'PY'
import base64
import sys

raw = base64.b64decode(sys.argv[1], validate=True)
with open(sys.argv[2], "wb") as output:
    output.write(raw)
PY

OUTPUT=$(
    "$SCRIPT_DIR/real_image_topk_host" \
        "$1" "$QUERY_FILE" \
        "${SEAWEED_COMPUTE_PARAM_K:-5}" 1 \
        "${SEAWEED_COMPUTE_PARAM_BASE_OFF:-0}"
)
printf '%s\n' "$OUTPUT" | sed -n '1{s/^result=//;p;}'
