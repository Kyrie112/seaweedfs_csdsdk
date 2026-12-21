#!/usr/bin/env python3
"""Run the E9 eight-point host versus CSD offload cost benchmark."""

import argparse
import csv
import hashlib
import heapq
import json
import random
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


DEPS_DIR = Path("/home/tan/new_workspace/.deps")
if DEPS_DIR.exists():
    sys.path.insert(0, str(DEPS_DIR))
SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import cifar10_image_search_experiment as image  # noqa: E402
import image_search_experiment as uploader  # noqa: E402


RECORD_SIZE = 4096
PATHS = ("python_host", "cpp_host", "csd_serial", "csd_concurrent")
CSD_VOLUMES = {"192.168.0.10:8080", "192.168.0.11:8080"}

FIELDS = (
    "experiment_id",
    "date",
    "code_commit",
    "agent_commit",
    "agent_binary_sha256",
    "xclbin_sha256",
    "dataset_sha256",
    "phase",
    "size_mib",
    "file_size",
    "record_count",
    "chunk_count",
    "configured_chunk_size_mb",
    "top_k",
    "replication",
    "topology",
    "cpu_limit",
    "bandwidth_limit",
    "cache_state",
    "path",
    "execution_path",
    "concurrency",
    "repetition",
    "sequence",
    "expected_result",
    "observed_result",
    "latency_ms",
    "download_ms",
    "read_ms",
    "kernel_ms",
    "dispatch_ms",
    "fanout_ms",
    "aggregation_ms",
    "returned_bytes",
    "result_bytes",
    "chunks_reported",
    "direct_hits",
    "cache_hits",
    "payload_bytes",
    "fanout_requested",
    "fanout_effective",
    "selected_hosts",
    "failed_hosts",
    "agent_direct_hit_delta",
    "agent_cache_hit_delta",
    "status",
    "failure_reason",
)


def parse_int(value):
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def get_json_url(url, timeout=30):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        raw = error.read()
        try:
            payload = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            payload = {"error": raw.decode("utf-8", "replace")}
        return error.code, payload


def http_get(url, timeout=1800):
    request = urllib.request.Request(url, method="GET")
    started = time.perf_counter()
    error_text = ""
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
            headers = {key.lower(): value for key, value in response.headers.items()}
            body = response.read()
    except urllib.error.HTTPError as error:
        status = error.code
        headers = {key.lower(): value for key, value in error.headers.items()}
        body = error.read()
        error_text = f"HTTP {error.code}"
    except Exception as error:
        status = 0
        headers = {}
        body = b""
        error_text = f"{type(error).__name__}: {error}"
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    return status, headers, body, elapsed_ms, error_text


def download_to_file(url, destination, timeout=1800):
    request = urllib.request.Request(url, method="GET")
    destination.parent.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    status = 0
    size = 0
    error_text = ""
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = response.status
            with destination.open("wb") as output:
                while True:
                    block = response.read(1024 * 1024)
                    if not block:
                        break
                    output.write(block)
                    size += len(block)
    except urllib.error.HTTPError as error:
        status = error.code
        error_text = f"HTTP {error.code}"
    except Exception as error:
        status = 0
        error_text = f"{type(error).__name__}: {error}"
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    return status, size, elapsed_ms, error_text


def file_metadata(filer, remote_path):
    url = (
        filer.rstrip("/") + "/" + remote_path.lstrip("/")
        + "?metadata=true&resolveManifest=true"
    )
    return get_json_url(url, timeout=30)


def lookup_replica_hosts(master, file_id):
    status, data = get_json_url(
        master.rstrip("/") + "/dir/lookup?fileId=" + urllib.parse.quote(file_id),
        timeout=10,
    )
    if status != 200:
        raise RuntimeError(f"lookup {file_id} returned HTTP {status}")
    hosts = []
    for location in data.get("locations") or []:
        value = str(location.get("url") or location.get("publicUrl") or "").strip()
        if value:
            hosts.append(value)
    return sorted(set(hosts))


