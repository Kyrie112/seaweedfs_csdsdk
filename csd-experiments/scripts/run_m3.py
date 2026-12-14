#!/usr/bin/env python3
"""Run M3 CPU affinity and contention experiments for image retrieval."""

import argparse
import csv
import hashlib
import json
import os
import random
import resource
import shutil
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


LEVEL_AFFINITY = {
    "unlimited": "",
    "2core": "0-1",
    "1core": "0",
    "1core+burn": "0",
}


def run(cmd, check=True, env=None):
    return subprocess.run(
        cmd, check=check, text=True, capture_output=True, env=env
    )


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def upload(filer, source, remote_path, content_type):
    url = filer.rstrip("/") + "/" + remote_path.lstrip("/")
    result = run([
        "curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}",
        "-F", f"file=@{source};type={content_type}", url,
    ])
    if result.stdout.strip() != "201":
        raise RuntimeError(f"upload {source} returned {result.stdout}")


def metadata(filer, remote_path):
    url = (
        filer.rstrip("/")
        + "/"
        + remote_path.lstrip("/")
        + "?metadata=true&resolveManifest=true"
    )
    with urllib.request.urlopen(url, timeout=10) as response:
        data = json.load(response)
    return data.get("chunks") or []


def parse_last_response_headers(path):
    headers = {}
    with path.open("r", encoding="iso-8859-1") as source:
        for raw_line in source:
            line = raw_line.rstrip("\r\n")
            if line.startswith("HTTP/"):
                headers = {}
            elif ":" in line:
                name, value = line.split(":", 1)
                headers[name.strip().lower()] = value.strip()
    return headers


def curl_timed(url, output):
    headers_path = output.with_name(output.name + ".headers")
    for path in (output, headers_path):
        path.unlink(missing_ok=True)
    started = time.perf_counter()
    result = run([
        "curl", "-sS", "--max-time", "600",
        "-D", str(headers_path),
        "-o", str(output),
        "-w", "%{http_code} %{size_download}",
        url,
    ], check=False)
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    parts = result.stdout.strip().split()
    status = int(parts[0]) if len(parts) >= 1 and parts[0].isdigit() else 0
    size = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
    headers = parse_last_response_headers(headers_path) if headers_path.exists() else {}
    return status, size, elapsed_ms, headers, result.stderr.strip()


def int_header(headers, name):
    try:
        return int(headers.get(name.lower(), ""))
    except (TypeError, ValueError):
        return ""


def parse_host_result(stdout):
    for line in stdout.splitlines():
        if line.startswith("result="):
            return line[len("result="):].strip()
    return ""


def child_cpu_ms():
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return (usage.ru_utime + usage.ru_stime) * 1000.0


def ssh(ip, key, command, check=True):
    return run([
        "ssh", "-i", str(key), "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=no", "-o", "ConnectTimeout=10",
        f"dess@{ip}", command,
    ], check=check)


def stop_burners(ip, key):
    ssh(ip, key, "pkill -f '^/bin/sh /home/dess/burner.sh$' 2>/dev/null || true")


def start_burners(ip, key):
    remote = (
        "for i in $(seq 1 32); do "
        "nohup setsid /home/dess/burner.sh >/dev/null 2>&1 < /dev/null & "
        "done; "
        "for wait in $(seq 1 60); do "
        "load=$(cut -d' ' -f1 /proc/loadavg | cut -d. -f1); "
        "[ ${load:-0} -ge 20 ] && break; "
        "sleep 1; "
        "done; "
        "echo burners=$(pgrep -fc '^/bin/sh /home/dess/burner.sh$'); "
        "cut -d' ' -f1-3 /proc/loadavg"
    )
    output = ssh(ip, key, remote).stdout.strip().splitlines()
    burner_count = 0
    loadavg = ""
    for line in output:
        if line.startswith("burners="):
            burner_count = int(line.split("=", 1)[1])
        elif line.strip():
            loadavg = line.strip()
    return burner_count, loadavg


