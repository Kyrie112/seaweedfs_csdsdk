#!/usr/bin/env bash
# Build/deploy the isolated E3 CPU and SmartSSD clusters, then run the
# host-versus-near-storage CPU/bandwidth experiment in direct and auto phases.
set -euo pipefail

ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
SSH_USER=${SSH_USER:-dess}
SSH_KEY=${SSH_KEY:?set SSH_KEY to the temporary E3 deployment key}
CPU_NODES_FILE=${CPU_NODES_FILE:-"$ROOT_DIR/csd-experiments/deploy/e3-cpu-cluster.nodes"}
P2P_NODES_FILE=${P2P_NODES_FILE:-"$ROOT_DIR/csd-experiments/deploy/e3-p2p-cluster.nodes"}
CPU_REMOTE_DIR=${CPU_REMOTE_DIR:-/home/dess/seaweed-e3-cpu}
P2P_REMOTE_DIR=${P2P_REMOTE_DIR:-/home/dess/seaweed-e3-p2p}
CPU_DATA_DIR=${CPU_DATA_DIR:-/mnt/smartssd/seaweed-e3-cpu-data}
P2P_DATA_DIR=${P2P_DATA_DIR:-/mnt/smartssd/seaweed-m1-p2p-data/e3-data}
CPU_IP=${CPU_IP:-192.168.0.10}
P2P_IP=${P2P_IP:-192.168.0.11}
COMPUTE_SCRIPT_DIR=${COMPUTE_SCRIPT_DIR:-/home/dess/e1_compute}

WEED_BIN=${WEED_BIN:-/home/tan/new_workspace/tmpbuild/weed_e3_static}
AGENT_BIN=${AGENT_BIN:-/tmp/seaweed-e3/csd_agent}
XCLBIN_BIN=${XCLBIN_BIN:-/home/tan/new_workspace/tmpbuild/file_sum64_v2.xclbin}
TOPK_XCLBIN_BIN=${TOPK_XCLBIN_BIN:-/home/tan/new_workspace/tmpbuild/real_image_topk.xclbin}
HOST_BIN=${HOST_BIN:-"$ROOT_DIR/smartssd/build/real_image_topk_host_bench"}
DATASET_MANIFEST=${DATASET_MANIFEST:-/home/tan/new_workspace/tmpbuild/m1_image_data/manifest.json}

RESULT_DIR=${RESULT_DIR:-"$ROOT_DIR/csd-experiments/results/e3"}
WORK_DIR=${WORK_DIR:-/tmp/seaweed-e3}
OUTPUT_DIR="$WORK_DIR/partials"
REPS=${REPS:-5}
BURNERS=${BURNERS:-8}
E3_MODE=${E3_MODE:-all}
E3_CPU_LEVELS=${E3_CPU_LEVELS:-unlimited,2core,1core,1core+burn}
E3_BANDWIDTHS=${E3_BANDWIDTHS:-unlimited,100Mbps,50Mbps,20Mbps,10Mbps}
SMOKE_ONLY=${SMOKE_ONLY:-0}
KEEP_CLUSTERS=${KEEP_CLUSTERS:-0}

DEPLOY="$ROOT_DIR/skills/deploy-mixed-smartssd-cluster/scripts/deploy_cluster.sh"
SSH_OPTS=(-i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=10)
SCP_OPTS=(-i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no)

mkdir -p "$RESULT_DIR" "$WORK_DIR" "$OUTPUT_DIR"
exec > >(tee "$RESULT_DIR/run.log") 2>&1

log() {
    printf '[E3] %s\n' "$*"
}

deploy_cluster() {
    local cluster=$1
    local action=$2
    local policy=${3:-direct}
    local nodes_file remote_dir data_dir
    if [[ "$cluster" == cpu ]]; then
        nodes_file=$CPU_NODES_FILE
        remote_dir=$CPU_REMOTE_DIR
        data_dir=$CPU_DATA_DIR
    else
        nodes_file=$P2P_NODES_FILE
        remote_dir=$P2P_REMOTE_DIR
        data_dir=$P2P_DATA_DIR
    fi
    SEAWEEDFS_CSD_REPO="$ROOT_DIR" \
        SSH_KEY="$SSH_KEY" SSH_USER="$SSH_USER" \
        NODES_FILE="$nodes_file" REMOTE_DIR="$remote_dir" \
        WEED_BIN="$WEED_BIN" AGENT_BIN="$AGENT_BIN" \
        XCLBIN_BIN="$XCLBIN_BIN" TOPK_XCLBIN_BIN="$TOPK_XCLBIN_BIN" \
        AGENT_KIND=hardware AGENT_CACHE_POLICY="$policy" \
        AGENT_MEMORY_PATH=p2p COMPUTE_SCRIPT_DIR="$COMPUTE_SCRIPT_DIR" \
        DEFAULT_REPLICATION=000 FILER_MAX_MB=16 \
        VOLUME_IDLE_TIMEOUT=0 VOLUME_MAX=8 VOLUME_SIZE_MB=1024 \
        "$DEPLOY" "$action"
}

wait_p2p_agent() {
    local expected=$1
    ssh "${SSH_OPTS[@]}" "$SSH_USER@$P2P_IP" \
        "for _ in \$(seq 1 60); do grep -q '$expected' '$P2P_REMOTE_DIR/logs/agent.log' && exit 0; sleep 1; done; exit 1"
}

