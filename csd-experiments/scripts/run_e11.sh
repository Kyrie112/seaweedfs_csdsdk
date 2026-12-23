#!/usr/bin/env bash
# Run E11 tail-latency, fairness, and resource-overhead measurements.
set -euo pipefail

ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
SSH_USER=${SSH_USER:-dess}
SSH_KEY=${SSH_KEY:?set SSH_KEY to the temporary E11 deployment key}
NODES_FILE=${NODES_FILE:-"$ROOT_DIR/csd-experiments/deploy/e11-mixed-cluster.nodes"}
REMOTE_DIR=${REMOTE_DIR:-/home/dess/seaweed-e11}
WEED_BIN=${WEED_BIN:-/home/tan/new_workspace/tmpbuild/weed_e11_static}
AGENT_BIN=${AGENT_BIN:-/home/tan/new_workspace/tmpbuild/csd_agent_e11}
XCLBIN_BIN=${XCLBIN_BIN:-/home/tan/new_workspace/tmpbuild/file_sum64_v2.xclbin}
TOPK_XCLBIN_BIN=${TOPK_XCLBIN_BIN:-/home/tan/new_workspace/tmpbuild/real_image_topk.xclbin}
COMPUTE_SCRIPT_DIR=${COMPUTE_SCRIPT_DIR:-/home/dess/e11_compute}
DATASET_MANIFEST=${DATASET_MANIFEST:-/home/tan/new_workspace/tmpbuild/e11_image_data/manifest.json}
RESULT_DIR=${RESULT_DIR:-"$ROOT_DIR/csd-experiments/results/e11"}
WORK_DIR=${WORK_DIR:-/tmp/seaweed-e11}
OUTPUT_DIR="$WORK_DIR/partials"
RESOURCE_DIR="$RESULT_DIR/resources"
REQUESTS_PER_CELL=${REQUESTS_PER_CELL:-100}
CONCURRENCIES=${CONCURRENCIES:-1,4,8,16}
SIZES=${SIZES:-64,256}
SERVICE_CPU_AFFINITY=${SERVICE_CPU_AFFINITY:-16-30}
SAMPLER_CPU=${SAMPLER_CPU:-31}
CLIENT_CPUS=${CLIENT_CPUS:-96-111}
RESOURCE_INTERVAL=${RESOURCE_INTERVAL:-0.5}
SMOKE_ONLY=${SMOKE_ONLY:-0}
CLEAN_START=${CLEAN_START:-0}
KEEP_CLUSTERS=${KEEP_CLUSTERS:-0}

CPU_IP=192.168.0.9
CSD1_IP=192.168.0.10
CSD2_IP=192.168.0.11
TOPOLOGY="tan09-master+filer+storage;tan10-smartssd;tan11-smartssd"
DEPLOY="$ROOT_DIR/skills/deploy-mixed-smartssd-cluster/scripts/deploy_cluster.sh"
HOST_BENCH="$ROOT_DIR/smartssd/build/real_image_topk_host_bench"
SAMPLER_SOURCE="$ROOT_DIR/csd-experiments/scripts/sample_e11_resources.py"
SSH_OPTS=(-i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=10)
SCP_OPTS=(-i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no)
CURRENT_PHASE=""

mkdir -p "$RESULT_DIR" "$RESOURCE_DIR" "$WORK_DIR" "$OUTPUT_DIR"
exec > >(tee "$RESULT_DIR/run.log") 2>&1

log() {
    printf '[E11] %s\n' "$*"
}

