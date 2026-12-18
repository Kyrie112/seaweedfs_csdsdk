#!/usr/bin/env bash
# Deploy an isolated mixed cluster and run the complete E1 correctness matrix.
set -euo pipefail

ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
SSH_USER=${SSH_USER:-dess}
SSH_KEY=${SSH_KEY:?set SSH_KEY to the temporary deployment key}
WEED_BIN=${WEED_BIN:-/home/tan/new_workspace/tmpbuild/weed_e1_static}
AGENT_BIN=${AGENT_BIN:-/home/tan/new_workspace/tmpbuild/csd_agent_consistency_v2}
XCLBIN_BIN=${XCLBIN_BIN:-/home/tan/new_workspace/tmpbuild/file_sum64_v2.xclbin}
TOPK_XCLBIN_BIN=${TOPK_XCLBIN_BIN:-/home/tan/new_workspace/tmpbuild/real_image_topk.xclbin}
NODES_FILE=${NODES_FILE:-"$ROOT_DIR/csd-experiments/deploy/e1-mixed-cluster.nodes"}
REMOTE_DIR=${REMOTE_DIR:-/home/dess/seaweed-e1}
COMPUTE_SCRIPT_DIR=${COMPUTE_SCRIPT_DIR:-/home/dess/e1_compute}
S3_PORT=${S3_PORT:-18333}
RESULT_DIR=${RESULT_DIR:-"$ROOT_DIR/csd-experiments/results/e1"}
WORK_DIR=${WORK_DIR:-/tmp/seaweed-e1}
OUTPUT_DIR="$WORK_DIR/partials"

export SEAWEEDFS_CSD_REPO="$ROOT_DIR"
export SSH_KEY SSH_USER NODES_FILE REMOTE_DIR WEED_BIN AGENT_BIN
export XCLBIN_BIN AGENT_KIND=hardware AGENT_CACHE_POLICY=direct
export COMPUTE_SCRIPT_DIR DEFAULT_REPLICATION=000 FILER_MAX_MB=1
export VOLUME_IDLE_TIMEOUT=0 VOLUME_MAX=8 VOLUME_SIZE_MB=256

DEPLOY="$ROOT_DIR/skills/deploy-mixed-smartssd-cluster/scripts/deploy_cluster.sh"
SSH_OPTS=(-i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=10)
SCP_OPTS=(-i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no)
S3_PID=""

