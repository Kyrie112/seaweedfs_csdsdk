#!/usr/bin/env python3
"""Run the E10 mechanism-ablation matrix on the mixed SmartSSD cluster."""

import argparse
import concurrent.futures
import csv
import hashlib
import json
import random
import shlex
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


MIB = 1024 * 1024
RECORD_SIZE = 4096
TOP_K = 5
FULL_SIZE = 64 * MIB
CHUNK_COUNT = 8
RECORDS_PER_SLICE = (8 * MIB) // RECORD_SIZE
FULL_REMOTE_PATH = "/e10/files/gallery-64MiB.bin"
SLICE_REMOTE_TEMPLATE = "/e10/files/slice-{index}-8MiB.bin"
CONTENT_TYPE = "image/x-cifar10-rgb32"

FIELDS = (
    "experiment_id",
    "phase",
    "ablation",
    "mechanism",
    "date",
    "code_commit",
    "agent_commit",
    "agent_binary_sha256",
    "xclbin_sha256",
    "dataset_sha256",
    "file_size",
    "chunk_count",
    "topology",
    "replication",
    "cache_state",
    "cache_state_observed",
    "cache_policy",
    "agent_cache_policy",
    "memory_path",
    "agent_memory_path",
    "schedule_policy",
    "fanout_requested",
    "fanout_effective",
    "consistency",
    "versioning",
    "topk_merge",
    "path_mode",
    "concurrency",
    "batch_size",
    "repetition",
    "order_position",
    "request_index",
    "http_status",
    "expected_result",
    "observed_result",
    "latency_ms",
    "client_merge_ms",
    "fanout_ms",
    "aggregation_ms",
    "dispatch_ms",
    "read_ms",
    "kernel_ms",
    "payload_bytes",
    "returned_bytes",
    "direct_hits",
    "cache_hits",
    "csd_chunk_hits",
    "non_csd_chunk_hits",
    "selected_hosts",
    "reported_schedule_policy",
    "reported_consistency_level",
    "reported_versioning",
    "reported_stale_chunks",
    "reported_topk_merge",
    "status",
    "failure_reason",
)


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def stable_seed(values):
    text = "|".join(str(value) for value in values)
    return int.from_bytes(hashlib.sha256(text.encode()).digest()[:4], "big")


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


def parse_host_counts(text):
    result = {}
    for part in (text or "").split(";"):
        if "=" not in part:
            continue
        host, raw = part.rsplit("=", 1)
        value = parse_int(raw)
        if host and value is not None:
            result[host] = result.get(host, 0) + value
    return result


def combine_host_counts(destination, source):
    for host, count in parse_host_counts(source).items():
        destination[host] = destination.get(host, 0) + count


def format_host_counts(counts):
    return ";".join(f"{host}={count}" for host, count in sorted(counts.items()))


def get_json(url, timeout=30):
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


def post_json(url, payload, timeout=900):
    raw_payload = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=raw_payload,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
            status = response.status
    except urllib.error.HTTPError as error:
        body = error.read()
        status = error.code
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    return status, body, elapsed_ms


def timed_request(url, timeout=1800):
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
    except Exception as error:  # transport errors are explicit experiment rows
        status = 0
        headers = {}
        body = b""
        error_text = f"{type(error).__name__}: {error}"
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    return status, headers, body, elapsed_ms, error_text


def expected_replica_count(replication):
    digits = [int(char) for char in replication if char.isdigit()]
    return 1 + sum(digits) if digits else 1


def file_metadata(filer, remote_path):
    url = (
        filer.rstrip("/")
        + "/"
        + remote_path.lstrip("/")
        + "?metadata=true&resolveManifest=true"
    )
    return get_json(url, timeout=60)


def lookup_replica_hosts(master, file_id):
    url = master.rstrip("/") + "/dir/lookup?fileId=" + urllib.parse.quote(file_id)
    status, data = get_json(url, timeout=15)
    if status != 200:
        raise RuntimeError(f"lookup {file_id} returned HTTP {status}: {data}")
    hosts = []
    for location in data.get("locations") or []:
        value = str(location.get("url") or location.get("publicUrl") or "").strip()
        if value:
            hosts.append(value)
    return sorted(set(hosts))


