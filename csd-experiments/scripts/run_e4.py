#!/usr/bin/env python3
"""Run the E4 cross-chunk fan-out scaling experiment.

The experiment keeps the file chunk size at 8 MiB and scales the logical file
from 1 to 32 chunks.  Every chunk has three replicas (replication=002), so a
three-node cluster gives two CSD-capable compute replicas per chunk.  The Filer
is called once per measurement with a bounded ``fanout`` request limit; the
client itself is strictly serial, so the measured speedup comes only from the
Filer's cross-chunk fan-out.
"""

import argparse
import csv
import hashlib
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


MIB = 1024 * 1024
CHUNK_SIZE_MIB = 8
RECORD_SIZE = 4096
TOP_K = 5
CONTENT_TYPE = "image/x-cifar10-rgb32"
CHUNK_COUNTS = (1, 4, 8, 16, 32)
FANOUTS = (1, 2, 4, 8)
OPERATORS = ("rawsum64", "real_image_topk")

FIELDS = (
    "experiment_id",
    "date",
    "code_commit",
    "agent_commit",
    "agent_binary_sha256",
    "xclbin_sha256",
    "dataset_sha256",
    "file_size_mib",
    "file_size",
    "record_count",
    "chunk_count",
    "replication",
    "replica_count_min",
    "replica_count_max",
    "csd_replica_count_min",
    "csd_replica_count_max",
    "csd_replica_hosts",
    "topology",
    "cpu_limit",
    "bandwidth_limit",
    "cache_state",
    "operator",
    "path",
    "concurrency",
    "fanout_requested",
    "fanout_effective",
    "repetition",
    "order_position",
    "rng_seed",
    "http_status",
    "expected_result",
    "observed_result",
    "latency_ms",
    "fanout_ms",
    "aggregation_ms",
    "dispatch_ms",
    "read_ms",
    "kernel_ms",
    "returned_bytes",
    "direct_hits",
    "cache_hits",
    "agent_direct_hits",
    "agent_cache_hits",
    "agent_spread",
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


def parse_int_header(headers, name):
    return parse_int(headers.get(name.lower()))


def parse_float_header(headers, name):
    value = headers.get(name.lower())
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def get_json(url, timeout=30):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        raw = error.read()
        try:
            data = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            data = {"error": raw.decode("utf-8", "replace")}
        return error.code, data


def run_command(cmd, timeout=None):
    return subprocess.run(cmd, text=True, capture_output=True, timeout=timeout)


def file_metadata(filer, remote_path):
    url = (
        filer.rstrip("/")
        + "/"
        + remote_path.lstrip("/")
        + "?metadata=true&resolveManifest=true"
    )
    return get_json(url, timeout=30)


def lookup_replica_hosts(master, file_id):
    url = master.rstrip("/") + "/dir/lookup?fileId=" + urllib.parse.quote(file_id)
    status, data = get_json(url, timeout=10)
    if status != 200:
        raise RuntimeError(f"lookup {file_id} returned HTTP {status}: {data}")
    locations = data.get("locations") or []
    hosts = []
    for location in locations:
        value = str(location.get("url") or location.get("publicUrl") or "").strip()
        if value:
            hosts.append(value)
    return sorted(set(hosts))


def expected_replica_count(replication):
    digits = [int(char) for char in replication if char.isdigit()]
    if not digits:
        return 1
    return 1 + sum(digits)


def validate_file_layout(master, filer, remote_path, item, replication, csd_ips):
    expected_chunks = int(item["chunk_count"])
    expected_size = int(item["bytes"])
    expected_replicas = expected_replica_count(replication)
    status, metadata = file_metadata(filer, remote_path)
    if status != 200:
        raise RuntimeError(f"metadata {remote_path} returned HTTP {status}")

    chunks = metadata.get("chunks") or []
    reported_size = metadata.get("FileSize", metadata.get("file_size"))
    if len(chunks) != expected_chunks:
        raise RuntimeError(
            f"{remote_path}: expected {expected_chunks} chunks, found {len(chunks)}"
        )
    if parse_int(reported_size) != expected_size:
        raise RuntimeError(
            f"{remote_path}: expected file size {expected_size}, found {reported_size}"
        )

    ordered = sorted(chunks, key=lambda chunk: parse_int(chunk.get("offset")) or 0)
    next_offset = 0
    replica_counts = []
    csd_counts = []
    csd_hosts = set()
    for index, chunk in enumerate(ordered):
        offset = parse_int(chunk.get("offset")) or 0
        size = parse_int(chunk.get("size"))
        if size is None or size <= 0:
            raise RuntimeError(f"{remote_path}: chunk {index} has invalid size {size}")
        if offset != next_offset:
            raise RuntimeError(
                f"{remote_path}: chunk {index} offset {offset}, expected {next_offset}"
            )
        if size % RECORD_SIZE != 0:
            raise RuntimeError(
                f"{remote_path}: chunk {index} size {size} is not record-aligned"
            )
        file_id = chunk.get("file_id") or chunk.get("fileId")
        if not file_id:
            raise RuntimeError(f"{remote_path}: chunk {index} has no file_id")
        hosts = lookup_replica_hosts(master, file_id)
        if len(hosts) != expected_replicas:
            raise RuntimeError(
                f"{remote_path}: chunk {index} has {len(hosts)} replicas, "
                f"expected {expected_replicas}: {hosts}"
            )
        node_names = {urllib.parse.urlparse("http://" + host).hostname for host in hosts}
        matching = sorted(node for node in node_names if node in csd_ips)
        replica_counts.append(len(hosts))
        csd_counts.append(len(matching))
        csd_hosts.update(host for host in hosts if urllib.parse.urlparse("http://" + host).hostname in csd_ips)
        next_offset += size

    if next_offset != expected_size:
        raise RuntimeError(
            f"{remote_path}: chunk coverage {next_offset} != file size {expected_size}"
        )
    return {
        "remote_path": remote_path,
        "replica_count_min": min(replica_counts),
        "replica_count_max": max(replica_counts),
        "csd_replica_count_min": min(csd_counts),
        "csd_replica_count_max": max(csd_counts),
        "csd_replica_hosts": "|".join(sorted(csd_hosts)),
    }


def upload_file(args, item):
    chunk_count = int(item["chunk_count"])
    size_mib = int(item["size_mib"])
    source = Path(item["path"])
    if not source.exists():
        raise RuntimeError(f"missing dataset: {source}")
    if source.stat().st_size != int(item["bytes"]):
        raise RuntimeError(f"dataset size changed: {source}")
    if sha256_file(source) != item["sha256"]:
        raise RuntimeError(f"dataset sha256 mismatch: {source}")

    remote_path = f"/e4/files/cifar10-{chunk_count}c-{size_mib}MiB.bin"
    try:
        layout = validate_file_layout(
            args.master, args.filer, remote_path, item,
            args.replication, args._csd_ips,
        )
        return {"remote_path": remote_path, **layout}
    except RuntimeError as existing_error:
        existing_message = str(existing_error)

    upload_url = (
        args.filer.rstrip("/")
        + "/"
        + remote_path.lstrip("/")
        + "?"
        + urllib.parse.urlencode({"replication": args.replication})
    )
    result = run_command([
        "curl", "-sS", "--max-time", "1200",
        "-o", "/dev/null", "-w", "%{http_code}",
        "-F", f"file=@{source};type={CONTENT_TYPE}",
        upload_url,
    ])
    if result.returncode != 0 or result.stdout.strip() not in ("200", "201"):
        raise RuntimeError(
            f"upload {remote_path} failed: rc={result.returncode} "
            f"http={result.stdout.strip()!r} stderr={result.stderr[:300]!r}; "
            f"existing metadata error: {existing_message}"
        )

    last_error = None
    for _ in range(20):
        try:
            layout = validate_file_layout(
                args.master, args.filer, remote_path, item,
                args.replication, args._csd_ips,
            )
            return {"remote_path": remote_path, **layout}
        except RuntimeError as error:
            last_error = error
            time.sleep(0.5)
    raise RuntimeError(f"post-upload validation failed for {remote_path}: {last_error}")


def agent_specs(raw):
    specs = []
    for value in raw.split(","):
        base = value.strip().rstrip("/")
        if not base:
            continue
        parsed = urllib.parse.urlparse(base)
        label = parsed.netloc or base
        specs.append((label, base))
    return specs


def collect_agent_stats(agents):
    stats = {}
    errors = []
    for label, base in agents:
        try:
            status, data = get_json(base + "/v1/stats", timeout=5)
            if status != 200:
                errors.append(f"{label}: HTTP {status}")
                continue
            stats[label] = data
        except Exception as error:  # network errors are recorded as failures
            errors.append(f"{label}: {type(error).__name__}: {error}")
    return stats, errors


def compute_url(args, remote_path, query_base64, fanout):
    params = {
        "compute": args.operator,
        "fanout": str(fanout),
    }
    if args.operator == "real_image_topk":
        params.update({
            "k": str(TOP_K),
            "rec": str(RECORD_SIZE),
            "q": query_base64,
        })
    return (
        args.filer.rstrip("/")
        + "/"
        + remote_path.lstrip("/")
        + "?"
        + urllib.parse.urlencode(params)
    )


def timed_request(url, timeout=1200):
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


def agent_deltas(before, after):
    direct = {}
    cache = {}
    for label in sorted(set(before) & set(after)):
        direct[label] = int(after[label].get("direct_hits", 0)) - int(before[label].get("direct_hits", 0))
        cache[label] = int(after[label].get("cache_hits", 0)) - int(before[label].get("cache_hits", 0))
    return direct, cache


def format_agent_deltas(values):
    return ";".join(f"{label}={values[label]}" for label in sorted(values))


def measurement_row(args, prepared, fanout, repetition, position, rng_seed):
    item = prepared
    request_url = compute_url(
        args, item["remote_path"], args._manifest["query_base64"], fanout
    )
    before, before_errors = collect_agent_stats(args._agents)
    status, headers, body, latency_ms, request_error = timed_request(request_url)
    after, after_errors = collect_agent_stats(args._agents)
    observed = body.decode("utf-8", "replace").strip()
    expected = (
        item["sum64_expected"]
        if args.operator == "rawsum64"
        else item["topk_expected"]
    )
    failures = []
    if before_errors:
        failures.append("agent stats before failed: " + "; ".join(before_errors))
    if after_errors:
        failures.append("agent stats after failed: " + "; ".join(after_errors))
    if request_error:
        failures.append(request_error)
    if status != 200:
        failures.append(f"HTTP {status}")
    if observed != expected:
        failures.append("result differs from independent reference")

    chunks_reported = parse_int_header(headers, "x-compute-chunks")
    direct_hits = parse_int_header(headers, "x-compute-direct-hits")
    cache_hits = parse_int_header(headers, "x-compute-cache-hits")
    payload_bytes = parse_int_header(headers, "x-compute-payload-bytes")
    fanout_requested = parse_int_header(headers, "x-compute-fanout-requested")
    fanout_effective = parse_int_header(headers, "x-compute-fanout-effective")
    fanout_ms = parse_float_header(headers, "x-compute-fanout-ms")
    aggregation_ms = parse_float_header(headers, "x-compute-aggregation-ms")
    dispatch_ms = parse_int_header(headers, "x-compute-dispatch-ms")
    read_ms = parse_int_header(headers, "x-compute-device-read-ms")
    kernel_ms = parse_int_header(headers, "x-compute-kernel-ms")
    expected_effective = min(fanout, int(item["chunk_count"]))

    if chunks_reported != int(item["chunk_count"]):
        failures.append(f"chunks header {chunks_reported} != {item['chunk_count']}")
    if direct_hits != int(item["chunk_count"]):
        failures.append(f"direct hits {direct_hits} != {item['chunk_count']}")
    if cache_hits != 0:
        failures.append(f"cache hits {cache_hits} != 0")
    if payload_bytes != int(item["bytes"]):
        failures.append(f"payload bytes {payload_bytes} != {item['bytes']}")
    if fanout_requested != fanout:
        failures.append(f"fanout requested header {fanout_requested} != {fanout}")
    if fanout_effective != expected_effective:
        failures.append(
            f"fanout effective header {fanout_effective} != {expected_effective}"
        )
    if fanout_ms is None or aggregation_ms is None:
        failures.append("missing fanout/aggregation timing headers")

    direct_delta, cache_delta = agent_deltas(before, after)
    if len(direct_delta) != len(args._agents):
        failures.append("not all agent stats available for delta")
    elif any(value < 0 for value in direct_delta.values()):
        failures.append("agent direct counter moved backwards")
    elif sum(direct_delta.values()) != int(item["chunk_count"]):
        failures.append(
            f"agent direct-hit delta {sum(direct_delta.values())} != {item['chunk_count']}"
        )
    if any(value != 0 for value in cache_delta.values()):
        failures.append("agent cache counter changed under direct policy")

    spread = sum(1 for value in direct_delta.values() if value > 0)
    return {
        "experiment_id": "E4",
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "code_commit": args.code_commit,
        "agent_commit": args.agent_commit,
        "agent_binary_sha256": args.agent_sha256,
        "xclbin_sha256": args.xclbin_sha256,
        "dataset_sha256": item["sha256"],
        "file_size_mib": item["size_mib"],
        "file_size": item["bytes"],
        "record_count": item["records"],
        "chunk_count": item["chunk_count"],
        "replication": args.replication,
        "replica_count_min": item["replica_count_min"],
        "replica_count_max": item["replica_count_max"],
        "csd_replica_count_min": item["csd_replica_count_min"],
        "csd_replica_count_max": item["csd_replica_count_max"],
        "csd_replica_hosts": item["csd_replica_hosts"],
        "topology": args.topology,
        "cpu_limit": "unlimited",
        "bandwidth_limit": "unlimited",
        "cache_state": "warm",
        "operator": args.operator,
        "path": "p2p-direct",
        "concurrency": 1,
        "fanout_requested": fanout,
        "fanout_effective": fanout_effective,
        "repetition": repetition,
        "order_position": position,
        "rng_seed": rng_seed,
        "http_status": status,
        "expected_result": expected,
        "observed_result": observed,
        "latency_ms": f"{latency_ms:.3f}",
        "fanout_ms": "" if fanout_ms is None else f"{fanout_ms:.3f}",
        "aggregation_ms": "" if aggregation_ms is None else f"{aggregation_ms:.3f}",
        "dispatch_ms": "" if dispatch_ms is None else dispatch_ms,
        "read_ms": "" if read_ms is None else read_ms,
        "kernel_ms": "" if kernel_ms is None else kernel_ms,
        "returned_bytes": len(body),
        "direct_hits": "" if direct_hits is None else direct_hits,
        "cache_hits": "" if cache_hits is None else cache_hits,
        "agent_direct_hits": format_agent_deltas(direct_delta),
        "agent_cache_hits": format_agent_deltas(cache_delta),
        "agent_spread": spread,
        "status": "PASS" if not failures else "FAIL",
        "failure_reason": "; ".join(failures),
    }


def write_rows(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--operator", choices=OPERATORS, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--filer", default="http://192.168.0.9:8888")
    parser.add_argument("--master", default="http://192.168.0.9:9333")
    parser.add_argument(
        "--agent-urls",
        default="http://192.168.0.10:18090,http://192.168.0.11:18090",
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--reps", type=int, default=5)
    parser.add_argument("--replication", default="002")
    parser.add_argument("--chunk-counts", default="1,4,8,16,32")
    parser.add_argument("--fanouts", default="1,2,4,8")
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

    args._manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    args._agents = agent_specs(args.agent_urls)
    if len(args._agents) != 2:
        raise SystemExit("E4 expects exactly two CSD agent URLs")
    args._csd_ips = {urllib.parse.urlparse(base).hostname for _, base in args._agents}

    chunk_counts = [int(value) for value in args.chunk_counts.split(",") if value]
    fanouts = [int(value) for value in args.fanouts.split(",") if value]
    prepared = {}
    for chunks in chunk_counts:
        key = str(chunks)
        if key not in args._manifest["files"]:
            raise SystemExit(f"manifest has no entry for {chunks} chunks")
        item = args._manifest["files"][key]
        if int(item["chunk_count"]) != chunks:
            raise SystemExit(f"manifest chunk count mismatch for {chunks}")
        layout = upload_file(args, item)
        prepared[chunks] = {**item, **layout}
        print(
            f"[E4] prepared chunks={chunks} size={item['size_mib']}MiB "
            f"replicas={prepared[chunks]['replica_count_min']}x "
            f"csd_replicas={prepared[chunks]['csd_replica_count_min']}x",
            flush=True,
        )

    combos = [(chunks, fanout) for chunks in chunk_counts for fanout in fanouts]
    for chunks, fanout in combos:
        row = measurement_row(
            args, prepared[chunks], fanout, repetition=0,
            position=0, rng_seed=0,
        )
        if row["status"] != "PASS":
            raise RuntimeError(
                f"warmup failed operator={args.operator} chunks={chunks} "
                f"fanout={fanout}: {row['failure_reason']}"
            )
        print(
            f"[E4] warmup operator={args.operator} chunks={chunks} "
            f"fanout={fanout} latency_ms={row['latency_ms']}",
            flush=True,
        )

    rows = []
    for repetition in range(1, args.reps + 1):
        seed = stable_seed(("E4", args.operator, repetition))
        ordered = list(combos)
        random.Random(seed).shuffle(ordered)
        for position, (chunks, fanout) in enumerate(ordered, start=1):
            row = measurement_row(
                args, prepared[chunks], fanout, repetition,
                position, seed,
            )
            rows.append(row)
            print(
                f"[E4] operator={args.operator} chunks={chunks} "
                f"fanout={fanout} rep={repetition} "
                f"latency_ms={row['latency_ms']} "
                f"fanout_ms={row['fanout_ms']} agg_ms={row['aggregation_ms']} "
                f"spread={row['agent_spread']} {row['status']}",
                flush=True,
            )

    write_rows(args.output, rows)
    failures = [row for row in rows if row["status"] != "PASS"]
    print(
        f"[E4] operator={args.operator} rows={len(rows)} failures={len(failures)}",
        flush=True,
    )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
