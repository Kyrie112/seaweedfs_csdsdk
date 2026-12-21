#!/usr/bin/env bash
# Run the E10 mechanism-ablation suite on an isolated mixed SmartSSD cluster.
set -euo pipefail

ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
SSH_USER=${SSH_USER:-dess}
SSH_KEY=${SSH_KEY:?set SSH_KEY to the temporary E10 deployment key}
NODES_FILE=${NODES_FILE:-"$ROOT_DIR/csd-experiments/deploy/e10-mixed-cluster.nodes"}
NO_CSD_NODES_FILE=${NO_CSD_NODES_FILE:-"$ROOT_DIR/csd-experiments/deploy/e10-no-csd.nodes"}
REMOTE_DIR=${REMOTE_DIR:-/home/dess/seaweed-e10}
WEED_BIN=${WEED_BIN:-/home/tan/new_workspace/tmpbuild/weed_e10_static}
AGENT_BIN=${AGENT_BIN:-/home/tan/new_workspace/tmpbuild/csd_agent_e10}
XCLBIN_BIN=${XCLBIN_BIN:-/home/tan/new_workspace/tmpbuild/file_sum64_v2.xclbin}
TOPK_XCLBIN_BIN=${TOPK_XCLBIN_BIN:-/home/tan/new_workspace/tmpbuild/real_image_topk.xclbin}
COMPUTE_SCRIPT_DIR=${COMPUTE_SCRIPT_DIR:-/home/dess/e10_compute}
DATASET_MANIFEST=${DATASET_MANIFEST:-/home/tan/new_workspace/tmpbuild/e10_image_data/manifest.json}
RESULT_DIR=${RESULT_DIR:-"$ROOT_DIR/csd-experiments/results/e10"}
WORK_DIR=${WORK_DIR:-/tmp/seaweed-e10}
OUTPUT_DIR="$WORK_DIR/partials"
REPS=${REPS:-5}
FANOUT=${FANOUT:-2}
SCHEDULE_CONCURRENCY=${SCHEDULE_CONCURRENCY:-8}
SMOKE_ONLY=${SMOKE_ONLY:-0}
CLEAN_START=${CLEAN_START:-0}
KEEP_CLUSTERS=${KEEP_CLUSTERS:-0}

CPU_IP=192.168.0.9
CSD1_IP=192.168.0.10
CSD2_IP=192.168.0.11
CACHE_NODE_1="$CSD1_IP|/mnt/smartssd/seaweed-e10-data|http://$CSD1_IP:18090"
CACHE_NODE_2="$CSD2_IP|/mnt/smartssd/seaweed-m1-p2p-data/e10-data|http://$CSD2_IP:18090"
TOPOLOGY="tan09-master+filer+storage;tan10-smartssd;tan11-smartssd"
NO_CSD_TOPOLOGY="tan09-master+filer+storage;tan10-storage;tan11-storage"
DEPLOY="$ROOT_DIR/skills/deploy-mixed-smartssd-cluster/scripts/deploy_cluster.sh"
HOST_BENCH="$ROOT_DIR/smartssd/build/real_image_topk_host_bench"
SSH_OPTS=(-i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=10)
SCP_OPTS=(-i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no)
ACTIVE_NODES_FILE="$NODES_FILE"

mkdir -p "$RESULT_DIR" "$WORK_DIR" "$OUTPUT_DIR"
exec > >(tee "$RESULT_DIR/run.log") 2>&1

log() {
    printf '[E10] %s\n' "$*"
}

