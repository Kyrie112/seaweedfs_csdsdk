#!/usr/bin/env bash
# Run E12 component-restart and transient-fault recovery experiments.
set -euo pipefail

ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
SSH_USER=${SSH_USER:-dess}
SSH_KEY=${SSH_KEY:?set SSH_KEY to a temporary E12 deployment key}
NODES_FILE=${NODES_FILE:-"$ROOT_DIR/csd-experiments/deploy/e12-mixed-cluster.nodes"}
REMOTE_DIR=${REMOTE_DIR:-/home/dess/seaweed-e12}
WEED_BIN=${WEED_BIN:-/home/tan/new_workspace/tmpbuild/weed_e8_static}
AGENT_BIN=${AGENT_BIN:-/home/tan/new_workspace/tmpbuild/csd_agent_e8_k20}
XCLBIN_BIN=${XCLBIN_BIN:-/home/tan/new_workspace/tmpbuild/file_sum64_v2.xclbin}
TOPK_XCLBIN_BIN=${TOPK_XCLBIN_BIN:-/home/tan/new_workspace/tmpbuild/real_image_topk_k20.xclbin}
DATASET_MANIFEST=${DATASET_MANIFEST:-/home/tan/new_workspace/tmpbuild/e10_image_data/manifest.json}
COMPUTE_SCRIPT_DIR=${COMPUTE_SCRIPT_DIR:-/home/dess/e1_compute}
RESULT_DIR=${RESULT_DIR:-"$ROOT_DIR/csd-experiments/results/e12"}
WORK_DIR=${WORK_DIR:-/tmp/seaweed-e12}
OUTPUT_DIR="$WORK_DIR/partials"
CYCLES=${CYCLES:-3}
BASELINE_REQUESTS=${BASELINE_REQUESTS:-10}
FAULT_REQUESTS=${FAULT_REQUESTS:-3}
POST_REQUESTS=${POST_REQUESTS:-5}
RECOVERY_TIMEOUT_S=${RECOVERY_TIMEOUT_S:-90}
SMOKE_ONLY=${SMOKE_ONLY:-0}
CLEAN_START=${CLEAN_START:-0}
KEEP_CLUSTERS=${KEEP_CLUSTERS:-0}

MASTER_IP=192.168.0.9
CSD_IP=192.168.0.11
TOPOLOGY="tan09-master+filer+storage;tan11-smartssd"
SESSION_CPUS=16-30
REMOTE_PATH=/e12/files/gallery-64MiB.bin
DEPLOY="$ROOT_DIR/skills/deploy-mixed-smartssd-cluster/scripts/deploy_cluster.sh"
SSH_OPTS=(-i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=10)
SCP_OPTS=(-i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no)

if [[ "$SMOKE_ONLY" == 1 ]]; then
    CYCLES=1
    BASELINE_REQUESTS=3
    FAULT_REQUESTS=1
    POST_REQUESTS=2
fi

mkdir -p "$RESULT_DIR" "$WORK_DIR" "$OUTPUT_DIR"
exec > >(tee "$RESULT_DIR/run.log") 2>&1

log() {
    printf '[E12] %s\n' "$*"
}

now_ms() {
    date +%s%3N
}

deploy_cluster() {
    local action=$1
    SEAWEEDFS_CSD_REPO="$ROOT_DIR" \
        SSH_KEY="$SSH_KEY" SSH_USER="$SSH_USER" \
        NODES_FILE="$NODES_FILE" REMOTE_DIR="$REMOTE_DIR" \
        WEED_BIN="$WEED_BIN" AGENT_BIN="$AGENT_BIN" \
        XCLBIN_BIN="$XCLBIN_BIN" TOPK_XCLBIN_BIN="$TOPK_XCLBIN_BIN" \
        AGENT_KIND=hardware AGENT_CACHE_POLICY=direct AGENT_MEMORY_PATH=p2p \
        COMPUTE_SCRIPT_DIR="$COMPUTE_SCRIPT_DIR" COMPUTE_CSD_STRICT=0 \
        DEFAULT_REPLICATION=001 FILER_MAX_MB=8 \
        VOLUME_IDLE_TIMEOUT=0 VOLUME_MAX=8 VOLUME_SIZE_MB=1024 \
        CPU_AFFINITY="$SESSION_CPUS" \
        "$DEPLOY" "$action"
}

