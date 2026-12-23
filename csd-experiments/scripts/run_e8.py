#!/usr/bin/env python3
"""Run E8 real-image Top-K application experiments on the SmartSSD cluster."""

import argparse
import csv
import hashlib
import heapq
import json
import math
import os
import random
import re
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


MIB = 1024 * 1024
RECORD_SIZE = 4096
ALL_PATHS = ("python_host", "cpp_host", "fpga_near_storage")
CPP_FPGA_PATHS = ("cpp_host", "fpga_near_storage")

FIELDS = (
    "experiment_id",
    "date",
    "code_commit",
    "agent_commit",
    "agent_binary_sha256",
    "xclbin_sha256",
    "train_parquet_sha256",
    "test_parquet_sha256",
    "dataset_sha256",
    "phase",
    "config_id",
    "factor_axes",
    "gallery_images",
    "file_size",
    "chunk_count",
    "configured_chunk_size_mb",
    "top_k",
    "query_count",
    "replication",
    "topology",
    "cpu_limit",
    "bandwidth_limit",
    "cache_state",
    "path",
    "execution_path",
    "query_index",
    "query_label",
    "concurrency",
    "repetition",
    "sequence",
    "expected_result",
    "observed_result",
    "latency_ms",
    "download_ms",
    "read_ms",
    "kernel_ms",
    "aggregation_ms",
    "dispatch_ms",
    "fanout_ms",
    "returned_bytes",
    "result_bytes",
    "precision_at_k",
    "exact",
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


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def parse_int(value):
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_float(value):
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def get_json_url(url, timeout=60):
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


def http_get(url, timeout=1200):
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


def download_to_file(url, destination, timeout=1200):
    request = urllib.request.Request(url, method="GET")
    destination.parent.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    error_text = ""
    size = 0
    status = 0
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
    url = master.rstrip("/") + "/dir/lookup?fileId=" + urllib.parse.quote(file_id)
    status, data = get_json_url(url, timeout=10)
    if status != 200:
        raise RuntimeError(f"lookup {file_id} returned HTTP {status}")
    hosts = []
    for location in data.get("locations") or []:
        value = str(location.get("url") or location.get("publicUrl") or "").strip()
        if value:
            hosts.append(value)
    return sorted(set(hosts))


def expected_replica_count(replication):
    return 1 + sum(int(char) for char in replication if char.isdigit())


def validate_file_layout(args, remote_path, expected_chunks, expected_size):
    status, metadata = file_metadata(args.filer, remote_path)
    if status != 200:
        raise RuntimeError(f"metadata {remote_path} returned HTTP {status}")
    chunks = metadata.get("chunks") or []
    reported_size = parse_int(metadata.get("FileSize", metadata.get("file_size")))
    if len(chunks) != expected_chunks:
        raise RuntimeError(
            f"{remote_path}: expected {expected_chunks} chunks, found {len(chunks)}"
        )
    if reported_size != expected_size:
        raise RuntimeError(
            f"{remote_path}: file size {reported_size} != {expected_size}"
        )
    expected_replicas = expected_replica_count(args.replication)
    ordered = sorted(chunks, key=lambda chunk: parse_int(chunk.get("offset")) or 0)
    next_offset = 0
    replica_counts = []
    csd_counts = []
    chunk_records = []
    for index, chunk in enumerate(ordered):
        offset = parse_int(chunk.get("offset")) or 0
        size = parse_int(chunk.get("size"))
        if size is None or size <= 0 or offset != next_offset or size % RECORD_SIZE != 0:
            raise RuntimeError(
                f"{remote_path}: invalid chunk {index}: offset={offset} size={size}"
            )
        file_id = chunk.get("file_id") or chunk.get("fileId")
        if not file_id:
            raise RuntimeError(f"{remote_path}: chunk {index} lacks file_id")
        hosts = lookup_replica_hosts(args.master, file_id)
        if len(hosts) != expected_replicas:
            raise RuntimeError(
                f"{remote_path}: chunk {index} has {len(hosts)} replicas, "
                f"expected {expected_replicas}: {hosts}"
            )
        host_ips = {urllib.parse.urlparse("http://" + host).hostname for host in hosts}
        csd = sorted(host for host in hosts if host in args._csd_volumes)
        if len(csd) != args.expected_csd_replicas:
            raise RuntimeError(
                f"{remote_path}: chunk {index} has {len(csd)} CSD replicas, "
                f"expected {args.expected_csd_replicas}: {hosts}"
            )
        replica_counts.append(len(hosts))
        csd_counts.append(len(csd))
        chunk_records.append({
            "offset": offset,
            "size": size,
            "file_id": file_id,
            "hosts": hosts,
            "csd_hosts": csd,
            "host_ips": sorted(host_ips),
        })
        next_offset += size
    if next_offset != expected_size:
        raise RuntimeError(
            f"{remote_path}: chunk coverage {next_offset} != {expected_size}"
        )
    return {
        "remote_path": remote_path,
        "chunks": chunk_records,
        "replica_count_min": min(replica_counts),
        "replica_count_max": max(replica_counts),
        "csd_replica_count_min": min(csd_counts),
        "csd_replica_count_max": max(csd_counts),
    }


def upload_gallery(args, source, remote_path, max_mb):
    query = urllib.parse.urlencode({
        "replication": args.replication,
        "maxMB": str(max_mb),
    })
    url = args.filer.rstrip("/") + "/" + remote_path.lstrip("/") + "?" + query
    return uploader.upload_file(
        str(source), url, content_type="image/x-cifar10-rgb32"
    )


def fast_descriptor(record):
    """Pure-Python descriptor with lower allocation overhead and exact semantics."""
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
            position = row + x
            value = luma[position]
            edge[cell * 2] += abs(value - luma[position + 1])
            edge[cell * 2 + 1] += abs(value - luma[position + 32])
    for cell_y in range(4):
        for cell_x in range(4):
            cell = cell_y * 4 + cell_x
            red_sum = green_sum = blue_sum = 0
            for dy in range(8):
                start = (cell_y * 8 + dy) * 32 + cell_x * 8
                red_sum += sum(red[start:start + 8])
                green_sum += sum(green[start:start + 8])
                blue_sum += sum(blue[start:start + 8])
            result[cell * 3] = red_sum // 64
            result[cell * 3 + 1] = green_sum // 64
            result[cell * 3 + 2] = blue_sum // 64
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
    stats = {}
    failures = []
    for agent in agents:
        try:
            status, data = get_json_url(agent.rstrip("/") + "/v1/stats", timeout=10)
            if status != 200:
                failures.append(f"{agent}: HTTP {status}")
            else:
                stats[agent] = data
        except Exception as error:
            failures.append(f"{agent}: {type(error).__name__}: {error}")
    return stats, failures


def agent_delta(before, after, field):
    parts = []
    total = 0
    for agent in sorted(set(before) & set(after)):
        delta = int(after[agent].get(field, 0)) - int(before[agent].get(field, 0))
        total += delta
        host = urllib.parse.urlparse(agent).hostname or agent
        parts.append(f"{host}={delta}")
    return total, ";".join(parts)


def configs_for_mode(smoke):
    all_specs = [
        {
            "config_id": "scale_1k_k5",
            "factor_axes": "gallery",
            "gallery": 1000,
            "max_mb": 8,
            "expected_chunks": 1,
            "k": 5,
            "paths": ALL_PATHS,
        },
        {
            "config_id": "scale_5k_k5",
            "factor_axes": "gallery",
            "gallery": 5000,
            "max_mb": 8,
            "expected_chunks": 3,
            "k": 5,
            "paths": ALL_PATHS,
        },
        {
            "config_id": "scale_10k_k5",
            "factor_axes": "gallery,chunk,topk",
            "gallery": 10000,
            "max_mb": 8,
            "expected_chunks": 5,
            "k": 5,
            "paths": ALL_PATHS,
        },
        {
            "config_id": "chunk_1_k5",
            "factor_axes": "chunk",
            "gallery": 10000,
            "max_mb": 40,
            "expected_chunks": 1,
            "k": 5,
            "paths": CPP_FPGA_PATHS,
        },
        {
            "config_id": "chunk_4_k5",
            "factor_axes": "chunk",
            "gallery": 10000,
            "max_mb": 11,
            "expected_chunks": 4,
            "k": 5,
            "paths": CPP_FPGA_PATHS,
        },
        {
            "config_id": "chunk_8_k5",
            "factor_axes": "chunk",
            "gallery": 10000,
            "max_mb": 5,
            "expected_chunks": 8,
            "k": 5,
            "paths": CPP_FPGA_PATHS,
        },
        {
            "config_id": "topk_1",
            "factor_axes": "topk",
            "gallery": 10000,
            "max_mb": 8,
            "expected_chunks": 5,
            "k": 1,
            "paths": CPP_FPGA_PATHS,
        },
        {
            "config_id": "topk_20",
            "factor_axes": "topk",
            "gallery": 10000,
            "max_mb": 8,
            "expected_chunks": 5,
            "k": 20,
            "paths": CPP_FPGA_PATHS,
        },
    ]
    if not smoke:
        return all_specs
    return [all_specs[0], all_specs[4], all_specs[7]]


def base_row(args, manifest, query, config, gallery, phase, path, repetition, sequence):
    precision = query["precision"][str(config["gallery"])][str(config["k"])]
    return {
        "experiment_id": "E8",
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "code_commit": args.code_commit,
        "agent_commit": args.agent_commit,
        "agent_binary_sha256": args.agent_binary_sha256,
        "xclbin_sha256": args.xclbin_sha256,
        "train_parquet_sha256": manifest["train_parquet_sha256"],
        "test_parquet_sha256": manifest["test_parquet_sha256"],
        "dataset_sha256": gallery["sha256"],
        "phase": phase,
        "config_id": config["config_id"],
        "factor_axes": config["factor_axes"],
        "gallery_images": config["gallery"],
        "file_size": gallery["bytes"],
        "chunk_count": config["expected_chunks"],
        "configured_chunk_size_mb": config["max_mb"],
        "top_k": config["k"],
        "query_count": len(manifest["queries"]),
        "replication": args.replication,
        "topology": args.topology,
        "cpu_limit": "unlimited",
        "bandwidth_limit": "unlimited",
        "cache_state": "cold" if phase == "cold_start" else "warm",
        "path": path,
        "execution_path": "",
        "query_index": query["index"],
        "query_label": query["label"],
        "concurrency": 1,
        "repetition": repetition,
        "sequence": sequence,
        "expected_result": query["expected"][str(config["gallery"])][str(config["k"])],
        "observed_result": "",
        "latency_ms": "",
        "download_ms": "",
        "read_ms": "",
        "kernel_ms": "",
        "aggregation_ms": "",
        "dispatch_ms": "",
        "fanout_ms": "",
        "returned_bytes": "",
        "result_bytes": "",
        "precision_at_k": f"{precision:.6f}",
        "exact": 0,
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


def measure_python(args, manifest, query, config, gallery, phase, repetition, sequence):
    row = base_row(args, manifest, query, config, gallery, phase, "python_host", repetition, sequence)
    download_url = args.filer.rstrip("/") + "/" + gallery["remote_path"].lstrip("/")
    status, headers, payload, download_ms, error = http_get(download_url)
    failures = []
    if status != 200:
        failures.append(error or f"gallery download returned HTTP {status}")
        observed = ""
        compute_ms = 0.0
    else:
        started = time.perf_counter()
        observed = python_search(payload, query["descriptor"], config["k"])
        compute_ms = (time.perf_counter() - started) * 1000.0
    expected = row["expected_result"]
    if observed != expected:
        failures.append("Python Host Top-K differs from reference")
    row.update({
        "execution_path": "python-host",
        "observed_result": observed,
        "latency_ms": f"{download_ms + compute_ms:.3f}",
        "download_ms": f"{download_ms:.3f}",
        "kernel_ms": f"{compute_ms:.3f}",
        "returned_bytes": len(payload),
        "result_bytes": len(observed),
        "exact": int(observed == expected),
        "status": "PASS" if not failures else "FAIL",
        "failure_reason": "; ".join(failures),
    })
    return row


def measure_cpp(args, manifest, query, config, gallery, phase, repetition, sequence):
    row = base_row(args, manifest, query, config, gallery, phase, "cpp_host", repetition, sequence)
    download_path = args.work / f"download-{config['config_id']}.bin"
    download_url = args.filer.rstrip("/") + "/" + gallery["remote_path"].lstrip("/")
    status, size, download_ms, error = download_to_file(download_url, download_path)
    failures = []
    observed = ""
    compute_ms = 0.0
    if status != 200:
        failures.append(error or f"gallery download returned HTTP {status}")
    else:
        started = time.perf_counter()
        completed = subprocess.run(
            [
                str(args.host_bin), str(download_path),
                str(query["descriptor_path"]), str(config["k"]), "1",
            ],
            capture_output=True,
            text=True,
            timeout=1200,
        )
        compute_ms = (time.perf_counter() - started) * 1000.0
        if completed.returncode == 0:
            try:
                observed = parse_host_result(completed.stdout)
            except RuntimeError as error:
                failures.append(str(error))
        else:
            failures.append(
                completed.stderr.strip() or f"host binary exited {completed.returncode}"
            )
    expected = row["expected_result"]
    if observed != expected:
        failures.append("C++ Host Top-K differs from reference")
    row.update({
        "execution_path": "cpp-host",
        "observed_result": observed,
        "latency_ms": f"{download_ms + compute_ms:.3f}",
        "download_ms": f"{download_ms:.3f}",
        "kernel_ms": f"{compute_ms:.3f}",
        "returned_bytes": size,
        "result_bytes": len(observed),
        "exact": int(observed == expected),
        "status": "PASS" if not failures else "FAIL",
        "failure_reason": "; ".join(failures),
    })
    return row


def measure_fpga(args, manifest, query, config, gallery, phase, repetition, sequence):
    row = base_row(args, manifest, query, config, gallery, phase, "fpga_near_storage", repetition, sequence)
    params = {
        "compute": "real_image_topk",
        "k": str(config["k"]),
        "rec": str(RECORD_SIZE),
        "q": query["descriptor_base64"],
        "fanout": str(args.fanout),
        "schedule_policy": "csd-load-failover",
    }
    url = (
        args.filer.rstrip("/") + "/" + gallery["remote_path"].lstrip("/")
        + "?" + urllib.parse.urlencode(params)
    )
    before, before_errors = collect_agent_stats(args.agents)
    status, headers, body, elapsed_ms, error = http_get(url)
    after, after_errors = collect_agent_stats(args.agents)
    observed = body.decode("utf-8", "replace").strip()
    expected = row["expected_result"]
    failures = []
    if error:
        failures.append(error)
    if status != 200:
        failures.append(f"HTTP {status}")
    if observed != expected:
        failures.append("FPGA Near-Storage Top-K differs from reference")
    if before_errors:
        failures.append("agent stats before failed: " + "; ".join(before_errors))
    if after_errors:
        failures.append("agent stats after failed: " + "; ".join(after_errors))

    chunks_reported = parse_int(headers.get("x-compute-chunks"))
    direct_hits = parse_int(headers.get("x-compute-direct-hits"))
    cache_hits = parse_int(headers.get("x-compute-cache-hits"))
    payload_bytes = parse_int(headers.get("x-compute-payload-bytes"))
    fanout_requested = parse_int(headers.get("x-compute-fanout-requested"))
    fanout_effective = parse_int(headers.get("x-compute-fanout-effective"))
    selected_hosts = headers.get("x-compute-host-hits", "")
    failed_hosts = headers.get("x-compute-failed-hosts", "")
    direct_delta, direct_delta_text = agent_delta(before, after, "direct_hits")
    cache_delta, cache_delta_text = agent_delta(before, after, "cache_hits")
    expected_effective = min(args.fanout, config["expected_chunks"])
    if chunks_reported != config["expected_chunks"]:
        failures.append(
            f"chunks header {chunks_reported} != {config['expected_chunks']}"
        )
    if direct_hits != config["expected_chunks"]:
        failures.append(
            f"direct hits {direct_hits} != {config['expected_chunks']}"
        )
    if cache_hits != 0:
        failures.append(f"cache hits {cache_hits} != 0")
    if payload_bytes != gallery["bytes"]:
        failures.append(f"payload bytes {payload_bytes} != {gallery['bytes']}")
    if fanout_requested != args.fanout or fanout_effective != expected_effective:
        failures.append(
            f"fanout requested/effective {fanout_requested}/{fanout_effective} "
            f"!= {args.fanout}/{expected_effective}"
        )
    if failed_hosts:
        failures.append(f"failed hosts reported: {failed_hosts}")
    if direct_delta != config["expected_chunks"]:
        failures.append(
            f"agent direct-hit delta {direct_delta} != {config['expected_chunks']}"
        )
    if cache_delta != 0:
        failures.append(f"agent cache-hit delta {cache_delta} != 0")
    selected = [part.split("=", 1)[0] for part in selected_hosts.split(";") if "=" in part]
    if selected and any(host not in args._csd_volumes for host in selected):
        failures.append(f"non-CSD selected host in {selected_hosts}")

    direct_verified = (
        direct_hits == config["expected_chunks"]
        and cache_hits == 0
        and direct_delta == config["expected_chunks"]
        and cache_delta == 0
    )
    row.update({
        "execution_path": "fpga-near-storage" if direct_verified else "non-fpga-fallback",
        "observed_result": observed,
        "latency_ms": f"{elapsed_ms:.3f}",
        "read_ms": headers.get("x-compute-device-read-ms", ""),
        "kernel_ms": headers.get("x-compute-kernel-ms", ""),
        "aggregation_ms": headers.get("x-compute-aggregation-ms", ""),
        "dispatch_ms": headers.get("x-compute-dispatch-ms", ""),
        "fanout_ms": headers.get("x-compute-fanout-ms", ""),
        "returned_bytes": len(body),
        "result_bytes": len(body),
        "exact": int(observed == expected),
        "chunks_reported": "" if chunks_reported is None else chunks_reported,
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


def measure_path(args, manifest, query, config, gallery, phase, path, repetition, sequence):
    if path == "python_host":
        return measure_python(args, manifest, query, config, gallery, phase, repetition, sequence)
    if path == "cpp_host":
        return measure_cpp(args, manifest, query, config, gallery, phase, repetition, sequence)
    return measure_fpga(args, manifest, query, config, gallery, phase, repetition, sequence)


def run_path(args, manifest, query, config, gallery, phase, path, repetition, sequence):
    row = measure_path(
        args, manifest, query, config, gallery, phase, path, repetition, sequence
    )
    print(
        f"[E8] seq={sequence:04d} phase={phase:10s} config={config['config_id']:15s} "
        f"path={path:17s} query={query['index']:02d} k={config['k']:2d} "
        f"latency={row['latency_ms']}ms bytes={row['returned_bytes']} "
        f"{row['status']}",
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
    parser.add_argument("--queries", type=int, default=20)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--replication", default="002")
    parser.add_argument("--expected-csd-replicas", type=int, default=0)
    parser.add_argument("--fanout", type=int, default=2)
    parser.add_argument("--code-commit", default="working-tree")
    parser.add_argument("--agent-commit", default="working-tree-build")
    parser.add_argument("--agent-binary-sha256", default="")
    parser.add_argument("--xclbin-sha256", default="")
    parser.add_argument(
        "--topology",
        default="tan09-master+filer+storage;tan10-smartssd;tan11-smartssd",
    )
    parser.add_argument("--random-seed", type=int, default=20261219)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    args.agents = [item.strip() for item in args.agents.split(",") if item.strip()]
    args._csd_volumes = {
        (urllib.parse.urlparse(agent).hostname or agent) + ":8080"
        for agent in args.agents
    }
    if args.expected_csd_replicas <= 0:
        args.expected_csd_replicas = len(args._csd_volumes)
    if args.expected_csd_replicas > expected_replica_count(args.replication):
        raise SystemExit(
            "expected CSD replicas exceed total replicas for replication="
            + args.replication
        )
    if args.smoke:
        args.queries = 1
        args.repetitions = 1
    else:
        if args.queries < 20:
            raise SystemExit("E8 formal run requires at least 20 queries")
        if args.repetitions < 3:
            raise SystemExit("E8 formal run requires at least 3 repetitions")

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    queries = manifest["queries"][:args.queries]
    if not queries:
        raise SystemExit("E8 manifest has no queries")
    if not args.host_bin.is_file():
        raise SystemExit(f"host binary not found: {args.host_bin}")
    args.work.mkdir(parents=True, exist_ok=True)
    args.raw_output.parent.mkdir(parents=True, exist_ok=True)
    args.layouts_output.parent.mkdir(parents=True, exist_ok=True)

    sample_gallery = Path(manifest["galleries"]["1000"]["path"])
    with sample_gallery.open("rb") as sample:
        for _ in range(8):
            record = sample.read(RECORD_SIZE)
            if len(record) != RECORD_SIZE:
                raise SystemExit("sample gallery ended before self-check")
            if fast_descriptor(record) != image.descriptor(record):
                raise SystemExit("fast Python descriptor differs from reference descriptor")

    configs = configs_for_mode(args.smoke)
    remote_prefix = "/e8-smoke" if args.smoke else "/e8"
    layouts = []
    rows = []
    sequence = 0
    rng = random.Random(args.random_seed)

    output = args.raw_output.open("w", newline="", encoding="utf-8")
    writer = csv.DictWriter(output, fieldnames=FIELDS, lineterminator="\n")
    writer.writeheader()
    output.flush()
    try:
        for config_index, raw_config in enumerate(configs):
            config = dict(raw_config)
            gallery = dict(manifest["galleries"][str(config["gallery"])])
            remote_path = f"{remote_prefix}/{config['config_id']}.bin"
            gallery["remote_path"] = remote_path
            print(
                f"[E8] upload config={config['config_id']} gallery={config['gallery']} "
                f"maxMB={config['max_mb']} expected_chunks={config['expected_chunks']}",
                flush=True,
            )
            upload_gallery(args, gallery["path"], remote_path, config["max_mb"])
            layout = validate_file_layout(
                args, remote_path, config["expected_chunks"], gallery["bytes"]
            )
            layout.update({
                "config_id": config["config_id"],
                "factor_axes": config["factor_axes"],
                "gallery_images": config["gallery"],
                "max_mb": config["max_mb"],
                "top_k": config["k"],
                "paths": list(config["paths"]),
                "gallery_sha256": gallery["sha256"],
            })
            layouts.append(layout)
            print(
                f"[E8] layout {config['config_id']}: chunks={len(layout['chunks'])} "
                f"replicas={layout['replica_count_min']} "
                f"csd_replicas={layout['csd_replica_count_min']}",
                flush=True,
            )

            # One independent first request per path for this newly uploaded
            # object, followed by an unrecorded warm-up and the 3x20 matrix.
            cold_paths = list(config["paths"])
            random.Random(args.random_seed + config_index).shuffle(cold_paths)
            for path in cold_paths:
                sequence += 1
                row = run_path(
                    args, manifest, queries[0], config, gallery,
                    "cold_start", path, 0, sequence,
                )
                rows.append(row)
                writer.writerow(row)
                output.flush()

            for path in config["paths"]:
                sequence += 1
                warmup = run_path(
                    args, manifest, queries[0], config, gallery,
                    "warmup", path, 0, sequence,
                )
                if warmup["status"] != "PASS":
                    raise RuntimeError(
                        f"warmup failed for {config['config_id']}/{path}: "
                        f"{warmup['failure_reason']}"
                    )

            warm_queries = list(queries)
            for repetition in range(1, args.repetitions + 1):
                random.Random(args.random_seed + config_index * 101 + repetition).shuffle(
                    warm_queries
                )
                for query in warm_queries:
                    path_order = list(config["paths"])
                    rng.shuffle(path_order)
                    for path in path_order:
                        sequence += 1
                        row = run_path(
                            args, manifest, query, config, gallery,
                            "warm", path, repetition, sequence,
                        )
                        rows.append(row)
                        writer.writerow(row)
                        output.flush()
    finally:
        output.close()

    args.layouts_output.write_text(
        json.dumps({"configs": layouts}, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    failures = [row for row in rows if row["status"] != "PASS"]
    matrix_rows = [row for row in rows if row["phase"] in ("cold_start", "warm")]
    print(
        f"[E8] rows={len(matrix_rows)} warm={sum(row['phase']=='warm' for row in rows)} "
        f"cold={sum(row['phase']=='cold_start' for row in rows)} failures={len(failures)}",
        flush=True,
    )
    for row in failures[:10]:
        print(
            f"[E8] FAIL config={row['config_id']} path={row['path']} "
            f"query={row['query_index']} {row['failure_reason']}",
            flush=True,
        )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
