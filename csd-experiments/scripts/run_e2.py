#!/usr/bin/env python3
"""Measure one E2 data-path strategy on the SmartSSD CSD agent.

The workload is the real-image Top-K operator. For each size and storage layout
(aligned payload or a real needle layout), the page cache is explicitly placed
into the requested cold/warm state before every timed request.
"""

import argparse
import csv
import hashlib
import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


MIB = 1024 * 1024
STRATEGIES = {
    "p2p-buffered": {"cache_policy": "buffered", "memory_path": "p2p"},
    "xrt-host-buffer": {"cache_policy": "buffered", "memory_path": "xrt-host"},
    "p2p-direct": {"cache_policy": "direct", "memory_path": "p2p"},
    "p2p-auto": {"cache_policy": "auto", "memory_path": "p2p"},
}

FIELDS = (
    "experiment_id",
    "date",
    "code_commit",
    "agent_commit",
    "agent_binary_sha256",
    "xclbin_sha256",
    "dataset_sha256",
    "payload_sha256",
    "file_sha256",
    "payload_size",
    "file_size",
    "alignment_overhead_bytes",
    "chunk_count",
    "replication",
    "topology",
    "cpu_limit",
    "bandwidth_limit",
    "cache_state",
    "path",
    "memory_path",
    "cache_policy",
    "layout",
    "payload_offset",
    "read_offset",
    "read_size",
    "payload_shift",
    "concurrency",
    "repetition",
    "sequence",
    "expected_result",
    "observed_result",
    "http_status",
    "latency_ms",
    "agent_total_us",
    "read_ms",
    "read_us",
    "h2d_ms",
    "h2d_us",
    "kernel_ms",
    "kernel_us",
    "aggregation_ms",
    "returned_bytes",
    "reported_path",
    "reported_read_bytes",
    "reported_direct",
    "reported_cache_hit",
    "direct_hit_delta",
    "cache_hit_delta",
    "cache_control_attempts",
    "cache_control_elapsed_us",
    "cache_before_pages",
    "cache_after_pages",
    "cache_total_pages",
    "status",
    "failure_reason",
)


def post_json(url, payload, timeout=300):
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError as error:
        raw = error.read()
        status = error.code
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    return status, raw, elapsed_ms


def get_json(url, timeout=60):
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.load(response)


def set_cache_state(agent, data_file, offset, size, cache_state, attempts=5):
    action = "evict" if cache_state == "cold" else "warm"
    last = None
    for attempt in range(1, attempts + 1):
        status, raw, elapsed_ms = post_json(
            agent.rstrip("/") + "/v1/cache-control",
            {
                "action": action,
                "file": data_file,
                "offset": offset,
                "size": size,
            },
        )
        if status != 200:
            raise RuntimeError(
                f"cache-control {action} failed: HTTP {status}: "
                f"{raw.decode(errors='replace')[:300]}"
            )
        last = json.loads(raw)
        after = last["after"]
        valid = (
            after["resident_pages"] == 0
            if cache_state == "cold"
            else bool(after["resident"])
        )
        if valid:
            return last, attempt, elapsed_ms
        time.sleep(0.05)
    raise RuntimeError(
        f"could not establish {cache_state} cache state after {attempts} tries: {last}"
    )