ssh_csd() {
    ssh "${SSH_OPTS[@]}" "$SSH_USER@$CSD_IP" "$@"
}

wait_http() {
    local url=$1
    local timeout=${2:-45}
    local deadline=$((SECONDS + timeout))
    while (( SECONDS < deadline )); do
        if curl -fsS --max-time 2 "$url" >/dev/null 2>&1; then
            return 0
        fi
        sleep 0.25
    done
    return 1
}

wait_agent_ready() {
    local timeout=${1:-90}
    ssh_csd "for _ in \$(seq 1 $((timeout * 4))); do grep -q 'real_image_topk FPGA=ready' '$REMOTE_DIR/logs/agent.log' && exit 0; sleep 0.25; done; exit 1"
}

wait_relay_ready() {
    local timeout=${1:-30}
    ssh_csd "for _ in \$(seq 1 $((timeout * 4))); do nc -z 127.0.0.1 18091 >/dev/null 2>&1 && exit 0; sleep 0.25; done; exit 1"
}

stop_pid_service() {
    local name=$1
    local target_comm=$2
    local pattern=$3
    ssh_csd bash -s -- "$REMOTE_DIR" "$name" "$target_comm" "$pattern" <<'REMOTE'
set -euo pipefail
root=$1 name=$2 target_comm=$3 pattern=$4
pidfile="$root/run/$name.pid"
if [ -f "$pidfile" ]; then
    pid=$(cat "$pidfile" 2>/dev/null || true)
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
        kill "$pid" 2>/dev/null || true
        for _ in $(seq 1 40); do kill -0 "$pid" 2>/dev/null || break; sleep 0.25; done
        if kill -0 "$pid" 2>/dev/null; then kill -9 "$pid" 2>/dev/null || true; fi
    fi
fi
pids=$(ps -eo pid=,comm=,args= | awk -v comm="$target_comm" -v pat="$pattern" '$2 == comm && index($0, pat) { print $1 }')
if [ -n "$pids" ]; then
    kill -TERM $pids 2>/dev/null || true
    for _ in $(seq 1 40); do
        left=$(ps -eo pid=,comm=,args= | awk -v comm="$target_comm" -v pat="$pattern" '$2 == comm && index($0, pat) { print $1 }')
        [ -z "$left" ] && break
        sleep 0.25
    done
    left=$(ps -eo pid=,comm=,args= | awk -v comm="$target_comm" -v pat="$pattern" '$2 == comm && index($0, pat) { print $1 }')
    [ -z "$left" ] || kill -KILL $left 2>/dev/null || true
fi
rm -f "$pidfile"
REMOTE
}

stop_agent() {
    stop_pid_service agent csd_agent "--topk-xclbin=$REMOTE_DIR/bin/real_image_topk.xclbin"
    for _ in $(seq 1 40); do
        curl -fsS --max-time 1 http://"$CSD_IP":18090/v1/stats >/dev/null 2>&1 || return 0
        sleep 0.25
    done
    return 1
}

start_agent() {
    ssh_csd bash -s -- "$REMOTE_DIR" "$SESSION_CPUS" <<'REMOTE'
set -euo pipefail
root=$1 affinity=$2
cd "$root"
source /opt/xilinx/xrt/setup.sh >/dev/null 2>&1
nohup setsid taskset -c "$affinity" ./bin/csd_agent \
    --xclbin="$root/bin/file_sum64.xclbin" \
    --topk-xclbin="$root/bin/real_image_topk.xclbin" \
    --listen=0.0.0.0:18090 --cache-policy=direct --memory-path=p2p \
    > logs/agent.log 2>&1 < /dev/null &
echo $! > run/agent.pid
REMOTE
    wait_agent_ready 90
}

stop_volume() {
    stop_pid_service volume weed "weed volume"
    for _ in $(seq 1 40); do
        curl -fsS --max-time 1 http://"$CSD_IP":8080/status >/dev/null 2>&1 || return 0
        sleep 0.25
    done
    return 1
}

