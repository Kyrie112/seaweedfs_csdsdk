#!/usr/bin/env bash
# Deploy the E4 two-CSD mixed cluster, run Sum and Top-K chunk/fan-out experiments,
# then aggregate the measurements into the E4 result directory.
set -euo pipefail

ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
SSH_USER=${SSH_USER:-dess}
SSH_KEY=${SSH_KEY:?set SSH_KEY to a temporary E4 deployment key}
NODES_FILE=${NODES_FILE:-"$ROOT_DIR/csd-experiments/deploy/e4-mixed-cluster.nodes"}
REMOTE_DIR=${REMOTE_DIR:-/home/dess/seaweed-e4}
WEED_BIN=${WEED_BIN:-/home/tan/new_workspace/tmpbuild/weed_e4_static}
AGENT_BIN=${AGENT_BIN:-/home/tan/new_workspace/tmpbuild/csd_agent_e4}
XCLBIN_BIN=${XCLBIN_BIN:-/home/tan/new_workspace/tmpbuild/file_sum64_v2.xclbin}
TOPK_XCLBIN_BIN=${TOPK_XCLBIN_BIN:-/home/tan/new_workspace/tmpbuild/real_image_topk.xclbin}
COMPUTE_SCRIPT_DIR=${COMPUTE_SCRIPT_DIR:-/home/dess/e1_compute}
DATASET_MANIFEST=${DATASET_MANIFEST:-/home/tan/new_workspace/tmpbuild/e4_image_data/manifest.json}
RESULT_DIR=${RESULT_DIR:-"$ROOT_DIR/csd-experiments/results/e4"}
WORK_DIR=${WORK_DIR:-/tmp/seaweed-e4}
OUTPUT_DIR="$WORK_DIR/partials"
REPS=${REPS:-5}
CHUNK_COUNTS=${CHUNK_COUNTS:-1,4,8,16,32}
FANOUTS=${FANOUTS:-1,2,4,8}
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

mkdir -p "$RESULT_DIR" "$WORK_DIR" "$OUTPUT_DIR"
exec > >(tee "$RESULT_DIR/run.log") 2>&1

log() {
    printf '[E4] %s\n' "$*"
}

deploy_cluster() {
    local action=$1
    # Use ${2-default} so an explicitly empty argument selects the sum-only
    # deployment instead of falling back to the default top-k xclbin.
    local topk=${2-"$TOPK_XCLBIN_BIN"}
    SEAWEEDFS_CSD_REPO="$ROOT_DIR" \
        SSH_KEY="$SSH_KEY" SSH_USER="$SSH_USER" \
        NODES_FILE="$NODES_FILE" REMOTE_DIR="$REMOTE_DIR" \
        WEED_BIN="$WEED_BIN" AGENT_BIN="$AGENT_BIN" \
        XCLBIN_BIN="$XCLBIN_BIN" TOPK_XCLBIN_BIN="$topk" \
        AGENT_KIND=hardware AGENT_CACHE_POLICY=direct AGENT_MEMORY_PATH=p2p \
        COMPUTE_SCRIPT_DIR="$COMPUTE_SCRIPT_DIR" \
        DEFAULT_REPLICATION=002 FILER_MAX_MB=8 \
        VOLUME_IDLE_TIMEOUT=0 VOLUME_MAX=8 VOLUME_SIZE_MB=1024 \
        "$DEPLOY" "$action"
}

