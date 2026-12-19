#!/usr/bin/env bash
# Deploy the E5 heterogeneous 2-CSD + 1-storage cluster, run the healthy policy
# matrix, stop the preferred CSD agent, run the failure matrix, and analyze.
set -euo pipefail

ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
SSH_USER=${SSH_USER:-dess}
SSH_KEY=${SSH_KEY:?set SSH_KEY to a temporary E5 deployment key}
NODES_FILE=${NODES_FILE:-"$ROOT_DIR/csd-experiments/deploy/e5-mixed-cluster.nodes"}
REMOTE_DIR=${REMOTE_DIR:-/home/dess/seaweed-e5}
WEED_BIN=${WEED_BIN:-/home/tan/new_workspace/tmpbuild/weed_e5_static}
AGENT_BIN=${AGENT_BIN:-/home/tan/new_workspace/tmpbuild/csd_agent_e5}
XCLBIN_BIN=${XCLBIN_BIN:-/home/tan/new_workspace/tmpbuild/file_sum64_v2.xclbin}
TOPK_XCLBIN_BIN=${TOPK_XCLBIN_BIN:-/home/tan/new_workspace/tmpbuild/real_image_topk.xclbin}
COMPUTE_SCRIPT_DIR=${COMPUTE_SCRIPT_DIR:-/home/dess/e1_compute}
DATASET_MANIFEST=${DATASET_MANIFEST:-/home/tan/new_workspace/tmpbuild/e4_image_data/manifest.json}
RESULT_DIR=${RESULT_DIR:-"$ROOT_DIR/csd-experiments/results/e5"}
WORK_DIR=${WORK_DIR:-/tmp/seaweed-e5}
OUTPUT_DIR="$WORK_DIR/partials"
POLICIES=${POLICIES:-random,csd,csd-load,csd-load-failover}
HEALTHY_CONCURRENCIES=${HEALTHY_CONCURRENCIES:-1,4,8,16}
FAILURE_CONCURRENCIES=${FAILURE_CONCURRENCIES:-1,8}
REQUESTS_PER_GROUP=${REQUESTS_PER_GROUP:-100}
CLEAN_START=${CLEAN_START:-0}
SMOKE_ONLY=${SMOKE_ONLY:-0}
KEEP_CLUSTERS=${KEEP_CLUSTERS:-0}

CPU_IP=192.168.0.9
CSD1_IP=192.168.0.10
CSD2_IP=192.168.0.11
TOPOLOGY="tan09-master+filer+storage;tan10-smartssd;tan11-smartssd"
DEPLOY="$ROOT_DIR/skills/deploy-mixed-smartssd-cluster/scripts/deploy_cluster.sh"
SSH_OPTS=(-i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=10)
SCP_OPTS=(-i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no)

if [[ "$SMOKE_ONLY" == 1 ]]; then
    REQUESTS_PER_GROUP=20
    HEALTHY_CONCURRENCIES=1,8
    FAILURE_CONCURRENCIES=1
fi

mkdir -p "$RESULT_DIR" "$WORK_DIR" "$OUTPUT_DIR"
exec > >(tee "$RESULT_DIR/run.log") 2>&1

log() {
    printf '[E5] %s\n' "$*"
}