mkdir -p "$RESULT_DIR" "$WORK_DIR" "$OUTPUT_DIR"
rm -f "$OUTPUT_DIR"/*.csv "$OUTPUT_DIR"/references-topk.txt
exec > >(tee "$RESULT_DIR/run.log") 2>&1

cleanup() {
    if [[ -n "$S3_PID" ]]; then
        kill "$S3_PID" 2>/dev/null || true
        wait "$S3_PID" 2>/dev/null || true
    fi
}
trap cleanup EXIT

log() {
    printf '[E1] %s\n' "$*"
}

read_nodes() {
    awk '!/^[[:space:]]*#/ && NF {print $1, $2}' "$NODES_FILE"
}

install_compute_scripts() {
    local ip
    while read -r _ ip; do
        log "installing compute scripts on $ip"
        ssh "${SSH_OPTS[@]}" "$SSH_USER@$ip" \
            "mkdir -p '$COMPUTE_SCRIPT_DIR/src'" </dev/null
        scp "${SCP_OPTS[@]}" -q \
            "$ROOT_DIR/csd-experiments/tools/rawsum64.sh" \
            "$ROOT_DIR/csd-experiments/tools/real_image_topk.sh" \
            "$ROOT_DIR/csd-experiments/tools/host_rawsum64.cpp" \
            "$ROOT_DIR/smartssd/src/real_image_topk_host_bench.cpp" \
            "$ROOT_DIR/smartssd/src/real_image_topk.h" \
            "$ROOT_DIR/smartssd/src/image_topk.h" \
            "$SSH_USER@$ip:$COMPUTE_SCRIPT_DIR/src/" </dev/null
        ssh "${SSH_OPTS[@]}" "$SSH_USER@$ip" \
            "set -e; cd '$COMPUTE_SCRIPT_DIR'; \
             g++ -O2 -std=c++17 -o rawsum64_host src/host_rawsum64.cpp; \
             g++ -O2 -std=c++17 -Isrc -o real_image_topk_host src/real_image_topk_host_bench.cpp; \
             cp src/rawsum64.sh rawsum64.sh; \
             cp src/real_image_topk.sh real_image_topk.sh; \
             chmod +x rawsum64.sh real_image_topk.sh rawsum64_host real_image_topk_host" </dev/null
    done < <(read_nodes)
}

wait_agent_log() {
    local expected=$1
    ssh "${SSH_OPTS[@]}" "$SSH_USER@192.168.0.11" \
        "grep -q '$expected' '$REMOTE_DIR/logs/agent.log'" || {
        log "agent did not report: $expected"
        exit 1
    }
}

run_phase() {
    local mode=$1
    local output=$2
    local expected_agent=$3

    log "running E1 mode=$mode"
    PYTHONPATH=/home/tan/new_workspace/.deps \
        python3 -u "$ROOT_DIR/csd-experiments/scripts/run_e1.py" \
        --mode="$mode" \
        --filer=http://192.168.0.9:8888 \
        --s3="http://127.0.0.1:$S3_PORT" \
        --agent=http://192.168.0.11:18090 \
        --data-node=192.168.0.11:8080 \
        --replication=000 \
        --partial="$output" \
        --code-commit="${CODE_COMMIT:-working-tree}" \
        --agent-commit="${AGENT_COMMIT:-working-tree-build}" \
        --agent-binary-sha256="$(sha256sum "$AGENT_BIN" | awk '{print $1}')" \
        --xclbin-sha256="$(sha256sum "$expected_agent" | awk '{print $1}')" \
        --topology="tan09-master+filer+storage;tan10-storage;tan11-smartssd"
}

log "closing any pre-existing E1 cluster state"
ALLOW_DESTRUCTIVE=1 "$DEPLOY" clean

log "starting sum-capable E1 cluster"
TOPK_XCLBIN_BIN="" "$DEPLOY" install
TOPK_XCLBIN_BIN="" "$DEPLOY" start
TOPK_XCLBIN_BIN="" "$DEPLOY" verify
wait_agent_log "file_sum64 args="
install_compute_scripts

log "starting local S3 gateway on 127.0.0.1:$S3_PORT"
"$WEED_BIN" s3 \
    -port="$S3_PORT" \
    -filer=192.168.0.9:8888 \
    -localSocket="$WORK_DIR/s3.sock" \
    > "$WORK_DIR/s3.log" 2>&1 &
S3_PID=$!
for _ in $(seq 1 60); do
    if (echo >/dev/tcp/127.0.0.1/"$S3_PORT") >/dev/null 2>&1; then
        break
    fi
    sleep 0.5
done
(echo >/dev/tcp/127.0.0.1/"$S3_PORT") >/dev/null 2>&1 ||
    { log "S3 gateway failed"; cat "$WORK_DIR/s3.log"; exit 1; }

run_phase sum "$OUTPUT_DIR/sum.csv" "$XCLBIN_BIN"
run_phase errors "$OUTPUT_DIR/errors-sum.csv" "$XCLBIN_BIN"

log "switching agent to real_image_topk"
"$DEPLOY" stop
TOPK_XCLBIN_BIN="$TOPK_XCLBIN_BIN" "$DEPLOY" install
TOPK_XCLBIN_BIN="$TOPK_XCLBIN_BIN" "$DEPLOY" start
TOPK_XCLBIN_BIN="$TOPK_XCLBIN_BIN" "$DEPLOY" verify
wait_agent_log "real_image_topk FPGA=ready"

run_phase topk "$OUTPUT_DIR/topk.csv" "$TOPK_XCLBIN_BIN"
run_phase errors-topk "$OUTPUT_DIR/errors-topk.csv" "$TOPK_XCLBIN_BIN"

log "generating E1 summary"
PYTHONPATH=/home/tan/new_workspace/.deps \
    python3 "$ROOT_DIR/csd-experiments/scripts/analyze_e1.py" \
    --partials-dir "$OUTPUT_DIR" \
    --result-dir "$RESULT_DIR"

log "E1 complete; result directory: $RESULT_DIR"
