#!/usr/bin/env python3
"""Prepare data and run E12 stability/recovery request batches."""

import argparse
import csv
import json
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


MIB = 1024 * 1024
FULL_SIZE = 64 * MIB
CHUNK_COUNT = 8
TOP_K = 5
RECORD_SIZE = 4096
CONTENT_TYPE = "image/x-cifar10-rgb32"
DEFAULT_REMOTE_PATH = "/e12/files/gallery-64MiB.bin"

FIELDS = (
    "experiment_id",
    "date",
    "phase",
    "state",
    "cycle",
    "repetition",
    "request_index",
    "code_commit",
    "agent_commit",
    "agent_binary_sha256",
    "xclbin_sha256",
    "dataset_sha256",
    "file_size",
    "chunk_count",
    "topology",
    "replication",
    "cache_policy",
    "memory_path",
    "schedule_policy",
    "fanout_requested",
    "fanout_effective",
    "versioning",
    "http_status",
    "expected_result",
    "observed_result",
    "exact",
    "latency_ms",
    "read_ms",
    "kernel_ms",
    "aggregation_ms",
    "dispatch_ms",
    "payload_bytes",
    "returned_bytes",
    "direct_hits",
    "cache_hits",
    "csd_chunk_hits",
    "non_csd_chunk_hits",
    "selected_hosts",
    "failed_hosts",
    "reported_schedule_policy",
    "reported_consistency_level",
    "reported_versioning",
    "reported_stale_chunks",
    "fault_started_epoch_ms",
    "repair_started_epoch_ms",
    "process_ready_ms",
    "service_recovery_ms",
    "outage_duration_ms",
    "recovery_attempts",
    "outcome",
    "status",
    "failure_reason",
)


def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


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


def format_host_counts(values):
    return ";".join(f"{host}={count}" for host, count in sorted(values.items()))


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


def timed_request(url, timeout):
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


def validate_layout(args, csd_ips, expected_csd_replicas):
    status, metadata = file_metadata(args.filer, args.remote_path)
    if status != 200:
        raise RuntimeError(f"metadata {args.remote_path} returned HTTP {status}")
    chunks = metadata.get("chunks") or []
    reported_size = parse_int(metadata.get("FileSize", metadata.get("file_size")))
    if len(chunks) != CHUNK_COUNT:
        raise RuntimeError(
            f"{args.remote_path}: expected {CHUNK_COUNT} chunks, found {len(chunks)}"
        )
    if reported_size != FULL_SIZE:
        raise RuntimeError(
            f"{args.remote_path}: expected size {FULL_SIZE}, found {reported_size}"
        )
    ordered = sorted(chunks, key=lambda item: parse_int(item.get("offset")) or 0)
    output_chunks = []
    next_offset = 0
    expected_replicas = expected_replica_count(args.replication)
    for index, chunk in enumerate(ordered):
        offset = parse_int(chunk.get("offset")) or 0
        size = parse_int(chunk.get("size"))
        if size is None or size <= 0 or size % RECORD_SIZE != 0:
            raise RuntimeError(f"chunk {index}: invalid size {size}")
        if offset != next_offset:
            raise RuntimeError(f"chunk {index}: offset {offset} != {next_offset}")
        file_id = chunk.get("file_id") or chunk.get("fileId")
        if not file_id:
            raise RuntimeError(f"chunk {index}: missing file_id")
        hosts = lookup_replica_hosts(args.master, file_id)
        if len(hosts) != expected_replicas:
            raise RuntimeError(
                f"chunk {index}: replicas={len(hosts)}, expected={expected_replicas}: {hosts}"
            )
        csd_hosts = [
            host
            for host in hosts
            if urllib.parse.urlparse("http://" + host).hostname in csd_ips
        ]
        if len(csd_hosts) != expected_csd_replicas:
            raise RuntimeError(
                f"chunk {index}: CSD replicas={csd_hosts}, "
                f"expected {expected_csd_replicas}"
            )
        output_chunks.append(
            {
                "index": index,
                "offset": offset,
                "size": size,
                "file_id": file_id,
                "hosts": hosts,
                "csd_hosts": csd_hosts,
            }
        )
        next_offset += size
    if next_offset != FULL_SIZE:
        raise RuntimeError(f"chunk coverage {next_offset} != file size {FULL_SIZE}")
    return {
        "remote_path": args.remote_path,
        "file_size": FULL_SIZE,
        "chunk_count": CHUNK_COUNT,
        "replication": args.replication,
        "replica_count": expected_replicas,
        "expected_csd_replicas": expected_csd_replicas,
        "chunks": output_chunks,
    }


