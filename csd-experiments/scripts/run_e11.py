#!/usr/bin/env python3
"""Run E11 tail-latency, fairness, and resource measurements under concurrency."""

import argparse
import concurrent.futures
import csv
import hashlib
import json
import random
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
CONTENT_TYPE = "image/x-cifar10-rgb32"
REMOTE_PATH_TEMPLATE = "/e11/files/gallery-{size_mib}MiB.bin"

FIELDS = (
    "experiment_id",
    "phase",
    "date",
    "code_commit",
    "agent_commit",
    "agent_binary_sha256",
    "xclbin_sha256",
    "dataset_sha256",
    "size_mib",
    "file_size",
    "record_count",
    "chunk_count",
    "replication",
    "replica_count_min",
    "replica_count_max",
    "csd_replica_count_min",
    "csd_replica_count_max",
    "topology",
    "service_cpu_affinity",
    "client_cpu_affinity",
    "cache_policy",
    "memory_path",
    "cache_state",
    "schedule_policy",
    "fanout_requested",
    "fanout_effective",
    "concurrency",
    "wave",
    "repetition",
    "order_position",
    "request_index",
    "window_start_wall_ms",
    "window_end_wall_ms",
    "request_start_wall_ms",
    "request_end_wall_ms",
    "http_status",
    "expected_result",
    "observed_result",
    "latency_ms",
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
    "selected_hosts",
    "reported_schedule_policy",
    "reported_consistency_level",
    "reported_versioning",
    "reported_stale_chunks",
    "reported_topk_merge",
    "agent_cache_policy_observed",
    "agent_memory_path_observed",
    "status",
    "failure_reason",
)