def compute_request(
    strategy, agent, query_base64, dataset, layout, cache_state, sequence
):
    expected_path = {
        "p2p-buffered": "buffered",
        "xrt-host-buffer": "buffered",
        "p2p-direct": "direct",
        "p2p-auto": "cache" if cache_state == "warm" else "direct",
    }[strategy]
    expected_memory = STRATEGIES[strategy]["memory_path"]
    expected_cache_policy = STRATEGIES[strategy]["cache_policy"]

    control, control_attempts, control_ms = set_cache_state(
        agent,
        layout["path"],
        layout["read_offset"],
        layout["read_size"],
        cache_state,
    )
    stats_before = get_json(agent.rstrip("/") + "/v1/stats")
    request_body = {
        "operation": "real_image_topk",
        "data_file": layout["path"],
        "offset": layout["payload_offset"],
        "size": dataset["payload_size"],
        "read_offset": layout["read_offset"],
        "read_size": layout["read_size"],
        "payload_shift": layout["payload_shift"],
        "params": {
            "k": "5",
            "rec": "4096",
            "base_off": "0",
            "snap": f"e2-{sequence}",
            "q": query_base64,
            "ncookie": str(layout["cookie"]),
            "nid": str(layout["needle_id"]),
            "csize": str(dataset["payload_size"]),
        },
    }

    status, raw, wall_ms = post_json(
        agent.rstrip("/") + "/v1/compute", request_body
    )
    stats_after = get_json(agent.rstrip("/") + "/v1/stats")
    text = raw.decode(errors="replace")
    try:
        response = json.loads(text)
    except json.JSONDecodeError:
        response = {"error": text}

    failures = []
    if status != 200:
        failures.append(f"HTTP {status}: {text[:240]}")
    observed = response.get("result", "")
    if observed != dataset["expected_result"]:
        failures.append(
            f"Top-K mismatch: observed={observed!r}, "
            f"expected={dataset['expected_result']!r}"
        )
    reported_path = response.get("path", "")
    if not reported_path.startswith(expected_path):
        failures.append(
            f"reported path {reported_path!r} does not start with {expected_path!r}"
        )
    if response.get("memory_path") != expected_memory:
        failures.append(
            f"memory path {response.get('memory_path')!r} != {expected_memory!r}"
        )
    if stats_before.get("cache_policy") != expected_cache_policy:
        failures.append(
            f"agent cache policy {stats_before.get('cache_policy')!r} != "
            f"{expected_cache_policy!r}"
        )
    if stats_before.get("memory_path") != expected_memory:
        failures.append(
            f"agent memory path {stats_before.get('memory_path')!r} != "
            f"{expected_memory!r}"
        )

    direct_delta = stats_after["direct_hits"] - stats_before["direct_hits"]
    cache_delta = stats_after["cache_hits"] - stats_before["cache_hits"]
    expected_direct_delta = 1 if (
        strategy == "p2p-direct" or (strategy == "p2p-auto" and cache_state == "cold")
    ) else 0
    expected_cache_delta = 1 if (
        strategy == "p2p-auto" and cache_state == "warm"
    ) else 0
    if direct_delta != expected_direct_delta:
        failures.append(
            f"direct hit delta {direct_delta} != {expected_direct_delta}"
        )
    if cache_delta != expected_cache_delta:
        failures.append(
            f"cache hit delta {cache_delta} != {expected_cache_delta}"
        )
    if response.get("read_bytes") != layout["read_size"]:
        failures.append(
            f"reported read bytes {response.get('read_bytes')} != "
            f"{layout['read_size']}"
        )
    h2d_us = int(response.get("h2d_us", 0) or 0)
    if expected_memory == "xrt-host" and h2d_us <= 0:
        failures.append("XRT host-buffer path reported no H2D migration time")
    if expected_memory == "p2p" and h2d_us != 0:
        failures.append("P2P path unexpectedly reported H2D migration time")

    return {
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "cache_state": cache_state,
        "expected_result": dataset["expected_result"],
        "observed_result": observed,
        "http_status": status,
        "latency_ms": f"{wall_ms:.3f}",
        "agent_total_us": response.get("total_us", ""),
        "read_ms": response.get("read_ms", ""),
        "read_us": response.get("read_us", ""),
        "h2d_ms": response.get("h2d_ms", ""),
        "h2d_us": response.get("h2d_us", ""),
        "kernel_ms": response.get("kernel_ms", ""),
        "kernel_us": response.get("kernel_us", ""),
        "aggregation_ms": "0",
        "returned_bytes": len(raw),
        "reported_path": reported_path,
        "reported_read_bytes": response.get("read_bytes", ""),
        "reported_direct": response.get("direct", ""),
        "reported_cache_hit": response.get("cache_hit", ""),
        "direct_hit_delta": direct_delta,
        "cache_hit_delta": cache_delta,
        "cache_control_attempts": control_attempts,
        "cache_control_elapsed_us": control["elapsed_us"],
        "cache_before_pages": control["before"]["resident_pages"],
        "cache_after_pages": control["after"]["resident_pages"],
        "cache_total_pages": control["after"]["total_pages"],
        "status": "PASS" if not failures else "FAIL",
        "failure_reason": "; ".join(failures),
    }


