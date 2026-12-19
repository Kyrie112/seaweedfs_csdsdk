#!/usr/bin/env python3
"""Run the E7 adaptive-cache strategy matrix and cache-bootstrap experiment."""

import argparse
import base64
import csv
import json
import random
import shlex
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


CACHE_STATES = ("cold", "partial50", "hot")
STRATEGIES = ("buffered", "direct", "auto")
PAGE_SIZE = 4096
FIELDS = (
    "experiment_id",
    "phase",
    "strategy",
    "cache_policy",
    "memory_path",
    "warm_method",
    "cache_state",
    "bootstrap_step",
    "date",
    "code_commit",
    "agent_commit",
    "agent_binary_sha256",
    "xclbin_sha256",
    "dataset_sha256",
    "file_sha256",
    "file_size",
    "payload_size",
    "chunk_count",
    "replication",
    "topology",
    "cpu_limit",
    "bandwidth_limit",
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
    "probe_ms",
    "probe_us",
    "read_ms",
    "read_us",
    "h2d_ms",
    "kernel_ms",
    "kernel_us",
    "aggregation_ms",
    "returned_bytes",
    "reported_path",
    "expected_path",
    "selection_correct",
    "reported_direct",
    "reported_cache_hit",
    "direct_hit_delta",
    "direct_miss_delta",
    "cache_hit_delta",
    "cache_miss_delta",
    "cache_partial_delta",
    "probe_error_delta",
    "cache_state_attempts",
    "cache_state_control_us",
    "residency_before_pages",
    "residency_after_pages",
    "residency_total_pages",
    "residency_before_fraction",
    "status",
    "failure_reason",
)


def post_json(url, payload, timeout=600):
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


def cache_control(agent, action, dataset):
    status, raw, wall_ms = post_json(
        agent.rstrip("/") + "/v1/cache-control",
        {
            "action": action,
            "file": dataset["path"],
            "offset": dataset["read_offset"],
            "size": dataset["read_size"],
        },
    )
    if status != 200:
        raise RuntimeError(
            f"cache-control {action} failed: HTTP {status}: "
            f"{raw.decode(errors='replace')[:300]}"
        )
    result = json.loads(raw)
    result["client_ms"] = wall_ms
    return result


def inspect_cache(agent, dataset):
    return cache_control(agent, "inspect", dataset)["after"]