def read_affinity_state(ip, key):
    remote = r"""
for pid in $(ps -eo pid=,args= | awk '/\.\/bin\/weed (master|filer|volume)/ {print $1}'); do
  role=$(tr '\0' ' ' < /proc/$pid/cmdline | awk '{print $2}')
  mask=$(for task in /proc/$pid/task/*/status; do
           awk '/Cpus_allowed_list:/ {print $2}' "$task"
         done | sort -u | paste -sd, -)
  echo "$role=$mask"
done
echo burners=$(pgrep -fc '^/bin/sh /home/dess/burner.sh$')
echo loadavg=$(cut -d' ' -f1-3 /proc/loadavg)
"""
    output = ssh(ip, key, remote).stdout.strip().splitlines()
    roles = {}
    burner_count = 0
    loadavg = ""
    for line in output:
        if line.startswith("burners="):
            burner_count = int(line.split("=", 1)[1])
        elif line.startswith("loadavg="):
            loadavg = line.split("=", 1)[1]
        elif "=" in line:
            role, mask = line.split("=", 1)
            roles[role] = mask
    return roles, burner_count, loadavg


def configure_cpu_level(level, args):
    stop_burners(args.cpu_node, args.ssh_key)
    affinity = LEVEL_AFFINITY[level]
    env = os.environ.copy()
    env.update({
        "NODES_FILE": str(args.cpu_nodes),
        "SSH_KEY": str(args.ssh_key),
        "REMOTE_DIR": args.cpu_remote_dir,
        "CPU_AFFINITY": affinity,
        "VOLUME_IDLE_TIMEOUT": "0",
        "FILER_MAX_MB": "16",
        "VOLUME_SIZE_MB": "1024",
        "DEFAULT_REPLICATION": "000",
    })
    run([str(args.deploy_script), "stop"], env=env)
    run([str(args.deploy_script), "start"], env=env)

    burner_count = 0
    loadavg = ""
    if level == "1core+burn":
        burner_count, loadavg = start_burners(args.cpu_node, args.ssh_key)
    roles, actual_burners, actual_load = read_affinity_state(
        args.cpu_node, args.ssh_key
    )
    if level == "1core+burn":
        actual_burners = max(actual_burners, burner_count)
    expected_mask = "0-31" if not affinity else affinity.split(",")[0]
    if expected_mask == "0-1":
        expected_mask = "0-1"
    for role in ("master", "filer", "volume"):
        if roles.get(role) != expected_mask:
            raise RuntimeError(
                f"{level}: {role} affinity mismatch: "
                f"expected {expected_mask}, got {roles.get(role)}"
            )
    if level == "1core+burn" and actual_burners != 32:
        raise RuntimeError(f"expected 32 burners, got {actual_burners}")
    return {
        "cpu_affinity": affinity or "0-31",
        "burner_count": actual_burners,
        "loadavg": actual_load or loadavg,
        "role_affinity": ",".join(
            f"{role}:{roles.get(role, '')}"
            for role in ("master", "filer", "volume")
        ),
    }


