#!/usr/bin/env bash
# Deploy the E8 two-CSD mixed cluster and run the real-image Top-K application matrix.
set -euo pipefail

ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
SSH_USER=${SSH_USER:-dess}
SSH_KEY=${SSH_KEY:?set SSH_KEY to a temporary E8 deployment key}
NODES_FILE=${NODES_FILE:-"$ROOT_DIR/csd-experiments/deploy/e8-mixed-cluster.nodes"}
REMOTE_DIR=${REMOTE_DIR:-/home/dess/seaweed-e8}
WEED_BIN=${WEED_BIN:-/home/tan/new_workspace/tmpbuild/weed_e8_static}
AGENT_BIN=${AGENT_BIN:-/home/tan/new_workspace/tmpbuild/csd_agent_e8}
TOPK_XCLBIN_BIN=${TOPK_XCLBIN_BIN:-/home/tan/new_workspace/tmpbuild/real_image_topk_k20.xclbin}
TRAIN_PARQUET=${TRAIN_PARQUET:-/home/tan/new_workspace/datasets/cifar10/hf/cifar10-train.parquet}
TEST_PARQUET=${TEST_PARQUET:-/home/tan/new_workspace/datasets/cifar10/hf/cifar10-test.parquet}
HOST_BENCH=${HOST_BENCH:-"$ROOT_DIR/smartssd/build/real_image_topk_host_bench"}
RESULT_DIR=${RESULT_DIR:-"$ROOT_DIR/csd-experiments/results/e8"}
WORK_DIR=${WORK_DIR:-/tmp/seaweed-e8}
OUTPUT_DIR="$WORK_DIR/partials"
QUERIES=${QUERIES:-20}
REPS=${REPS:-3}
FANOUT=${FANOUT:-2}
REPLICATION=${REPLICATION:-002}
SERVICE_CPU_AFFINITY=${SERVICE_CPU_AFFINITY:-16-30}
CLIENT_CPUS=${CLIENT_CPUS:-96-111}
SMOKE_ONLY=${SMOKE_ONLY:-0}
SKIP_DATA_PREP=${SKIP_DATA_PREP:-0}
CLEAN_START=${CLEAN_START:-0}
KEEP_CLUSTERS=${KEEP_CLUSTERS:-0}

CPU_IP=192.168.0.9
CSD1_IP=192.168.0.10
CSD2_IP=192.168.0.11
CSD_IPS=${CSD_IPS:-"$CSD1_IP,$CSD2_IP"}
TOPOLOGY=${TOPOLOGY:-"tan09-master+filer+storage;tan10-smartssd;tan11-smartssd"}
DEPLOY="$ROOT_DIR/skills/deploy-mixed-smartssd-cluster/scripts/deploy_cluster.sh"
SSH_OPTS=(-i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=10)
SCP_OPTS=(-i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no)

IFS=',' read -r -a CSD_IP_LIST <<< "$CSD_IPS"
CSD_COUNT=${#CSD_IP_LIST[@]}
AGENT_URLS=""
for ip in "${CSD_IP_LIST[@]}"; do
    AGENT_URLS="${AGENT_URLS:+$AGENT_URLS,}http://$ip:18090"
done

mkdir -p "$RESULT_DIR" "$WORK_DIR" "$OUTPUT_DIR" "$WORK_DIR/dataset" "$WORK_DIR/run"
exec > >(tee "$RESULT_DIR/run.log") 2>&1

log() {
    printf '[E8] %s\n' "$*"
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
        DEFAULT_REPLICATION="$REPLICATION" FILER_MAX_MB=8 \
        VOLUME_IDLE_TIMEOUT=0 VOLUME_MAX=8 VOLUME_SIZE_MB=1024 \
        CPU_AFFINITY="$SERVICE_CPU_AFFINITY" \
        "$DEPLOY" "$action"
}

wait_agent_log() {
    local ip
    for ip in "${CSD_IP_LIST[@]}"; do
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
    local ip node_name
    while read -r _ ip _; do
        case "$ip" in
            192.168.0.9) node_name=tan09 ;;
            192.168.0.10) node_name=tan10 ;;
            192.168.0.11) node_name=tan11 ;;
            *) node_name=$ip ;;
        esac
        scp "${SCP_OPTS[@]}" -q "$SSH_USER@$ip:$REMOTE_DIR/logs/volume.log" \
            "$RESULT_DIR/volume-$node_name-$tag.log" || true
    done < <(awk '!/^[[:space:]]*#/ && NF {print $1, $2}' "$NODES_FILE")
    for ip in "${CSD_IP_LIST[@]}"; do
        case "$ip" in
            192.168.0.9) node_name=tan09 ;;
            192.168.0.10) node_name=tan10 ;;
            192.168.0.11) node_name=tan11 ;;
            *) node_name=$ip ;;
        esac
        scp "${SCP_OPTS[@]}" -q "$SSH_USER@$ip:$REMOTE_DIR/logs/agent.log" \
            "$RESULT_DIR/agent-$node_name-$tag.log" || true
    done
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