def partial_size(dataset):
    half = dataset["read_size"] // 2
    aligned = (half // PAGE_SIZE) * PAGE_SIZE
    if aligned <= 0:
        aligned = PAGE_SIZE
    return min(max(aligned, PAGE_SIZE), dataset["read_size"] - PAGE_SIZE)


def establish_cache_state(agent, dataset, cache_state):
    total_attempts = 0
    total_us = 0
    last = None
    for _ in range(4):
        if cache_state == "cold":
            result = cache_control(agent, "evict", dataset)
            total_attempts += 1
            total_us += int(result.get("elapsed_us", 0))
        elif cache_state == "hot":
            result = cache_control(agent, "warm", dataset)
            total_attempts += 1
            total_us += int(result.get("elapsed_us", 0))
        elif cache_state == "partial50":
            result = cache_control(agent, "evict", dataset)
            total_attempts += 1
            total_us += int(result.get("elapsed_us", 0))
            partial = {
                **dataset,
                "read_size": partial_size(dataset),
            }
            result = cache_control(agent, "warm", partial)
            total_attempts += 1
            total_us += int(result.get("elapsed_us", 0))
        else:
            raise RuntimeError(f"unknown cache state: {cache_state}")

        inspected = cache_control(agent, "inspect", dataset)
        total_attempts += 1
        total_us += int(inspected.get("elapsed_us", 0))
        last = inspected["after"]
        resident = int(last["resident_pages"])
        total = int(last["total_pages"])
        if cache_state == "cold" and resident == 0:
            return last, total_attempts, total_us
        if cache_state == "hot" and resident == total:
            return last, total_attempts, total_us
        if cache_state == "partial50" and 0 < resident < total:
            return last, total_attempts, total_us
        time.sleep(0.05)
    raise RuntimeError(f"could not establish {cache_state} cache state: {last}")


def ordinary_read(args, dataset):
    if not args.ssh_key or not args.remote_host:
        raise RuntimeError("ordinary-read bootstrap requires --ssh-key and --remote-host")
    command = (
        f"dd if={shlex.quote(dataset['path'])} of=/dev/null "
        f"iflag=skip_bytes,count_bytes skip={dataset['read_offset']} "
        f"count={dataset['read_size']} bs=1048576 status=none"
    )
    completed = subprocess.run(
        [
            "ssh", "-i", str(args.ssh_key),
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=no",
            "-o", "ConnectTimeout=10",
            f"{args.remote_user}@{args.remote_host}", command,
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=600,
    )
    return completed.stderr.strip()


def integer_field(mapping, name):
    value = mapping.get(name)
    if value is None:
        raise RuntimeError(f"missing agent field: {name}")
    try:
        return int(value)
    except (TypeError, ValueError) as error:
        raise RuntimeError(f"non-integer agent field {name}={value!r}") from error


def expected_path_for(strategy, cache_state, phase, warm_method):
    if phase == "bootstrap" and warm_method == "ordinary-read":
        return "cache"
    if strategy == "buffered":
        return "buffered"
    if strategy == "direct":
        return "direct"
    if cache_state == "hot":
        return "cache"
    return "direct"


def compute_once(
    args,
    manifest,
    dataset,
    strategy,
    phase,
    cache_state,
    warm_method,
    repetition,
    sequence,
    before_residency,
    state_attempts,
    state_control_us,
    bootstrap_step="",
):
    expected_path = expected_path_for(strategy, cache_state, phase, warm_method)
    expected_result = dataset["expected_result"]
    stats_before = get_json(args.agent.rstrip("/") + "/v1/stats")
    request_body = {
        "operation": "real_image_topk",
        "data_file": dataset["path"],
        "offset": dataset["payload_offset"],
        "size": dataset["payload_size"],
        "read_offset": dataset["read_offset"],
        "read_size": dataset["read_size"],
        "payload_shift": dataset["payload_shift"],
        "params": {
            "k": str(manifest["topk"]),
            "rec": str(manifest["record_size"]),
            "base_off": "0",
            "snap": f"e7-{phase}-{sequence}",
            "q": manifest["query_base64"],
            "ncookie": str(dataset["cookie"]),
            "nid": str(dataset["needle_id"]),
            "csize": str(dataset["payload_size"]),
        },
    }
    status, raw, wall_ms = post_json(
        args.agent.rstrip("/") + "/v1/compute", request_body
    )
    stats_after = get_json(args.agent.rstrip("/") + "/v1/stats")
    after_residency = inspect_cache(args.agent, dataset)
    text = raw.decode("utf-8", "replace")
    try:
        response = json.loads(text)
    except json.JSONDecodeError:
        response = {"error": text}

    failures = []
    if status != 200:
        failures.append(f"HTTP {status}: {text[:240]}")
    observed = response.get("result", "")
    if observed != expected_result:
        failures.append(
            f"Top-K mismatch: observed={observed!r} expected={expected_result!r}"
        )
    reported_path = response.get("path", "")
    reported_base = reported_path.split("+", 1)[0]
    selection_correct = reported_base == expected_path
    if not selection_correct:
        failures.append(
            f"path selection {reported_path!r} != expected {expected_path!r}"
        )
    if response.get("memory_path") != "p2p":
        failures.append(f"memory_path={response.get('memory_path')!r} != 'p2p'")
    if stats_before.get("cache_policy") != strategy:
        failures.append(
            f"agent cache policy {stats_before.get('cache_policy')!r} != {strategy!r}"
        )

    try:
        direct_delta = integer_field(stats_after, "direct_hits") - integer_field(stats_before, "direct_hits")
        direct_miss_delta = integer_field(stats_after, "direct_misses") - integer_field(stats_before, "direct_misses")
        cache_delta = integer_field(stats_after, "cache_hits") - integer_field(stats_before, "cache_hits")
        miss_delta = integer_field(stats_after, "cache_misses") - integer_field(stats_before, "cache_misses")
        partial_delta = integer_field(stats_after, "cache_partial") - integer_field(stats_before, "cache_partial")
        probe_error_delta = integer_field(stats_after, "probe_errors") - integer_field(stats_before, "probe_errors")
    except RuntimeError as error:
        direct_delta = direct_miss_delta = cache_delta = miss_delta = partial_delta = probe_error_delta = ""
        failures.append(str(error))

    if direct_miss_delta != 0:
        failures.append(f"unexpected O_DIRECT open miss delta: {direct_miss_delta}")
    if probe_error_delta != 0:
        failures.append(f"unexpected probe-error delta: {probe_error_delta}")

    if strategy == "buffered":
        expected_direct = expected_cache = 0
    elif strategy == "direct":
        expected_direct, expected_cache = 1, 0
    elif expected_path == "cache":
        expected_direct, expected_cache = 0, 1
    else:
        expected_direct, expected_cache = 1, 0
    if direct_delta != expected_direct:
        failures.append(f"direct delta {direct_delta} != {expected_direct}")
    if cache_delta != expected_cache:
        failures.append(f"cache-hit delta {cache_delta} != {expected_cache}")

    if strategy == "auto" and cache_delta == 0:
        if phase == "bootstrap" and warm_method == "compute-only" and str(bootstrap_step) != "1":
            if direct_delta != 1 or miss_delta + partial_delta != 1:
                failures.append(
                    f"compute-only step {bootstrap_step} should remain direct with a miss/partial probe"
                )
        elif cache_state == "partial50":
            if partial_delta != 1 or miss_delta != 0:
                failures.append(
                    f"partial probe deltas: miss={miss_delta} partial={partial_delta}"
                )
        else:
            if miss_delta != 1 or partial_delta != 0:
                failures.append(
                    f"cold probe deltas: miss={miss_delta} partial={partial_delta}"
                )

    if response.get("read_bytes") != dataset["read_size"]:
        failures.append(
            f"read_bytes={response.get('read_bytes')} != {dataset['read_size']}"
        )
    try:
        if integer_field(response, "h2d_us") != 0:
            failures.append(f"P2P request reported h2d_us={response.get('h2d_us')}")
    except RuntimeError as error:
        failures.append(str(error))

    probe_us = response.get("probe_us")
    if probe_us is None:
        failures.append("compute response lacks probe_us")
        probe_us = ""
    elif strategy != "auto" and int(probe_us) != 0:
        failures.append(f"non-auto policy reported probe_us={probe_us}")

    before_pages = int(before_residency["resident_pages"])
    before_total = int(before_residency["total_pages"])
    after_pages = int(after_residency["resident_pages"])
    after_total = int(after_residency["total_pages"])
    if phase == "bootstrap" and warm_method == "compute-only" and after_pages == after_total:
        failures.append("compute-only auto unexpectedly populated the full page-cache window")

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return {
        "experiment_id": "E7",
        "phase": phase,
        "strategy": strategy,
        "cache_policy": strategy,
        "memory_path": "p2p",
        "warm_method": warm_method,
        "cache_state": cache_state,
        "bootstrap_step": bootstrap_step,
        "date": now,
        "code_commit": args.code_commit,
        "agent_commit": args.agent_commit,
        "agent_binary_sha256": args.agent_binary_sha256,
        "xclbin_sha256": args.xclbin_sha256,
        "dataset_sha256": dataset["payload_sha256"],
        "file_sha256": dataset["file_sha256"],
        "file_size": dataset["file_size"],
        "payload_size": dataset["payload_size"],
        "chunk_count": 1,
        "replication": "isolated-agent",
        "topology": args.topology,
        "cpu_limit": f"pinned-cpu-{args.device_cpuset}",
        "bandwidth_limit": "unlimited",
        "layout": dataset["layout"],
        "payload_offset": dataset["payload_offset"],
        "read_offset": dataset["read_offset"],
        "read_size": dataset["read_size"],
        "payload_shift": dataset["payload_shift"],
        "concurrency": 1,
        "repetition": repetition,
        "sequence": sequence,
        "expected_result": expected_result,
        "observed_result": observed,
        "http_status": status,
        "latency_ms": f"{wall_ms:.3f}",
        "agent_total_us": response.get("total_us", ""),
        "probe_ms": response.get("probe_ms", ""),
        "probe_us": probe_us,
        "read_ms": response.get("read_ms", ""),
        "read_us": response.get("read_us", ""),
        "h2d_ms": response.get("h2d_ms", ""),
        "kernel_ms": response.get("kernel_ms", ""),
        "kernel_us": response.get("kernel_us", ""),
        "aggregation_ms": "0",
        "returned_bytes": len(raw),
        "reported_path": reported_path,
        "expected_path": expected_path,
        "selection_correct": str(selection_correct).lower(),
        "reported_direct": response.get("direct", ""),
        "reported_cache_hit": response.get("cache_hit", ""),
        "direct_hit_delta": direct_delta,
        "direct_miss_delta": direct_miss_delta,
        "cache_hit_delta": cache_delta,
        "cache_miss_delta": miss_delta,
        "cache_partial_delta": partial_delta,
        "probe_error_delta": probe_error_delta,
        "cache_state_attempts": state_attempts,
        "cache_state_control_us": state_control_us,
        "residency_before_pages": before_pages,
        "residency_after_pages": after_pages,
        "residency_total_pages": after_total,
        "residency_before_fraction": f"{before_pages / before_total:.6f}" if before_total else "0",
        "status": "PASS" if not failures else "FAIL",
        "failure_reason": "; ".join(failures),
    }


def warm_up(args, manifest):
    dataset = next(item for item in manifest["datasets"] if item["size_mib"] == 4)
    before, attempts, control_us = establish_cache_state(args.agent, dataset, "cold")
    row = compute_once(
        args, manifest, dataset, args.strategy, "warmup", "cold", "cache-control",
        0, 0, before, attempts, control_us,
    )
    if row["status"] != "PASS":
        raise RuntimeError(f"warm-up failed: {row['failure_reason']}")
    return row


def run_matrix(args, manifest, rows, sequence_start):
    datasets = manifest["datasets"]
    configs = [
        (dataset, state, repetition)
        for dataset in datasets
        for state in CACHE_STATES
        for repetition in range(1, args.repetitions + 1)
    ]
    seed = {"buffered": 7101, "direct": 7202, "auto": 7303}[args.strategy]
    random.Random(seed).shuffle(configs)
    sequence = sequence_start
    for dataset, state, repetition in configs:
        sequence += 1
        before, attempts, control_us = establish_cache_state(
            args.agent, dataset, state
        )
        row = compute_once(
            args, manifest, dataset, args.strategy, "matrix", state,
            "cache-control", repetition, sequence, before, attempts, control_us,
        )
        rows.append(row)
        print(
            f"[E7] phase=matrix strategy={args.strategy:8s} "
            f"size={dataset['size_mib']:3d}MiB state={state:9s} "
            f"rep={repetition} path={row['reported_path']} "
            f"latency={row['latency_ms']}ms probe={row['probe_us']}us "
            f"{row['status']}",
            flush=True,
        )
    return sequence


def run_bootstrap(args, manifest, rows, sequence_start):
    if args.strategy != "auto":
        return sequence_start
    sequence = sequence_start
    for dataset in manifest["datasets"]:
        for repetition in range(1, args.repetitions + 1):
            before, attempts, control_us = establish_cache_state(
                args.agent, dataset, "cold"
            )
            for step in range(1, 4):
                if step > 1:
                    inspected = cache_control(args.agent, "inspect", dataset)
                    before = inspected["after"]
                    attempts += 1
                    control_us += int(inspected.get("elapsed_us", 0))
                sequence += 1
                row = compute_once(
                    args, manifest, dataset, "auto", "bootstrap", "cold",
                    "compute-only", repetition, sequence, before, attempts,
                    control_us, bootstrap_step=step,
                )
                rows.append(row)
                print(
                    f"[E7] phase=bootstrap mode=compute-only "
                    f"size={dataset['size_mib']:3d}MiB step={step} "
                    f"rep={repetition} path={row['reported_path']} "
                    f"pages={row['residency_after_pages']}/{row['residency_total_pages']} "
                    f"latency={row['latency_ms']}ms {row['status']}",
                    flush=True,
                )

            before, attempts, control_us = establish_cache_state(
                args.agent, dataset, "cold"
            )
            ordinary_error = ordinary_read(args, dataset)
            inspected = cache_control(args.agent, "inspect", dataset)
            before = inspected["after"]
            attempts += 1
            control_us += int(inspected.get("elapsed_us", 0))
            if int(before["resident_pages"]) != int(before["total_pages"]):
                raise RuntimeError(
                    f"ordinary read did not populate cache for {dataset['size_mib']} MiB: "
                    f"{before['resident_pages']}/{before['total_pages']}"
                )
            sequence += 1
            row = compute_once(
                args, manifest, dataset, "auto", "bootstrap", "cold",
                "ordinary-read", repetition, sequence, before, attempts,
                control_us, bootstrap_step="after-read",
            )
            if ordinary_error:
                row["failure_reason"] = (
                    row["failure_reason"] + "; " if row["failure_reason"] else ""
                ) + f"dd stderr={ordinary_error[:160]}"
                row["status"] = "FAIL"
            rows.append(row)
            print(
                f"[E7] phase=bootstrap mode=ordinary-read "
                f"size={dataset['size_mib']:3d}MiB rep={repetition} "
                f"pages={row['residency_before_pages']}/{row['residency_total_pages']} "
                f"path={row['reported_path']} latency={row['latency_ms']}ms "
                f"{row['status']}",
                flush=True,
            )
    return sequence


def write_rows(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--strategy", choices=STRATEGIES, required=True)
    parser.add_argument("--phase", default="matrix,bootstrap")
    parser.add_argument("--agent", required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--partial", type=Path, required=True)
    parser.add_argument("--code-commit", default="working-tree")
    parser.add_argument("--agent-commit", default="working-tree-build")
    parser.add_argument("--agent-binary-sha256", required=True)
    parser.add_argument("--xclbin-sha256", required=True)
    parser.add_argument("--device-cpuset", default="24")
    parser.add_argument("--topology", default="tan11-smartssd-agent;cpu-affinity=24;p2p")
    parser.add_argument("--remote-host", default="")
    parser.add_argument("--remote-user", default="dess")
    parser.add_argument("--ssh-key", type=Path)
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()

    phases = {item.strip() for item in args.phase.split(",") if item.strip()}
    if not phases or not phases.issubset({"matrix", "bootstrap"}):
        raise SystemExit("--phase must contain matrix and/or bootstrap")
    if args.smoke:
        args.repetitions = 1
    elif args.repetitions < 3:
        raise SystemExit("E7 formal run requires at least 3 repetitions")

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    if args.smoke:
        manifest["datasets"] = [
            item for item in manifest["datasets"] if item["size_mib"] == 4
        ]
    warm_up(args, manifest)
    rows = []
    sequence = 0
    if "matrix" in phases:
        sequence = run_matrix(args, manifest, rows, sequence)
    if "bootstrap" in phases:
        sequence = run_bootstrap(args, manifest, rows, sequence)
    write_rows(args.partial, rows)
    failures = [row for row in rows if row["status"] == "FAIL"]
    print(
        f"[E7] strategy={args.strategy} rows={len(rows)} failures={len(failures)}",
        flush=True,
    )
    for row in failures[:10]:
        print(
            f"[E7] FAIL phase={row['phase']} size={row['payload_size']} "
            f"state={row['cache_state']} step={row['bootstrap_step']} "
            f"{row['failure_reason']}",
            flush=True,
        )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