def validate_layout(args, remote_path, expected_chunks, expected_size):
    status, metadata = file_metadata(args.filer, remote_path)
    if status != 200:
        raise RuntimeError(f"metadata {remote_path} returned HTTP {status}")
    chunks = metadata.get("chunks") or []
    if len(chunks) != expected_chunks:
        raise RuntimeError(
            f"{remote_path}: chunks={len(chunks)}, expected={expected_chunks}"
        )
    reported_size = parse_int(metadata.get("FileSize", metadata.get("file_size")))
    if reported_size != expected_size:
        raise RuntimeError(
            f"{remote_path}: file size={reported_size}, expected={expected_size}"
        )
    ordered = sorted(chunks, key=lambda item: parse_int(item.get("offset")) or 0)
    next_offset = 0
    replica_counts = []
    csd_counts = []
    records = []
    for index, chunk in enumerate(ordered):
        offset = parse_int(chunk.get("offset")) or 0
        size = parse_int(chunk.get("size"))
        if size is None or offset != next_offset or size <= 0 or size % RECORD_SIZE:
            raise RuntimeError(
                f"{remote_path}: invalid chunk {index} offset={offset} size={size}"
            )
        file_id = chunk.get("file_id") or chunk.get("fileId")
        if not file_id:
            raise RuntimeError(f"{remote_path}: chunk {index} lacks file_id")
        hosts = lookup_replica_hosts(args.master, file_id)
        csd_hosts = sorted(host for host in hosts if host in CSD_VOLUMES)
        if len(hosts) != 3 or len(csd_hosts) != 2:
            raise RuntimeError(
                f"{remote_path}: chunk {index} hosts={hosts}, expected 3 replicas with 2 CSD"
            )
        replica_counts.append(len(hosts))
        csd_counts.append(len(csd_hosts))
        records.append({
            "offset": offset,
            "size": size,
            "file_id": file_id,
            "hosts": hosts,
            "csd_hosts": csd_hosts,
        })
        next_offset += size
    if next_offset != expected_size:
        raise RuntimeError(
            f"{remote_path}: chunk coverage={next_offset}, expected={expected_size}"
        )
    return {
        "remote_path": remote_path,
        "chunks": records,
        "replica_count_min": min(replica_counts),
        "replica_count_max": max(replica_counts),
        "csd_replica_count_min": min(csd_counts),
        "csd_replica_count_max": max(csd_counts),
    }


def upload_gallery(args, manifest, item, remote_path):
    query = urllib.parse.urlencode({"maxMB": "8", "replication": args.replication})
    url = args.filer.rstrip("/") + "/" + remote_path.lstrip("/") + "?" + query
    return uploader.upload_file(
        item["path"], url, content_type="image/x-cifar10-rgb32"
    )