def prepare(args, csd_ips, expected_csd_replicas):
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    source = Path(manifest["full"]["path"])
    if not source.is_file() or source.stat().st_size != FULL_SIZE:
        raise RuntimeError(f"invalid E12 dataset file: {source}")
    try:
        layout = validate_layout(args, csd_ips, expected_csd_replicas)
    except RuntimeError:
        upload_url = (
            args.filer.rstrip("/")
            + "/"
            + args.remote_path.lstrip("/")
            + "?"
            + urllib.parse.urlencode({"replication": args.replication})
        )
        completed = subprocess.run(
            [
                "curl",
                "-sS",
                "--max-time",
                "1200",
                "-o",
                "/dev/null",
                "-w",
                "%{http_code}",
                "-F",
                f"file=@{source};type={CONTENT_TYPE}",
                upload_url,
            ],
            text=True,
            capture_output=True,
        )
        if completed.returncode != 0 or completed.stdout.strip() not in ("200", "201"):
            raise RuntimeError(
                f"upload {args.remote_path} failed: rc={completed.returncode} "
                f"http={completed.stdout.strip()!r} stderr={completed.stderr[:300]!r}"
            )
        last_error = None
        for _ in range(30):
            try:
                layout = validate_layout(args, csd_ips, expected_csd_replicas)
                break
            except RuntimeError as error:
                last_error = error
                time.sleep(0.5)
        else:
            raise RuntimeError(f"post-upload validation failed: {last_error}")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(layout, indent=2) + "\n", encoding="utf-8")
    print(
        f"[E12] prepared {args.remote_path}: chunks={CHUNK_COUNT} "
        f"replicas={layout['replica_count']} csd={expected_csd_replicas}"
    )


def build_url(args, manifest):
    params = {
        "compute": "real_image_topk",
        "k": str(TOP_K),
        "rec": str(RECORD_SIZE),
        "q": manifest["query_base64"],
        "fanout": "1",
        "schedule_policy": "csd-load-failover",
        "consistency": "l1",
        "versioning": "on",
        "topk_merge": "on",
    }
    return (
        args.filer.rstrip("/")
        + "/"
        + args.remote_path.lstrip("/")
        + "?"
        + urllib.parse.urlencode(params)
    )