def restore_cpu_cluster(args):
    stop_burners(args.cpu_node, args.ssh_key)
    env = os.environ.copy()
    env.update({
        "NODES_FILE": str(args.cpu_nodes),
        "SSH_KEY": str(args.ssh_key),
        "REMOTE_DIR": args.cpu_remote_dir,
        "CPU_AFFINITY": "",
        "VOLUME_IDLE_TIMEOUT": "0",
        "FILER_MAX_MB": "16",
        "VOLUME_SIZE_MB": "1024",
        "DEFAULT_REPLICATION": "000",
    })
    run([str(args.deploy_script), "stop"], env=env)
    run([str(args.deploy_script), "start"], env=env)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--host-filer", required=True)
    parser.add_argument("--cpu-filer", required=True)
    parser.add_argument("--p2p-filer", default="")
    parser.add_argument("--host-bin", type=Path, required=True)
    parser.add_argument("--ssh-key", type=Path, required=True)
    parser.add_argument("--cpu-node", default="192.168.0.10")
    parser.add_argument("--cpu-nodes", type=Path, required=True)
    parser.add_argument("--cpu-remote-dir", default="/home/dess/seaweed-m1-cpu")
    parser.add_argument("--deploy-script", type=Path, required=True)
    parser.add_argument("--size", type=int, default=176)
    parser.add_argument("--levels", default="unlimited,2core,1core,1core+burn")
    parser.add_argument("--reps", type=int, default=5)
    parser.add_argument("--paths", default="host,cpu,p2p")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--code-commit", default="")
    parser.add_argument("--agent-sha256", default="")
    parser.add_argument("--xclbin-sha256", default="")
    parser.add_argument("--work-dir", type=Path)
    parser.add_argument("--topology", default="tan10-cpu;tan11-smartssd")
    parser.add_argument("--content-type", default="image/x-cifar10-rgb32")
    args = parser.parse_args()

    manifest = json.loads(args.manifest.read_text())
    paths = [value for value in args.paths.split(",") if value]
    levels = [value for value in args.levels.split(",") if value]
    if any(level not in LEVEL_AFFINITY for level in levels):
        raise SystemExit(f"unknown CPU level; choose from {list(LEVEL_AFFINITY)}")
    if "p2p" in paths and not args.p2p_filer:
        raise SystemExit("--p2p-filer is required when path p2p is enabled")

    file_meta = manifest["files"][str(args.size)]
    source = Path(file_meta["path"])
    dataset_sha256 = sha256_file(source)
    if dataset_sha256 != file_meta["sha256"]:
        raise RuntimeError(f"dataset checksum mismatch: {source}")
    expected = str(file_meta["expected_result"]).strip()
    query_path = args.manifest.parent / "query.int32.bin"
    query_encoded = urllib.parse.quote(manifest["query_base64"], safe="")
    query_sha256 = sha256_file(query_path)
    k = int(manifest["topk"])
    record_size = int(manifest["record_size"])
    remote_path = f"m3/cifar10_{args.size}MiB.bin"
    compute_query = (
        f"?compute=real_image_topk&k={k}&rec={record_size}&q={query_encoded}"
    )

    stop_burners(args.cpu_node, args.ssh_key)
    restore_cpu_cluster(args)
    upload(args.cpu_filer, source, remote_path, args.content_type)
    if "p2p" in paths:
        upload(args.p2p_filer, source, remote_path, args.content_type)
    cpu_chunks = metadata(args.cpu_filer, remote_path)
    p2p_chunks = metadata(args.p2p_filer, remote_path) if "p2p" in paths else []

    experiment_date = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows = []
    work = Path(tempfile.mkdtemp(prefix="seaweed-m3-image-", dir=args.work_dir))
    try:
        for level_index, level in enumerate(levels):
            state = configure_cpu_level(level, args)
            print(
                f"[cpu] level={level} affinity={state['cpu_affinity']} "
                f"burners={state['burner_count']} load={state['loadavg']}"
            )
            for path in paths:
                filer = {
                    "host": args.host_filer,
                    "cpu": args.cpu_filer,
                    "p2p": args.p2p_filer,
                }[path]
                url = filer.rstrip("/") + "/" + remote_path.lstrip("/")
                if path != "host":
                    url += compute_query
                warm_file = work / f"warm_{level}_{path}"
                status, _, _, warm_headers, warm_error = curl_timed(url, warm_file)
                if status != 200:
                    raise RuntimeError(
                        f"warmup {level} {path} failed with HTTP {status}: {warm_error}"
                    )
                if path == "p2p":
                    direct_hits = int_header(warm_headers, "x-compute-direct-hits")
                    cache_hits = int_header(warm_headers, "x-compute-cache-hits")
                    if direct_hits != len(p2p_chunks) or cache_hits != 0:
                        raise RuntimeError(
                            f"P2P warmup invalid: direct_hits={direct_hits} "
                            f"cache_hits={cache_hits} chunks={len(p2p_chunks)}"
                        )

            rng = random.Random(20261216 + args.size + level_index)
            for rep in range(1, args.reps + 1):
                order = list(paths)
                rng.shuffle(order)
                for position, path in enumerate(order, start=1):
                    download = work / f"download_{level}_{path}_{rep}.bin"
                    response = work / f"response_{level}_{path}_{rep}.txt"
                    failure_reason = ""
                    downloaded = ""
                    compute_payload = ""
                    direct_hits = ""
                    cache_hits = ""
                    read_ms = ""
                    kernel_ms = ""
                    dispatch_ms = ""
                    download_ms = ""
                    compute_ms = ""
                    cpu_before = child_cpu_ms()
                    if path == "host":
                        url = args.host_filer.rstrip() + "/" + remote_path.lstrip("/")
                        status, downloaded, download_ms, headers, curl_error = curl_timed(
                            url, download
                        )
                        started = time.perf_counter()
                        host_run = run([
                            str(args.host_bin), str(download), str(query_path),
                            str(k), "1",
                        ], check=False)
                        compute_ms = (time.perf_counter() - started) * 1000.0
                        observed = (
                            parse_host_result(host_run.stdout)
                            if host_run.returncode == 0 else ""
                        )
                        latency_ms = download_ms + compute_ms
                        returned = len(observed.encode()) + (1 if observed else 0)
                        if host_run.returncode != 0:
                            failure_reason = (
                                host_run.stderr.strip() or "host image search failed"
                            )
                    else:
                        filer = args.cpu_filer if path == "cpu" else args.p2p_filer
                        url = (
                            filer.rstrip()
                            + "/"
                            + remote_path.lstrip("/")
                            + compute_query
                        )
                        status, returned, latency_ms, headers, curl_error = curl_timed(
                            url, response
                        )
                        observed = (
                            response.read_text().strip() if response.exists() else ""
                        )
                        read_ms = int_header(headers, "x-compute-device-read-ms")
                        kernel_ms = int_header(headers, "x-compute-kernel-ms")
                        dispatch_ms = int_header(headers, "x-compute-dispatch-ms")
                        compute_payload = int_header(headers, "x-compute-payload-bytes")
                        direct_hits = int_header(headers, "x-compute-direct-hits")
                        cache_hits = int_header(headers, "x-compute-cache-hits")
                    client_cpu_ms = child_cpu_ms() - cpu_before
                    ok = int(status == 200 and observed == expected)
                    if path == "p2p" and status == 200:
                        p2p_direct_ok = (
                            direct_hits == len(p2p_chunks) and cache_hits == 0
                        )
                        ok = int(ok and p2p_direct_ok)
                        if not p2p_direct_ok:
                            failure_reason = (
                                "P2P direct-read acceptance failed: "
                                f"direct_hits={direct_hits}, cache_hits={cache_hits}, "
                                f"chunks={len(p2p_chunks)}"
                            )
                    if not ok and not failure_reason:
                        failure_reason = curl_error or f"result mismatch or HTTP {status}"
                    rows.append({
                        "experiment_id": "M3",
                        "benchmark": "cifar10_real_image_topk",
                        "operator": "real_image_topk",
                        "date": experiment_date,
                        "code_commit": args.code_commit,
                        "agent_sha256": args.agent_sha256,
                        "xclbin_sha256": args.xclbin_sha256,
                        "size_mib": args.size,
                        "record_count": file_meta["records"],
                        "record_size": record_size,
                        "topk": k,
                        "query_descriptor_sha256": query_sha256,
                        "dataset_sha256": dataset_sha256,
                        "cpu_config": level,
                        "cpu_affinity": state["cpu_affinity"],
                        "role_affinity": state["role_affinity"],
                        "burner_count": state["burner_count"],
                        "node_loadavg": state["loadavg"],
                        "path": path,
                        "rep": rep,
                        "order_position": position,
                        "rng_seed": 20261216 + args.size + level_index,
                        "cache_state": "warm",
                        "concurrency": 1,
                        "bandwidth_limit": "unlimited",
                        "topology": args.topology,
                        "http": status,
                        "chunk_count": len(cpu_chunks) if path != "p2p" else len(p2p_chunks),
                        "download_ms": f"{download_ms:.3f}" if download_ms != "" else "",
                        "compute_ms": f"{compute_ms:.3f}" if compute_ms != "" else "",
                        "client_cpu_ms": f"{client_cpu_ms:.3f}",
                        "latency_ms": f"{latency_ms:.3f}",
                        "read_ms": read_ms,
                        "kernel_ms": kernel_ms,
                        "dispatch_ms": dispatch_ms,
                        "downloaded_bytes": downloaded,
                        "compute_payload_bytes": compute_payload,
                        "returned_bytes": returned,
                        "direct_hits": direct_hits,
                        "cache_hits": cache_hits,
                        "expected": expected,
                        "observed": observed,
                        "status": "PASS" if ok else "FAIL",
                        "failure_reason": failure_reason,
                    })
                    print(
                        f"[run] {level} {path} rep={rep} "
                        f"latency_ms={latency_ms:.3f} status={'PASS' if ok else 'FAIL'}"
                    )
            for temporary in work.glob(f"*_{level}_*"):
                temporary.unlink(missing_ok=True)
            stop_burners(args.cpu_node, args.ssh_key)

        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("w", newline="") as output:
            writer = csv.DictWriter(
                output, fieldnames=rows[0].keys(), lineterminator="\n"
            )
            writer.writeheader()
            writer.writerows(rows)
    finally:
        stop_burners(args.cpu_node, args.ssh_key)
        restore_cpu_cluster(args)
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