copy_logs() {
    local tag=$1
    scp "${SCP_OPTS[@]}" -q \
        "$SSH_USER@$P2P_IP:$P2P_REMOTE_DIR/logs/agent.log" \
        "$RESULT_DIR/agent-$tag.log" || true
    scp "${SCP_OPTS[@]}" -q \
        "$SSH_USER@$P2P_IP:$P2P_REMOTE_DIR/logs/volume.log" \
        "$RESULT_DIR/p2p-volume-$tag.log" || true
    scp "${SCP_OPTS[@]}" -q \
        "$SSH_USER@$CPU_IP:$CPU_REMOTE_DIR/logs/volume.log" \
        "$RESULT_DIR/cpu-volume-$tag.log" || true
}

cleanup() {
    if [[ "$KEEP_CLUSTERS" == 1 ]]; then
        return
    fi
    deploy_cluster p2p stop >/dev/null 2>&1 || true
    deploy_cluster cpu stop >/dev/null 2>&1 || true
}
trap cleanup EXIT

for required in "$SSH_KEY" "$WEED_BIN" "$AGENT_BIN" "$XCLBIN_BIN" "$TOPK_XCLBIN_BIN" "$HOST_BIN" "$DATASET_MANIFEST"; do
    [[ -e "$required" ]] || {
        log "missing required input: $required"
        exit 1
    }
done

log "stopping any previous E3 clusters"
deploy_cluster p2p stop || true
deploy_cluster cpu stop || true

log "installing and starting CPU/Host cluster on $CPU_IP"
deploy_cluster cpu install direct
deploy_cluster cpu start direct
deploy_cluster cpu verify direct

log "installing and starting P2P cluster on $P2P_IP (cache-policy=direct)"
deploy_cluster p2p install direct
deploy_cluster p2p start direct
deploy_cluster p2p verify direct
wait_p2p_agent "real_image_topk FPGA=ready"

CODE_COMMIT=${CODE_COMMIT:-"$(git -C "$ROOT_DIR" rev-parse --short HEAD)+e3-worktree"}
AGENT_SHA=$(sha256sum "$AGENT_BIN" | awk '{print $1}')
TOPK_SHA=$(sha256sum "$TOPK_XCLBIN_BIN" | awk '{print $1}')
HOST_SHA=$(sha256sum "$HOST_BIN" | awk '{print $1}')
TOPOLOGY="tan10-cpu-cluster;tan11-smartssd-cluster"

log "running direct-agent phase (mode=$E3_MODE reps=$REPS burners=$BURNERS)"
python3 -u "$ROOT_DIR/csd-experiments/scripts/run_e3.py" \
    --phase direct \
    --mode "$E3_MODE" \
    --manifest "$DATASET_MANIFEST" \
    --host-filer "http://$CPU_IP:8888" \
    --cpu-filer "http://$CPU_IP:8888" \
    --p2p-filer "http://$P2P_IP:8888" \
    --host-bin "$HOST_BIN" \
    --work-dir "$WORK_DIR" \
    --output "$OUTPUT_DIR/direct.csv" \
    --reps "$REPS" \
    --burners "$BURNERS" \
    --cpu-levels "$E3_CPU_LEVELS" \
    --bandwidths "$E3_BANDWIDTHS" \
    --code-commit "$CODE_COMMIT" \
    --agent-sha256 "$AGENT_SHA" \
    --xclbin-sha256 "$TOPK_SHA" \
    --topology "$TOPOLOGY"
copy_logs direct

log "switching P2P agent to cache-policy=auto"
deploy_cluster p2p stop direct
deploy_cluster p2p start auto
deploy_cluster p2p verify auto
wait_p2p_agent "real_image_topk FPGA=ready"

log "running auto-agent phase (mode=$E3_MODE reps=$REPS burners=$BURNERS)"
python3 -u "$ROOT_DIR/csd-experiments/scripts/run_e3.py" \
    --phase auto \
    --mode "$E3_MODE" \
    --manifest "$DATASET_MANIFEST" \
    --host-filer "http://$CPU_IP:8888" \
    --cpu-filer "http://$CPU_IP:8888" \
    --p2p-filer "http://$P2P_IP:8888" \
    --host-bin "$HOST_BIN" \
    --work-dir "$WORK_DIR" \
    --output "$OUTPUT_DIR/auto.csv" \
    --reps "$REPS" \
    --burners "$BURNERS" \
    --cpu-levels "$E3_CPU_LEVELS" \
    --bandwidths "$E3_BANDWIDTHS" \
    --code-commit "$CODE_COMMIT" \
    --agent-sha256 "$AGENT_SHA" \
    --xclbin-sha256 "$TOPK_SHA" \
    --topology "$TOPOLOGY"
copy_logs auto

if [[ "$SMOKE_ONLY" == 1 ]]; then
    log "E3 smoke complete; skipping formal aggregation"
    exit 0
fi

log "aggregating E3 measurements and generating report"
python3 -u "$ROOT_DIR/csd-experiments/scripts/analyze_e3.py" \
    --direct "$OUTPUT_DIR/direct.csv" \
    --auto "$OUTPUT_DIR/auto.csv" \
    --result-dir "$RESULT_DIR" \
    --manifest "$DATASET_MANIFEST" \
    --code-commit "$CODE_COMMIT" \
    --agent-sha256 "$AGENT_SHA" \
    --xclbin-sha256 "$TOPK_SHA" \
    --host-sha256 "$HOST_SHA" \
    --topology "$TOPOLOGY"

log "E3 complete; results: $RESULT_DIR"
