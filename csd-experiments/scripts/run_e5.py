#!/usr/bin/env python3
"""Run E5 heterogeneous replica-scheduling measurements.

The healthy phase issues 100 serial-image Top-K requests for every
policy x client-concurrency pair.  The failure phase reruns the policies after
the agent preferred by the CSD-aware policy has been stopped.  A strict CSD
volume turns that agent outage into an explicit node error, allowing the
csd-load-failover policy to exclude the failed replica and retry the healthy
CSD replica.
"""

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
CONTENT_TYPE = "image/x-cifar10-rgb32"
TOP_K = 5
RECORD_SIZE = 4096
POLICIES = ("random", "csd", "csd-load", "csd-load-failover")
HEALTHY_CONCURRENCIES = (1, 4, 8, 16)
FAILURE_CONCURRENCIES = (1, 8)

FIELDS = (
    "experiment_id",
    "phase",
    "date",
    "code_commit",
    "agent_commit",
    "agent_binary_sha256",
    "xclbin_sha256",
    "dataset_sha256",
    "file_size",
    "chunk_count",
    "replication",
    "topology",
    "policy",
    "reported_policy",
    "concurrency",
    "repetition",
    "order_position",
    "request_index",
    "http_status",
    "latency_ms",
    "selected_hosts",
    "csd_selected_host",
    "csd_hit",
    "failed_hosts",
    "failed_target",
    "direct_hits",
    "cache_hits",
    "retries",
    "retry_successes",
    "expected_result",
    "observed_result",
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


def lookup_hosts(master, file_id):
    url = master.rstrip("/") + "/dir/lookup?fileId=" + urllib.parse.quote(file_id)
    status, data = get_json(url, timeout=10)
    if status != 200:
        raise RuntimeError(f"lookup {file_id} returned HTTP {status}: {data}")
    hosts = []
    for location in data.get("locations") or []:
        value = str(location.get("url") or location.get("publicUrl") or "").strip()
        if value:
            hosts.append(value)
    return sorted(set(hosts))


def validate_dataset_file(filer, master, remote_path, item, replication, csd_ips):
    status, data = get_json(
        filer.rstrip("/") + "/" + remote_path.lstrip("/")
        + "?metadata=true&resolveManifest=true",
        timeout=30,
    )
    if status != 200:
        raise RuntimeError(f"metadata {remote_path} returned HTTP {status}")
    chunks = data.get("chunks") or []
    file_size = parse_int(data.get("FileSize", data.get("file_size")))
    if len(chunks) != 1 or file_size != int(item["bytes"]):
        raise RuntimeError(
            f"{remote_path}: expected one chunk of {item['bytes']} bytes, "
            f"found {len(chunks)} chunks and {file_size} bytes"
        )
    file_id = chunks[0].get("file_id") or chunks[0].get("fileId")
    hosts = lookup_hosts(master, file_id)
    if len(hosts) != 3:
        raise RuntimeError(f"{remote_path}: expected 3 replicas, found {hosts}")
    csd_hosts = [
        host for host in hosts
        if urllib.parse.urlparse("http://" + host).hostname in csd_ips
    ]
    if len(csd_hosts) != 2:
        raise RuntimeError(f"{remote_path}: expected 2 CSD replicas, found {hosts}")
    return hosts, sorted(csd_hosts)


def prepare_file(args, item):
    source = Path(item["path"])
    if not source.exists() or source.stat().st_size != int(item["bytes"]):
        raise RuntimeError(f"invalid E5 dataset file: {source}")
    if sha256_file(source) != item["sha256"]:
        raise RuntimeError(f"dataset sha256 mismatch: {source}")

    remote_path = "/e5/files/cifar10-4MiB.bin"
    try:
        hosts, csd_hosts = validate_dataset_file(
            args.filer, args.master, remote_path, item,
            args.replication, args._csd_ips,
        )
        return remote_path, hosts, csd_hosts
    except RuntimeError as existing_error:
        existing_message = str(existing_error)

    upload_url = (
        args.filer.rstrip("/") + "/" + remote_path.lstrip("/")
        + "?" + urllib.parse.urlencode({"replication": args.replication})
    )
    completed = subprocess.run([
        "curl", "-sS", "--max-time", "600",
        "-o", "/dev/null", "-w", "%{http_code}",
        "-F", f"file=@{source};type={CONTENT_TYPE}",
        upload_url,
    ], text=True, capture_output=True)
    if completed.returncode != 0 or completed.stdout.strip() not in ("200", "201"):
        raise RuntimeError(
            f"upload failed: rc={completed.returncode} http={completed.stdout.strip()!r} "
            f"stderr={completed.stderr[:300]!r}; existing error: {existing_message}"
        )
    last_error = None
    for _ in range(20):
        try:
            hosts, csd_hosts = validate_dataset_file(
                args.filer, args.master, remote_path, item,
                args.replication, args._csd_ips,
            )
            return remote_path, hosts, csd_hosts
        except RuntimeError as error:
            last_error = error
            time.sleep(0.5)
    raise RuntimeError(f"post-upload validation failed: {last_error}")


def build_url(args, remote_path, policy):
    params = {
        "compute": "real_image_topk",
        "k": str(TOP_K),
        "rec": str(RECORD_SIZE),
        "q": args._manifest["query_base64"],
        "fanout": "1",
        "schedule_policy": policy,
    }
    return (
        args.filer.rstrip("/")
        + "/"
        + remote_path.lstrip("/")
        + "?"
        + urllib.parse.urlencode(params)
    )


def timed_request(url, timeout=180):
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
        # HTTP status and body are the explicit failure response; only transport
        # exceptions are recorded as request_error.
        error_text = ""
    except Exception as error:
        status = 0
        headers = {}
        body = b""
        error_text = f"{type(error).__name__}: {error}"
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    return status, headers, body, elapsed_ms, error_text


def measure_request(args, remote_path, policy, concurrency, repetition, order_position,
                    request_index):
    url = build_url(args, remote_path, policy)
    status, headers, body, latency_ms, request_error = timed_request(url)
    reported_policy = headers.get("x-compute-schedule-policy", "")
    observed = body.decode("utf-8", "replace").strip()
    host_counts = parse_host_counts(headers.get("x-compute-host-hits", ""))
    failed_counts = parse_host_counts(headers.get("x-compute-failed-hosts", ""))
    selected = sorted(host_counts.items())
    selected_host = selected[0][0] if len(selected) == 1 and selected[0][1] == 1 else ""
    csd_hit = 1 if selected_host and urllib.parse.urlparse("http://" + selected_host).hostname in args._csd_ips else 0
    direct_hits = parse_int(headers.get("x-compute-direct-hits"))
    cache_hits = parse_int(headers.get("x-compute-cache-hits"))
    chunks = parse_int(headers.get("x-compute-chunks"))
    retries = parse_int(headers.get("x-compute-retries")) or 0
    retry_successes = parse_int(headers.get("x-compute-retry-successes")) or 0
    expected = args._item["topk_expected"]

    failures = []
    if request_error:
        failures.append(request_error)

    if status == 200:
        if reported_policy != policy:
            failures.append(
                f"schedule policy header {reported_policy!r} != {policy!r}"
            )
        if observed != expected:
            failures.append("Top-K result differs from independent reference")
        if chunks != 1:
            failures.append(f"chunks header {chunks} != 1")
        if selected_host:
            if direct_hits != csd_hit:
                failures.append(f"direct hits {direct_hits} != selected CSD state {csd_hit}")
        else:
            failures.append(f"ambiguous selected host distribution: {host_counts}")
        if cache_hits != 0:
            failures.append(f"cache hits {cache_hits} != 0")
        if args.phase == "healthy" and policy != "random" and csd_hit != 1:
            failures.append(f"{policy} selected non-CSD host {selected_host}")
        if args.phase == "failure" and selected_host and urllib.parse.urlparse("http://" + selected_host).hostname == args.failed_agent:
            failures.append(f"request succeeded on failed agent host {selected_host}")
        if args.phase == "healthy" and retries != 0:
            failures.append(f"unexpected retries in healthy phase: {retries}")
        result_status = "PASS" if not failures else "FAIL"
    elif args.phase == "failure" and status >= 500:
        if policy == "csd-load-failover":
            failures.append(f"failover policy returned HTTP {status}")
        result_status = "FAIL" if failures else "EXPLICIT_FAILURE"
        if not body:
            failures.append(f"explicit failure HTTP {status} has empty body")
            result_status = "FAIL"
    else:
        failures.append(f"unexpected HTTP status {status}")
        result_status = "FAIL"

    if result_status == "EXPLICIT_FAILURE" and not failures:
        failure_reason = f"HTTP {status}: {body.decode('utf-8', 'replace')[:240]}"
    else:
        failure_reason = "; ".join(failures)

    return {
        "experiment_id": "E5",
        "phase": args.phase,
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "code_commit": args.code_commit,
        "agent_commit": args.agent_commit,
        "agent_binary_sha256": args.agent_sha256,
        "xclbin_sha256": args.xclbin_sha256,
        "dataset_sha256": args._item["sha256"],
        "file_size": args._item["bytes"],
        "chunk_count": 1,
        "replication": args.replication,
        "topology": args.topology,
        "policy": policy,
        "reported_policy": reported_policy,
        "concurrency": concurrency,
        "repetition": repetition,
        "order_position": order_position,
        "request_index": request_index,
        "http_status": status,
        "latency_ms": f"{latency_ms:.3f}",
        "selected_hosts": ";".join(f"{host}={count}" for host, count in selected),
        "csd_selected_host": selected_host if csd_hit else "",
        "csd_hit": csd_hit if status == 200 else 0,
        "failed_hosts": ";".join(f"{host}={count}" for host, count in sorted(failed_counts.items())),
        "failed_target": args.failed_agent if args.phase == "failure" else "",
        "direct_hits": "" if direct_hits is None else direct_hits,
        "cache_hits": "" if cache_hits is None else cache_hits,
        "retries": retries,
        "retry_successes": retry_successes,
        "expected_result": expected,
        "observed_result": observed,
        "status": result_status,
        "failure_reason": failure_reason,
    }


def run_batch(args, remote_path, policy, concurrency, repetition, order_position, start_index):
    indexes = list(range(start_index, start_index + 20))
    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency) as executor:
        futures = [
            executor.submit(
                measure_request, args, remote_path, policy, concurrency,
                repetition, order_position, index,
            )
            for index in indexes
        ]
        return [future.result() for future in futures]