start_volume() {
    local endpoint_port=$1
    local csd_timeout=$2
    local csd_strict=$3
    ssh_csd bash -s -- "$REMOTE_DIR" "$CSD_IP" "$MASTER_IP" "$endpoint_port" "$csd_timeout" "$csd_strict" "$SESSION_CPUS" <<'REMOTE'
set -euo pipefail
root=$1 ip=$2 master_ip=$3 endpoint_port=$4 csd_timeout=$5 csd_strict=$6 affinity=$7
cd "$root"
nohup setsid taskset -c "$affinity" ./bin/weed volume \
    -ip="$ip" -port=8080 \
    -dir=/mnt/smartssd/seaweed-m1-p2p-data/e12-data \
    -master="$master_ip:9333" -max=8 \
    -volume.compute.enabled=true \
    -volume.compute.dir=/home/dess/e1_compute \
    -idleTimeout=0 -volume.compute.timeout=300s \
    -volume.compute.maxOutputMB=16 \
    -volume.compute.csd.enabled=true \
    -volume.compute.csd.strict="$csd_strict" \
    -volume.compute.csd.endpoint="http://127.0.0.1:$endpoint_port" \
    -volume.compute.csd.timeout="$csd_timeout" \
    > logs/volume.log 2>&1 < /dev/null &
echo $! > run/volume.pid
REMOTE
    wait_http "http://$CSD_IP:8080/status" 45
}

stop_filer() {
    ssh -i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no dess@"$MASTER_IP" \
        bash -s -- "$REMOTE_DIR" <<'REMOTE'
set -euo pipefail
root=$1
pidfile="$root/run/filer.pid"
if [ -f "$pidfile" ]; then
    pid=$(cat "$pidfile" 2>/dev/null || true)
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
        kill "$pid" 2>/dev/null || true
        for _ in $(seq 1 40); do kill -0 "$pid" 2>/dev/null || break; sleep 0.25; done
        if kill -0 "$pid" 2>/dev/null; then kill -9 "$pid" 2>/dev/null || true; fi
    fi
fi
rm -f "$pidfile"
REMOTE
    for _ in $(seq 1 40); do
        curl -fsS --max-time 1 http://"$MASTER_IP":8888/ >/dev/null 2>&1 || return 0
        sleep 0.25
    done
    return 1
}

start_filer() {
    ssh -i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no dess@"$MASTER_IP" \
        bash -s -- "$REMOTE_DIR" "$MASTER_IP" "$SESSION_CPUS" <<'REMOTE'
set -euo pipefail
root=$1 ip=$2 affinity=$3
cd "$root"
nohup setsid taskset -c "$affinity" ./bin/weed filer \
    -ip="$ip" -port=8888 -master="$ip:9333" \
    -defaultStoreDir="$root/filer" -maxMB=8 \
    > logs/filer.log 2>&1 < /dev/null &
echo $! > run/filer.pid
REMOTE
    wait_http "http://$MASTER_IP:8888/" 45
}

start_relay() {
    ssh_csd bash -s -- "$REMOTE_DIR" <<'REMOTE'
set -euo pipefail
root=$1
cd "$root"
mkdir -p tools logs run
nohup setsid python3 tools/tcp_relay.py \
    --listen-host 127.0.0.1 --listen-port 18091 \
    --target-host 127.0.0.1 --target-port 18090 \
    > logs/relay.log 2>&1 < /dev/null &
echo $! > run/relay.pid
REMOTE
    wait_relay_ready 30
}

stop_relay() {
    stop_pid_service relay python3 "tcp_relay.py --listen-host 127.0.0.1 --listen-port 18091"
    for _ in $(seq 1 40); do
        if ! ssh_csd "nc -z 127.0.0.1 18091 >/dev/null 2>&1"; then
            return 0
        fi
        sleep 0.25
    done
    return 1
}

for required in "$SSH_KEY" "$WEED_BIN" "$AGENT_BIN" "$XCLBIN_BIN" "$TOPK_XCLBIN_BIN" "$DATASET_MANIFEST"; do
    [[ -e "$required" ]] || {
        log "missing required input: $required"
        exit 1
    }
done

CODE_COMMIT=${CODE_COMMIT:-"$(git -C "$ROOT_DIR" rev-parse --short HEAD)+e12-worktree"}
AGENT_COMMIT=${AGENT_COMMIT:-working-tree-build}
AGENT_SHA=$(sha256sum "$AGENT_BIN" | awk '{print $1}')
TOPK_SHA=$(sha256sum "$TOPK_XCLBIN_BIN" | awk '{print $1}')