for required in "$SSH_KEY" "$WEED_BIN" "$AGENT_BIN" "$TOPK_XCLBIN_BIN" "$TRAIN_PARQUET" "$TEST_PARQUET" "$HOST_BENCH"; do
    [[ -e "$required" ]] || {
        log "missing required input: $required"
        exit 1
    }
done

if [[ "$CLEAN_START" == 1 ]]; then
    log "cleaning dedicated E8 cluster state"
    ALLOW_DESTRUCTIVE=1 deploy_cluster clean
else
    log "stopping any previous E8 cluster"
    deploy_cluster stop || true
fi

CODE_COMMIT=${CODE_COMMIT:-"$(git -C "$ROOT_DIR" rev-parse --short HEAD)+e8-worktree"}
AGENT_COMMIT=${AGENT_COMMIT:-"$CODE_COMMIT"}
AGENT_SHA=$(sha256sum "$AGENT_BIN" | awk '{print $1}')
TOPK_SHA=$(sha256sum "$TOPK_XCLBIN_BIN" | awk '{print $1}')

log "installing and starting E8 mixed cluster"
deploy_cluster install
deploy_cluster start
deploy_cluster verify
wait_agent_log

if [[ "$SKIP_DATA_PREP" == 1 ]]; then
    log "reusing prepared E8 dataset from $WORK_DIR/dataset/e8-manifest.json"
else
    log "preparing CIFAR-10 train galleries and held-out test queries"
    PYTHONPATH="/home/tan/new_workspace/.deps:${PYTHONPATH:-}" \
        taskset -c "$CLIENT_CPUS" python3 "$ROOT_DIR/csd-experiments/scripts/prepare_e8_dataset.py" \
        --train "$TRAIN_PARQUET" \
        --test "$TEST_PARQUET" \
        --work "$WORK_DIR/dataset" \
        --output "$WORK_DIR/dataset/e8-manifest.json" \
        --queries "$QUERIES"
fi

smoke_arg=()
if [[ "$SMOKE_ONLY" == 1 ]]; then
    smoke_arg=(--smoke)
fi

PYTHONPATH="/home/tan/new_workspace/.deps:${PYTHONPATH:-}" \
    taskset -c "$CLIENT_CPUS" python3 -u "$ROOT_DIR/csd-experiments/scripts/run_e8.py" \
    --manifest "$WORK_DIR/dataset/e8-manifest.json" \
    --raw-output "$OUTPUT_DIR/raw.csv" \
    --layouts-output "$OUTPUT_DIR/layouts.json" \
    --work "$WORK_DIR/run" \
    --filer "http://$CPU_IP:8888" \
    --master "http://$CPU_IP:9333" \
    --agents "$AGENT_URLS" \
    --host-bin "$HOST_BENCH" \
    --queries "$QUERIES" \
    --repetitions "$REPS" \
    --replication "$REPLICATION" \
    --fanout "$FANOUT" \
    --expected-csd-replicas "$CSD_COUNT" \
    --code-commit "$CODE_COMMIT" \
    --agent-commit "$AGENT_COMMIT" \
    --agent-binary-sha256 "$AGENT_SHA" \
    --xclbin-sha256 "$TOPK_SHA" \
    --topology "$TOPOLOGY" \
    "${smoke_arg[@]}"
copy_logs main

if [[ "$SMOKE_ONLY" == 1 ]]; then
    log "E8 smoke complete; skipping formal aggregation"
    exit 0
fi

log "aggregating E8 measurements and generating report"
taskset -c "$CLIENT_CPUS" python3 -u "$ROOT_DIR/csd-experiments/scripts/analyze_e8.py" \
    --raw "$OUTPUT_DIR/raw.csv" \
    --layouts "$OUTPUT_DIR/layouts.json" \
    --dataset-manifest "$WORK_DIR/dataset/e8-manifest.json" \
    --result-dir "$RESULT_DIR" \
    --code-commit "$CODE_COMMIT" \
    --agent-commit "$AGENT_COMMIT" \
    --agent-sha256 "$AGENT_SHA" \
    --xclbin-sha256 "$TOPK_SHA" \
    --topology "$TOPOLOGY" \
    --replication "$REPLICATION" \
    --expected-csd-replicas "$CSD_COUNT"

log "E8 complete; results: $RESULT_DIR"
