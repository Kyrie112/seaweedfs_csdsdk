#!/usr/bin/env bash
# Synthesize and link the real-image top-k kernel for the SmartSSD U.2 shell.
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
OUT_DIR=${OUT_DIR:-/mnt/smartssd/fpga-build/real_image_topk}
VITIS=${VITIS:-/home/dess/workspace/dess_smartssd_setups/Vitis/2022.2}
PLATFORM=${PLATFORM:-/opt/xilinx/platforms/xilinx_u2_gen3x4_xdma_gc_2_202110_1/xilinx_u2_gen3x4_xdma_gc_2_202110_1.xpfm}

mkdir -p "$OUT_DIR"

"$VITIS/bin/v++" -c -t hw --platform "$PLATFORM" \
    -k real_image_topk \
    --temp_dir "$OUT_DIR/temp" \
    -o "$OUT_DIR/real_image_topk.xo" \
    "$ROOT/src/real_image_topk_kernel.cpp"

"$VITIS/bin/v++" --link -t hw --platform "$PLATFORM" \
    -k real_image_topk \
    --temp_dir "$OUT_DIR/temp" \
    -o "$OUT_DIR/real_image_topk.xclbin" \
    "$OUT_DIR/real_image_topk.xo"