client_meta=(
    --manifest "$DATASET_MANIFEST"
    --filer "http://$MASTER_IP:8888"
    --master "http://$MASTER_IP:9333"
    --remote-path "$REMOTE_PATH"
    --replication 001
    --csd-ips "$CSD_IP"
    --expected-csd-replicas 1
    --topology "$TOPOLOGY"
    --code-commit "$CODE_COMMIT"
    --agent-commit "$AGENT_COMMIT"
    --agent-sha256 "$AGENT_SHA"
    --xclbin-sha256 "$TOPK_SHA"
)

measure_part() {
    local phase=$1
    local cycle=$2
    local state=$3
    local requests=$4
    local fault_start=${5:-0}
    local repair_start=${6:-0}
    local process_ready=${7:-0}
    python3 -u "$ROOT_DIR/csd-experiments/scripts/run_e12.py" \
        --action measure \
        "${client_meta[@]}" \
        --phase "$phase" --cycle "$cycle" --state "$state" \
        --requests "$requests" \
        --fault-start-ms "$fault_start" \
        --repair-start-ms "$repair_start" \
        --process-ready-ms "$process_ready" \
        --output "$OUTPUT_DIR/${phase}-c${cycle}-${state}.csv"
}

recover_part() {
    local phase=$1
    local cycle=$2
    local fault_start=$3
    local repair_start=$4
    local process_ready=$5
    python3 -u "$ROOT_DIR/csd-experiments/scripts/run_e12.py" \
        --action recover \
        "${client_meta[@]}" \
        --phase "$phase" --cycle "$cycle" \
        --fault-start-ms "$fault_start" \
        --repair-start-ms "$repair_start" \
        --process-ready-ms "$process_ready" \
        --recovery-timeout-s "$RECOVERY_TIMEOUT_S" \
        --output "$OUTPUT_DIR/${phase}-c${cycle}-first_recovery.csv"
}

finish_recovery_measurements() {
    local phase=$1
    local cycle=$2
    local fault_start=$3
    local repair_start=$4
    local process_ready=$5
    recover_part "$phase" "$cycle" "$fault_start" "$repair_start" "$process_ready"
    measure_part "$phase" "$cycle" post_recovery "$POST_REQUESTS"
}

copy_logs() {
    scp "${SCP_OPTS[@]}" -q "$SSH_USER@$CSD_IP:$REMOTE_DIR/logs/agent.log" \
        "$RESULT_DIR/agent-tan11.log" || true
    scp "${SCP_OPTS[@]}" -q "$SSH_USER@$CSD_IP:$REMOTE_DIR/logs/volume.log" \
        "$RESULT_DIR/volume-tan11.log" || true
    scp "${SCP_OPTS[@]}" -q "$SSH_USER@$CSD_IP:$REMOTE_DIR/logs/relay.log" \
        "$RESULT_DIR/relay-tan11.log" || true
    scp "${SCP_OPTS[@]}" -q "$SSH_USER@$MASTER_IP:$REMOTE_DIR/logs/filer.log" \
        "$RESULT_DIR/filer-tan09.log" || true
    scp "${SCP_OPTS[@]}" -q "$SSH_USER@$MASTER_IP:$REMOTE_DIR/logs/volume.log" \
        "$RESULT_DIR/volume-tan09.log" || true
}

cleanup() {
    if [[ "$KEEP_CLUSTERS" == 1 ]]; then
        return
    fi
    stop_relay >/dev/null 2>&1 || true
    deploy_cluster stop >/dev/null 2>&1 || true
}
trap cleanup EXIT

if [[ "$CLEAN_START" == 1 ]]; then
    log "cleaning dedicated E12 cluster state"
    ALLOW_DESTRUCTIVE=1 deploy_cluster clean
else
    log "stopping any previous E12 cluster"
    deploy_cluster stop || true
fi

log "installing and starting E12 recovery cluster"
deploy_cluster install
ssh_csd "mkdir -p '$REMOTE_DIR/tools'"
scp "${SCP_OPTS[@]}" -q "$ROOT_DIR/csd-experiments/tools/tcp_relay.py" \
    "$SSH_USER@$CSD_IP:$REMOTE_DIR/tools/tcp_relay.py"
deploy_cluster start
deploy_cluster verify
wait_agent_ready 90