def execute_request(args, manifest, url, state, repetition, request_index):
    status, headers, body, latency_ms, transport_error = timed_request(
        url, args.request_timeout
    )
    expected = manifest["full"]["expected_result"]
    observed = body.decode("utf-8", "replace").strip() if status == 200 else ""
    exact = status == 200 and observed == expected

    direct_hits = parse_int(headers.get("x-compute-direct-hits")) or 0
    cache_hits = parse_int(headers.get("x-compute-cache-hits")) or 0
    payload_bytes = parse_int(headers.get("x-compute-payload-bytes")) or 0
    host_counts = parse_host_counts(headers.get("x-compute-host-hits", ""))
    csd_chunk_hits = 0
    non_csd_chunk_hits = sum(host_counts.values())
    if exact and direct_hits + cache_hits == CHUNK_COUNT:
        outcome = "success_csd"
    elif exact and sum(host_counts.values()) == CHUNK_COUNT:
        outcome = "fallback_script"
    elif status == 200:
        outcome = "silent_error"
    elif status == 0:
        outcome = "explicit_transport_failure"
    else:
        outcome = "explicit_http_failure"

    failures = []
    if status == 200 and not exact:
        failures.append(
            f"silent result mismatch observed={observed!r} expected={expected!r}"
        )
    if state in ("baseline", "pre", "post_recovery", "first_recovery"):
        if status != 200 or not exact or direct_hits != CHUNK_COUNT or cache_hits != 0:
            failures.append(
                f"{state} did not recover CSD direct path: status={status} "
                f"exact={exact} direct={direct_hits} cache={cache_hits} outcome={outcome}"
            )
    elif state == "fault":
        if outcome == "silent_error":
            failures.append("fault returned HTTP 200 with an incorrect result")

    returned = {
        "http_status": status,
        "expected_result": expected,
        "observed_result": observed,
        "exact": 1 if exact else 0,
        "latency_ms": f"{latency_ms:.3f}",
        "read_ms": headers.get("x-compute-device-read-ms", ""),
        "kernel_ms": headers.get("x-compute-device-kernel-ms", ""),
        "aggregation_ms": headers.get("x-compute-aggregation-ms", ""),
        "dispatch_ms": headers.get("x-compute-dispatch-ms", ""),
        "payload_bytes": payload_bytes,
        "returned_bytes": len(body),
        "direct_hits": direct_hits,
        "cache_hits": cache_hits,
        "csd_chunk_hits": csd_chunk_hits,
        "non_csd_chunk_hits": non_csd_chunk_hits,
        "selected_hosts": format_host_counts(host_counts),
        "failed_hosts": headers.get("x-compute-failed-hosts", ""),
        "reported_schedule_policy": headers.get("x-compute-schedule-policy", ""),
        "reported_consistency_level": headers.get(
            "x-compute-consistency-level", ""
        ),
        "reported_versioning": headers.get("x-compute-versioning", ""),
        "reported_stale_chunks": headers.get("x-compute-stale-chunks", ""),
        "fanout_requested": headers.get("x-compute-fanout-requested", ""),
        "fanout_effective": headers.get("x-compute-fanout-effective", ""),
        "outcome": outcome,
        "status": "PASS" if not failures else "FAIL",
        "failure_reason": "; ".join(failures) or transport_error,
    }
    # Host-IP attribution is retained as a diagnostic, while CSD/fallback is
    # classified from X-CSD direct/cache headers to avoid mislabeling a same-host
    # script fallback as native CSD execution.
    row_csd_hosts = [
        host
        for host in host_counts
        if urllib.parse.urlparse("http://" + host).hostname in args._csd_ips
    ]
    returned["csd_chunk_hits"] = sum(host_counts[host] for host in row_csd_hosts)
    returned["non_csd_chunk_hits"] = sum(host_counts.values()) - returned["csd_chunk_hits"]
    return returned


def base_row(args, manifest, phase, state, cycle, repetition, request_index):
    return {
        "experiment_id": "E12",
        "date": utcnow(),
        "phase": phase,
        "state": state,
        "cycle": cycle,
        "repetition": repetition,
        "request_index": request_index,
        "code_commit": args.code_commit,
        "agent_commit": args.agent_commit,
        "agent_binary_sha256": args.agent_sha256,
        "xclbin_sha256": args.xclbin_sha256,
        "dataset_sha256": manifest["canonical_sha256"],
        "file_size": FULL_SIZE,
        "chunk_count": CHUNK_COUNT,
        "topology": args.topology,
        "replication": args.replication,
        "cache_policy": "direct",
        "memory_path": "p2p",
        "schedule_policy": "csd-load-failover",
        "versioning": "on",
        "fault_started_epoch_ms": args.fault_start_ms or "",
        "repair_started_epoch_ms": args.repair_start_ms or "",
        "process_ready_ms": f"{args.process_ready_ms:.3f}" if args.process_ready_ms else "",
        "service_recovery_ms": "",
        "outage_duration_ms": "",
        "recovery_attempts": "",
    }