def validate_layout(args, remote_path, expected_bytes, expected_chunks, require_csd):
    status, metadata = file_metadata(args.filer, remote_path)
    if status != 200:
        raise RuntimeError(f"metadata {remote_path} returned HTTP {status}")
    chunks = metadata.get("chunks") or []
    reported_size = parse_int(metadata.get("FileSize", metadata.get("file_size")))
    if len(chunks) != expected_chunks:
        raise RuntimeError(
            f"{remote_path}: expected {expected_chunks} chunks, found {len(chunks)}"
        )
    if reported_size != expected_bytes:
        raise RuntimeError(
            f"{remote_path}: expected size {expected_bytes}, found {reported_size}"
        )
    ordered = sorted(chunks, key=lambda item: parse_int(item.get("offset")) or 0)
    next_offset = 0
    replica_counts = []
    csd_counts = []
    for index, chunk in enumerate(ordered):
        offset = parse_int(chunk.get("offset")) or 0
        size = parse_int(chunk.get("size"))
        if size is None or size <= 0 or size % RECORD_SIZE != 0:
            raise RuntimeError(f"{remote_path}: chunk {index} invalid size {size}")
        if offset != next_offset:
            raise RuntimeError(
                f"{remote_path}: chunk {index} offset {offset}, expected {next_offset}"
            )
        file_id = chunk.get("file_id") or chunk.get("fileId")
        if not file_id:
            raise RuntimeError(f"{remote_path}: chunk {index} lacks file_id")
        hosts = lookup_replica_hosts(args.master, file_id)
        expected_replicas = expected_replica_count(args.replication)
        if len(hosts) != expected_replicas:
            raise RuntimeError(
                f"{remote_path}: chunk {index} replicas={len(hosts)}, "
                f"expected={expected_replicas}: {hosts}"
            )
        csd_hosts = [
            host
            for host in hosts
            if urllib.parse.urlparse("http://" + host).hostname in args._csd_ips
        ]
        if require_csd and len(csd_hosts) != 2:
            raise RuntimeError(
                f"{remote_path}: chunk {index} CSD replicas={csd_hosts}, expected 2"
            )
        replica_counts.append(len(hosts))
        csd_counts.append(len(csd_hosts))
        next_offset += size
    if next_offset != expected_bytes:
        raise RuntimeError(
            f"{remote_path}: chunk coverage {next_offset} != file size {expected_bytes}"
        )
    return {
        "remote_path": remote_path,
        "bytes": expected_bytes,
        "chunks": expected_chunks,
        "replica_count_min": min(replica_counts),
        "replica_count_max": max(replica_counts),
        "csd_replica_count_min": min(csd_counts),
        "csd_replica_count_max": max(csd_counts),
    }


def upload_and_validate(args, local_path, remote_path, expected_bytes, expected_chunks, require_csd):
    source = Path(local_path)
    if not source.is_file() or source.stat().st_size != expected_bytes:
        raise RuntimeError(f"invalid E10 dataset file: {source}")
    try:
        return validate_layout(
            args, remote_path, expected_bytes, expected_chunks, require_csd
        )
    except RuntimeError as existing_error:
        existing_message = str(existing_error)

    upload_url = (
        args.filer.rstrip("/")
        + "/"
        + remote_path.lstrip("/")
        + "?"
        + urllib.parse.urlencode({"replication": args.replication})
    )
    completed = subprocess.run(
        [
            "curl", "-sS", "--max-time", "1200",
            "-o", "/dev/null", "-w", "%{http_code}",
            "-F", f"file=@{source};type={CONTENT_TYPE}",
            upload_url,
        ],
        text=True,
        capture_output=True,
    )
    if completed.returncode != 0 or completed.stdout.strip() not in ("200", "201"):
        raise RuntimeError(
            f"upload {remote_path} failed: rc={completed.returncode} "
            f"http={completed.stdout.strip()!r} stderr={completed.stderr[:300]!r}; "
            f"existing error: {existing_message}"
        )
    last_error = None
    for _ in range(30):
        try:
            return validate_layout(
                args, remote_path, expected_bytes, expected_chunks, require_csd
            )
        except RuntimeError as error:
            last_error = error
            time.sleep(0.5)
    raise RuntimeError(f"post-upload validation failed for {remote_path}: {last_error}")


