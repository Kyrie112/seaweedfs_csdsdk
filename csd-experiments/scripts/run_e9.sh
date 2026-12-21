#!/usr/bin/env bash
# Run the E9 eight-size host/CSD cost-model validation experiment.
set -euo pipefail

ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
SSH_USER=${SSH_USER:-dess}
SSH_KEY=${SSH_KEY:?set SSH_KEY to a temporary E9 deployment key}
NODES_FILE=${NODES_FILE:-"$ROOT_DIR/csd-experiments/deploy/e9-mixed-cluster.nodes"}
REMOTE_DIR=${REMOTE_DIR:-/home/dess/seaweed-e9}
WEED_BIN=${WEED_BIN:-/home/tan/new_workspace/tmpbuild/weed_e6_static}
AGENT_BIN=${AGENT_BIN:-/home/tan/new_workspace/tmpbuild/csd_agent_e9}
TOPK_XCLBIN_BIN=${TOPK_XCLBIN_BIN:-/home/tan/new_workspace/tmpbuild/real_image_topk.xclbin}
HOST_BENCH=${HOST_BENCH:-"$ROOT_DIR/smartssd/build/real_image_topk_host_bench"}
RESULT_DIR=${RESULT_DIR:-"$ROOT_DIR/csd-experiments/results/e9"}
WORK_DIR=${WORK_DIR:-/home/tan/new_workspace/tmpbuild/e9_work}
DATASET_DIR=${DATASET_DIR:-/home/tan/new_workspace/tmpbuild/e9_image_data}
OUTPUT_DIR="$WORK_DIR/partials"
REPETITIONS=${REPETITIONS:-3}
SMOKE_ONLY=${SMOKE_ONLY:-0}
CLEAN_START=${CLEAN_START:-0}
KEEP_CLUSTERS=${KEEP_CLUSTERS:-0}

CPU_IP=192.168.0.9
CSD1_IP=192.168.0.10
CSD2_IP=192.168.0.11
TOPOLOGY="tan09-master+filer+storage;tan10-smartssd;tan11-smartssd"
DEPLOY="$ROOT_DIR/skills/deploy-mixed-smartssd-cluster/scripts/deploy_cluster.sh"
SSH_OPTS=(-i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=10)
SCP_OPTS=(-i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no)

mkdir -p "$RESULT_DIR" "$WORK_DIR" "$OUTPUT_DIR" "$WORK_DIR/downloads"
exec > >(tee "$RESULT_DIR/run.log") 2>&1

log() {
    printf '[E9] %s\n' "$*"
}

deploy_cluster() {
    local action=$1
    SEAWEEDFS_CSD_REPO="$ROOT_DIR" \
        SSH_KEY="$SSH_KEY" SSH_USER="$SSH_USER" \
        NODES_FILE="$NODES_FILE" REMOTE_DIR="$REMOTE_DIR" \
        WEED_BIN="$WEED_BIN" AGENT_BIN="$AGENT_BIN" \
        TOPK_XCLBIN_BIN="$TOPK_XCLBIN_BIN" \
        AGENT_KIND=hardware AGENT_CACHE_POLICY=direct AGENT_MEMORY_PATH=p2p \
        COMPUTE_SCRIPT_DIR=/home/dess/e1_compute COMPUTE_CSD_STRICT=1 \
        DEFAULT_REPLICATION=002 FILER_MAX_MB=8 \
        VOLUME_IDLE_TIMEOUT=0 VOLUME_MAX=8 VOLUME_SIZE_MB=1024 \
        "$DEPLOY" "$action"
}

wait_agent_log() {
    local ip
    for ip in "$CSD1_IP" "$CSD2_IP"; do
        ssh "${SSH_OPTS[@]}" "$SSH_USER@$ip" \
            "for _ in \$(seq 1 90); do grep -q 'real_image_topk FPGA=ready' '$REMOTE_DIR/logs/agent.log' && exit 0; sleep 1; done; exit 1" \
            </dev/null || {
                log "agent on $ip did not report Top-K readiness"
                return 1
            }
    done
}