deploy_cluster() {
    local action=$1
    local memory_path=$2
    SEAWEEDFS_CSD_REPO="$ROOT_DIR" \
        SSH_KEY="$SSH_KEY" SSH_USER="$SSH_USER" \
        NODES_FILE="$NODES_FILE" REMOTE_DIR="$REMOTE_DIR" \
        WEED_BIN="$WEED_BIN" AGENT_BIN="$AGENT_BIN" \
        XCLBIN_BIN="$XCLBIN_BIN" TOPK_XCLBIN_BIN="$TOPK_XCLBIN_BIN" \
        AGENT_KIND=hardware AGENT_CACHE_POLICY=direct \
        AGENT_MEMORY_PATH="$memory_path" \
        COMPUTE_SCRIPT_DIR="$COMPUTE_SCRIPT_DIR" COMPUTE_CSD_STRICT=1 \
        DEFAULT_REPLICATION=002 FILER_MAX_MB=8 \
        VOLUME_IDLE_TIMEOUT=0 VOLUME_MAX=8 VOLUME_SIZE_MB=1024 \
        CPU_AFFINITY="$SERVICE_CPU_AFFINITY" \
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

install_sampler() {
    local ip
    for ip in "$CPU_IP" "$CSD1_IP" "$CSD2_IP"; do
        ssh "${SSH_OPTS[@]}" "$SSH_USER@$ip" "mkdir -p '$REMOTE_DIR/resources'" </dev/null
        scp "${SCP_OPTS[@]}" -q "$SAMPLER_SOURCE" \
            "$SSH_USER@$ip:$REMOTE_DIR/sample_e11_resources.py" </dev/null
        ssh "${SSH_OPTS[@]}" "$SSH_USER@$ip" \
            "chmod +x '$REMOTE_DIR/sample_e11_resources.py'" </dev/null
    done
}

start_samplers() {
    local phase=$1
    local ip
    for ip in "$CPU_IP" "$CSD1_IP" "$CSD2_IP"; do
        log "starting resource sampler for $phase on $ip"
        ssh "${SSH_OPTS[@]}" "$SSH_USER@$ip" bash -s -- \
            "$REMOTE_DIR" "$RESOURCE_INTERVAL" "$SAMPLER_CPU" <<'REMOTE'
set -euo pipefail
root=$1 interval=$2 sampler_cpu=$3
rm -f "$root/resources/current.csv" "$root/run/sampler.pid"
nohup setsid taskset -c "$sampler_cpu" python3 "$root/sample_e11_resources.py" \
    --root "$root" --output "$root/resources/current.csv" --interval "$interval" \
    > "$root/resources/sampler.log" 2>&1 < /dev/null &
echo $! > "$root/run/sampler.pid"
REMOTE
    done
    sleep 1
}

stop_samplers() {
    local phase=$1
    local ip
    for ip in "$CPU_IP" "$CSD1_IP" "$CSD2_IP"; do
        ssh "${SSH_OPTS[@]}" "$SSH_USER@$ip" bash -s -- "$REMOTE_DIR" <<'REMOTE' >/dev/null 2>&1 || true
set -euo pipefail
root=$1
pidfile="$root/run/sampler.pid"
[ -r "$pidfile" ] || exit 0
pid=$(cat "$pidfile")
[ -n "$pid" ] || exit 0
kill -TERM "$pid" 2>/dev/null || true
for _ in $(seq 1 20); do
    kill -0 "$pid" 2>/dev/null || break
    sleep 0.1
done
kill -9 "$pid" 2>/dev/null || true
REMOTE
        local node_name
        case "$ip" in
            192.168.0.9) node_name=tan09 ;;
            192.168.0.10) node_name=tan10 ;;
            192.168.0.11) node_name=tan11 ;;
        esac
        scp "${SCP_OPTS[@]}" -q \
            "$SSH_USER@$ip:$REMOTE_DIR/resources/current.csv" \
            "$RESOURCE_DIR/$phase-$node_name.csv" </dev/null || true
        scp "${SCP_OPTS[@]}" -q \
            "$SSH_USER@$ip:$REMOTE_DIR/resources/sampler.log" \
            "$RESULT_DIR/sampler-$phase-$node_name.log" </dev/null || true
    done
}

copy_logs() {
    local tag=$1
    scp "${SCP_OPTS[@]}" -q "$SSH_USER@$CSD1_IP:$REMOTE_DIR/logs/agent.log" \
        "$RESULT_DIR/agent-tan10-$tag.log" </dev/null || true
    scp "${SCP_OPTS[@]}" -q "$SSH_USER@$CSD2_IP:$REMOTE_DIR/logs/agent.log" \
        "$RESULT_DIR/agent-tan11-$tag.log" </dev/null || true
    scp "${SCP_OPTS[@]}" -q "$SSH_USER@$CSD1_IP:$REMOTE_DIR/logs/volume.log" \
        "$RESULT_DIR/volume-tan10-$tag.log" </dev/null || true
    scp "${SCP_OPTS[@]}" -q "$SSH_USER@$CSD2_IP:$REMOTE_DIR/logs/volume.log" \
        "$RESULT_DIR/volume-tan11-$tag.log" </dev/null || true
    scp "${SCP_OPTS[@]}" -q "$SSH_USER@$CPU_IP:$REMOTE_DIR/logs/filer.log" \
        "$RESULT_DIR/filer-$tag.log" </dev/null || true
}

verify_affinity() {
    local ip
    for ip in "$CPU_IP" "$CSD1_IP" "$CSD2_IP"; do
        ssh "${SSH_OPTS[@]}" "$SSH_USER@$ip" bash -s -- "$REMOTE_DIR" <<'REMOTE'
set -euo pipefail
root=$1
for name in master filer volume agent; do
    file="$root/run/$name.pid"
    [ -r "$file" ] || continue
    pid=$(cat "$file")
    mask=$(taskset -pc "$pid" 2>/dev/null | sed 's/^.*: //')
    echo "$name:$mask"
done
REMOTE
    done
}