def prepare_remote_files(args):
    require_csd = bool(args._csd_ips)
    full = upload_and_validate(
        args,
        args._manifest["full"]["path"],
        FULL_REMOTE_PATH,
        FULL_SIZE,
        CHUNK_COUNT,
        require_csd,
    )
    slices = []
    for item in args._manifest["slices"]:
        remote_path = SLICE_REMOTE_TEMPLATE.format(index=item["index"])
        prepared = upload_and_validate(
            args,
            item["path"],
            remote_path,
            8 * MIB,
            1,
            require_csd,
        )
        slices.append({**item, **prepared})
    return full, slices


def parse_partial(text):
    hits = []
    for item in text.strip().split(","):
        if not item:
            continue
        left, right = item.split(":", 1)
        hits.append((int(left), int(right)))
    return hits


def merge_partials(partials, k, shifts=None):
    candidates = []
    for index, text in enumerate(partials):
        shift = 0 if shifts is None else shifts[index]
        for item_index, distance in parse_partial(text):
            candidates.append((item_index + shift, distance))
    candidates.sort(key=lambda value: (value[1], value[0]))
    return ",".join(f"{index}:{distance}" for index, distance in candidates[:k])


def build_url(
    args,
    remote_path,
    schedule_policy,
    fanout,
    consistency="l1",
    versioning="on",
    topk_merge="on",
):
    params = {
        "compute": "real_image_topk",
        "k": str(TOP_K),
        "rec": str(RECORD_SIZE),
        "q": args._manifest["query_base64"],
        "fanout": str(fanout),
        "schedule_policy": schedule_policy,
        "consistency": consistency,
        "versioning": versioning,
        "topk_merge": topk_merge,
    }
    return (
        args.filer.rstrip("/")
        + "/"
        + remote_path.lstrip("/")
        + "?"
        + urllib.parse.urlencode(params)
    )


def agent_stats(args):
    stats = []
    errors = []
    for _, base in args._agents:
        try:
            status, payload = get_json(base + "/v1/stats", timeout=5)
            if status != 200:
                errors.append(f"{base}: HTTP {status}")
            else:
                stats.append({**payload, "agent": base})
        except Exception as error:
            errors.append(f"{base}: {type(error).__name__}: {error}")
    return stats, errors


def parse_cache_node(value):
    parts = value.split("|")
    if len(parts) != 3:
        raise ValueError("--cache-node must be ip|remote_data_dir|agent_url")
    return {"ip": parts[0], "data_dir": parts[1], "agent": parts[2]}


def list_cache_files(args):
    files = []
    for node in args._cache_nodes:
        command = (
            f"find {shlex.quote(node['data_dir'])} -type f -name '*.dat' "
            "-printf '%p %s\\n' 2>/dev/null"
        )
        completed = subprocess.run(
            [
                "ssh", "-i", str(args.ssh_key),
                "-o", "BatchMode=yes",
                "-o", "StrictHostKeyChecking=no",
                "-o", "ConnectTimeout=10",
                f"{args.ssh_user}@{node['ip']}", command,
            ],
            text=True,
            capture_output=True,
            timeout=60,
        )
        if completed.returncode != 0:
            raise RuntimeError(
                f"list cache files on {node['ip']} failed: {completed.stderr[:300]}"
            )
        for line in completed.stdout.splitlines():
            parts = line.rsplit(" ", 1)
            if len(parts) != 2:
                continue
            size = parse_int(parts[1])
            if size and size > 0:
                files.append({"node": node, "file": parts[0], "size": size})
    if not files:
        raise RuntimeError("no .dat files found on E10 cache nodes")
    return files


def cache_action(item, action):
    status, body, _ = post_json(
        item["node"]["agent"].rstrip("/") + "/v1/cache-control",
        {
            "action": action,
            "file": item["file"],
            "offset": 0,
            "size": item["size"],
        },
    )
    if status != 200:
        raise RuntimeError(
            f"cache-control {action} failed for {item['file']}: HTTP {status}: "
            f"{body.decode('utf-8', 'replace')[:240]}"
        )
    return json.loads(body)