def warm_up(agent, manifest):
    dataset = next(item for item in manifest["datasets"] if item["size_mib"] == 4)
    layout = dataset["layouts"]["aligned"]
    set_cache_state(agent, layout["path"], layout["read_offset"], layout["read_size"], "warm")
    request_body = {
        "operation": "real_image_topk",
        "data_file": layout["path"],
        "offset": layout["payload_offset"],
        "size": dataset["payload_size"],
        "read_offset": layout["read_offset"],
        "read_size": layout["read_size"],
        "payload_shift": layout["payload_shift"],
        "params": {
            "k": "5",
            "rec": "4096",
            "base_off": "0",
            "snap": "e2-warmup",
            "q": manifest["query_base64"],
            "ncookie": str(layout["cookie"]),
            "nid": str(layout["needle_id"]),
            "csize": str(dataset["payload_size"]),
        },
    }
    status, raw, elapsed_ms = post_json(agent.rstrip("/") + "/v1/compute", request_body)
    if status != 200:
        raise RuntimeError(
            f"warm-up compute failed: HTTP {status}: "
            f"{raw.decode(errors='replace')[:300]}"
        )
    response = json.loads(raw)
    if response.get("result") != dataset["expected_result"]:
        raise RuntimeError("warm-up Top-K result mismatch")
    return elapsed_ms


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--strategy", choices=tuple(STRATEGIES), required=True)
    parser.add_argument("--agent", required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--repetitions", type=int, default=9)
    parser.add_argument("--partial", type=Path)
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--smoke-size", type=int, choices=(4, 16, 64, 256), default=4)
    parser.add_argument("--code-commit", default="working-tree")
    parser.add_argument("--agent-commit", default="working-tree-build")
    parser.add_argument("--agent-binary-sha256", required=True)
    parser.add_argument("--xclbin-sha256", required=True)
    parser.add_argument(
        "--topology",
        default="tan11-smartssd-agent;cpu-affinity=24;bandwidth=unlimited",
    )
    args = parser.parse_args()
    if not args.smoke and args.repetitions < 9:
        raise SystemExit("E2 requires at least 9 repetitions per configuration")
    if not args.smoke and args.partial is None:
        raise SystemExit("--partial is required unless --smoke is used")

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    warmup_ms = warm_up(args.agent, manifest)
    print(
        f"[E2] strategy={args.strategy} agent={args.agent} "
        f"warmup={warmup_ms:.3f} ms",
        flush=True,
    )
    if args.smoke:
        dataset = next(
            item for item in manifest["datasets"] if item["size_mib"] == args.smoke_size
        )
        layout = dataset["layouts"]["aligned"]
        failures = []
        for sequence, cache_state in enumerate(("cold", "warm"), start=1):
            result = compute_request(
                args.strategy,
                args.agent,
                manifest["query_base64"],
                dataset,
                layout,
                cache_state,
                sequence,
            )
            print(
                f"[E2-smoke] strategy={args.strategy} cache={cache_state} "
                f"wall={result['latency_ms']} ms path={result['reported_path']} "
                f"read={result['read_us']} us h2d={result['h2d_us']} us "
                f"kernel={result['kernel_us']} us {result['status']}",
                flush=True,
            )
            if result["status"] != "PASS":
                failures.append(
                    f"{cache_state}: {result['failure_reason']}"
                )
        return 1 if failures else 0

    rows = []
    sequence = 0
    for dataset in manifest["datasets"]:
        for layout_name in ("aligned", "needle"):
            layout = dataset["layouts"][layout_name]
            for cache_state in ("cold", "warm"):
                for repetition in range(1, args.repetitions + 1):
                    sequence += 1
                    result = compute_request(
                        args.strategy,
                        args.agent,
                        manifest["query_base64"],
                        dataset,
                        layout,
                        cache_state,
                        sequence,
                    )
                    row = {field: "" for field in FIELDS}
                    row.update({
                        "experiment_id": "E2",
                        "code_commit": args.code_commit,
                        "agent_commit": args.agent_commit,
                        "agent_binary_sha256": args.agent_binary_sha256,
                        "xclbin_sha256": args.xclbin_sha256,
                        "dataset_sha256": dataset["payload_sha256"],
                        "payload_sha256": dataset["payload_sha256"],
                        "file_sha256": layout["file_sha256"],
                        "payload_size": dataset["payload_size"],
                        "file_size": layout["file_size"],
                        "alignment_overhead_bytes": (
                            layout["read_size"] - dataset["payload_size"]
                        ),
                        "chunk_count": 1,
                        "replication": "isolated",
                        "topology": args.topology,
                        "cpu_limit": "pinned-cpu-24",
                        "bandwidth_limit": "unlimited",
                        "path": args.strategy,
                        "memory_path": STRATEGIES[args.strategy]["memory_path"],
                        "cache_policy": STRATEGIES[args.strategy]["cache_policy"],
                        "layout": layout_name,
                        "payload_offset": layout["payload_offset"],
                        "read_offset": layout["read_offset"],
                        "read_size": layout["read_size"],
                        "payload_shift": layout["payload_shift"],
                        "concurrency": 1,
                        "repetition": repetition,
                        "sequence": sequence,
                    })
                    row.update(result)
                    rows.append(row)
                    print(
                        f"[E2] seq={sequence:03d} size={dataset['size_mib']:3d}MiB "
                        f"layout={layout_name:7s} cache={cache_state:4s} "
                        f"rep={repetition:02d} wall={row['latency_ms']} ms "
                        f"read={row['read_ms']} ms h2d={row['h2d_ms']} ms "
                        f"kernel={row['kernel_ms']} ms path={row['reported_path']} "
                        f"{row['status']}",
                        flush=True,
                    )

    args.partial.parent.mkdir(parents=True, exist_ok=True)
    with args.partial.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    failures = [row for row in rows if row["status"] != "PASS"]
    print(
        f"[E2] strategy={args.strategy} rows={len(rows)} failures={len(failures)}",
        flush=True,
    )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