run_phase() {
    local phase=$1
    local memory_path=$2
    local requests=$3
    CURRENT_PHASE="$phase"
    start_samplers "$phase"
    log "starting E11 phase=$phase memory_path=$memory_path requests_per_cell=$requests"
    taskset -c "$CLIENT_CPUS" python3 -u "$ROOT_DIR/csd-experiments/scripts/run_e11.py" \
        --phase "$phase" \
        --manifest "$DATASET_MANIFEST" \
        --filer "http://$CPU_IP:8888" \
        --master "http://$CPU_IP:9333" \
        --output "$OUTPUT_DIR/raw-$phase.csv" \
        --windows-output "$OUTPUT_DIR/windows-$phase.csv" \
        --requests-per-cell "$requests" \
        --concurrencies "$CONCURRENCIES" \
        --sizes "$SIZES" \
        --fanout 2 \
        --replication 002 \
        --cache-policy direct \
        --memory-path "$memory_path" \
        --service-cpu-affinity "$SERVICE_CPU_AFFINITY" \
        --client-cpu-affinity "$CLIENT_CPUS" \
        --code-commit "$CODE_COMMIT" \
        --agent-commit "$AGENT_COMMIT" \
        --agent-sha256 "$AGENT_SHA" \
        --xclbin-sha256 "$TOPK_SHA" \
        --topology "$TOPOLOGY"
    stop_samplers "$phase"
    copy_logs "$phase"
}

cleanup() {
    if [[ -n "$CURRENT_PHASE" ]]; then
        stop_samplers "$CURRENT_PHASE" || true
    fi
    if [[ "$KEEP_CLUSTERS" == 1 ]]; then
        return
    fi
    deploy_cluster stop p2p >/dev/null 2>&1 || true
}
trap cleanup EXIT

for required in "$SSH_KEY" "$NODES_FILE" "$WEED_BIN" "$AGENT_BIN" "$XCLBIN_BIN" "$TOPK_XCLBIN_BIN" "$HOST_BENCH" "$SAMPLER_SOURCE"; do
    [[ -e "$required" ]] || {
        log "missing required input: $required"
        exit 1
    }
done

if [[ "$SMOKE_ONLY" == 1 ]]; then
    REQUESTS_PER_CELL=1
fi

CODE_COMMIT=${CODE_COMMIT:-"$(git -C "$ROOT_DIR" rev-parse --short HEAD)+e11-worktree"}
AGENT_COMMIT=${AGENT_COMMIT:-"$CODE_COMMIT"}
AGENT_SHA=$(sha256sum "$AGENT_BIN" | awk '{print $1}')
TOPK_SHA=$(sha256sum "$TOPK_XCLBIN_BIN" | awk '{print $1}')

log "preparing E11 64/256 MiB dataset references"
python3 "$ROOT_DIR/csd-experiments/scripts/prepare_e11_dataset.py" \
    --host-bin "$HOST_BENCH" \
    --output "$DATASET_MANIFEST"

if [[ "$CLEAN_START" == 1 ]]; then
    log "cleaning dedicated E11 cluster state"
    ALLOW_DESTRUCTIVE=1 deploy_cluster clean p2p
else
    log "stopping any previous E11 cluster"
    deploy_cluster stop p2p || true
fi

log "installing and starting E11 P2P cluster with CPU affinity $SERVICE_CPU_AFFINITY"
deploy_cluster install p2p
deploy_cluster start p2p
deploy_cluster verify p2p
wait_agent_log
install_sampler
verify_affinity
run_phase p2p p2p "$REQUESTS_PER_CELL"

log "switching E11 agents to xrt-host while keeping CPU affinity $SERVICE_CPU_AFFINITY"
deploy_cluster stop p2p
deploy_cluster start xrt-host
deploy_cluster verify xrt-host
wait_agent_log
verify_affinity
run_phase xrt-host xrt-host "$REQUESTS_PER_CELL"

if [[ "$SMOKE_ONLY" == 1 ]]; then
    log "E11 smoke complete; skipping formal aggregation"
    exit 0
fi

log "analyzing E11 tails, fairness, and resource usage"
taskset -c "$CLIENT_CPUS" python3 -u "$ROOT_DIR/csd-experiments/scripts/analyze_e11.py" \
    --raw-p2p "$OUTPUT_DIR/raw-p2p.csv" \
    --raw-xrt "$OUTPUT_DIR/raw-xrt-host.csv" \
    --windows-p2p "$OUTPUT_DIR/windows-p2p.csv" \
    --windows-xrt "$OUTPUT_DIR/windows-xrt-host.csv" \
    --resources-dir "$RESOURCE_DIR" \
    --dataset-manifest "$DATASET_MANIFEST" \
    --result-dir "$RESULT_DIR" \
    --requests-per-cell "$REQUESTS_PER_CELL" \
    --code-commit "$CODE_COMMIT" \
    --agent-commit "$AGENT_COMMIT" \
    --agent-sha256 "$AGENT_SHA" \
    --xclbin-sha256 "$TOPK_SHA" \
    --topology "$TOPOLOGY"

log "E11 complete; results: $RESULT_DIR"
