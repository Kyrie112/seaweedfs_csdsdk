#!/usr/bin/env bash
# Build the current CSD agent on the SmartSSD host and run the complete E2
# real-image Top-K data-path microbenchmark.
set -euo pipefail

ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
SSH_USER=${SSH_USER:-dess}
SSH_KEY=${SSH_KEY:?set SSH_KEY to a deployment key}
NODE_IP=${NODE_IP:-192.168.0.11}
DEVICE_CPUSET=${DEVICE_CPUSET:-24}
REMOTE_DIR=${REMOTE_DIR:-/home/dess/seaweed-e2}
REMOTE_SOURCE_DIR="$REMOTE_DIR/source"
REMOTE_DATA_DIR=${REMOTE_DATA_DIR:-/mnt/smartssd/seaweed-m1-p2p-data/e2-data}
AGENT_PORT=${AGENT_PORT:-18091}
REPETITIONS=${REPETITIONS:-9}
SMOKE_ONLY=${SMOKE_ONLY:-0}
SMOKE_SIZE=${SMOKE_SIZE:-4}
SKIP_DATA_PREP=${SKIP_DATA_PREP:-0}
RESULT_DIR=${RESULT_DIR:-"$ROOT_DIR/csd-experiments/results/e2"}
WORK_DIR=${WORK_DIR:-/tmp/seaweed-e2}
OUTPUT_DIR="$WORK_DIR/partials"

LOCAL_DATASET_DIR=${LOCAL_DATASET_DIR:-/home/tan/new_workspace/tmpbuild/m1_image_data}
HOST_BENCH=${HOST_BENCH:-"$ROOT_DIR/smartssd/build/real_image_topk_host_bench"}
XCLBIN_BIN=${XCLBIN_BIN:-/home/tan/new_workspace/tmpbuild/file_sum64_v2.xclbin}
TOPK_XCLBIN_BIN=${TOPK_XCLBIN_BIN:-/home/tan/new_workspace/tmpbuild/real_image_topk.xclbin}

SSH_OPTS=(-i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=10)
SCP_OPTS=(-i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=no)

mkdir -p "$RESULT_DIR" "$WORK_DIR" "$OUTPUT_DIR" "$WORK_DIR/source"
exec > >(tee "$RESULT_DIR/run.log") 2>&1

log() {
    printf '[E2] %s\n' "$*"
}

ssh_run() {
    ssh "${SSH_OPTS[@]}" "$SSH_USER@$NODE_IP" "$@"
}

scp_to() {
    scp "${SCP_OPTS[@]}" -q "$1" "$SSH_USER@$NODE_IP:$2"
}

scp_from() {
    scp "${SCP_OPTS[@]}" -q "$SSH_USER@$NODE_IP:$1" "$2"
}

stop_agent() {
    ssh_run bash -s -- "$REMOTE_DIR" "$AGENT_PORT" <<'REMOTE' >/dev/null 2>&1 || true
set -euo pipefail
root=$1 port=$2
pidfile="$root/run/e2_agent.pid"
[ -r "$pidfile" ] || exit 0
pid=$(cat "$pidfile")
[ -n "$pid" ] || exit 0
[ -r "/proc/$pid/cmdline" ] || exit 0
cmd=$(tr '\0' ' ' < "/proc/$pid/cmdline")
case "$cmd" in
    *"$root/bin/csd_agent"*|*"./bin/csd_agent"*) ;;
    *) exit 0 ;;
esac
kill "$pid" 2>/dev/null || true
for _ in $(seq 1 40); do
    kill -0 "$pid" 2>/dev/null || break
    sleep 0.25
done
kill -9 "$pid" 2>/dev/null || true
REMOTE
}