def fast_descriptor(record):
    red = record[0:3072:3]
    green = record[1:3072:3]
    blue = record[2:3072:3]
    luma = bytearray(1024)
    histogram = [0] * 64
    for index, (r, g, b) in enumerate(zip(red, green, blue)):
        luma[index] = (77 * r + 150 * g + 29 * b) >> 8
        histogram[((r >> 6) << 4) | ((g >> 6) << 2) | (b >> 6)] += 1
    result = [0] * 144
    edge = [0] * 32
    for y in range(31):
        row = y * 32
        for x in range(31):
            cell = (y // 8) * 4 + x // 8
            pos = row + x
            value = luma[pos]
            edge[cell * 2] += abs(value - luma[pos + 1])
            edge[cell * 2 + 1] += abs(value - luma[pos + 32])
    for cy in range(4):
        for cx in range(4):
            cell = cy * 4 + cx
            sr = sg = sb = 0
            for dy in range(8):
                start = (cy * 8 + dy) * 32 + cx * 8
                sr += sum(red[start:start + 8])
                sg += sum(green[start:start + 8])
                sb += sum(blue[start:start + 8])
            result[cell * 3] = sr // 64
            result[cell * 3 + 1] = sg // 64
            result[cell * 3 + 2] = sb // 64
    for index, value in enumerate(edge):
        result[48 + index] = value // 64
    for index, value in enumerate(histogram):
        result[80 + index] = value * 4
    return result


def python_search(payload, query_descriptor, k):
    count = len(payload) // RECORD_SIZE
    scored = (
        (
            image.distance(
                query_descriptor,
                fast_descriptor(payload[index * RECORD_SIZE:(index + 1) * RECORD_SIZE]),
            ),
            index,
        )
        for index in range(count)
    )
    best = heapq.nsmallest(k, scored)
    return ",".join(f"{index}:{distance}" for distance, index in best)


def parse_host_result(stdout):
    for line in stdout.splitlines():
        if line.startswith("result="):
            return line.split("=", 1)[1].strip()
    raise RuntimeError(f"host binary produced no result: {stdout[:200]!r}")


def collect_agent_stats(agents):
    values = {}
    failures = []
    for agent in agents:
        try:
            status, payload = get_json_url(agent.rstrip("/") + "/v1/stats", timeout=5)
            if status != 200:
                failures.append(f"{agent}: HTTP {status}")
            else:
                values[agent] = payload
        except Exception as error:
            failures.append(f"{agent}: {type(error).__name__}: {error}")
    return values, failures


def agent_delta(before, after, name):
    parts = []
    total = 0
    for agent in sorted(set(before) & set(after)):
        delta = int(after[agent].get(name, 0)) - int(before[agent].get(name, 0))
        total += delta
        host = urllib.parse.urlparse(agent).hostname or agent
        parts.append(f"{host}={delta}")
    return total, ";".join(parts)


def base_row(args, query, item, path, repetition, sequence):
    return {
        "experiment_id": "E9",
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "code_commit": args.code_commit,
        "agent_commit": args.agent_commit,
        "agent_binary_sha256": args.agent_binary_sha256,
        "xclbin_sha256": args.xclbin_sha256,
        "dataset_sha256": item["sha256"],
        "phase": "warm",
        "size_mib": item["size_mib"],
        "file_size": item["bytes"],
        "record_count": item["records"],
        "chunk_count": item["expected_chunks"],
        "configured_chunk_size_mb": item["configured_chunk_size_mib"],
        "top_k": args.k,
        "replication": args.replication,
        "topology": args.topology,
        "cpu_limit": "unlimited",
        "bandwidth_limit": "unlimited",
        "cache_state": "warm",
        "path": path,
        "execution_path": "",
        "concurrency": 1,
        "repetition": repetition,
        "sequence": sequence,
        "expected_result": item["expected_result"],
        "observed_result": "",
        "latency_ms": "",
        "download_ms": "",
        "read_ms": "",
        "kernel_ms": "",
        "dispatch_ms": "",
        "fanout_ms": "",
        "aggregation_ms": "",
        "returned_bytes": "",
        "result_bytes": "",
        "chunks_reported": "",
        "direct_hits": "",
        "cache_hits": "",
        "payload_bytes": "",
        "fanout_requested": "",
        "fanout_effective": "",
        "selected_hosts": "",
        "failed_hosts": "",
        "agent_direct_hit_delta": "",
        "agent_cache_hit_delta": "",
        "status": "FAIL",
        "failure_reason": "",
    }


def run_python(args, query, item, remote_path, repetition, sequence):
    row = base_row(args, query, item, "python_host", repetition, sequence)
    destination = args.work / f"python-{item['size_mib']}MiB.bin"
    status, size, download_ms, error = download_to_file(
        args.filer.rstrip("/") + "/" + remote_path.lstrip("/"), destination
    )
    failures = []
    observed = ""
    compute_ms = 0.0
    if status != 200:
        failures.append(error or f"download returned HTTP {status}")
    else:
        started = time.perf_counter()
        payload = destination.read_bytes()
        observed = python_search(payload, query["descriptor"], args.k)
        compute_ms = (time.perf_counter() - started) * 1000.0
    if observed != item["expected_result"]:
        failures.append("Python Host result differs from reference")
    row.update({
        "execution_path": "python-host",
        "observed_result": observed,
        "latency_ms": f"{download_ms + compute_ms:.3f}",
        "download_ms": f"{download_ms:.3f}",
        "kernel_ms": f"{compute_ms:.3f}",
        "returned_bytes": size,
        "result_bytes": len(observed),
        "status": "PASS" if not failures else "FAIL",
        "failure_reason": "; ".join(failures),
    })
    return row


def run_cpp(args, query, item, remote_path, repetition, sequence):
    row = base_row(args, query, item, "cpp_host", repetition, sequence)
    destination = args.work / f"cpp-{item['size_mib']}MiB.bin"
    status, size, download_ms, error = download_to_file(
        args.filer.rstrip("/") + "/" + remote_path.lstrip("/"), destination
    )
    failures = []
    observed = ""
    compute_ms = 0.0
    if status != 200:
        failures.append(error or f"download returned HTTP {status}")
    else:
        started = time.perf_counter()
        completed = subprocess.run(
            [
                str(args.host_bin), str(destination),
                str(query["descriptor_path"]), str(args.k), "1",
            ],
            capture_output=True,
            text=True,
            timeout=1800,
        )
        compute_ms = (time.perf_counter() - started) * 1000.0
        if completed.returncode == 0:
            observed = parse_host_result(completed.stdout)
        else:
            failures.append(completed.stderr.strip() or f"host exited {completed.returncode}")
    if observed != item["expected_result"]:
        failures.append("C++ Host result differs from reference")
    row.update({
        "execution_path": "cpp-host",
        "observed_result": observed,
        "latency_ms": f"{download_ms + compute_ms:.3f}",
        "download_ms": f"{download_ms:.3f}",
        "kernel_ms": f"{compute_ms:.3f}",
        "returned_bytes": size,
        "result_bytes": len(observed),
        "status": "PASS" if not failures else "FAIL",
        "failure_reason": "; ".join(failures),
    })
    return row


def run_csd(args, query, item, remote_path, mode, repetition, sequence):
    path = "csd_serial" if mode == "serial" else "csd_concurrent"
    fanout = 1 if mode == "serial" else 2
    row = base_row(args, query, item, path, repetition, sequence)
    params = {
        "compute": "real_image_topk",
        "k": str(args.k),
        "rec": str(RECORD_SIZE),
        "q": query["query_base64"],
        "fanout": str(fanout),
        "schedule_policy": "csd-load-failover",
    }
    url = (
        args.filer.rstrip("/") + "/" + remote_path.lstrip("/")
        + "?" + urllib.parse.urlencode(params)
    )
    before, before_errors = collect_agent_stats(args.agents)
    status, headers, body, elapsed_ms, error = http_get(url)
    after, after_errors = collect_agent_stats(args.agents)
    observed = body.decode("utf-8", "replace").strip()
    failures = []
    if error:
        failures.append(error)
    if status != 200:
        failures.append(f"HTTP {status}")
    if observed != item["expected_result"]:
        failures.append("CSD result differs from reference")
    if before_errors:
        failures.append("agent stats before failed: " + "; ".join(before_errors))
    if after_errors:
        failures.append("agent stats after failed: " + "; ".join(after_errors))

    chunks = parse_int(headers.get("x-compute-chunks"))
    direct_hits = parse_int(headers.get("x-compute-direct-hits"))
    cache_hits = parse_int(headers.get("x-compute-cache-hits"))
    payload_bytes = parse_int(headers.get("x-compute-payload-bytes"))
    fanout_requested = parse_int(headers.get("x-compute-fanout-requested"))
    fanout_effective = parse_int(headers.get("x-compute-fanout-effective"))
    selected_hosts = headers.get("x-compute-host-hits", "")
    failed_hosts = headers.get("x-compute-failed-hosts", "")
    direct_delta, direct_delta_text = agent_delta(before, after, "direct_hits")
    cache_delta, cache_delta_text = agent_delta(before, after, "cache_hits")
    expected_effective = min(fanout, item["expected_chunks"])
    if chunks != item["expected_chunks"]:
        failures.append(f"chunks {chunks} != {item['expected_chunks']}")
    if direct_hits != item["expected_chunks"]:
        failures.append(f"direct_hits {direct_hits} != {item['expected_chunks']}")
    if cache_hits != 0:
        failures.append(f"cache_hits {cache_hits} != 0")
    if payload_bytes != item["bytes"]:
        failures.append(f"payload_bytes {payload_bytes} != {item['bytes']}")
    if fanout_requested != fanout or fanout_effective != expected_effective:
        failures.append(
            f"fanout {fanout_requested}/{fanout_effective} != {fanout}/{expected_effective}"
        )
    if direct_delta != item["expected_chunks"] or cache_delta != 0:
        failures.append(
            f"agent deltas direct={direct_delta} cache={cache_delta}"
        )
    if failed_hosts:
        failures.append(f"failed_hosts={failed_hosts}")
    selected = [part.split("=", 1)[0] for part in selected_hosts.split(";") if "=" in part]
    if selected and any(host not in CSD_VOLUMES for host in selected):
        failures.append(f"non-CSD selected hosts: {selected_hosts}")

    verified = (
        direct_hits == item["expected_chunks"]
        and cache_hits == 0
        and direct_delta == item["expected_chunks"]
        and cache_delta == 0
    )
    row.update({
        "execution_path": f"fpga-{mode}" if verified else "non-fpga-fallback",
        "observed_result": observed,
        "latency_ms": f"{elapsed_ms:.3f}",
        "read_ms": headers.get("x-compute-device-read-ms", ""),
        "kernel_ms": headers.get("x-compute-kernel-ms", ""),
        "dispatch_ms": headers.get("x-compute-dispatch-ms", ""),
        "fanout_ms": headers.get("x-compute-fanout-ms", ""),
        "aggregation_ms": headers.get("x-compute-aggregation-ms", ""),
        "returned_bytes": len(body),
        "result_bytes": len(body),
        "chunks_reported": "" if chunks is None else chunks,
        "direct_hits": "" if direct_hits is None else direct_hits,
        "cache_hits": "" if cache_hits is None else cache_hits,
        "payload_bytes": "" if payload_bytes is None else payload_bytes,
        "fanout_requested": "" if fanout_requested is None else fanout_requested,
        "fanout_effective": "" if fanout_effective is None else fanout_effective,
        "selected_hosts": selected_hosts,
        "failed_hosts": failed_hosts,
        "agent_direct_hit_delta": direct_delta_text,
        "agent_cache_hit_delta": cache_delta_text,
        "status": "PASS" if not failures else "FAIL",
        "failure_reason": "; ".join(failures),
    })
    return row


def run_measurement(args, query, item, remote_path, path, repetition, sequence):
    if path == "python_host":
        row = run_python(args, query, item, remote_path, repetition, sequence)
    elif path == "cpp_host":
        row = run_cpp(args, query, item, remote_path, repetition, sequence)
    elif path == "csd_serial":
        row = run_csd(args, query, item, remote_path, "serial", repetition, sequence)
    else:
        row = run_csd(args, query, item, remote_path, "concurrent", repetition, sequence)
    print(
        f"[E9] seq={sequence:03d} size={item['size_mib']:3d}MiB path={path:15s} "
        f"rep={repetition} latency={row['latency_ms']}ms "
        f"download={row['download_ms']} read={row['read_ms']} "
        f"kernel={row['kernel_ms']} {row['status']}",
        flush=True,
    )
    return row


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--raw-output", type=Path, required=True)
    parser.add_argument("--layouts-output", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--filer", default="http://192.168.0.9:8888")
    parser.add_argument("--master", default="http://192.168.0.9:9333")
    parser.add_argument(
        "--agents", default="http://192.168.0.10:18090,http://192.168.0.11:18090"
    )
    parser.add_argument(
        "--host-bin",
        type=Path,
        default=Path(__file__).resolve().parent.parent.parent
        / "smartssd" / "build" / "real_image_topk_host_bench",
    )
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--replication", default="002")
    parser.add_argument("--code-commit", default="working-tree")
    parser.add_argument("--agent-commit", default="working-tree-build")
    parser.add_argument("--agent-binary-sha256", default="")
    parser.add_argument("--xclbin-sha256", default="")
    parser.add_argument(
        "--topology",
        default="tan09-master+filer+storage;tan10-smartssd;tan11-smartssd",
    )
    parser.add_argument("--random-seed", type=int, default=20261221)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    args.agents = [value.strip() for value in args.agents.split(",") if value.strip()]
    if args.smoke:
        args.repetitions = 1
    elif args.repetitions < 3:
        raise SystemExit("E9 formal run requires at least 3 repetitions")
    if not args.host_bin.is_file():
        raise SystemExit(f"host binary not found: {args.host_bin}")

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    raw_query = Path(manifest["query_path"]).read_bytes()
    query = {
        "query_base64": manifest["query_base64"],
        "descriptor_path": manifest["query_path"],
        "descriptor": [
            int.from_bytes(raw_query[offset:offset + 4], "little", signed=True)
            for offset in range(0, len(raw_query), 4)
        ],
    }
    if len(query["descriptor"]) != 144:
        raise SystemExit("E9 query descriptor is not 144-dimensional")

    datasets = list(manifest["datasets"])
    if args.smoke:
        datasets = [item for item in datasets if item["size_mib"] in (16, 32)]
    if not datasets:
        raise SystemExit("E9 dataset manifest is empty")

    sample_path = Path(datasets[0]["path"])
    with sample_path.open("rb") as sample:
        for _ in range(8):
            record = sample.read(RECORD_SIZE)
            if len(record) != RECORD_SIZE or fast_descriptor(record) != image.descriptor(record):
                raise SystemExit("fast Python descriptor differs from reference")

    args.work.mkdir(parents=True, exist_ok=True)
    args.raw_output.parent.mkdir(parents=True, exist_ok=True)
    args.layouts_output.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(args.random_seed)
    layouts = []
    rows = []
    sequence = 0
    output = args.raw_output.open("w", newline="", encoding="utf-8")
    writer = csv.DictWriter(output, fieldnames=FIELDS, lineterminator="\n")
    writer.writeheader()
    output.flush()
    try:
        for item in datasets:
            remote_path = f"/e9/files/cifar10_{item['size_mib']}MiB.bin"
            print(
                f"[E9] upload size={item['size_mib']}MiB "
                f"expected_chunks={item['expected_chunks']}",
                flush=True,
            )
            upload_gallery(args, manifest, item, remote_path)
            layout = validate_layout(
                args, remote_path, item["expected_chunks"], item["bytes"]
            )
            layout.update({
                "size_mib": item["size_mib"],
                "expected_chunks": item["expected_chunks"],
                "configured_chunk_size_mb": item["configured_chunk_size_mib"],
            })
            layouts.append(layout)
            print(
                f"[E9] layout size={item['size_mib']}MiB chunks={len(layout['chunks'])} "
                f"replicas={layout['replica_count_min']} "
                f"csd_replicas={layout['csd_replica_count_min']}",
                flush=True,
            )
            for path in PATHS:
                sequence += 1
                warmup = run_measurement(
                    args, query, item, remote_path, path, 0, sequence
                )
                if warmup["status"] != "PASS":
                    raise RuntimeError(
                        f"warmup failed size={item['size_mib']} path={path}: "
                        f"{warmup['failure_reason']}"
                    )
            for repetition in range(1, args.repetitions + 1):
                order = list(PATHS)
                rng.shuffle(order)
                for path in order:
                    sequence += 1
                    row = run_measurement(
                        args, query, item, remote_path, path, repetition, sequence
                    )
                    rows.append(row)
                    writer.writerow(row)
                    output.flush()
    finally:
        output.close()

    args.layouts_output.write_text(
        json.dumps({"layouts": layouts}, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    failures = [row for row in rows if row["status"] != "PASS"]
    print(
        f"[E9] rows={len(rows)} failures={len(failures)}", flush=True
    )
    for row in failures[:10]:
        print(
            f"[E9] FAIL size={row['size_mib']} path={row['path']} "
            f"rep={row['repetition']} {row['failure_reason']}",
            flush=True,
        )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