log "preparing and validating 64 MiB / 8 chunk CIFAR-10 file"
python3 -u "$ROOT_DIR/csd-experiments/scripts/run_e12.py" \
    --action prepare \
    --manifest "$DATASET_MANIFEST" \
    --output "$OUTPUT_DIR/layout.json" \
    --filer "http://$MASTER_IP:8888" \
    --master "http://$MASTER_IP:9333" \
    --remote-path "$REMOTE_PATH" \
    --replication 001 \
    --csd-ips "$CSD_IP" \
    --expected-csd-replicas 1

log "running healthy baseline (${BASELINE_REQUESTS} requests)"
measure_part baseline 0 baseline "$BASELINE_REQUESTS"

for cycle in $(seq 1 "$CYCLES"); do
    log "cycle $cycle/$CYCLES: agent restart"
    measure_part agent_restart "$cycle" pre 1
    fault_start=$(now_ms)
    stop_agent
    measure_part agent_restart "$cycle" fault "$FAULT_REQUESTS" "$fault_start"
    repair_start=$(now_ms)
    start_agent
    process_ready=$(( $(now_ms) - repair_start ))
    finish_recovery_measurements agent_restart "$cycle" "$fault_start" "$repair_start" "$process_ready"

    log "cycle $cycle/$CYCLES: CSD endpoint interruption through local relay"
    stop_volume
    start_relay
    start_volume 18091 60s 0
    measure_part endpoint_interrupt "$cycle" pre 1
    fault_start=$(now_ms)
    stop_relay
    measure_part endpoint_interrupt "$cycle" fault "$FAULT_REQUESTS" "$fault_start"
    repair_start=$(now_ms)
    start_relay
    process_ready=$(( $(now_ms) - repair_start ))
    finish_recovery_measurements endpoint_interrupt "$cycle" "$fault_start" "$repair_start" "$process_ready"
    stop_volume
    start_volume 18090 60s 0
    stop_relay

    log "cycle $cycle/$CYCLES: tan11 Volume restart"
    measure_part volume_restart "$cycle" pre 1
    fault_start=$(now_ms)
    stop_volume
    measure_part volume_restart "$cycle" fault "$FAULT_REQUESTS" "$fault_start"
    repair_start=$(now_ms)
    start_volume 18090 60s 0
    process_ready=$(( $(now_ms) - repair_start ))
    finish_recovery_measurements volume_restart "$cycle" "$fault_start" "$repair_start" "$process_ready"

    log "cycle $cycle/$CYCLES: Filer restart"
    measure_part filer_restart "$cycle" pre 1
    fault_start=$(now_ms)
    stop_filer
    measure_part filer_restart "$cycle" fault "$FAULT_REQUESTS" "$fault_start"
    repair_start=$(now_ms)
    start_filer
    process_ready=$(( $(now_ms) - repair_start ))
    finish_recovery_measurements filer_restart "$cycle" "$fault_start" "$repair_start" "$process_ready"

    log "cycle $cycle/$CYCLES: forced CSD timeout and recovery"
    measure_part csd_timeout "$cycle" pre 1
    fault_start=$(now_ms)
    stop_volume
    start_volume 18090 10ms 1
    measure_part csd_timeout "$cycle" fault "$FAULT_REQUESTS" "$fault_start"
    stop_volume
    repair_start=$(now_ms)
    start_volume 18090 60s 0
    process_ready=$(( $(now_ms) - repair_start ))
    finish_recovery_measurements csd_timeout "$cycle" "$fault_start" "$repair_start" "$process_ready"
done

copy_logs
deploy_cluster verify

if [[ "$SMOKE_ONLY" == 1 ]]; then
    log "E12 smoke complete; skipping formal aggregation"
    exit 0
fi

log "aggregating E12 recovery results"
python3 -u "$ROOT_DIR/csd-experiments/scripts/analyze_e12.py" \
    --parts-dir "$OUTPUT_DIR" \
    --layout "$OUTPUT_DIR/layout.json" \
    --result-dir "$RESULT_DIR" \
    --code-commit "$CODE_COMMIT" \
    --agent-commit "$AGENT_COMMIT" \
    --agent-sha256 "$AGENT_SHA" \
    --xclbin-sha256 "$TOPK_SHA" \
    --topology "$TOPOLOGY" \
    --cycles "$CYCLES"

log "E12 complete; results: $RESULT_DIR"
