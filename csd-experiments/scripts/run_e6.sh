#!/usr/bin/env bash
# Deploy the E6 consistency cluster, inject consistency and availability faults,
# and aggregate the resulting invariant matrix.
set -euo pipefail

ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
SSH_USER=${SSH_USER:-dess}
SSH_KEY=${SSH_KEY:?set SSH_KEY to a temporary E6 deployment key}
NODES_FILE=${NODES_FILE:-"$ROOT_DIR/csd-experiments/deploy/e6-mixed-cluster.nodes"}
REMOTE_DIR=${REMOTE_DIR:-/home/dess/seaweed-e6}
WEED_BIN=${WEED_BIN:-/home/tan/new_workspace/tmpbuild/weed_e6_static}
AGENT_BIN=${AGENT_BIN:-/home/tan/new_workspace/tmpbuild/csd_agent_e6}
LEGACY_AGENT_BIN=${LEGACY_AGENT_BIN:-/home/tan/new_workspace/tmpbuild/csd_agent_e6_legacy}
XCLBIN_BIN=${XCLBIN_BIN:-/home/tan/new_workspace/tmpbuild/file_sum64_v2.xclbin}
TOPK_XCLBIN_BIN=${TOPK_XCLBIN_BIN:-/home/tan/new_workspace/tmpbuild/real_image_topk.xclbin}
COMPUTE_SCRIPT_DIR=${COMPUTE_SCRIPT_DIR:-/home/dess/e1_compute}
DATASET_MANIFEST=${DATASET_MANIFEST:-/home/tan/new_workspace/tmpbuild/e6_image_data/manifest.json}
RESULT_DIR=${RESULT_DIR:-"$ROOT_DIR/csd-experiments/results/e6"}
WORK_DIR=${WORK_DIR:-/tmp/seaweed-e6}
OUTPUT_DIR="$WORK_DIR/partials"
REPS=${REPS:-3}
GC_TARGETS=${GC_TARGETS:-3}
FAILED_NODE=${FAILED_NODE:-192.168.0.10}
E6_PHASES=${E6_PHASES:-core,agent-exit,replica-unavailable,mixed-version}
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
    REPS=1
    GC_TARGETS=1
fi

mkdir -p "$RESULT_DIR" "$WORK_DIR" "$OUTPUT_DIR"
exec > >(tee "$RESULT_DIR/run.log") 2>&1

log() {
    printf '[E6] %s\n' "$*"
}

has_phase() {
    [[ ",$E6_PHASES," == *",$1,"* ]]
}