def establish_cache_state(args, desired):
    if desired == "not_applicable":
        return "not_applicable"
    if args._cache_files is None:
        args._cache_files = list_cache_files(args)
    for _ in range(4):
        min_fraction = 1.0
        max_fraction = 0.0
        for item in args._cache_files:
            action = "warm" if desired == "hot" else "evict"
            result = cache_action(item, action)
            after = result.get("after") or {}
            resident = int(after.get("resident_pages", 0))
            total = int(after.get("total_pages", 0))
            fraction = resident / total if total else 0.0
            min_fraction = min(min_fraction, fraction)
            max_fraction = max(max_fraction, fraction)
        if desired == "hot" and min_fraction >= 0.99:
            return "hot"
        if desired == "cold" and max_fraction <= 0.01:
            return "cold"
        time.sleep(0.05)
    observed = "hot" if max_fraction > 0.5 else "partial"
    raise RuntimeError(
        f"could not establish {desired} cache state: resident range "
        f"{min_fraction:.4f}..{max_fraction:.4f}, observed={observed}"
    )


def config_label(config):
    parts = [config["ablation"]]
    if config.get("cache_state", ""):
        parts.append(config["cache_state"])
    return ":".join(parts)


def phase_configs(args):
    if args.phase == "primary":
        return [
            {
                "ablation": "full",
                "mechanism": "full_system",
                "path_mode": "full",
                "versioning": "on",
                "topk_merge": "on",
                "schedule_policy": "csd-load-failover",
                "cache_state": "cold",
            },
            {
                "ablation": "no_cross_chunk",
                "mechanism": "cross_chunk_fanout_and_aggregation",
                "path_mode": "slices",
                "versioning": "on",
                "topk_merge": "on",
                "schedule_policy": "csd-load-failover",
                "cache_state": "cold",
            },
            {
                "ablation": "no_versioning",
                "mechanism": "version_links_leases_snapshot_tokens",
                "path_mode": "full",
                "versioning": "off",
                "topk_merge": "on",
                "schedule_policy": "csd-load-failover",
                "cache_state": "cold",
            },
            {
                "ablation": "no_topk_merge",
                "mechanism": "filer_hierarchical_topk_merge",
                "path_mode": "full",
                "versioning": "on",
                "topk_merge": "off",
                "schedule_policy": "csd-load-failover",
                "cache_state": "cold",
            },
        ]
    if args.phase == "adaptive":
        return [
            {
                "ablation": "adaptive_policy",
                "mechanism": "adaptive_path_selection",
                "path_mode": "full",
                "versioning": "on",
                "topk_merge": "on",
                "schedule_policy": "csd-load-failover",
                "cache_policy": args.cache_policy,
                "cache_state": state,
            }
            for state in args._cache_states
        ]
    if args.phase == "no-p2p":
        return [
            {
                "ablation": "no_p2p",
                "mechanism": "p2p_memory_mapping",
                "path_mode": "full",
                "versioning": "on",
                "topk_merge": "on",
                "schedule_policy": "csd-load-failover",
                "cache_state": "cold",
            }
        ]
    if args.phase == "scheduling":
        return [
            {
                "ablation": "full_scheduling",
                "mechanism": "capability_plus_load_plus_failover",
                "path_mode": "full",
                "versioning": "on",
                "topk_merge": "on",
                "schedule_policy": "csd-load-failover",
                "cache_state": "cold",
            },
            {
                "ablation": "no_capability_scheduling",
                "mechanism": "csd_capability_scheduling",
                "path_mode": "full",
                "versioning": "on",
                "topk_merge": "on",
                "schedule_policy": "load",
                "cache_state": "cold",
            },
            {
                "ablation": "no_load_scheduling",
                "mechanism": "load_aware_scheduling",
                "path_mode": "full",
                "versioning": "on",
                "topk_merge": "on",
                "schedule_policy": "csd",
                "cache_state": "cold",
            },
        ]
    if args.phase == "no-csd":
        return [
            {
                "ablation": "no_csd",
                "mechanism": "native_csd_execution",
                "path_mode": "full",
                "versioning": "on",
                "topk_merge": "on",
                "schedule_policy": "csd-load-failover",
                "cache_state": "not_applicable",
            }
        ]
    raise RuntimeError(f"unsupported E10 phase: {args.phase}")


def add_timing_headers(row, headers):
    row["fanout_requested"] = headers.get("x-compute-fanout-requested", "")
    row["fanout_effective"] = headers.get("x-compute-fanout-effective", "")
    row["fanout_ms"] = headers.get("x-compute-fanout-ms", "")
    row["aggregation_ms"] = headers.get("x-compute-aggregation-ms", "")
    row["dispatch_ms"] = headers.get("x-compute-dispatch-ms", "")
    row["read_ms"] = headers.get("x-compute-device-read-ms", "")
    row["kernel_ms"] = headers.get("x-compute-device-kernel-ms", "")


