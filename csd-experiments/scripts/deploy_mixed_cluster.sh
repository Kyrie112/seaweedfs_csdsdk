#!/usr/bin/env bash
# Deploy one SeaweedFS cluster across SmartSSD and storage-only hosts.
#
# The first node in the node file runs master + filer. Every node runs a volume
# server. Nodes with a detected SmartSSD also run a local CSD agent and expose
# /compute/status as enabled; storage-only nodes report it as disabled.
#
# Usage:
#   deploy_mixed_cluster.sh clean|install|start|stop|restart|status|verify|experiment
#
# Required environment for clean:
#   ALLOW_DESTRUCTIVE=1
set -euo pipefail

ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
ACTION=${1:-status}
NODES_FILE=${NODES_FILE:-"$ROOT_DIR/csd-experiments/deploy/mixed-cluster.nodes"}
SSH_USER=${SSH_USER:-dess}
SSH_KEY=${SSH_KEY:-}
REMOTE_DIR=${REMOTE_DIR:-/home/dess/seaweed}
WEED_BIN=${WEED_BIN:-"$ROOT_DIR/../tmpbuild/weed_phase1"}
AGENT_KIND=${AGENT_KIND:-hardware}
AGENT_BIN=${AGENT_BIN:-"$ROOT_DIR/../tmpbuild/csd_agent_hw"}
XCLBIN_BIN=${XCLBIN_BIN:-"$ROOT_DIR/../tmpbuild/file_sum64.xclbin"}
# An explicitly empty TOPK_XCLBIN_BIN selects the sum-only M1 deployment.
# Using `${VAR-default}` rather than `${VAR:-default}` preserves that choice.
TOPK_XCLBIN_BIN=${TOPK_XCLBIN_BIN-"$ROOT_DIR/../tmpbuild/real_image_topk.xclbin"}
MASTER_PORT=${MASTER_PORT:-9333}
FILER_PORT=${FILER_PORT:-8888}
FILER_MAX_MB=${FILER_MAX_MB:-1024}
VOLUME_PORT=${VOLUME_PORT:-8080}
AGENT_PORT=${AGENT_PORT:-18090}
VOLUME_MAX=${VOLUME_MAX:-8}
VOLUME_SIZE_MB=${VOLUME_SIZE_MB:-256}
DEFAULT_REPLICATION=${DEFAULT_REPLICATION:-001}
AGENT_CACHE_POLICY=${AGENT_CACHE_POLICY:-auto}
AGENT_MEMORY_PATH=${AGENT_MEMORY_PATH:-p2p}
COMPUTE_SCRIPT_DIR=${COMPUTE_SCRIPT_DIR:-/home/dess/compute_program}
COMPUTE_CSD_STRICT=${COMPUTE_CSD_STRICT:-0}
VOLUME_IDLE_TIMEOUT=${VOLUME_IDLE_TIMEOUT:-30}
CPU_AFFINITY=${CPU_AFFINITY:-}
IMAGES=${IMAGES:-4096}
TOPK=${TOPK:-5}
REPS=${REPS:-5}

NODE_NAMES=()
NODE_IPS=()
NODE_CSD_MODES=()
NODE_DATA_DIRS=()

SSH_OPTS=(-o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=10)
if [[ -n "$SSH_KEY" ]]; then
    SSH_OPTS+=(-i "$SSH_KEY")
fi

log() { printf '[mixed-cluster] %s\n' "$*" >&2; }
die() { log "ERROR: $*"; exit 1; }