def write_rows(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def choose_failure_target(rows, csd_ips):
    counts = {}
    for row in rows:
        if row["policy"] != "csd" or row["status"] != "PASS":
            continue
        host = row["csd_selected_host"]
        if host:
            counts[host] = counts.get(host, 0) + 1
    if not counts:
        raise RuntimeError("cannot determine a healthy CSD policy target for failure injection")
    host = max(counts, key=lambda value: (counts[value], value))
    ip = urllib.parse.urlparse("http://" + host).hostname
    if ip not in csd_ips:
        raise RuntimeError(f"CSD policy selected non-CSD target {host}")
    return ip


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", choices=("healthy", "failure"), required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--filer", default="http://192.168.0.9:8888")
    parser.add_argument("--master", default="http://192.168.0.9:9333")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--replication", default="002")
    parser.add_argument("--policies", default="random,csd,csd-load,csd-load-failover")
    parser.add_argument("--concurrencies", default="")
    parser.add_argument("--requests-per-group", type=int, default=100)
    parser.add_argument("--code-commit", default="working-tree")
    parser.add_argument("--agent-commit", default="working-tree-build")
    parser.add_argument("--agent-sha256", default="")
    parser.add_argument("--xclbin-sha256", default="")
    parser.add_argument("--failed-agent", default="")
    parser.add_argument("--failure-target-output", type=Path)
    parser.add_argument(
        "--topology",
        default="tan09-master+filer+storage;tan10-smartssd;tan11-smartssd",
    )
    args = parser.parse_args()

    args._manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    args._item = args._manifest["files"]["1"]
    if int(args._item["chunk_count"]) != 1 or int(args._item["size_mib"]) != 4:
        raise SystemExit("E5 requires the 4 MiB, 1-chunk CIFAR-10 dataset")
    args._csd_ips = {"192.168.0.10", "192.168.0.11"}
    if args.phase == "failure":
        if not args.failed_agent or args.failed_agent not in args._csd_ips:
            raise SystemExit("--failed-agent must be one of 192.168.0.10 or 192.168.0.11")

    policies = [value.strip() for value in args.policies.split(",") if value.strip()]
    if any(policy not in POLICIES for policy in policies):
        raise SystemExit(f"unknown policy in {policies}")
    concurrencies = (
        [int(value) for value in args.concurrencies.split(",") if value]
        if args.concurrencies
        else list(HEALTHY_CONCURRENCIES if args.phase == "healthy" else FAILURE_CONCURRENCIES)
    )
    if args.requests_per_group % 20 != 0:
        raise SystemExit("--requests-per-group must be a multiple of 20 (five 20-request waves)")
    repetitions = args.requests_per_group // 20

    remote_path, hosts, csd_hosts = prepare_file(args, args._item)
    print(
        f"[E5] file={remote_path} replicas={','.join(hosts)} csd_replicas={','.join(csd_hosts)}",
        flush=True,
    )

    if args.phase == "healthy":
        for policy in policies:
            warmup = measure_request(args, remote_path, policy, 1, 0, 0, 0)
            if warmup["status"] != "PASS":
                raise RuntimeError(
                    f"warmup failed for policy={policy}: {warmup['failure_reason']}"
                )

    rows = []
    for concurrency in concurrencies:
        for repetition in range(1, repetitions + 1):
            ordered = list(policies)
            rng = random.Random(stable_seed(("E5", args.phase, concurrency, repetition)))
            rng.shuffle(ordered)
            for position, policy in enumerate(ordered, start=1):
                batch = run_batch(
                    args, remote_path, policy, concurrency, repetition,
                    position, (repetition - 1) * 20 + 1,
                )
                rows.extend(batch)
                failures = sum(row["status"] == "FAIL" for row in batch)
                print(
                    f"[E5] phase={args.phase} policy={policy} concurrency={concurrency} "
                    f"rep={repetition} requests={len(batch)} failures={failures}",
                    flush=True,
                )

    write_rows(args.output, rows)
    if args.phase == "healthy" and args.failure_target_output:
        target = choose_failure_target(rows, args._csd_ips)
        args.failure_target_output.parent.mkdir(parents=True, exist_ok=True)
        args.failure_target_output.write_text(target + "\n", encoding="utf-8")
        print(f"[E5] failure target for next phase: {target}", flush=True)

    invalid = [row for row in rows if row["status"] == "FAIL"]
    print(
        f"[E5] phase={args.phase} rows={len(rows)} invalid={len(invalid)}",
        flush=True,
    )
    return 1 if invalid else 0


if __name__ == "__main__":
    raise SystemExit(main())