copy_logs() {
    local tag=$1
    scp "${SCP_OPTS[@]}" -q "$SSH_USER@$CSD1_IP:$REMOTE_DIR/logs/agent.log" \
        "$RESULT_DIR/agent-tan10-$tag.log" || true
    scp "${SCP_OPTS[@]}" -q "$SSH_USER@$CSD2_IP:$REMOTE_DIR/logs/agent.log" \
        "$RESULT_DIR/agent-tan11-$tag.log" || true
    scp "${SCP_OPTS[@]}" -q "$SSH_USER@$CSD1_IP:$REMOTE_DIR/logs/volume.log" \
        "$RESULT_DIR/volume-tan10-$tag.log" || true
    scp "${SCP_OPTS[@]}" -q "$SSH_USER@$CSD2_IP:$REMOTE_DIR/logs/volume.log" \
        "$RESULT_DIR/volume-tan11-$tag.log" || true
    scp "${SCP_OPTS[@]}" -q "$SSH_USER@$CPU_IP:$REMOTE_DIR/logs/filer.log" \
        "$RESULT_DIR/filer-$tag.log" || true
}

cleanup() {
    if [[ "$KEEP_CLUSTERS" == 1 ]]; then
        return
    fi
    deploy_cluster stop >/dev/null 2>&1 || true
}
trap cleanup EXIT

for required in "$SSH_KEY" "$WEED_BIN" "$AGENT_BIN" "$TOPK_XCLBIN_BIN" "$HOST_BENCH"; do
    [[ -e "$required" ]] || {
        log "missing required input: $required"
        exit 1
    }
done

if [[ "$CLEAN_START" == 1 ]]; then
    log "cleaning dedicated E9 cluster state"
    ALLOW_DESTRUCTIVE=1 deploy_cluster clean
else
    log "stopping any previous E9 cluster"
    deploy_cluster stop || true
fi

CODE_COMMIT=${CODE_COMMIT:-"$(git -C "$ROOT_DIR" rev-parse --short HEAD)+e9-worktree"}
AGENT_COMMIT=${AGENT_COMMIT:-"$CODE_COMMIT"}
AGENT_SHA=$(sha256sum "$AGENT_BIN" | awk '{print $1}')
TOPK_SHA=$(sha256sum "$TOPK_XCLBIN_BIN" | awk '{print $1}')

log "installing and starting E9 mixed cluster"
deploy_cluster install
deploy_cluster start
deploy_cluster verify
wait_agent_log

log "preparing canonical eight-size E9 dataset"
python3 "$ROOT_DIR/csd-experiments/scripts/prepare_e9_dataset.py" \
    --work "$DATASET_DIR" \
    --host-bin "$HOST_BENCH" \
    --output "$DATASET_DIR/manifest.json"

smoke_arg=()
if [[ "$SMOKE_ONLY" == 1 ]]; then
    smoke_arg=(--smoke)
fi

python3 -u "$ROOT_DIR/csd-experiments/scripts/run_e9.py" \
    --manifest "$DATASET_DIR/manifest.json" \
    --raw-output "$OUTPUT_DIR/raw.csv" \
    --layouts-output "$OUTPUT_DIR/layouts.json" \
    --work "$WORK_DIR/downloads" \
    --filer "http://$CPU_IP:8888" \
    --master "http://$CPU_IP:9333" \
    --agents "http://$CSD1_IP:18090,http://$CSD2_IP:18090" \
    --host-bin "$HOST_BENCH" \
    --repetitions "$REPETITIONS" \
    --replication 002 \
    --code-commit "$CODE_COMMIT" \
    --agent-commit "$AGENT_COMMIT" \
    --agent-binary-sha256 "$AGENT_SHA" \
    --xclbin-sha256 "$TOPK_SHA" \
    --topology "$TOPOLOGY" \
    "${smoke_arg[@]}"
copy_logs main

if [[ "$SMOKE_ONLY" == 1 ]]; then
    log "E9 smoke complete; skipping formal aggregation"
    exit 0
fi

log "fitting E9 cost models and validating against E3/E4"
python3 -u "$ROOT_DIR/csd-experiments/scripts/analyze_e9.py" \
    --raw "$OUTPUT_DIR/raw.csv" \
    --layouts "$OUTPUT_DIR/layouts.json" \
    --dataset-manifest "$DATASET_DIR/manifest.json" \
    --e3 "$ROOT_DIR/csd-experiments/results/e3/raw.csv" \
    --e4 "$ROOT_DIR/csd-experiments/results/e4/raw.csv" \
    --result-dir "$RESULT_DIR" \
    --code-commit "$CODE_COMMIT" \
    --agent-commit "$AGENT_COMMIT" \
    --agent-sha256 "$AGENT_SHA" \
    --xclbin-sha256 "$TOPK_SHA" \
    --topology "$TOPOLOGY"

log "E9 complete; results: $RESULT_DIR"