deploy_cluster() {
    local action=$1
    local topk=${2-"$TOPK_XCLBIN_BIN"}
    SEAWEEDFS_CSD_REPO="$ROOT_DIR" \
        SSH_KEY="$SSH_KEY" SSH_USER="$SSH_USER" \
        NODES_FILE="$NODES_FILE" REMOTE_DIR="$REMOTE_DIR" \
        WEED_BIN="$WEED_BIN" AGENT_BIN="$AGENT_BIN" \
        XCLBIN_BIN="$XCLBIN_BIN" TOPK_XCLBIN_BIN="$topk" \
        AGENT_KIND=hardware AGENT_CACHE_POLICY=direct AGENT_MEMORY_PATH=p2p \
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

install_compute_script() {
    local ip
    for ip in "$CPU_IP" "$CSD1_IP" "$CSD2_IP"; do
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
             cp src/real_image_topk.sh real_image_topk.sh; chmod +x real_image_topk.sh real_image_topk_host" \
            </dev/null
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

stop_agent() {
    local ip=$1
    ssh "${SSH_OPTS[@]}" "$SSH_USER@$ip" \
        "pkill -f '^./bin/csd_agent ' || true; \
         for _ in \$(seq 1 30); do \
           if ! curl -fsS --max-time 1 http://127.0.0.1:18090/v1/stats >/dev/null 2>&1; then exit 0; fi; \
           sleep 0.5; \
         done; exit 1" </dev/null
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
    log "cleaning dedicated E5 cluster state"
    ALLOW_DESTRUCTIVE=1 deploy_cluster clean
else
    log "stopping any previous E5 cluster"
    deploy_cluster stop || true
fi

CODE_COMMIT=${CODE_COMMIT:-"$(git -C "$ROOT_DIR" rev-parse --short HEAD)+e5-worktree"}
AGENT_COMMIT=${AGENT_COMMIT:-working-tree-build}
AGENT_SHA=$(sha256sum "$AGENT_BIN" | awk '{print $1}')
TOPK_SHA=$(sha256sum "$TOPK_XCLBIN_BIN" | awk '{print $1}')

log "installing E5 cluster and Top-K agent"
deploy_cluster install
deploy_cluster start
deploy_cluster verify
wait_agent_log
install_compute_script

log "running healthy policy matrix"
python3 -u "$ROOT_DIR/csd-experiments/scripts/run_e5.py" \
    --phase healthy \
    --manifest "$DATASET_MANIFEST" \
    --filer "http://$CPU_IP:8888" \
    --master "http://$CPU_IP:9333" \
    --output "$OUTPUT_DIR/healthy.csv" \
    --replication 002 \
    --policies "$POLICIES" \
    --concurrencies "$HEALTHY_CONCURRENCIES" \
    --requests-per-group "$REQUESTS_PER_GROUP" \
    --failure-target-output "$WORK_DIR/failure-target.txt" \
    --code-commit "$CODE_COMMIT" \
    --agent-commit "$AGENT_COMMIT" \
    --agent-sha256 "$AGENT_SHA" \
    --xclbin-sha256 "$TOPK_SHA" \
    --topology "$TOPOLOGY"
copy_logs healthy

FAILED_IP=$(tr -d '\r\n' < "$WORK_DIR/failure-target.txt")
[[ "$FAILED_IP" == "$CSD1_IP" || "$FAILED_IP" == "$CSD2_IP" ]] || {
    log "invalid failure target: $FAILED_IP"
    exit 1
}
log "stopping CSD agent on $FAILED_IP for failure phase"
stop_agent "$FAILED_IP"

log "running failure policy matrix"
python3 -u "$ROOT_DIR/csd-experiments/scripts/run_e5.py" \
    --phase failure \
    --manifest "$DATASET_MANIFEST" \
    --filer "http://$CPU_IP:8888" \
    --master "http://$CPU_IP:9333" \
    --output "$OUTPUT_DIR/failure.csv" \
    --replication 002 \
    --policies "$POLICIES" \
    --concurrencies "$FAILURE_CONCURRENCIES" \
    --requests-per-group "$REQUESTS_PER_GROUP" \
    --failed-agent "$FAILED_IP" \
    --code-commit "$CODE_COMMIT" \
    --agent-commit "$AGENT_COMMIT" \
    --agent-sha256 "$AGENT_SHA" \
    --xclbin-sha256 "$TOPK_SHA" \
    --topology "$TOPOLOGY"
copy_logs failure

if [[ "$SMOKE_ONLY" == 1 ]]; then
    log "E5 smoke complete; skipping formal aggregation"
    exit 0
fi

log "aggregating E5 measurements and generating report"
python3 -u "$ROOT_DIR/csd-experiments/scripts/analyze_e5.py" \
    --healthy "$OUTPUT_DIR/healthy.csv" \
    --failure "$OUTPUT_DIR/failure.csv" \
    --dataset-manifest "$DATASET_MANIFEST" \
    --failed-agent "$FAILED_IP" \
    --result-dir "$RESULT_DIR" \
    --code-commit "$CODE_COMMIT" \
    --agent-commit "$AGENT_COMMIT" \
    --agent-sha256 "$AGENT_SHA" \
    --xclbin-sha256 "$TOPK_SHA" \
    --topology "$TOPOLOGY"

log "E5 complete; results: $RESULT_DIR"
