#!/usr/bin/env bash
# Download either the public CIFAR-10 train or test Parquet shard.
set -euo pipefail

SPLIT=${1:-test}
OUT_DIR=${OUT_DIR:-/home/tan/new_workspace/datasets/cifar10/hf}

case "$SPLIT" in
    test)
        FILE=test-00000-of-00001.parquet
        EXPECTED_SHA256=841389e6f2d64f28bf17310e430aebac20ec3ba611a3c5e231dc93c645ce84de
        ;;
    train)
        FILE=train-00000-of-00001.parquet
        EXPECTED_SHA256=8428b53a88a11ac374111006708df51469e315a22ac6d66470afd9c78d2ae883
        ;;
    *)
        printf 'usage: %s [train|test]\n' "$0" >&2
        exit 2
        ;;
esac

URL=${CIFAR10_URL:-"https://hf-mirror.com/datasets/uoft-cs/cifar10/resolve/main/plain_text/$FILE"}
OUTPUT="$OUT_DIR/cifar10-$SPLIT.parquet"
mkdir -p "$OUT_DIR"

if [[ ! -s "$OUTPUT" ]]; then
    curl -fL --retry 3 --connect-timeout 20 -o "$OUTPUT" "$URL"
fi

actual=$(sha256sum "$OUTPUT" | awk '{print $1}')
if [[ "$actual" != "$EXPECTED_SHA256" ]]; then
    printf 'CIFAR-10 %s checksum mismatch: got %s want %s\n' \
        "$SPLIT" "$actual" "$EXPECTED_SHA256" >&2
    exit 1
fi
printf 'CIFAR-10 %s shard ready: %s (%s bytes)\n' \
    "$SPLIT" "$OUTPUT" "$(stat -c %s "$OUTPUT")"