def numeric_header_sum(headers_list, name):
    total = 0
    for headers in headers_list:
        value = parse_float(headers.get(name))
        if value is not None:
            total += value
    return total


def execute_measurement(args, config, full_file, slices, repetition, position, request_index):
    started = time.perf_counter()
    failures = []
    status_values = []
    headers_list = []
    bodies = []
    request_errors = []
    client_merge_ms = 0.0

    if config["path_mode"] == "slices":
        rows_input = slices
        for index, slice_item in enumerate(rows_input):
            url = build_url(
                args,
                slice_item["remote_path"],
                config["schedule_policy"],
                args.fanout,
                versioning=config["versioning"],
                topk_merge=config["topk_merge"],
            )
            status, headers, body, _, request_error = timed_request(url)
            status_values.append(status)
            headers_list.append(headers)
            bodies.append(body)
            if request_error:
                request_errors.append(f"slice {index}: {request_error}")
        merge_started = time.perf_counter()
        try:
            partials = [body.decode("utf-8", "replace").strip() for body in bodies]
            shifts = [item["index"] * RECORDS_PER_SLICE for item in rows_input]
            observed = merge_partials(partials, TOP_K, shifts)
        except Exception as error:
            observed = ""
            failures.append(f"client top-k merge failed: {error}")
        client_merge_ms = (time.perf_counter() - merge_started) * 1000.0
    else:
        url = build_url(
            args,
            full_file["remote_path"],
            config["schedule_policy"],
            args.fanout,
            versioning=config["versioning"],
            topk_merge=config["topk_merge"],
        )
        status, headers, body, _, request_error = timed_request(url)
        status_values.append(status)
        headers_list.append(headers)
        bodies.append(body)
        if request_error:
            request_errors.append(request_error)
        if config["topk_merge"] == "off" and status == 200:
            merge_started = time.perf_counter()
            try:
                partial_payload = json.loads(body)
                partials = partial_payload.get("partials") or []
                if len(partials) != CHUNK_COUNT:
                    failures.append(
                        f"Filer returned {len(partials)} partials, expected {CHUNK_COUNT}"
                    )
                observed = merge_partials(partials, TOP_K)
                if headers.get("x-compute-topk-merge", "").lower() != "off":
                    failures.append(
                        f"topk_merge header={headers.get('x-compute-topk-merge', '')!r} != 'off'"
                    )
                content_type = headers.get("content-type", "")
                if not content_type.startswith("application/json"):
                    failures.append(f"topk_merge=off content-type={content_type!r}")
            except Exception as error:
                observed = ""
                failures.append(f"raw partial merge failed: {error}")
            client_merge_ms = (time.perf_counter() - merge_started) * 1000.0
        else:
            observed = body.decode("utf-8", "replace").strip()

    latency_ms = (time.perf_counter() - started) * 1000.0
    expected = args._manifest["full"]["expected_result"]
    failures.extend(request_errors)
    if any(status != 200 for status in status_values):
        failures.append(f"HTTP statuses={status_values}")
    if observed != expected:
        failures.append(
            f"Top-K mismatch observed={observed!r} expected={expected!r}"
        )

    combined_hosts = {}
    for headers in headers_list:
        combine_host_counts(combined_hosts, headers.get("x-compute-host-hits", ""))
    csd_chunk_hits = sum(
        count
        for host, count in combined_hosts.items()
        if urllib.parse.urlparse("http://" + host).hostname in args._csd_ips
    )
    total_host_hits = sum(combined_hosts.values())
    non_csd_chunk_hits = total_host_hits - csd_chunk_hits

    direct_hits = sum(parse_int(headers.get("x-compute-direct-hits")) or 0 for headers in headers_list)
    cache_hits = sum(parse_int(headers.get("x-compute-cache-hits")) or 0 for headers in headers_list)
    payload_bytes = sum(parse_int(headers.get("x-compute-payload-bytes")) or 0 for headers in headers_list)
    reported_chunks = sum(parse_int(headers.get("x-compute-chunks")) or 0 for headers in headers_list)
    returned_bytes = sum(len(body) for body in bodies)

    if payload_bytes != FULL_SIZE:
        failures.append(f"payload bytes {payload_bytes} != {FULL_SIZE}")
    if reported_chunks != CHUNK_COUNT:
        failures.append(f"chunks reported {reported_chunks} != {CHUNK_COUNT}")
    if total_host_hits != CHUNK_COUNT:
        failures.append(f"host hit total {total_host_hits} != {CHUNK_COUNT}")

    first_headers = headers_list[0] if headers_list else {}
    reported_schedule = first_headers.get("x-compute-schedule-policy", "")
    reported_consistency = first_headers.get("x-compute-consistency-level", "")
    reported_versioning = first_headers.get("x-compute-versioning", "")
    reported_stale = first_headers.get("x-compute-stale-chunks", "")
    reported_topk_merge = first_headers.get("x-compute-topk-merge", "")
    if reported_schedule != config["schedule_policy"]:
        failures.append(
            f"schedule header={reported_schedule!r} != {config['schedule_policy']!r}"
        )
    if config["versioning"] == "off":
        if reported_versioning.lower() != "disabled":
            failures.append(f"versioning header={reported_versioning!r} != 'disabled'")
        if reported_consistency != "L0":
            failures.append(f"versioning=off consistency={reported_consistency!r} != 'L0'")
    else:
        if reported_versioning.lower() != "enabled":
            failures.append(f"versioning header={reported_versioning!r} != 'enabled'")
        allows_script_fallback = (
            config["schedule_policy"] == "load" or args.phase == "no-csd"
        )
        stale_value = parse_int(reported_stale)
        if stale_value is None:
            stale_value = 0
        if allows_script_fallback:
            expected_stale = CHUNK_COUNT if args.phase == "no-csd" else non_csd_chunk_hits
            expected_levels = {"L0"} if expected_stale else {"L1"}
            if reported_consistency not in expected_levels:
                failures.append(
                    f"fallback consistency={reported_consistency!r}, "
                    f"expected one of {sorted(expected_levels)}"
                )
            if stale_value != expected_stale:
                failures.append(
                    f"fallback stale_chunks={reported_stale!r}, expected={expected_stale}"
                )
        else:
            if reported_consistency != "L1":
                failures.append(f"consistency={reported_consistency!r} != 'L1'")
            if stale_value != 0:
                failures.append(f"stable request reported stale_chunks={reported_stale}")

    if config["path_mode"] == "full" and config["topk_merge"] == "on":
        if reported_topk_merge.lower() != "on":
            failures.append(f"topk_merge header={reported_topk_merge!r} != 'on'")

    if args._csd_ips:
        if config["schedule_policy"] == "load":
            if direct_hits != csd_chunk_hits:
                failures.append(
                    f"direct hits {direct_hits} != CSD chunk hits {csd_chunk_hits}"
                )
        else:
            if csd_chunk_hits != CHUNK_COUNT:
                failures.append(
                    f"expected all {CHUNK_COUNT} chunks on CSD, got {csd_chunk_hits}"
                )
            if config["cache_state"] == "hot" and args.cache_policy == "auto":
                if cache_hits != CHUNK_COUNT or direct_hits != 0:
                    failures.append(
                        f"hot auto expected cache hits {CHUNK_COUNT}/direct 0, "
                        f"got cache={cache_hits}/direct={direct_hits}"
                    )
            elif args.cache_policy == "buffered":
                if direct_hits != 0:
                    failures.append(f"buffered policy reported direct hits {direct_hits}")
            else:
                if direct_hits != CHUNK_COUNT or cache_hits != 0:
                    failures.append(
                        f"expected direct hits {CHUNK_COUNT}/cache 0, "
                        f"got direct={direct_hits}/cache={cache_hits}"
                    )
    else:
        if csd_chunk_hits != 0:
            failures.append(f"no-CSD cluster reported {csd_chunk_hits} CSD chunk hits")

    stats, stats_errors = agent_stats(args)
    failures.extend(stats_errors)
    agent_cache_policies = sorted({item.get("cache_policy", "") for item in stats})
    agent_memory_paths = sorted({item.get("memory_path", "") for item in stats})
    if stats:
        if agent_cache_policies != [args.cache_policy]:
            failures.append(
                f"agent cache policy {agent_cache_policies} != {args.cache_policy!r}"
            )
        if agent_memory_paths != [args.memory_path]:
            failures.append(
                f"agent memory path {agent_memory_paths} != {args.memory_path!r}"
            )

    fanout_effective = sum(
        parse_int(headers.get("x-compute-fanout-effective")) or 0
        for headers in headers_list
    )
    row = {
        "experiment_id": "E10",
        "phase": args.phase,
        "ablation": config["ablation"],
        "mechanism": config["mechanism"],
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "code_commit": args.code_commit,
        "agent_commit": args.agent_commit,
        "agent_binary_sha256": args.agent_sha256,
        "xclbin_sha256": args.xclbin_sha256,
        "dataset_sha256": args._manifest["canonical_sha256"],
        "file_size": FULL_SIZE,
        "chunk_count": CHUNK_COUNT,
        "topology": args.topology,
        "replication": args.replication,
        "cache_state": config["cache_state"],
        "cache_state_observed": args._observed_cache_state,
        "cache_policy": args.cache_policy,
        "agent_cache_policy": ";".join(agent_cache_policies),
        "memory_path": args.memory_path,
        "agent_memory_path": ";".join(agent_memory_paths),
        "schedule_policy": config["schedule_policy"],
        "fanout_requested": first_headers.get("x-compute-fanout-requested", ""),
        "fanout_effective": fanout_effective,
        "consistency": "l0" if config["versioning"] == "off" else "l1",
        "versioning": config["versioning"],
        "topk_merge": config["topk_merge"],
        "path_mode": config["path_mode"],
        "concurrency": args.concurrency,
        "batch_size": args.batch_size,
        "repetition": repetition,
        "order_position": position,
        "request_index": request_index,
        "http_status": status_values[-1] if status_values else 0,
        "expected_result": expected,
        "observed_result": observed,
        "latency_ms": f"{latency_ms:.3f}",
        "client_merge_ms": f"{client_merge_ms:.3f}",
        "fanout_ms": f"{numeric_header_sum(headers_list, 'x-compute-fanout-ms'):.3f}",
        "aggregation_ms": f"{numeric_header_sum(headers_list, 'x-compute-aggregation-ms'):.3f}",
        "dispatch_ms": int(numeric_header_sum(headers_list, "x-compute-dispatch-ms")),
        "read_ms": int(numeric_header_sum(headers_list, "x-compute-device-read-ms")),
        "kernel_ms": int(numeric_header_sum(headers_list, "x-compute-device-kernel-ms")),
        "payload_bytes": payload_bytes,
        "returned_bytes": returned_bytes,
        "direct_hits": direct_hits,
        "cache_hits": cache_hits,
        "csd_chunk_hits": csd_chunk_hits,
        "non_csd_chunk_hits": non_csd_chunk_hits,
        "selected_hosts": format_host_counts(combined_hosts),
        "reported_schedule_policy": reported_schedule,
        "reported_consistency_level": reported_consistency,
        "reported_versioning": reported_versioning,
        "reported_stale_chunks": reported_stale,
        "reported_topk_merge": reported_topk_merge,
        "status": "PASS" if not failures else "FAIL",
        "failure_reason": "; ".join(failures),
    }
    return row