WINDOW_FIELDS = (
    "phase",
    "memory_path",
    "size_mib",
    "chunk_count",
    "concurrency",
    "order_position",
    "requests",
    "window_start_wall_ms",
    "window_end_wall_ms",
    "wall_duration_ms",
    "status",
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


def validate_layout(args, remote_path, expected_bytes, expected_chunks):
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
        if len(csd_hosts) != 2:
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


def upload_and_validate(args, item):
    source = Path(item["path"])
    expected_bytes = int(item["bytes"])
    expected_chunks = int(item["chunk_count"])
    if not source.is_file() or source.stat().st_size != expected_bytes:
        raise RuntimeError(f"invalid E11 dataset file: {source}")
    if sha256_file(source) != item["sha256"]:
        raise RuntimeError(f"E11 dataset sha256 mismatch: {source}")
    remote_path = REMOTE_PATH_TEMPLATE.format(size_mib=item["size_mib"])
    try:
        layout = validate_layout(args, remote_path, expected_bytes, expected_chunks)
        return {**item, **layout}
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
            "curl", "-sS", "--max-time", "1800",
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
            layout = validate_layout(args, remote_path, expected_bytes, expected_chunks)
            return {**item, **layout}
        except RuntimeError as error:
            last_error = error
            time.sleep(0.5)
    raise RuntimeError(f"post-upload validation failed for {remote_path}: {last_error}")


def build_url(args, item):
    params = {
        "compute": "real_image_topk",
        "k": str(TOP_K),
        "rec": str(RECORD_SIZE),
        "q": args._manifest["query_base64"],
        "fanout": str(args.fanout),
        "schedule_policy": "csd-load-failover",
        "consistency": "l1",
        "versioning": "on",
        "topk_merge": "on",
    }
    return (
        args.filer.rstrip("/")
        + "/"
        + item["remote_path"].lstrip("/")
        + "?"
        + urllib.parse.urlencode(params)
    )


def timed_request(url, timeout=1800):
    request = urllib.request.Request(url, method="GET")
    request_start_wall_ms = int(time.time() * 1000)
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
    request_end_wall_ms = int(time.time() * 1000)
    return (
        status,
        headers,
        body,
        elapsed_ms,
        request_start_wall_ms,
        request_end_wall_ms,
        error_text,
    )


def collect_agent_state(args):
    states = []
    errors = []
    for _, base in args._agents:
        try:
            status, data = get_json(base + "/v1/stats", timeout=5)
            if status != 200:
                errors.append(f"{base}: HTTP {status}")
            else:
                states.append(data)
        except Exception as error:
            errors.append(f"{base}: {type(error).__name__}: {error}")
    cache_policies = sorted({item.get("cache_policy", "") for item in states})
    memory_paths = sorted({item.get("memory_path", "") for item in states})
    if errors:
        return cache_policies, memory_paths, errors
    if cache_policies != [args.cache_policy]:
        errors.append(f"agent cache_policy={cache_policies}, expected={args.cache_policy}")
    if memory_paths != [args.memory_path]:
        errors.append(f"agent memory_path={memory_paths}, expected={args.memory_path}")
    return cache_policies, memory_paths, errors


def execute_request(
    args,
    item,
    concurrency,
    order_position,
    request_index,
    wave,
    window_start_ms,
    cache_policies,
    memory_paths,
    agent_errors,
    timeout_override=None,
):
    status, headers, body, latency_ms, start_ms, end_ms, request_error = timed_request(
        build_url(args, item), timeout=timeout_override or args.timeout
    )
    expected = item["expected_result"]
    observed = body.decode("utf-8", "replace").strip()
    failures = []
    if request_error:
        failures.append(request_error)
    if agent_errors:
        failures.extend(agent_errors)
    if status != 200:
        failures.append(f"HTTP {status}")
    if observed != expected:
        failures.append("Top-K differs from independent reference")

    chunks = parse_int(headers.get("x-compute-chunks"))
    direct_hits = parse_int(headers.get("x-compute-direct-hits"))
    cache_hits = parse_int(headers.get("x-compute-cache-hits"))
    payload_bytes = parse_int(headers.get("x-compute-payload-bytes"))
    fanout_requested = parse_int(headers.get("x-compute-fanout-requested"))
    fanout_effective = parse_int(headers.get("x-compute-fanout-effective"))
    host_counts = parse_host_counts(headers.get("x-compute-host-hits", ""))
    csd_chunk_hits = sum(
        count
        for host, count in host_counts.items()
        if urllib.parse.urlparse("http://" + host).hostname in args._csd_ips
    )
    expected_fanout = min(args.fanout, int(item["chunk_count"]))

    if chunks != int(item["chunk_count"]):
        failures.append(f"chunks={chunks}, expected={item['chunk_count']}")
    if direct_hits != int(item["chunk_count"]):
        failures.append(f"direct_hits={direct_hits}, expected={item['chunk_count']}")
    if cache_hits != 0:
        failures.append(f"cache_hits={cache_hits}, expected=0")
    if payload_bytes != int(item["bytes"]):
        failures.append(f"payload_bytes={payload_bytes}, expected={item['bytes']}")
    if fanout_requested != args.fanout:
        failures.append(f"fanout_requested={fanout_requested}, expected={args.fanout}")
    if fanout_effective != expected_fanout:
        failures.append(
            f"fanout_effective={fanout_effective}, expected={expected_fanout}"
        )
    if sum(host_counts.values()) != int(item["chunk_count"]):
        failures.append(f"host hits sum={sum(host_counts.values())}, expected={item['chunk_count']}")
    if csd_chunk_hits != int(item["chunk_count"]):
        failures.append(
            f"CSD chunk hits={csd_chunk_hits}, expected={item['chunk_count']}"
        )
    if headers.get("x-compute-schedule-policy") != "csd-load-failover":
        failures.append(
            f"schedule_policy={headers.get('x-compute-schedule-policy')!r}"
        )
    if headers.get("x-compute-consistency-level") != "L1":
        failures.append(
            f"consistency={headers.get('x-compute-consistency-level')!r}, expected='L1'"
        )
    if headers.get("x-compute-versioning", "").lower() != "enabled":
        failures.append(
            f"versioning={headers.get('x-compute-versioning')!r}, expected='enabled'"
        )
    if headers.get("x-compute-stale-chunks") not in ("", "0"):
        failures.append(f"stale_chunks={headers.get('x-compute-stale-chunks')}")
    if headers.get("x-compute-topk-merge", "").lower() != "on":
        failures.append(f"topk_merge={headers.get('x-compute-topk-merge')!r}")

    return {
        "experiment_id": "E11",
        "phase": args.phase,
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "code_commit": args.code_commit,
        "agent_commit": args.agent_commit,
        "agent_binary_sha256": args.agent_sha256,
        "xclbin_sha256": args.xclbin_sha256,
        "dataset_sha256": item["sha256"],
        "size_mib": item["size_mib"],
        "file_size": item["bytes"],
        "record_count": item["records"],
        "chunk_count": item["chunk_count"],
        "replication": args.replication,
        "replica_count_min": item["replica_count_min"],
        "replica_count_max": item["replica_count_max"],
        "csd_replica_count_min": item["csd_replica_count_min"],
        "csd_replica_count_max": item["csd_replica_count_max"],
        "topology": args.topology,
        "service_cpu_affinity": args.service_cpu_affinity,
        "client_cpu_affinity": args.client_cpu_affinity,
        "cache_policy": args.cache_policy,
        "memory_path": args.memory_path,
        "cache_state": "direct",
        "schedule_policy": "csd-load-failover",
        "fanout_requested": fanout_requested,
        "fanout_effective": fanout_effective,
        "concurrency": concurrency,
        "wave": wave,
        "repetition": 1,
        "order_position": order_position,
        "request_index": request_index,
        "window_start_wall_ms": window_start_ms,
        "window_end_wall_ms": "",
        "request_start_wall_ms": start_ms,
        "request_end_wall_ms": end_ms,
        "http_status": status,
        "expected_result": expected,
        "observed_result": observed,
        "latency_ms": f"{latency_ms:.3f}",
        "fanout_ms": headers.get("x-compute-fanout-ms", ""),
        "aggregation_ms": headers.get("x-compute-aggregation-ms", ""),
        "dispatch_ms": headers.get("x-compute-dispatch-ms", ""),
        "read_ms": headers.get("x-compute-device-read-ms", ""),
        "kernel_ms": headers.get("x-compute-kernel-ms", ""),
        "payload_bytes": payload_bytes,
        "returned_bytes": len(body),
        "direct_hits": direct_hits,
        "cache_hits": cache_hits,
        "csd_chunk_hits": csd_chunk_hits,
        "selected_hosts": format_host_counts(host_counts),
        "reported_schedule_policy": headers.get("x-compute-schedule-policy", ""),
        "reported_consistency_level": headers.get("x-compute-consistency-level", ""),
        "reported_versioning": headers.get("x-compute-versioning", ""),
        "reported_stale_chunks": headers.get("x-compute-stale-chunks", ""),
        "reported_topk_merge": headers.get("x-compute-topk-merge", ""),
        "agent_cache_policy_observed": ";".join(cache_policies),
        "agent_memory_path_observed": ";".join(memory_paths),
        "status": "PASS" if not failures else "FAIL",
        "failure_reason": "; ".join(failures),
    }


def write_csv(path, rows, fieldnames):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", choices=("p2p", "xrt-host"), required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--filer", default="http://192.168.0.9:8888")
    parser.add_argument("--master", default="http://192.168.0.9:9333")
    parser.add_argument(
        "--agents", default="http://192.168.0.10:18090,http://192.168.0.11:18090"
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--windows-output", type=Path, required=True)
    parser.add_argument("--requests-per-cell", type=int, default=100)
    parser.add_argument("--concurrencies", default="1,4,8,16")
    parser.add_argument("--sizes", default="64,256")
    parser.add_argument("--fanout", type=int, default=2)
    parser.add_argument("--replication", default="002")
    parser.add_argument("--cache-policy", choices=("auto", "direct", "buffered"), default="direct")
    parser.add_argument("--memory-path", choices=("p2p", "xrt-host"), required=True)
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--service-cpu-affinity", default="16-30")
    parser.add_argument("--client-cpu-affinity", default="96-111")
    parser.add_argument("--code-commit", default="working-tree")
    parser.add_argument("--agent-commit", default="working-tree-build")
    parser.add_argument("--agent-sha256", default="")
    parser.add_argument("--xclbin-sha256", default="")
    parser.add_argument(
        "--topology",
        default="tan09-master+filer+storage;tan10-smartssd;tan11-smartssd",
    )
    args = parser.parse_args()

    if args.requests_per_cell < 1:
        raise SystemExit("--requests-per-cell must be >= 1")
    args._manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    args._agents = []
    for value in args.agents.split(","):
        base = value.strip().rstrip("/")
        if base:
            args._agents.append((urllib.parse.urlparse(base).netloc, base))
    if len(args._agents) != 2:
        raise SystemExit("E11 expects exactly two CSD agent URLs")
    args._csd_ips = {urllib.parse.urlparse(base).hostname for _, base in args._agents}

    concurrencies = [int(value) for value in args.concurrencies.split(",") if value]
    sizes = [int(value) for value in args.sizes.split(",") if value]
    by_size = {int(item["size_mib"]): item for item in args._manifest["datasets"]}
    prepared = {}
    for size_mib in sizes:
        if size_mib not in by_size:
            raise SystemExit(f"manifest has no {size_mib} MiB dataset")
        prepared[size_mib] = upload_and_validate(args, by_size[size_mib])
        print(
            f"[E11] phase={args.phase} size={size_mib}MiB chunks={prepared[size_mib]['chunks']} "
            f"replicas={prepared[size_mib]['replica_count_min']}x "
            f"csd_replicas={prepared[size_mib]['csd_replica_count_min']}x",
            flush=True,
        )

    cache_policies, memory_paths, agent_errors = collect_agent_state(args)
    if agent_errors:
        raise RuntimeError("agent state mismatch: " + "; ".join(agent_errors))
    print(
        f"[E11] agents cache_policy={cache_policies} memory_path={memory_paths}",
        flush=True,
    )

    cells = [(size_mib, concurrency) for size_mib in sizes for concurrency in concurrencies]
    rng = random.Random(stable_seed(("E11", args.phase)))
    rng.shuffle(cells)

    for position, (size_mib, concurrency) in enumerate(cells, start=1):
        item = prepared[size_mib]
        warmup = execute_request(
            args,
            item,
            concurrency=concurrency,
            order_position=position,
            request_index=0,
            wave=0,
            window_start_ms=0,
            cache_policies=cache_policies,
            memory_paths=memory_paths,
            agent_errors=agent_errors,
        )
        if warmup["status"] != "PASS":
            raise RuntimeError(
                f"warmup failed {args.phase} size={size_mib} c={concurrency}: "
                f"{warmup['failure_reason']}"
            )
        print(
            f"[E11] warmup phase={args.phase} size={size_mib}MiB c={concurrency} "
            f"latency_ms={warmup['latency_ms']}",
            flush=True,
        )

    rows = []
    windows = []
    for position, (size_mib, concurrency) in enumerate(cells, start=1):
        item = prepared[size_mib]
        window_start_ms = int(time.time() * 1000)
        cell_started = time.perf_counter()
        with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as executor:
            futures = [
                executor.submit(
                    execute_request,
                    args,
                    item,
                    concurrency,
                    position,
                    request_index,
                    ((request_index - 1) // concurrency) + 1,
                    window_start_ms,
                    cache_policies,
                    memory_paths,
                    agent_errors,
                )
                for request_index in range(1, args.requests_per_cell + 1)
            ]
            batch = [future.result() for future in futures]
        window_end_ms = int(time.time() * 1000)
        duration_ms = (time.perf_counter() - cell_started) * 1000.0
        for row in batch:
            row["window_end_wall_ms"] = window_end_ms
        rows.extend(batch)
        failures = sum(row["status"] != "PASS" for row in batch)
        windows.append({
            "phase": args.phase,
            "memory_path": args.memory_path,
            "size_mib": size_mib,
            "chunk_count": item["chunk_count"],
            "concurrency": concurrency,
            "order_position": position,
            "requests": len(batch),
            "window_start_wall_ms": window_start_ms,
            "window_end_wall_ms": window_end_ms,
            "wall_duration_ms": f"{duration_ms:.3f}",
            "status": "PASS" if failures == 0 else "FAIL",
        })
        latencies = sorted(float(row["latency_ms"]) for row in batch)
        print(
            f"[E11] done phase={args.phase} size={size_mib}MiB c={concurrency} "
            f"requests={len(batch)} failures={failures} wall_s={duration_ms/1000:.1f} "
            f"p50_ms={latencies[len(latencies)//2]:.1f} max_ms={latencies[-1]:.1f}",
            flush=True,
        )

    write_csv(args.output, rows, FIELDS)
    write_csv(args.windows_output, windows, WINDOW_FIELDS)
    failures = [row for row in rows if row["status"] != "PASS"]
    print(
        f"[E11] phase={args.phase} rows={len(rows)} failures={len(failures)}",
        flush=True,
    )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