start_agent() {
    local strategy=$1
    local cache_policy=$2
    local memory_path=$3
    log "starting agent strategy=$strategy cache_policy=$cache_policy memory_path=$memory_path"
    stop_agent
    for _ in $(seq 1 20); do
        if ! (echo >/dev/tcp/"$NODE_IP"/"$AGENT_PORT") >/dev/null 2>&1; then
            break
        fi
        sleep 0.5
    done
    if (echo >/dev/tcp/"$NODE_IP"/"$AGENT_PORT") >/dev/null 2>&1; then
        log "port $AGENT_PORT is still occupied before starting $strategy"
        return 1
    fi
    ssh_run bash -s -- "$REMOTE_DIR" "$AGENT_PORT" "$DEVICE_CPUSET" \
        "$cache_policy" "$memory_path" "$strategy" <<'REMOTE'
set -euo pipefail
root=$1 port=$2 cpuset=$3 cache_policy=$4 memory_path=$5 strategy=$6
source /opt/xilinx/xrt/setup.sh >/dev/null 2>&1
cd "$root"
rm -f run/e2_agent.pid
nohup setsid taskset -c "$cpuset" ./bin/csd_agent \
    --xclbin="$root/bin/file_sum64_v2.xclbin" \
    --topk-xclbin="$root/bin/real_image_topk.xclbin" \
    --listen="0.0.0.0:$port" \
    --cache-policy="$cache_policy" \
    --memory-path="$memory_path" \
    --self-check=true \
    > "logs/agent-$strategy.log" 2>&1 < /dev/null &
echo $! > run/e2_agent.pid
REMOTE

    local deadline=$((SECONDS + 90))
    while ((SECONDS < deadline)); do
        if ssh_run "grep -q 'real_image_topk FPGA=ready' '$REMOTE_DIR/logs/agent-$strategy.log' 2>/dev/null"; then
            if (echo >/dev/tcp/"$NODE_IP"/"$AGENT_PORT") >/dev/null 2>&1; then
                return 0
            fi
        fi
        sleep 1
    done
    log "agent failed to become ready for $strategy"
    ssh_run "cat '$REMOTE_DIR/logs/agent-$strategy.log'" || true
    return 1
}

install_remote() {
    log "preparing remote directories and compiling CSD agent on $NODE_IP"
    ssh_run mkdir -p \
        "$REMOTE_DIR/bin" "$REMOTE_DIR/source" "$REMOTE_DIR/logs" \
        "$REMOTE_DIR/run" "$REMOTE_DATA_DIR"

    scp_to "$ROOT_DIR/smartssd/src/csd_agent.cpp" "$REMOTE_SOURCE_DIR/"
    scp_to "$ROOT_DIR/smartssd/src/aligned_range.h" "$REMOTE_SOURCE_DIR/"
    scp_to "$ROOT_DIR/smartssd/src/image_topk.h" "$REMOTE_SOURCE_DIR/"
    scp_to "$ROOT_DIR/smartssd/src/real_image_topk.h" "$REMOTE_SOURCE_DIR/"
    scp_to "$ROOT_DIR/csd-experiments/scripts/prepare_e2_dataset.py" \
        "$REMOTE_DIR/prepare_e2_dataset.py"
    local local_sum remote_sum
    local_sum=$(sha256sum "$XCLBIN_BIN" | cut -d' ' -f1)
    remote_sum=$(ssh_run "sha256sum '$REMOTE_DIR/bin/file_sum64_v2.xclbin' 2>/dev/null | cut -d' ' -f1 || true")
    if [[ "$local_sum" != "$remote_sum" ]]; then
        scp_to "$XCLBIN_BIN" "$REMOTE_DIR/bin/file_sum64_v2.xclbin"
    fi
    local_sum=$(sha256sum "$TOPK_XCLBIN_BIN" | cut -d' ' -f1)
    remote_sum=$(ssh_run "sha256sum '$REMOTE_DIR/bin/real_image_topk.xclbin' 2>/dev/null | cut -d' ' -f1 || true")
    if [[ "$local_sum" != "$remote_sum" ]]; then
        scp_to "$TOPK_XCLBIN_BIN" "$REMOTE_DIR/bin/real_image_topk.xclbin"
    fi

    ssh_run bash -s -- "$REMOTE_DIR" <<'REMOTE'
set -euo pipefail
root=$1
g++ -O2 -std=c++17 -Wall -Wextra \
    -I/opt/xilinx/xrt/include -I/usr/include -I/usr/include/CL \
    -o "$root/bin/csd_agent" "$root/source/csd_agent.cpp" \
    -L/opt/xilinx/xrt/lib -l:libxilinxopencl.so \
    -Wl,-rpath,/opt/xilinx/xrt/lib
chmod +x "$root/bin/csd_agent" "$root/prepare_e2_dataset.py"
REMOTE
}

prepare_data() {
    log "building local E2 manifest and verifying all Top-K reference results"
    python3 "$ROOT_DIR/csd-experiments/scripts/prepare_e2_dataset.py" local \
        --source-dir "$LOCAL_DATASET_DIR" \
        --work-dir "$WORK_DIR/source" \
        --host-bench "$HOST_BENCH" \
        --output "$WORK_DIR/local-manifest.json"

    for size in 16 64 256; do
        scp_to "$LOCAL_DATASET_DIR/cifar10_${size}MiB.bin" \
            "$REMOTE_SOURCE_DIR/e2-payload-${size}MiB.bin"
    done
    scp_to "$LOCAL_DATASET_DIR/query.int32.bin" "$REMOTE_SOURCE_DIR/query.int32.bin"
    scp_to "$WORK_DIR/local-manifest.json" "$REMOTE_SOURCE_DIR/local-manifest.json"

    log "constructing aligned and real-needle files on the SmartSSD"
    ssh_run python3 "$REMOTE_DIR/prepare_e2_dataset.py" remote \
        --source-dir "$REMOTE_SOURCE_DIR" \
        --data-dir "$REMOTE_DATA_DIR" \
        --local-manifest "$REMOTE_SOURCE_DIR/local-manifest.json" \
        --output "$REMOTE_DATA_DIR/e2-manifest.json"
    scp_from "$REMOTE_DATA_DIR/e2-manifest.json" "$WORK_DIR/e2-manifest.json"
}