def run_single(args, config, full_file, slices, repetition, position, request_index):
    args._observed_cache_state = establish_cache_state(args, config["cache_state"])
    return execute_measurement(
        args, config, full_file, slices, repetition, position, request_index
    )


def run_concurrent_batch(args, config, full_file, slices, repetition, position):
    args._observed_cache_state = establish_cache_state(args, config["cache_state"])
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as executor:
        futures = [
            executor.submit(
                execute_measurement,
                args,
                config,
                full_file,
                slices,
                repetition,
                position,
                request_index,
            )
            for request_index in range(1, args.batch_size + 1)
        ]
        return [future.result() for future in futures]


def write_rows(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--phase",
        required=True,
        choices=("primary", "adaptive", "no-p2p", "scheduling", "no-csd"),
    )
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--filer", default="http://192.168.0.9:8888")
    parser.add_argument("--master", default="http://192.168.0.9:9333")
    parser.add_argument(
        "--agents",
        default="http://192.168.0.10:18090,http://192.168.0.11:18090",
    )
    parser.add_argument("--cache-node", action="append", default=[])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--replication", default="002")
    parser.add_argument("--reps", type=int, default=5)
    parser.add_argument("--fanout", type=int, default=2)
    parser.add_argument("--cache-policy", choices=("auto", "direct", "buffered"), default="auto")
    parser.add_argument("--memory-path", choices=("p2p", "xrt-host"), default="p2p")
    parser.add_argument("--cache-states", default="cold,hot")
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--batch-size", type=int, default=8)
    parser.add_argument("--ssh-key", type=Path)
    parser.add_argument("--ssh-user", default="dess")
    parser.add_argument("--code-commit", default="working-tree")
    parser.add_argument("--agent-commit", default="working-tree-build")
    parser.add_argument("--agent-sha256", default="")
    parser.add_argument("--xclbin-sha256", default="")
    parser.add_argument(
        "--topology",
        default="tan09-master+filer+storage;tan10-smartssd;tan11-smartssd",
    )
    args = parser.parse_args()

    if args.reps < 1:
        raise SystemExit("--reps must be >= 1")
    if args.concurrency < 1 or args.batch_size < 1:
        raise SystemExit("--concurrency and --batch-size must be >= 1")
    args._manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    agent_specs = []
    for value in args.agents.split(","):
        base = value.strip().rstrip("/")
        if base:
            agent_specs.append((urllib.parse.urlparse(base).netloc, base))
    args._agents = agent_specs
    args._csd_ips = {
        urllib.parse.urlparse(base).hostname for _, base in agent_specs
    }
    if args.phase == "no-csd":
        # No CSD agent is started in this phase; force an empty capability set
        # even when the common CLI default still names the two usual agents.
        args._agents = []
        args._csd_ips = set()
    args._cache_nodes = [parse_cache_node(value) for value in args.cache_node]
    args._cache_states = [value.strip() for value in args.cache_states.split(",") if value.strip()]
    args._cache_files = None
    args._observed_cache_state = ""
    if args.phase != "no-csd":
        if not args.ssh_key:
            raise SystemExit("--ssh-key is required to control cache state")
        if len(args._cache_nodes) != 2:
            raise SystemExit("full E10 phases require exactly two --cache-node values")

    full_file, slices = prepare_remote_files(args)
    print(
        f"[E10] phase={args.phase} full_chunks={full_file['chunks']} "
        f"replicas={full_file['replica_count_min']}x "
        f"csd_replicas={full_file['csd_replica_count_min']}x slices={len(slices)}",
        flush=True,
    )

    configs = phase_configs(args)
    for config in configs:
        warmup = run_single(
            args, config, full_file, slices, repetition=0,
            position=0, request_index=0,
        )
        if warmup["status"] != "PASS":
            raise RuntimeError(
                f"warm-up failed for {config_label(config)}: {warmup['failure_reason']}"
            )
        print(
            f"[E10] warmup {config_label(config)} latency_ms={warmup['latency_ms']} "
            f"cache={warmup['cache_state_observed']}", flush=True,
        )

    rows = []
    if args.phase == "scheduling":
        for repetition in range(1, args.reps + 1):
            ordered = list(configs)
            rng = random.Random(stable_seed(("E10", args.phase, repetition)))
            rng.shuffle(ordered)
            for position, config in enumerate(ordered, start=1):
                batch = run_concurrent_batch(
                    args, config, full_file, slices, repetition, position
                )
                rows.extend(batch)
                failures = sum(row["status"] != "PASS" for row in batch)
                print(
                    f"[E10] rep={repetition} {config_label(config)} "
                    f"requests={len(batch)} failures={failures} "
                    f"p50_ms={sorted(float(r['latency_ms']) for r in batch)[len(batch)//2]:.1f}",
                    flush=True,
                )
    else:
        for repetition in range(1, args.reps + 1):
            ordered = list(configs)
            rng = random.Random(stable_seed(("E10", args.phase, repetition)))
            rng.shuffle(ordered)
            for position, config in enumerate(ordered, start=1):
                row = run_single(
                    args, config, full_file, slices, repetition,
                    position, 1,
                )
                rows.append(row)
                print(
                    f"[E10] rep={repetition} {config_label(config)} "
                    f"latency_ms={row['latency_ms']} merge_ms={row['client_merge_ms']} "
                    f"csd_hits={row['csd_chunk_hits']}/{CHUNK_COUNT} {row['status']}",
                    flush=True,
                )

    write_rows(args.output, rows)
    failures = [row for row in rows if row["status"] != "PASS"]
    print(
        f"[E10] phase={args.phase} rows={len(rows)} failures={len(failures)}",
        flush=True,
    )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