wait_agent_log() {
    local expected=$1
    local ip
    for ip in "$CSD1_IP" "$CSD2_IP"; do
        ssh "${SSH_OPTS[@]}" "$SSH_USER@$ip" \
            "for _ in \$(seq 1 90); do grep -q '$expected' '$REMOTE_DIR/logs/agent.log' && exit 0; sleep 1; done; exit 1" \
            </dev/null || {
                log "agent on $ip did not report: $expected"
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

for required in "$SSH_KEY" "$WEED_BIN" "$AGENT_BIN" "$XCLBIN_BIN" "$TOPK_XCLBIN_BIN" "$DATASET_MANIFEST"; do
    [[ -e "$required" ]] || {
        log "missing required input: $required"
        exit 1
    }
done

if [[ "$CLEAN_START" == 1 ]]; then
    log "cleaning dedicated E4 cluster state"
    ALLOW_DESTRUCTIVE=1 deploy_cluster clean "$TOPK_XCLBIN_BIN"
else
    log "stopping any previous E4 cluster"
    deploy_cluster stop "$TOPK_XCLBIN_BIN" || true
fi

CODE_COMMIT=${CODE_COMMIT:-"$(git -C "$ROOT_DIR" rev-parse --short HEAD)+e4-worktree"}
AGENT_COMMIT=${AGENT_COMMIT:-working-tree-build}
AGENT_SHA=$(sha256sum "$AGENT_BIN" | awk '{print $1}')
SUM_XCLBIN_SHA=$(sha256sum "$XCLBIN_BIN" | awk '{print $1}')
TOPK_XCLBIN_SHA=$(sha256sum "$TOPK_XCLBIN_BIN" | awk '{print $1}')

log "starting Sum deployment (file_sum64 FPGA)"
deploy_cluster install ""
deploy_cluster start ""
deploy_cluster verify ""
wait_agent_log "file_sum64 args="

log "running E4 rawsum64 matrix"
python3 -u "$ROOT_DIR/csd-experiments/scripts/run_e4.py" \
    --operator rawsum64 \
    --manifest "$DATASET_MANIFEST" \
    --filer "http://$CPU_IP:8888" \
    --master "http://$CPU_IP:9333" \
    --agent-urls "http://$CSD1_IP:18090,http://$CSD2_IP:18090" \
    --output "$OUTPUT_DIR/sum.csv" \
    --reps "$REPS" \
    --chunk-counts "$CHUNK_COUNTS" \
    --fanouts "$FANOUTS" \
    --replication 002 \
    --code-commit "$CODE_COMMIT" \
    --agent-commit "$AGENT_COMMIT" \
    --agent-sha256 "$AGENT_SHA" \
    --xclbin-sha256 "$SUM_XCLBIN_SHA" \
    --topology "$TOPOLOGY"
copy_logs sum

log "switching both CSD agents to real_image_topk"
deploy_cluster stop "$TOPK_XCLBIN_BIN"
deploy_cluster install "$TOPK_XCLBIN_BIN"
deploy_cluster start "$TOPK_XCLBIN_BIN"
deploy_cluster verify "$TOPK_XCLBIN_BIN"
wait_agent_log "real_image_topk FPGA=ready"

log "running E4 real_image_topk matrix"
python3 -u "$ROOT_DIR/csd-experiments/scripts/run_e4.py" \
    --operator real_image_topk \
    --manifest "$DATASET_MANIFEST" \
    --filer "http://$CPU_IP:8888" \
    --master "http://$CPU_IP:9333" \
    --agent-urls "http://$CSD1_IP:18090,http://$CSD2_IP:18090" \
    --output "$OUTPUT_DIR/topk.csv" \
    --reps "$REPS" \
    --chunk-counts "$CHUNK_COUNTS" \
    --fanouts "$FANOUTS" \
    --replication 002 \
    --code-commit "$CODE_COMMIT" \
    --agent-commit "$AGENT_COMMIT" \
    --agent-sha256 "$AGENT_SHA" \
    --xclbin-sha256 "$TOPK_XCLBIN_SHA" \
    --topology "$TOPOLOGY"
copy_logs topk

if [[ "$SMOKE_ONLY" == 1 ]]; then
    log "E4 smoke complete; skipping formal aggregation"
    exit 0
fi

log "aggregating E4 measurements and generating report"
python3 -u "$ROOT_DIR/csd-experiments/scripts/analyze_e4.py" \
    --sum "$OUTPUT_DIR/sum.csv" \
    --topk "$OUTPUT_DIR/topk.csv" \
    --dataset-manifest "$DATASET_MANIFEST" \
    --result-dir "$RESULT_DIR" \
    --code-commit "$CODE_COMMIT" \
    --agent-commit "$AGENT_COMMIT" \
    --agent-sha256 "$AGENT_SHA" \
    --sum-xclbin-sha256 "$SUM_XCLBIN_SHA" \
    --topk-xclbin-sha256 "$TOPK_XCLBIN_SHA" \
    --topology "$TOPOLOGY"

log "E4 complete; results: $RESULT_DIR"