deploy_cluster() {
    local action=$1
    local nodes_file=${2:-$NODES_FILE}
    local cache_policy=${3:-auto}
    local memory_path=${4:-p2p}
    ACTIVE_NODES_FILE="$nodes_file"
    SEAWEEDFS_CSD_REPO="$ROOT_DIR" \
        SSH_KEY="$SSH_KEY" SSH_USER="$SSH_USER" \
        NODES_FILE="$nodes_file" REMOTE_DIR="$REMOTE_DIR" \
        WEED_BIN="$WEED_BIN" AGENT_BIN="$AGENT_BIN" \
        XCLBIN_BIN="$XCLBIN_BIN" TOPK_XCLBIN_BIN="$TOPK_XCLBIN_BIN" \
        AGENT_KIND=hardware AGENT_CACHE_POLICY="$cache_policy" \
        AGENT_MEMORY_PATH="$memory_path" \
        COMPUTE_SCRIPT_DIR="$COMPUTE_SCRIPT_DIR" COMPUTE_CSD_STRICT=1 \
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

install_compute_scripts() {
    local ip
    for ip in "$CPU_IP" "$CSD1_IP" "$CSD2_IP"; do
        log "installing compute scripts on $ip"
        ssh "${SSH_OPTS[@]}" "$SSH_USER@$ip" \
            "mkdir -p '$COMPUTE_SCRIPT_DIR/src'" </dev/null
        scp "${SCP_OPTS[@]}" -q \
            "$ROOT_DIR/csd-experiments/tools/real_image_topk.sh" \
            "$ROOT_DIR/smartssd/src/real_image_topk_host_bench.cpp" \
            "$ROOT_DIR/smartssd/src/real_image_topk.h" \
            "$ROOT_DIR/smartssd/src/image_topk.h" \
            "$SSH_USER@$ip:$COMPUTE_SCRIPT_DIR/src/" </dev/null
        ssh "${SSH_OPTS[@]}" "$SSH_USER@$ip" \
            "set -e; cd '$COMPUTE_SCRIPT_DIR'; \
             g++ -O2 -std=c++17 -Isrc -o real_image_topk_host src/real_image_topk_host_bench.cpp; \
             cp src/real_image_topk.sh real_image_topk.sh; \
             chmod +x real_image_topk.sh real_image_topk_host" </dev/null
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

restart_full_cluster() {
    local cache_policy=$1
    local memory_path=$2
    local label=$3
    log "restarting full E10 cluster cache_policy=$cache_policy memory_path=$memory_path"
    deploy_cluster stop "$NODES_FILE" "$cache_policy" "$memory_path"
    deploy_cluster start "$NODES_FILE" "$cache_policy" "$memory_path"
    deploy_cluster verify "$NODES_FILE" "$cache_policy" "$memory_path"
    wait_agent_log
    log "cluster ready for $label"
}

run_phase() {
    local phase=$1
    local cache_policy=$2
    local memory_path=$3
    local output=$4
    local topology=$5
    shift 5
    python3 -u "$ROOT_DIR/csd-experiments/scripts/run_e10.py" \
        --phase "$phase" \
        --manifest "$DATASET_MANIFEST" \
        --filer "http://$CPU_IP:8888" \
        --master "http://$CPU_IP:9333" \
        --output "$OUTPUT_DIR/$output" \
        --reps "$REPS" \
        --fanout "$FANOUT" \
        --cache-policy "$cache_policy" \
        --memory-path "$memory_path" \
        --concurrency "$SCHEDULE_CONCURRENCY" \
        --batch-size "$SCHEDULE_CONCURRENCY" \
        --ssh-key "$SSH_KEY" \
        --ssh-user "$SSH_USER" \
        --code-commit "$CODE_COMMIT" \
        --agent-commit "$AGENT_COMMIT" \
        --agent-sha256 "$AGENT_SHA" \
        --xclbin-sha256 "$TOPK_SHA" \
        --topology "$topology" \
        "$@"
}

cleanup() {
    if [[ "$KEEP_CLUSTERS" == 1 ]]; then
        return
    fi
    deploy_cluster stop "$ACTIVE_NODES_FILE" >/dev/null 2>&1 || true
}
trap cleanup EXIT

for required in "$SSH_KEY" "$NODES_FILE" "$NO_CSD_NODES_FILE" "$WEED_BIN" "$AGENT_BIN" "$XCLBIN_BIN" "$TOPK_XCLBIN_BIN" "$HOST_BENCH"; do
    [[ -e "$required" ]] || {
        log "missing required input: $required"
        exit 1
    }
done

if [[ "$SMOKE_ONLY" == 1 ]]; then
    REPS=1
fi

CODE_COMMIT=${CODE_COMMIT:-"$(git -C "$ROOT_DIR" rev-parse --short HEAD)+e10-worktree"}
AGENT_COMMIT=${AGENT_COMMIT:-"$CODE_COMMIT"}
AGENT_SHA=$(sha256sum "$AGENT_BIN" | awk '{print $1}')
TOPK_SHA=$(sha256sum "$TOPK_XCLBIN_BIN" | awk '{print $1}')

log "preparing E10 canonical 64 MiB gallery and eight 8 MiB slices"
python3 "$ROOT_DIR/csd-experiments/scripts/prepare_e10_dataset.py" \
    --host-bin "$HOST_BENCH" \
    --output "$DATASET_MANIFEST"

if [[ "$CLEAN_START" == 1 ]]; then
    log "cleaning dedicated E10 cluster state"
    ALLOW_DESTRUCTIVE=1 deploy_cluster clean "$NODES_FILE" auto p2p
else
    log "stopping any previous E10 cluster"
    deploy_cluster stop "$NODES_FILE" auto p2p || true
fi

log "installing full E10 cluster (2 CSD + 1 storage-only)"
deploy_cluster install "$NODES_FILE" auto p2p
deploy_cluster start "$NODES_FILE" auto p2p
deploy_cluster verify "$NODES_FILE" auto p2p
wait_agent_log
install_compute_scripts

log "running primary ablations: full, no_cross_chunk, no_versioning, no_topk_merge"
run_phase primary auto p2p primary.csv "$TOPOLOGY" \
    --cache-node "$CACHE_NODE_1" --cache-node "$CACHE_NODE_2"
copy_logs primary

log "running adaptive cache matrix with agent cache_policy=auto"
run_phase adaptive auto p2p adaptive-auto.csv "$TOPOLOGY" \
    --cache-node "$CACHE_NODE_1" --cache-node "$CACHE_NODE_2"
copy_logs adaptive-auto

restart_full_cluster direct p2p direct-p2p
log "running adaptive cache matrix with agent cache_policy=direct"
run_phase adaptive direct p2p adaptive-direct.csv "$TOPOLOGY" \
    --cache-node "$CACHE_NODE_1" --cache-node "$CACHE_NODE_2"
copy_logs adaptive-direct

restart_full_cluster buffered p2p buffered-p2p
log "running adaptive cache matrix with agent cache_policy=buffered"
run_phase adaptive buffered p2p adaptive-buffered.csv "$TOPOLOGY" \
    --cache-node "$CACHE_NODE_1" --cache-node "$CACHE_NODE_2"
copy_logs adaptive-buffered

restart_full_cluster auto xrt-host xrt-host
log "running no_p2p ablation with memory_path=xrt-host"
run_phase no-p2p auto xrt-host no-p2p.csv "$TOPOLOGY" \
    --cache-node "$CACHE_NODE_1" --cache-node "$CACHE_NODE_2"
copy_logs no-p2p

restart_full_cluster auto p2p scheduling
log "running scheduling ablations under concurrency=$SCHEDULE_CONCURRENCY"
run_phase scheduling auto p2p scheduling.csv "$TOPOLOGY" \
    --cache-node "$CACHE_NODE_1" --cache-node "$CACHE_NODE_2"
copy_logs scheduling

log "switching all volumes to compute-script mode for no_csd ablation"
deploy_cluster stop "$NODES_FILE" auto p2p
deploy_cluster install "$NO_CSD_NODES_FILE" auto p2p
deploy_cluster start "$NO_CSD_NODES_FILE" auto p2p
deploy_cluster verify "$NO_CSD_NODES_FILE" auto p2p
run_phase no-csd auto p2p no-csd.csv "$NO_CSD_TOPOLOGY"
copy_logs no-csd

if [[ "$SMOKE_ONLY" == 1 ]]; then
    log "E10 smoke complete; skipping formal aggregation"
    exit 0
fi

log "analyzing E10 ablations and generating report"
python3 -u "$ROOT_DIR/csd-experiments/scripts/analyze_e10.py" \
    --raw-dir "$OUTPUT_DIR" \
    --dataset-manifest "$DATASET_MANIFEST" \
    --result-dir "$RESULT_DIR" \
    --code-commit "$CODE_COMMIT" \
    --agent-commit "$AGENT_COMMIT" \
    --agent-sha256 "$AGENT_SHA" \
    --xclbin-sha256 "$TOPK_SHA" \
    --topology "$TOPOLOGY"

log "E10 complete; results: $RESULT_DIR"
