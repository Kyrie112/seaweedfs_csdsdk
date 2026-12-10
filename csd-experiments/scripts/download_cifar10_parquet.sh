#!/usr/bin/env bash
# Download the public CIFAR-10 test shard used by the real-image SmartSSD test.
set -euo pipefail

OUT_DIR=${OUT_DIR:-/home/tan/new_workspace/datasets/cifar10/hf}
URL=${CIFAR10_URL:-https://hf-mirror.com/datasets/uoft-cs/cifar10/resolve/main/plain_text/test-00000-of-00001.parquet}
EXPECTED_SHA256=841389e6f2d64f28bf17310e430aebac20ec3ba611a3c5e231dc93c645ce84de
OUTPUT="$OUT_DIR/cifar10-test.parquet"

mkdir -p "$OUT_DIR"
if [[ ! -s "$OUTPUT" ]]; then
    curl -fL --retry 3 --connect-timeout 20 -o "$OUTPUT" "$URL"
fi

actual=$(sha256sum "$OUTPUT" | awk '{print $1}')
if [[ "$actual" != "$EXPECTED_SHA256" ]]; then
    printf 'CIFAR-10 checksum mismatch: got %s want %s\n' \
        "$actual" "$EXPECTED_SHA256" >&2
    exit 1
fi
printf 'CIFAR-10 test shard ready: %s (%s bytes)\n' \
    "$OUTPUT" "$(stat -c %s "$OUTPUT")"