def write_rows(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def run_measure(args, manifest):
    url = build_url(args, manifest)
    rows = []
    for index in range(1, args.requests + 1):
        row = base_row(
            args, manifest, args.phase, args.state, args.cycle, index, index
        )
        row.update(execute_request(args, manifest, url, args.state, index, index))
        rows.append(row)
    write_rows(args.output, rows)
    print(
        f"[E12] {args.phase}/{args.state} cycle={args.cycle} "
        f"rows={len(rows)} fail={sum(row['status'] == 'FAIL' for row in rows)}"
    )


def run_recover(args, manifest):
    url = build_url(args, manifest)
    deadline = time.monotonic() + args.recovery_timeout_s
    attempt = 0
    last_result = None
    while time.monotonic() < deadline:
        attempt += 1
        result = execute_request(
            args, manifest, url, "first_recovery", attempt, attempt
        )
        last_result = result
        if result["status"] == "PASS" and result["outcome"] == "success_csd":
            row = base_row(
                args,
                manifest,
                args.phase,
                "first_recovery",
                args.cycle,
                attempt,
                1,
            )
            row.update(result)
            now_ms = int(time.time() * 1000)
            row["recovery_attempts"] = attempt
            if args.repair_start_ms:
                row["service_recovery_ms"] = f"{max(0, now_ms - args.repair_start_ms):.3f}"
            if args.fault_start_ms:
                row["outage_duration_ms"] = f"{max(0, now_ms - args.fault_start_ms):.3f}"
            write_rows(args.output, [row])
            print(
                f"[E12] {args.phase} recovered in attempts={attempt} "
                f"service_recovery_ms={row['service_recovery_ms']}"
            )
            return
        time.sleep(args.recovery_poll_s)

    row = base_row(
        args,
        manifest,
        args.phase,
        "first_recovery",
        args.cycle,
        attempt,
        1,
    )
    if last_result is None:
        last_result = {
            "http_status": 0,
            "expected_result": manifest["full"]["expected_result"],
            "observed_result": "",
            "exact": 0,
            "latency_ms": "",
            "outcome": "recovery_timeout",
            "status": "FAIL",
            "failure_reason": "recovery deadline expired before any request",
        }
    row.update(last_result)
    row["recovery_attempts"] = attempt
    row["status"] = "FAIL"
    row["failure_reason"] = (
        f"CSD path did not recover within {args.recovery_timeout_s}s; "
        + row.get("failure_reason", "")
    )
    write_rows(args.output, [row])
    raise SystemExit(f"E12 recovery timed out for {args.phase} cycle {args.cycle}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--action", choices=("prepare", "measure", "recover"), required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--filer", default="http://192.168.0.9:8888")
    parser.add_argument("--master", default="http://192.168.0.9:9333")
    parser.add_argument("--remote-path", default=DEFAULT_REMOTE_PATH)
    parser.add_argument("--replication", default="001")
    parser.add_argument("--csd-ips", default="192.168.0.11")
    parser.add_argument("--expected-csd-replicas", type=int, default=1)
    parser.add_argument("--phase", default="baseline")
    parser.add_argument(
        "--state",
        choices=("baseline", "pre", "fault", "first_recovery", "post_recovery"),
        default="baseline",
    )
    parser.add_argument("--cycle", type=int, default=0)
    parser.add_argument("--requests", type=int, default=1)
    parser.add_argument("--request-timeout", type=float, default=45.0)
    parser.add_argument("--recovery-timeout-s", type=float, default=90.0)
    parser.add_argument("--recovery-poll-s", type=float, default=0.5)
    parser.add_argument("--fault-start-ms", type=int, default=0)
    parser.add_argument("--repair-start-ms", type=int, default=0)
    parser.add_argument("--process-ready-ms", type=float, default=0.0)
    parser.add_argument("--code-commit", default="working-tree")
    parser.add_argument("--agent-commit", default="working-tree-build")
    parser.add_argument("--agent-sha256", default="")
    parser.add_argument("--xclbin-sha256", default="")
    parser.add_argument(
        "--topology",
        default="tan09-master+filer+storage;tan11-smartssd",
    )
    args = parser.parse_args()
    args._csd_ips = {value.strip() for value in args.csd_ips.split(",") if value.strip()}

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    if args.action == "prepare":
        prepare(args, args._csd_ips, args.expected_csd_replicas)
    elif args.action == "measure":
        run_measure(args, manifest)
    else:
        run_recover(args, manifest)


if __name__ == "__main__":
    main()