load_nodes() {
    [[ -r "$NODES_FILE" ]] || die "node file not readable: $NODES_FILE"
    while read -r name ip csd_mode data_dir extra; do
        [[ -z "${name:-}" || "$name" == \#* ]] && continue
        [[ -z "${extra:-}" ]] || die "invalid node line for $name"
        [[ "$csd_mode" == auto || "$csd_mode" == true || "$csd_mode" == false ]] ||
            die "invalid csd mode for $name: $csd_mode"
        [[ "$data_dir" == /* ]] || die "data directory must be absolute for $name"
        NODE_NAMES+=("$name")
        NODE_IPS+=("$ip")
        NODE_CSD_MODES+=("$csd_mode")
        NODE_DATA_DIRS+=("$data_dir")
    done < "$NODES_FILE"
    ((${#NODE_NAMES[@]} > 0)) || die "no nodes configured"
}

ssh_run() {
    local ip=$1
    shift
    ssh "${SSH_OPTS[@]}" "$SSH_USER@$ip" "$@"
}

scp_to() {
    local src=$1
    local ip=$2
    local dst=$3
    scp "${SSH_OPTS[@]}" -q "$src" "$SSH_USER@$ip:$dst"
}

node_index_by_ip() {
    local wanted=$1
    local i
    for i in "${!NODE_IPS[@]}"; do
        if [[ "${NODE_IPS[$i]}" == "$wanted" ]]; then
            printf '%s\n' "$i"
            return 0
        fi
    done
    return 1
}

detect_csd() {
    local ip=$1
    ssh_run "$ip" bash -s <<'REMOTE'
if lspci -Dnn 2>/dev/null | grep -q '10ee:6988' &&
   lspci -Dnn 2>/dev/null | grep -q '144d:a825'; then
    echo true
else
    echo false
fi
REMOTE
}

resolve_csd() {
    local index=$1
    local configured=${NODE_CSD_MODES[$index]}
    if [[ "$configured" != auto ]]; then
        printf '%s\n' "$configured"
        return
    fi
    local detected
    detected=$(detect_csd "${NODE_IPS[$index]}")
    if [[ "$configured" == true && "$detected" != true ]]; then
        die "${NODE_NAMES[$index]} requires SmartSSD but none was detected"
    fi
    printf '%s\n' "$detected"
}

safe_remote_remove() {
    local ip=$1
    local target=$2
    [[ "$target" == /* && "$target" == *seaweed* ]] ||
        die "refusing to delete unsafe path: $target"
    ssh_run "$ip" bash -s -- "$target" <<'REMOTE'
set -euo pipefail
target=$1
[ "$target" != "/" ] || { echo "refusing /" >&2; exit 1; }
case "$target" in
    /home|/home/*/|/mnt|/mnt/*/|/media|/media/*/) echo "refusing broad path: $target" >&2; exit 1 ;;
esac
rm -rf -- "$target"
REMOTE
}

stop_node() {
    local ip=$1
    ssh_run "$ip" bash -s -- "$REMOTE_DIR" <<'REMOTE'
set -euo pipefail
root=$1
uid=$(id -u)
pids=()
for proc in /proc/[0-9]*; do
    pid=${proc##*/}
    [ -r "$proc/cmdline" ] || continue
    [ "$(stat -c %u "$proc" 2>/dev/null || true)" = "$uid" ] || continue
    args=$(tr '\0' ' ' < "$proc/cmdline" 2>/dev/null || true)
    cwd=$(readlink -f "$proc/cwd" 2>/dev/null || true)
    case "$args" in
        *"weed master"*|*"weed filer"*|*"weed volume"*|*"csd_agent"*|*"csd-agent-sim"*) ;;
        *) continue ;;
    esac
    if [ "$cwd" = "$root" ] || [[ "$args" == *"$root"* ]]; then
        pids+=("$pid")
    fi
done
if ((${#pids[@]})); then
    kill "${pids[@]}" 2>/dev/null || true
    for _ in $(seq 1 30); do
        alive=0
        for pid in "${pids[@]}"; do kill -0 "$pid" 2>/dev/null && alive=1; done
        [ "$alive" -eq 0 ] && break
        sleep 0.2
    done
    for pid in "${pids[@]}"; do kill -9 "$pid" 2>/dev/null || true; done
fi
REMOTE
}

stop_all() {
    local i
    for i in "${!NODE_IPS[@]}"; do
        log "stopping processes on ${NODE_NAMES[$i]} (${NODE_IPS[$i]})"
        stop_node "${NODE_IPS[$i]}"
    done
}

wait_http() {
    local url=$1
    local timeout=${2:-30}
    local deadline=$((SECONDS + timeout))
    while ((SECONDS < deadline)); do
        if curl -fsS -o /dev/null --max-time 2 "$url" 2>/dev/null; then
            return 0
        fi
        sleep 0.5
    done
    return 1
}

wait_tcp() {
    local host=$1
    local port=$2
    local timeout=${3:-30}
    local deadline=$((SECONDS + timeout))
    while ((SECONDS < deadline)); do
        if (echo >/dev/tcp/"$host"/"$port") >/dev/null 2>&1; then
            return 0
        fi
        sleep 0.5
    done
    return 1
}

install_node() {
    local index=$1
    local ip=${NODE_IPS[$index]}
    local csd
    csd=$(resolve_csd "$index")
    log "installing ${NODE_NAMES[$index]} (${ip}), csd=$csd"
    ssh_run "$ip" mkdir -p \
        "$REMOTE_DIR/bin" "$REMOTE_DIR/logs" "$REMOTE_DIR/run" \
        "$REMOTE_DIR/master" "$REMOTE_DIR/filer" "${NODE_DATA_DIRS[$index]}"
    scp_to "$WEED_BIN" "$ip" "$REMOTE_DIR/bin/weed"
    ssh_run "$ip" chmod +x "$REMOTE_DIR/bin/weed"
    if [[ "$csd" == true ]]; then
        [[ -x "$AGENT_BIN" ]] || die "CSD agent binary is not executable: $AGENT_BIN"
        scp_to "$AGENT_BIN" "$ip" "$REMOTE_DIR/bin/csd_agent"
        ssh_run "$ip" chmod +x "$REMOTE_DIR/bin/csd_agent"
        if [[ "$AGENT_KIND" == hardware ]]; then
            [[ -r "$XCLBIN_BIN" ]] || die "xclbin is not readable: $XCLBIN_BIN"
            scp_to "$XCLBIN_BIN" "$ip" "$REMOTE_DIR/bin/file_sum64.xclbin"
            # Never let an xclbin from a previous top-k deployment switch this
            # agent into the other kernel mode.
            ssh_run "$ip" rm -f "$REMOTE_DIR/bin/real_image_topk.xclbin"
            if [[ -r "$TOPK_XCLBIN_BIN" ]]; then
                scp_to "$TOPK_XCLBIN_BIN" "$ip" "$REMOTE_DIR/bin/real_image_topk.xclbin"
            else
                log "top-k xclbin not configured: $TOPK_XCLBIN_BIN"
            fi
        fi
    fi
}

install_all() {
    [[ -x "$WEED_BIN" ]] || die "weed binary is not executable: $WEED_BIN"
    local i
    for i in "${!NODE_IPS[@]}"; do
        install_node "$i"
    done
}

start_master_and_filer() {
    local ip=${NODE_IPS[0]}
    log "starting master and filer on ${NODE_NAMES[0]} (${ip})"
    ssh_run "$ip" bash -s -- "$REMOTE_DIR" "$ip" "$MASTER_PORT" "$FILER_PORT" \
        "$VOLUME_SIZE_MB" "$FILER_MAX_MB" "$DEFAULT_REPLICATION" "$CPU_AFFINITY" <<'REMOTE'
set -euo pipefail
root=$1 ip=$2 master_port=$3 filer_port=$4 volume_size_mb=$5 filer_max_mb=$6 replication=$7 affinity=${8:-}
cd "$root"
launch=()
if [ -n "$affinity" ]; then launch=(taskset -c "$affinity"); fi
nohup setsid "${launch[@]}" ./bin/weed master \
    -ip="$ip" -port="$master_port" -mdir="$root/master" \
    -volumeSizeLimitMB="$volume_size_mb" -defaultReplication="$replication" \
    > logs/master.log 2>&1 < /dev/null &
echo $! > run/master.pid
nohup setsid "${launch[@]}" ./bin/weed filer \
    -ip="$ip" -port="$filer_port" -master="$ip:$master_port" \
    -defaultStoreDir="$root/filer" -maxMB="$filer_max_mb" \
    > logs/filer.log 2>&1 < /dev/null &
echo $! > run/filer.pid
REMOTE
    wait_http "http://$ip:$MASTER_PORT/dir/status" 45 || die "master failed to start"
    wait_http "http://$ip:$FILER_PORT/" 45 || die "filer failed to start"
}

start_agent() {
    local ip=$1
    ssh_run "$ip" bash -s -- \
        "$REMOTE_DIR" "$ip" "$AGENT_PORT" "$AGENT_KIND" \
        "$AGENT_CACHE_POLICY" "$AGENT_MEMORY_PATH" "$CPU_AFFINITY" <<'REMOTE'
set -euo pipefail
root=$1 ip=$2 port=$3 kind=$4 cache_policy=$5 memory_path=$6 affinity=${7:-}
cd "$root"
launch=()
if [ -n "$affinity" ]; then
    launch=(taskset -c "$affinity")
fi
if [ "$kind" = hardware ]; then
    source /opt/xilinx/xrt/setup.sh >/dev/null 2>&1
    args=(./bin/csd_agent "--xclbin=$root/bin/file_sum64.xclbin")
    if [ -f "$root/bin/real_image_topk.xclbin" ]; then
        args+=("--topk-xclbin=$root/bin/real_image_topk.xclbin")
    fi
    args+=(
        "--listen=0.0.0.0:$port"
        "--cache-policy=$cache_policy"
        "--memory-path=$memory_path"
    )
    nohup setsid "${launch[@]}" "${args[@]}" > logs/agent.log 2>&1 < /dev/null &
else
    nohup setsid "${launch[@]}" ./bin/csd_agent \
        -listen="0.0.0.0:$port" -mode=direct \
        > logs/agent.log 2>&1 < /dev/null &
fi
echo $! > run/agent.pid
REMOTE
}

start_volume() {
    local index=$1
    local csd=$2
    local ip=${NODE_IPS[$index]}
    local data_dir=${NODE_DATA_DIRS[$index]}
    log "starting volume on ${NODE_NAMES[$index]} (${ip}), csd=$csd, data=$data_dir"
    ssh_run "$ip" bash -s -- \
        "$REMOTE_DIR" "$ip" "${NODE_IPS[0]}" "$MASTER_PORT" "$VOLUME_PORT" \
        "$data_dir" "$VOLUME_MAX" "$csd" "$AGENT_PORT" "$COMPUTE_SCRIPT_DIR" \
        "$VOLUME_IDLE_TIMEOUT" "$COMPUTE_CSD_STRICT" "$CPU_AFFINITY" <<'REMOTE'
set -euo pipefail
root=$1 ip=$2 master_ip=$3 master_port=$4 volume_port=$5
data_dir=$6 max_volumes=$7 csd=$8 agent_port=$9 compute_script_dir=${10} idle_timeout=${11} csd_strict=${12:-0} affinity=${13:-}
cd "$root"
args=(
    volume
    -ip="$ip"
    -port="$volume_port"
    -dir="$data_dir"
    -master="$master_ip:$master_port"
    -max="$max_volumes"
    -volume.compute.enabled=true
    -volume.compute.dir="$compute_script_dir"
    -idleTimeout="$idle_timeout"
    -volume.compute.timeout=300s
    -volume.compute.maxOutputMB=16
    -volume.compute.csd.enabled="$csd"
    -volume.compute.csd.strict="$csd_strict"
)
if [ "$csd" = true ]; then
    args+=(
        -volume.compute.csd.endpoint="http://127.0.0.1:$agent_port"
        -volume.compute.csd.timeout=60s
    )
fi
launch=()
if [ -n "$affinity" ]; then launch=(taskset -c "$affinity"); fi
nohup setsid "${launch[@]}" ./bin/weed "${args[@]}" > logs/volume.log 2>&1 < /dev/null &
echo $! > run/volume.pid
REMOTE
}

start_all() {
    start_master_and_filer
    local i
    local csd
    for i in "${!NODE_IPS[@]}"; do
        csd=$(resolve_csd "$i")
        if [[ "$csd" == true ]]; then
            start_agent "${NODE_IPS[$i]}"
            wait_tcp "${NODE_IPS[$i]}" "$AGENT_PORT" 30 ||
                die "CSD agent failed on ${NODE_NAMES[$i]}"
        fi
        start_volume "$i" "$csd"
    done
    for i in "${!NODE_IPS[@]}"; do
        wait_http "http://${NODE_IPS[$i]}:$VOLUME_PORT/status" 45 ||
            die "volume server failed on ${NODE_NAMES[$i]}"
    done
}

status_all() {
    local master=${NODE_IPS[0]}
    wait_http "http://$master:$MASTER_PORT/dir/status" 3 ||
        die "master is unreachable"
    log "master OK: http://$master:$MASTER_PORT"
    wait_http "http://$master:$FILER_PORT/" 3 ||
        die "filer is unreachable"
    log "filer OK: http://$master:$FILER_PORT"
    local i
    local csd
    for i in "${!NODE_IPS[@]}"; do
        csd=$(resolve_csd "$i")
        curl -fsS "http://${NODE_IPS[$i]}:$VOLUME_PORT/status" >/dev/null ||
            die "volume unreachable on ${NODE_NAMES[$i]}"
        capability=$(curl -fsS "http://${NODE_IPS[$i]}:$VOLUME_PORT/compute/status")
        log "${NODE_NAMES[$i]} volume OK, expected_csd=$csd, status=$capability"
    done
}

verify_all() {
    local master=${NODE_IPS[0]}
    local expected=${#NODE_IPS[@]}
    local body
    body=$(curl -fsS "http://$master:$MASTER_PORT/dir/status")
    BODY="$body" EXPECTED="$expected" python3 - <<'PY'
import json
import os
import sys

data = json.loads(os.environ["BODY"])
nodes = {}
for dc in data.get("Topology", {}).get("DataCenters", []):
    for rack in dc.get("Racks", []):
        for node in rack.get("DataNodes", []):
            nodes[node["Url"]] = node
expected = int(os.environ["EXPECTED"])
if len(nodes) != expected:
    print(f"expected {expected} volume servers, found {len(nodes)}", file=sys.stderr)
    sys.exit(1)
print(f"master sees {len(nodes)} volume servers: {', '.join(sorted(nodes))}")
PY
    local i
    local csd
    for i in "${!NODE_IPS[@]}"; do
        csd=$(resolve_csd "$i")
        capability=$(curl -fsS "http://${NODE_IPS[$i]}:$VOLUME_PORT/compute/status")
        CAP="$capability" WANT="$csd" NAME="${NODE_NAMES[$i]}" python3 - <<'PY'
import json
import os
import sys

cap = json.loads(os.environ["CAP"])
want = os.environ["WANT"] == "true"
if bool(cap.get("csd_enabled")) != want:
    print(f"{os.environ['NAME']}: CSD capability mismatch: {cap}", file=sys.stderr)
    sys.exit(1)
print(f"{os.environ['NAME']}: csd_enabled={cap.get('csd_enabled')} endpoint={cap.get('csd_endpoint', '')}")
PY
        if [[ "$csd" == true ]]; then
            ssh_run "${NODE_IPS[$i]}" bash -s -- "${NODE_DATA_DIRS[$i]}" <<'REMOTE'
set -euo pipefail
data_dir=$1
source=$(findmnt -n -o SOURCE -T "$data_dir")
target=$(findmnt -n -o TARGET -T "$data_dir")
case "$source" in
    /dev/nvme*) ;;
    *) echo "CSD data is not on local NVMe: $data_dir -> $source" >&2; exit 1 ;;
esac
echo "$data_dir -> $source at $target"
REMOTE
            test_csd=$(curl -s -o /dev/null -w '%{http_code}' \
                "http://${NODE_IPS[$i]}:$AGENT_PORT/")
            [[ "$test_csd" != 000 ]] || die "CSD agent unreachable on ${NODE_NAMES[$i]}"
        fi
    done
    log "mixed-cluster verification passed"
}

run_experiment() {
    local master=${NODE_IPS[0]}
    local csv="$ROOT_DIR/csd-experiments/results/mixed_cluster_image_search.csv"
    python3 "$ROOT_DIR/csd-experiments/scripts/image_search_experiment.py" \
        --filer="http://$master:$FILER_PORT" \
        --work="/tmp/seaweed-csd-mixed-imgsearch" \
        --images="$IMAGES" --k="$TOPK" --reps="$REPS" --csv="$csv"
}

clean_all() {
    [[ "${ALLOW_DESTRUCTIVE:-0}" == 1 ]] ||
        die "set ALLOW_DESTRUCTIVE=1 to remove cluster processes and data"
    stop_all
    local i
    for i in "${!NODE_IPS[@]}"; do
        log "removing cluster root and data on ${NODE_NAMES[$i]}"
        safe_remote_remove "${NODE_IPS[$i]}" "$REMOTE_DIR"
        if [[ "${NODE_DATA_DIRS[$i]}" != "$REMOTE_DIR"/* ]]; then
            safe_remote_remove "${NODE_IPS[$i]}" "${NODE_DATA_DIRS[$i]}"
        fi
    done
}

load_nodes
case "$ACTION" in
    clean) clean_all ;;
    install) install_all ;;
    start) start_all ;;
    stop) stop_all ;;
    restart) stop_all; start_all ;;
    status) status_all ;;
    verify) verify_all ;;
    experiment) run_experiment ;;
    *)
        echo "usage: $0 clean|install|start|stop|restart|status|verify|experiment" >&2
        exit 2
        ;;
esac