deploy_cluster() {
    local action=$1
    SEAWEEDFS_CSD_REPO="$ROOT_DIR" \
        SSH_KEY="$SSH_KEY" SSH_USER="$SSH_USER" \
        NODES_FILE="$NODES_FILE" REMOTE_DIR="$REMOTE_DIR" \
        WEED_BIN="$WEED_BIN" AGENT_BIN="$AGENT_BIN" \
        XCLBIN_BIN="$XCLBIN_BIN" TOPK_XCLBIN_BIN="$TOPK_XCLBIN_BIN" \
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

stop_agent() {
    local ip=$1
    ssh "${SSH_OPTS[@]}" "$SSH_USER@$ip" \
        "pkill -f '^./bin/csd_agent ' || true; \
         for _ in \$(seq 1 30); do \
           if ! curl -fsS --max-time 1 http://127.0.0.1:18090/v1/stats >/dev/null 2>&1; then exit 0; fi; \
           sleep 0.5; \
         done; exit 1" </dev/null
}

stop_volume() {
    local ip=$1
    local escaped=${ip//./\\.}
    ssh "${SSH_OPTS[@]}" "$SSH_USER@$ip" \
        "pkill -f '^./bin/weed volume .* -ip=$escaped ' || true; \
         for _ in \$(seq 1 30); do \
           if ! curl -fsS --max-time 1 http://127.0.0.1:8080/status >/dev/null 2>&1; then exit 0; fi; \
           sleep 0.5; \
         done; exit 1" </dev/null
}

restart_cluster() {
    log "restarting E6 cluster while preserving data"
    deploy_cluster stop
    deploy_cluster start
    deploy_cluster verify
    wait_agent_log
}

copy_logs() {
    local tag=$1
    scp "${SCP_OPTS[@]}" -q "$SSH_USER@$CSD1_IP:$REMOTE_DIR/logs/agent.log" \
        "$RESULT_DIR/agent-tan10-$tag.log" || true
    scp "${SCP_OPTS[@]}" -q "$SSH_USER@$CSD2_IP:$REMOTE_DIR/logs/agent.log" \
        "$RESULT_DIR/agent-tan11-$tag.log" || true
    if [[ "$tag" == "mixed-version" ]]; then
        scp "${SCP_OPTS[@]}" -q "$SSH_USER@$CSD2_IP:$REMOTE_DIR/logs/agent-legacy.log" \
            "$RESULT_DIR/agent-tan11-legacy-$tag.log" || true
    fi
    scp "${SCP_OPTS[@]}" -q "$SSH_USER@$CSD1_IP:$REMOTE_DIR/logs/volume.log" \
        "$RESULT_DIR/volume-tan10-$tag.log" || true
    scp "${SCP_OPTS[@]}" -q "$SSH_USER@$CSD2_IP:$REMOTE_DIR/logs/volume.log" \
        "$RESULT_DIR/volume-tan11-$tag.log" || true
    scp "${SCP_OPTS[@]}" -q "$SSH_USER@$CPU_IP:$REMOTE_DIR/logs/filer.log" \
        "$RESULT_DIR/filer-$tag.log" || true
}

run_phase() {
    local phase=$1
    local legacy_ready=${2:-0}
    python3 -u "$ROOT_DIR/csd-experiments/scripts/run_e6.py" \
        --phase "$phase" \
        --manifest "$DATASET_MANIFEST" \
        --output "$OUTPUT_DIR/$phase.csv" \
        --filer "http://$CPU_IP:8888" \
        --master "http://$CPU_IP:9333" \
        --weed-bin "$WEED_BIN" \
        --volume-urls "http://$CSD1_IP:8080,http://$CSD2_IP:8080" \
        --agents "http://$CSD1_IP:18090,http://$CSD2_IP:18090" \
        --failed-agent "$FAILED_NODE" \
        --legacy-ready "$legacy_ready" \
        --reps "$REPS" \
        --gc-targets "$GC_TARGETS" \
        --replication 002 \
        --code-commit "$CODE_COMMIT" \
        --agent-commit "$AGENT_COMMIT" \
        --agent-sha256 "$AGENT_SHA" \
        --legacy-agent-sha256 "$LEGACY_SHA" \
        --xclbin-sha256 "$TOPK_SHA" \
        --topology "$TOPOLOGY"
    copy_logs "$phase"
}

start_legacy_agent() {
    scp "${SCP_OPTS[@]}" -q "$LEGACY_AGENT_BIN" \
        "$SSH_USER@$CSD2_IP:$REMOTE_DIR/bin/csd_agent_legacy" </dev/null
    ssh "${SSH_OPTS[@]}" "$SSH_USER@$CSD2_IP" \
        "chmod +x '$REMOTE_DIR/bin/csd_agent_legacy'; pkill -f '^./bin/csd_agent ' || true; \
         for _ in \$(seq 1 30); do \
           if ! curl -fsS --max-time 1 http://127.0.0.1:18090/v1/stats >/dev/null 2>&1; then break; fi; \
           sleep 0.5; \
         done; \
         cd '$REMOTE_DIR'; source /opt/xilinx/xrt/setup.sh >/dev/null 2>&1; \
         nohup setsid ./bin/csd_agent_legacy \
           --xclbin='$REMOTE_DIR/bin/file_sum64.xclbin' \
           --topk-xclbin='$REMOTE_DIR/bin/real_image_topk.xclbin' \
           --listen=0.0.0.0:18090 --cache-policy=direct --self-check=on \
           > logs/agent-legacy.log 2>&1 < /dev/null &" </dev/null
    local attempt
    for attempt in $(seq 1 60); do
        if ssh "${SSH_OPTS[@]}" "$SSH_USER@$CSD2_IP" \
            "ss -ltn | grep -q ':18090 ' && grep -q 'real_image_topk FPGA=ready' '$REMOTE_DIR/logs/agent-legacy.log'" \
            </dev/null; then
            return 0
        fi
        sleep 1
    done
    return 1
}

cleanup() {
    if [[ "$KEEP_CLUSTERS" == 1 ]]; then
        return
    fi
    deploy_cluster stop >/dev/null 2>&1 || true
}
trap cleanup EXIT

for required in "$SSH_KEY" "$WEED_BIN" "$AGENT_BIN" "$LEGACY_AGENT_BIN" "$XCLBIN_BIN" "$TOPK_XCLBIN_BIN" "$DATASET_MANIFEST"; do
    [[ -e "$required" ]] || {
        log "missing required input: $required"
        exit 1
    }
done

if [[ "$CLEAN_START" == 1 ]]; then
    log "cleaning dedicated E6 cluster state"
    ALLOW_DESTRUCTIVE=1 deploy_cluster clean
else
    log "stopping any previous E6 cluster"
    deploy_cluster stop || true
fi

CODE_COMMIT=${CODE_COMMIT:-"$(git -C "$ROOT_DIR" rev-parse --short HEAD)+e6-worktree"}
AGENT_COMMIT=${AGENT_COMMIT:-working-tree-build}
AGENT_SHA=$(sha256sum "$AGENT_BIN" | awk '{print $1}')
LEGACY_SHA=$(sha256sum "$LEGACY_AGENT_BIN" | awk '{print $1}')
TOPK_SHA=$(sha256sum "$TOPK_XCLBIN_BIN" | awk '{print $1}')

log "installing and starting E6 consistency cluster"
deploy_cluster install
deploy_cluster start
deploy_cluster verify
wait_agent_log

LEGACY_READY=0

if has_phase core; then
    log "running core consistency matrix"
    run_phase core
fi

if has_phase agent-exit; then
    log "stopping CSD agent on $FAILED_NODE for agent-exit phase"
    stop_agent "$FAILED_NODE"
    run_phase agent-exit
    restart_cluster
fi

if has_phase replica-unavailable; then
    log "stopping volume server on $FAILED_NODE for replica-unavailable phase"
    stop_volume "$FAILED_NODE"
    run_phase replica-unavailable
    restart_cluster
fi

if has_phase mixed-version; then
    log "starting legacy protocol agent on tan11"
    if start_legacy_agent; then
        LEGACY_READY=1
    else
        log "legacy agent did not become ready; mixed-version will be recorded as SKIPPED"
    fi
    run_phase mixed-version "$LEGACY_READY"
fi

if [[ "$SMOKE_ONLY" == 1 ]]; then
    log "E6 smoke complete; skipping formal aggregation"
    exit 0
fi

log "aggregating E6 consistency results and generating report"
python3 -u "$ROOT_DIR/csd-experiments/scripts/analyze_e6.py" \
    --core "$OUTPUT_DIR/core.csv" \
    --agent-exit "$OUTPUT_DIR/agent-exit.csv" \
    --replica-unavailable "$OUTPUT_DIR/replica-unavailable.csv" \
    --mixed-version "$OUTPUT_DIR/mixed-version.csv" \
    --dataset-manifest "$DATASET_MANIFEST" \
    --result-dir "$RESULT_DIR" \
    --code-commit "$CODE_COMMIT" \
    --agent-commit "$AGENT_COMMIT" \
    --agent-sha256 "$AGENT_SHA" \
    --legacy-agent-sha256 "$LEGACY_SHA" \
    --legacy-ready "$LEGACY_READY" \
    --xclbin-sha256 "$TOPK_SHA" \
    --topology "$TOPOLOGY" \
    --replica-count 3 \
    --failed-agent "$FAILED_NODE"

log "E6 complete; results: $RESULT_DIR"