run_strategy() {
    local strategy=$1
    local cache_policy=$2
    local memory_path=$3
    start_agent "$strategy" "$cache_policy" "$memory_path"
    python3 -u "$ROOT_DIR/csd-experiments/scripts/run_e2.py" \
        --strategy="$strategy" \
        --agent="http://$NODE_IP:$AGENT_PORT" \
        --manifest="$WORK_DIR/e2-manifest.json" \
        --repetitions="$REPETITIONS" \
        --partial="$OUTPUT_DIR/$strategy.csv" \
        --code-commit="$CODE_COMMIT" \
        --agent-commit="$AGENT_COMMIT" \
        --agent-binary-sha256="$AGENT_SHA" \
        --xclbin-sha256="$TOPK_SHA" \
        --topology="tan11-smartssd-agent;cpu-affinity=$DEVICE_CPUSET;bandwidth=unlimited"
    scp_from "$REMOTE_DIR/logs/agent-$strategy.log" \
        "$RESULT_DIR/agent-$strategy.log"
    stop_agent
}

smoke_strategy() {
    local strategy=$1
    local cache_policy=$2
    local memory_path=$3
    start_agent "$strategy" "$cache_policy" "$memory_path"
    python3 -u "$ROOT_DIR/csd-experiments/scripts/run_e2.py" \
        --strategy="$strategy" \
        --agent="http://$NODE_IP:$AGENT_PORT" \
        --manifest="$WORK_DIR/e2-manifest.json" \
        --smoke \
        --smoke-size="$SMOKE_SIZE" \
        --code-commit="$CODE_COMMIT" \
        --agent-commit="$AGENT_COMMIT" \
        --agent-binary-sha256="$AGENT_SHA" \
        --xclbin-sha256="$TOPK_SHA" \
        --topology="tan11-smartssd-agent;cpu-affinity=$DEVICE_CPUSET;bandwidth=unlimited"
    scp_from "$REMOTE_DIR/logs/agent-$strategy.log" \
        "$RESULT_DIR/agent-smoke-$strategy.log"
    stop_agent
}

cleanup() {
    stop_agent || true
}
trap cleanup EXIT

CODE_COMMIT=${CODE_COMMIT:-"$(git -C "$ROOT_DIR" rev-parse --short HEAD)+e2-worktree"}

install_remote
AGENT_SHA=$(ssh_run "sha256sum '$REMOTE_DIR/bin/csd_agent' | cut -d' ' -f1")
TOPK_SHA=$(ssh_run "sha256sum '$REMOTE_DIR/bin/real_image_topk.xclbin' | cut -d' ' -f1")
AGENT_COMMIT=${AGENT_COMMIT:-"$CODE_COMMIT"}
log "agent_sha256=$AGENT_SHA"
log "topk_xclbin_sha256=$TOPK_SHA"

if [[ "$SKIP_DATA_PREP" == 1 ]]; then
    log "reusing prepared SmartSSD layouts from $REMOTE_DATA_DIR"
    scp_from "$REMOTE_DATA_DIR/e2-manifest.json" "$WORK_DIR/e2-manifest.json"
else
    prepare_data
fi

if [[ "$SMOKE_ONLY" == 1 ]]; then
    smoke_strategy p2p-buffered buffered p2p
    smoke_strategy xrt-host-buffer buffered xrt-host
    smoke_strategy p2p-direct direct p2p
    smoke_strategy p2p-auto auto p2p
    log "E2 smoke passed for all four data paths"
    exit 0
fi

run_strategy p2p-buffered buffered p2p
run_strategy xrt-host-buffer buffered xrt-host
run_strategy p2p-direct direct p2p
run_strategy p2p-auto auto p2p

log "aggregating E2 measurements and generating report"
python3 "$ROOT_DIR/csd-experiments/scripts/analyze_e2.py" \
    --partials-dir "$OUTPUT_DIR" \
    --result-dir "$RESULT_DIR" \
    --manifest "$WORK_DIR/e2-manifest.json"

log "E2 complete; results: $RESULT_DIR"
