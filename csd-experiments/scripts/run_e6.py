#!/usr/bin/env python3
"""Run E6 consistency, versioning, lease/GC, and fault-injection scenarios."""

import argparse
import concurrent.futures
import csv
import hashlib
import json
import secrets
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


MIB = 1024 * 1024
RECORD_SIZE = 4096
TOPK = 5
CONTENT_TYPE = "image/x-cifar10-rgb32"

FIELDS = (
    "experiment_id",
    "phase",
    "scenario",
    "chunk_mode",
    "date",
    "code_commit",
    "agent_commit",
    "agent_binary_sha256",
    "legacy_agent_sha256",
    "xclbin_sha256",
    "dataset_sha256",
    "file_size",
    "chunk_count",
    "replication",
    "topology",
    "cpu_limit",
    "bandwidth_limit",
    "cache_state",
    "path",
    "concurrency",
    "repetition",
    "http_status",
    "latency_ms",
    "read_ms",
    "kernel_ms",
    "aggregation_ms",
    "returned_bytes",
    "expected_result",
    "observed_result",
    "consistency_level",
    "snapshot",
    "stale_chunks",
    "error_class",
    "retry_reason",
    "retries",
    "retry_successes",
    "selected_hosts",
    "failed_hosts",
    "failed_target",
    "generation_before",
    "generation_after",
    "active_versions",
    "volume_id",
    "agent_stale_delta",
    "outcome",
    "status",
    "failure_reason",
    "details",
)


def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def http_call(url, method="GET", data=None, timeout=300):
    request = urllib.request.Request(url, data=data, method=method)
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
    except Exception as error:
        status = 0
        headers = {}
        body = b""
        error_text = f"{type(error).__name__}: {error}"
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    return {
        "status": status,
        "headers": headers,
        "body": body,
        "text": body.decode("utf-8", "replace").strip(),
        "latency_ms": elapsed_ms,
        "error": error_text,
    }


def get_json(url, timeout=30):
    response = http_call(url, timeout=timeout)
    try:
        payload = json.loads(response["body"] or b"{}")
    except json.JSONDecodeError:
        payload = {"error": response["text"]}
    return response["status"], payload, response


def force_upload(args, source, remote_path):
    url = (
        args.filer.rstrip("/") + "/" + remote_path.lstrip("/")
        + "?" + urllib.parse.urlencode({"replication": args.replication})
    )
    started = time.perf_counter()
    completed = subprocess.run([
        "curl", "-sS", "--max-time", "600",
        "-o", "/dev/null", "-w", "%{http_code}",
        "-F", f"file=@{source};type={CONTENT_TYPE}",
        url,
    ], text=True, capture_output=True)
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    status = int(completed.stdout.strip()) if completed.stdout.strip().isdigit() else 0
    if completed.returncode != 0 or status not in (200, 201):
        raise RuntimeError(
            f"upload {source} -> {remote_path} failed: rc={completed.returncode} "
            f"http={status} stderr={completed.stderr[:300]!r}"
        )
    return elapsed_ms


def delete_remote(args, remote_path):
    url = args.filer.rstrip("/") + "/" + remote_path.lstrip("/")
    response = http_call(url, method="DELETE", timeout=60)
    return response


def file_metadata(args, remote_path):
    url = (
        args.filer.rstrip("/") + "/" + remote_path.lstrip("/")
        + "?metadata=true&resolveManifest=true"
    )
    return get_json(url, timeout=30)


def ensure_file(args, item, remote_path):
    status, data, _ = file_metadata(args, remote_path)
    chunks = data.get("chunks") or []
    size = data.get("FileSize", data.get("file_size"))
    if status == 200 and len(chunks) == int(item["chunk_count"]) and int(size or -1) == int(item["bytes"]):
        return False
    force_upload(args, item["path"], remote_path)
    return True


def volume_id_of(args, remote_path):
    status, data, _ = file_metadata(args, remote_path)
    if status != 200:
        raise RuntimeError(f"metadata {remote_path} returned HTTP {status}")
    chunks = data.get("chunks") or []
    if not chunks:
        raise RuntimeError(f"{remote_path} has no chunks")
    file_id = chunks[0].get("file_id") or chunks[0].get("fileId") or ""
    volume_id = file_id.split(",", 1)[0]
    if not volume_id.isdigit():
        raise RuntimeError(f"cannot parse volume id from {file_id!r}")
    return volume_id


def version_url(base, volume_id, extra=None):
    query = {"volume": volume_id}
    if extra:
        query.update(extra)
    return base.rstrip("/") + "/compute/versions?" + urllib.parse.urlencode(query)


def get_versions(base, volume_id):
    status, data, response = get_json(version_url(base, volume_id), timeout=30)
    return status, data, response


def version_action(base, volume_id, extra):
    return http_call(version_url(base, volume_id, extra), method="POST", data=b"", timeout=30)


def volume_vacuum(args, volume_id, threshold=0.001):
    master = args.master.replace("http://", "").replace("https://", "").rstrip("/")
    command = [
        str(args.weed_bin), "shell", f"-master={master}",
    ]
    shell_input = (
        "lock\n"
        f"volume.vacuum -garbageThreshold={threshold} -volumeId={volume_id}\n"
        "unlock\n"
        "exit\n"
    )
    started = time.perf_counter()
    completed = subprocess.run(
        command, input=shell_input, text=True, capture_output=True, timeout=300
    )
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    succeeded = completed.returncode == 0 and "error:" not in completed.stderr.lower()
    return {
        "status": 200 if succeeded else 0,
        "latency_ms": elapsed_ms,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
    }


def agent_fault(agent_url, mode="mutate-on-read", count=1):
    url = agent_url.rstrip("/") + "/v1/fault?" + urllib.parse.urlencode(
        {"mode": mode, "count": str(count)}
    )
    return http_call(url, method="POST", data=b"", timeout=10)


def agent_stats(agents):
    result = {}
    for agent in agents:
        status, data, _ = get_json(agent.rstrip("/") + "/v1/stats", timeout=5)
        if status == 200:
            result[agent] = data
    return result


def stale_total(agents):
    stats = agent_stats(agents)
    return sum(int(item.get("stale_ranges", 0)) for item in stats.values()), stats


def clear_faults(agents):
    for agent in agents:
        agent_fault(agent, mode="noop", count=1)


def compute_url(args, manifest, remote_path, fanout, extra):
    query = {
        "compute": "real_image_topk",
        "k": str(manifest["topk"]),
        "rec": str(manifest["record_size"]),
        "q": manifest["query_base64"],
        "fanout": str(fanout),
    }
    query.update({key: str(value) for key, value in extra.items()})
    return (
        args.filer.rstrip("/")
        + "/"
        + remote_path.lstrip("/")
        + "?"
        + urllib.parse.urlencode(query)
    )


def compute_request(args, manifest, remote_path, fanout, extra):
    return http_call(compute_url(args, manifest, remote_path, fanout, extra), timeout=300)


def volume_file_info(args, remote_path):
    status, data, _ = file_metadata(args, remote_path)
    if status != 200:
        raise RuntimeError(f"metadata {remote_path} returned HTTP {status}")
    chunks = data.get("chunks") or []
    if not chunks:
        raise RuntimeError(f"{remote_path} has no chunks")
    file_id = chunks[0].get("file_id") or chunks[0].get("fileId") or ""
    volume_id, separator, file_key = file_id.partition(",")
    if not separator or not volume_id.isdigit() or not file_key:
        raise RuntimeError(f"cannot parse volume/file key from {file_id!r}")
    return volume_id, file_key


def direct_volume_compute(args, base, volume_id, file_key, filename, item, manifest):
    query = {
        "compute": "real_image_topk",
        "k": str(manifest["topk"]),
        "rec": str(manifest["record_size"]),
        "q": manifest["query_base64"],
        "csize": str(item["bytes"]),
        "base_off": "0",
        "chunk": "0",
        "fanout": "1",
    }
    url = (
        base.rstrip("/") + f"/{volume_id}/{file_key}/{urllib.parse.quote(filename)}"
        + "?" + urllib.parse.urlencode(query)
    )
    return http_call(url, timeout=300)


def volume_write_url(base, volume_id, file_key):
    return base.rstrip("/") + f"/{volume_id},{file_key}"


def volume_object_url(base, volume_id, file_key, filename):
    return (
        base.rstrip("/") + f"/{volume_id}/{file_key}/"
        + urllib.parse.quote(filename, safe="")
    )


def direct_volume_upload(args, base, volume_id, file_key, filename, source):
    # The write handler parses the needle fid after the comma in the URL path.
    # The multipart filename carries the original name for the stored needle.
    url = volume_write_url(base, volume_id, file_key)
    started = time.perf_counter()
    completed = subprocess.run([
        "curl", "-sS", "--max-time", "600",
        "-o", "/dev/null", "-w", "%{http_code}",
        "-F", f"file=@{source};filename={filename};type={CONTENT_TYPE}",
        url,
    ], text=True, capture_output=True)
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    raw_status = completed.stdout.strip()
    status = int(raw_status) if raw_status.isdigit() else 0
    return {
        "status": status,
        "latency_ms": elapsed_ms,
        "stderr": completed.stderr[:300],
    }


def direct_volume_delete(args, base, volume_id, file_key, filename):
    return http_call(
        volume_write_url(base, volume_id, file_key),
        method="DELETE",
        timeout=300,
    )


def int_header(headers, name):
    raw = headers.get(name.lower(), "")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return ""


def apply_response(row, response):
    headers = response["headers"]
    row.update({
        "http_status": response["status"],
        "latency_ms": f"{response['latency_ms']:.3f}",
        "read_ms": headers.get("x-compute-device-read-ms", ""),
        "kernel_ms": headers.get("x-compute-kernel-ms", ""),
        "aggregation_ms": headers.get("x-compute-aggregation-ms", ""),
        "returned_bytes": len(response["body"]),
        "observed_result": response["text"][:4000],
        "consistency_level": headers.get("x-compute-consistency-level", ""),
        "snapshot": headers.get("x-compute-snapshot", ""),
        "stale_chunks": headers.get("x-compute-stale-chunks", ""),
        "error_class": headers.get("x-compute-error-class", ""),
        "retry_reason": headers.get("x-compute-retry-reason", ""),
        "retries": int_header(headers, "x-compute-retries"),
        "retry_successes": int_header(headers, "x-compute-retry-successes"),
        "selected_hosts": headers.get("x-compute-host-hits", ""),
        "failed_hosts": headers.get("x-compute-failed-hosts", ""),
    })
    if response["error"]:
        row["details"] = response["error"]
    return row


def new_row(args, phase, scenario, chunk_mode, repetition, item=None, legacy=False):
    row = {field: "" for field in FIELDS}
    row.update({
        "experiment_id": "E6",
        "phase": phase,
        "scenario": scenario,
        "chunk_mode": chunk_mode,
        "date": utcnow(),
        "code_commit": args.code_commit,
        "agent_commit": args.agent_commit,
        "agent_binary_sha256": args.agent_sha256,
        "legacy_agent_sha256": args.legacy_agent_sha256 if legacy else "",
        "xclbin_sha256": args.xclbin_sha256,
        "dataset_sha256": item["sha256"] if item else "",
        "file_size": item["bytes"] if item else "",
        "chunk_count": item["chunk_count"] if item else "",
        "replication": args.replication,
        "topology": args.topology,
        "cpu_limit": "unlimited",
        "bandwidth_limit": "unlimited",
        "cache_state": "warm",
        "path": "p2p-direct",
        "concurrency": 1,
        "repetition": repetition,
    })
    return row


def explicit_result(response):
    status = response["status"]
    if status in (404, 409, 500, 503):
        cls = response["headers"].get("x-compute-error-class", "")
        return True, f"explicit_{cls}" if cls else f"explicit_http_{status}"
    return False, ""


def judge_exact(response, expected, require_snapshot=False):
    if response["status"] == 200 and response["text"] == expected:
        if require_snapshot and not response["headers"].get("x-compute-snapshot"):
            return "FAIL", "missing_snapshot", "HTTP 200 lacked X-Compute-Snapshot"
        return "PASS", "snapshot_a", ""
    return "FAIL", "unexpected_response", f"expected exact reference, got HTTP {response['status']}: {response['text'][:160]}"


def judge_safe(response, allowed, expected_a=None):
    if response["status"] == 200 and response["text"] in allowed:
        label = "a" if expected_a is not None and response["text"] == expected_a else "b"
        return "PASS", f"complete_snapshot_{label}", ""
    explicit, outcome = explicit_result(response)
    if explicit:
        return "PASS", outcome, ""
    return "FAIL", "unexpected_response", f"HTTP {response['status']} returned no allowed snapshot: {response['text'][:160]}"


def choose_preferred_agent(args, manifest):
    response = compute_request(
        args, manifest, "/e6/files/stable-single.bin", 1,
        {"consistency": "l2", "schedule_policy": "csd"},
    )
    host_hits = response["headers"].get("x-compute-host-hits", "")
    host = host_hits.split("=", 1)[0] if host_hits else ""
    mapping = {
        "192.168.0.10:8080": "http://192.168.0.10:18090",
        "192.168.0.11:8080": "http://192.168.0.11:18090",
    }
    return mapping.get(host, args.agents[0] if args.agents else "http://192.168.0.10:18090")


def run_stale_pair(args, manifest, rows, mode, path, item, preferred_agent):
    for rep in range(1, args.reps + 1):
        for kind in ("stale_fail", "stale_retry"):
            arm_resp = agent_fault(preferred_agent, "mutate-on-read", 1)
            before_total, _ = stale_total(args.agents)
            extra = {
                "consistency": "l2",
                "schedule_policy": "csd",
            }
            if kind == "stale_fail":
                extra["on_stale"] = "fail"
            response = compute_request(args, manifest, path, item["chunk_count"], extra)
            after_total, _ = stale_total(args.agents)
            clear_faults(args.agents)
            delta = max(0, after_total - before_total)
            row = new_row(args, "core", f"{kind}_{mode}", mode, rep, item)
            apply_response(row, response)
            row["expected_result"] = item["topk_expected"]
            row["agent_stale_delta"] = delta
            row["details"] = f"armed={arm_resp['status']}; fault_agent={preferred_agent}"
            if kind == "stale_fail":
                ok = (
                    response["status"] == 409
                    and response["headers"].get("x-compute-error-class") == "stale_range"
                    and delta >= 1
                )
                row["status"] = "PASS" if ok else "FAIL"
                row["outcome"] = "explicit_stale_range" if ok else "unexpected_response"
                if not ok:
                    row["failure_reason"] = (
                        f"stale fail not detected: HTTP {response['status']} "
                        f"class={response['headers'].get('x-compute-error-class','')} delta={delta}"
                    )
            else:
                ok = (
                    response["status"] == 200
                    and response["text"] == item["topk_expected"]
                    and response["headers"].get("x-compute-retry-reason") == "stale_range"
                    and delta >= 1
                )
                row["status"] = "PASS" if ok else "FAIL"
                row["outcome"] = "retry_succeeded" if ok else "unexpected_response"
                if not ok:
                    row["failure_reason"] = (
                        f"stale retry failed: HTTP {response['status']} "
                        f"retry_reason={response['headers'].get('x-compute-retry-reason','')} delta={delta}"
                    )
            rows.append(row)


def run_overwrite(args, manifest, rows, mode, path, item_a, item_b, reps):
    for rep in range(1, reps + 1):
        force_upload(args, item_a["path"], path)
        result = {}

        def worker():
            result["response"] = compute_request(
                args, manifest, path, item_a["chunk_count"],
                {"consistency": "l2", "schedule_policy": "csd-load-failover"},
            )

        thread = threading.Thread(target=worker)
        thread.start()
        time.sleep(0.02 if mode == "multi" else 0.01)
        upload_ms = force_upload(args, item_b["path"], path)
        thread.join()
        row = new_row(args, "core", f"overwrite_{mode}", mode, rep, item_a)
        apply_response(row, result["response"])
        row["expected_result"] = f"{item_a['topk_expected']}|{item_b['topk_expected']}"
        status, outcome, reason = judge_safe(
            result["response"], {item_a["topk_expected"], item_b["topk_expected"]},
            item_a["topk_expected"],
        )
        row.update({"status": status, "outcome": outcome, "failure_reason": reason})
        row["details"] = f"concurrent upload B completed in {upload_ms:.1f} ms"
        rows.append(row)

        post = compute_request(
            args, manifest, path, item_a["chunk_count"],
            {"consistency": "l2", "schedule_policy": "csd-load-failover"},
        )
        post_row = new_row(args, "core", f"overwrite_post_{mode}", mode, rep, item_b)
        apply_response(post_row, post)
        post_row["expected_result"] = item_b["topk_expected"]
        ok = post["status"] == 200 and post["text"] == item_b["topk_expected"]
        post_row["status"] = "PASS" if ok else "FAIL"
        post_row["outcome"] = "snapshot_b" if ok else "unexpected_response"
        if not ok:
            post_row["failure_reason"] = f"post-overwrite expected B, got HTTP {post['status']}"
        rows.append(post_row)


def run_delete(args, manifest, rows, mode, path, item, reps):
    for rep in range(1, reps + 1):
        force_upload(args, item["path"], path)
        result = {}

        def worker():
            result["response"] = compute_request(
                args, manifest, path, item["chunk_count"],
                {"consistency": "l2", "schedule_policy": "csd-load-failover"},
            )

        thread = threading.Thread(target=worker)
        thread.start()
        time.sleep(0.02 if mode == "multi" else 0.01)
        delete_resp = delete_remote(args, path)
        thread.join()
        row = new_row(args, "core", f"delete_{mode}", mode, rep, item)
        apply_response(row, result["response"])
        row["expected_result"] = item["topk_expected"]
        status, outcome, reason = judge_safe(
            result["response"], {item["topk_expected"]}, item["topk_expected"]
        )
        row.update({"status": status, "outcome": outcome, "failure_reason": reason})
        row["details"] = f"delete_http={delete_resp['status']}"
        rows.append(row)

        post_status, post_data, _ = file_metadata(args, path)
        post_row = new_row(args, "core", f"delete_post_{mode}", mode, rep, item)
        post_row["expected_result"] = "HTTP 404/410"
        post_row["observed_result"] = str(post_data)
        post_row["http_status"] = post_status
        ok = post_status in (404, 410)
        post_row["status"] = "PASS" if ok else "FAIL"
        post_row["outcome"] = "deleted_missing" if ok else "unexpected_present"
        if not ok:
            post_row["failure_reason"] = f"deleted path still returned HTTP {post_status}"
        rows.append(post_row)


def find_version_base(args, volume_id):
    fallback = None
    for base in args.volume_urls:
        status, data, _ = get_versions(base, volume_id)
        if status == 200 and data.get("versions"):
            return base, data
        if status == 200 and fallback is None:
            fallback = (base, data)
    if fallback is not None:
        return fallback
    raise RuntimeError(f"no volume server exposes /compute/versions for volume {volume_id}")


def wait_generation(args, base, volume_id, before, timeout=20):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        status, data, _ = get_versions(base, volume_id)
        if status == 200:
            last = data
            if int(data.get("generation", 0)) > before:
                return data
        time.sleep(0.25)
    return last


def run_compaction(args, manifest, rows, path, item_a, item_b, reps):
    for rep in range(1, reps + 1):
        force_upload(args, item_a["path"], path)
        force_upload(args, item_b["path"], path)
        volume_id, _ = volume_file_info(args, path)
        base, versions = find_version_base(args, volume_id)
        gen_before = int(versions.get("generation", 0))

        # Add and remove a dedicated needle on this volume so vacuum has a
        # deterministic garbage ratio without moving the live file to another
        # volume or rewriting its chunks.
        garbage_fid = secrets.token_hex(12)
        garbage_name = f"e6-compaction-garbage-{rep}.bin"
        garbage_upload = direct_volume_upload(
            args, base, volume_id, garbage_fid, garbage_name,
            manifest["files"]["single_a"]["path"],
        )
        garbage_delete = direct_volume_delete(
            args, base, volume_id, garbage_fid, garbage_name,
        )

        result = {}

        def worker():
            result["response"] = compute_request(
                args, manifest, path, 8,
                {"consistency": "l2", "schedule_policy": "csd-load-failover"},
            )

        thread = threading.Thread(target=worker)
        thread.start()
        time.sleep(0.02)
        vacuum = volume_vacuum(args, volume_id, 0.001)
        thread.join()
        after = wait_generation(args, base, volume_id, gen_before, timeout=20)
        gen_after = int(after.get("generation", 0)) if after else gen_before
        if gen_after <= gen_before:
            volume_vacuum(args, volume_id, 0.0)
            after = wait_generation(args, base, volume_id, gen_before, timeout=20)
            gen_after = int(after.get("generation", 0)) if after else gen_before

        row = new_row(args, "core", "compaction_multi", "multi", rep, item_b)
        apply_response(row, result["response"])
        row["expected_result"] = f"{item_a['topk_expected']}|{item_b['topk_expected']}"
        status, outcome, reason = judge_safe(
            result["response"], {item_b["topk_expected"]},
        )
        garbage_ok = (
            garbage_upload["status"] in (200, 201)
            and garbage_delete["status"] in (200, 202, 204)
        )
        if not garbage_ok:
            status = "FAIL"
            outcome = "garbage_injection_failed"
            reason = (
                f"direct garbage upload={garbage_upload['status']} "
                f"delete={garbage_delete['status']}"
            )
        elif vacuum["status"] != 200 or gen_after <= gen_before:
            status = "FAIL"
            outcome = "compaction_not_observed"
            reason = f"vacuum_http={vacuum['status']} generation {gen_before}->{gen_after}"
        row.update({
            "status": status,
            "outcome": outcome,
            "failure_reason": reason,
            "generation_before": gen_before,
            "generation_after": gen_after,
            "active_versions": len(after.get("versions", [])) if after else "",
            "volume_id": volume_id,
        })
        row["details"] = (
            f"vacuum_http={vacuum['status']} generation={gen_before}->{gen_after} "
            f"garbage_upload={garbage_upload['status']} "
            f"garbage_delete={garbage_delete['status']}"
        )
        if vacuum["stderr"]:
            row["details"] += f" vacuum_stderr={vacuum['stderr'][:160]!r}"
        rows.append(row)

        post = compute_request(
            args, manifest, path, 8,
            {"consistency": "l2", "schedule_policy": "csd-load-failover"},
        )
        post_row = new_row(args, "core", "compaction_post_multi", "multi", rep, item_b)
        apply_response(post_row, post)
        post_row["expected_result"] = item_b["topk_expected"]
        post_row["generation_before"] = gen_before
        post_row["generation_after"] = gen_after
        post_row["volume_id"] = volume_id
        ok = post["status"] == 200 and post["text"] == item_b["topk_expected"]
        post_row["status"] = "PASS" if ok else "FAIL"
        post_row["outcome"] = "snapshot_b" if ok else "unexpected_response"
        if not ok:
            post_row["failure_reason"] = f"post-compaction expected B, got HTTP {post['status']}"
        rows.append(post_row)


def run_gc_lease(args, manifest, rows, path, item, reps):
    item_a = item
    item_b = manifest["files"]["single_b"]
    force_upload(args, item["path"], path)
    volume_id, file_key = volume_file_info(args, path)
    base, initial = find_version_base(args, volume_id)
    seed = direct_volume_compute(
        args, base, volume_id, file_key, Path(path).name, item, manifest
    )
    if seed["status"] != 200 or seed["text"] != item["topk_expected"]:
        skipped = new_row(args, "core", "gc_lease_setup", "single", 1, item)
        skipped.update({
            "status": "FAIL",
            "outcome": "seed_compute_failed",
            "failure_reason": f"GC seed request failed: HTTP {seed['status']}",
        })
        rows.append(skipped)
        return

    current = get_versions(base, volume_id)[1] or initial
    if not current or not current.get("versions"):
        skipped = new_row(args, "core", "gc_lease_setup", "single", 1, item)
        skipped.update({
            "status": "FAIL",
            "outcome": "no_version_link",
            "failure_reason": "seed compute did not create a retained version link",
            "volume_id": volume_id,
        })
        rows.append(skipped)
        return

    eligible = []
    previous_gen = int(current.get("generation", 0))
    for cycle in range(1, 11):
        current_item = item_b if cycle % 2 == 1 else item_a
        upload = direct_volume_upload(
            args, base, volume_id, file_key, Path(path).name, current_item["path"]
        )
        if upload["status"] not in (200, 201):
            failed = new_row(args, "core", "gc_lease_setup", "single", 1, item)
            failed.update({
                "status": "FAIL",
                "outcome": "same_volume_overwrite_failed",
                "failure_reason": (
                    f"direct overwrite on volume {volume_id} returned HTTP "
                    f"{upload['status']}"
                ),
                "volume_id": volume_id,
                "generation_after": previous_gen,
            })
            rows.append(failed)
            return
        vacuum = volume_vacuum(args, volume_id, 0.001)
        current = wait_generation(args, base, volume_id, previous_gen, timeout=15)
        if not current or int(current.get("generation", 0)) <= previous_gen:
            volume_vacuum(args, volume_id, 0.0)
            current = wait_generation(args, base, volume_id, previous_gen, timeout=15)
        if not current:
            break
        previous_gen = int(current.get("generation", 0))
        link_response = direct_volume_compute(
            args, base, volume_id, file_key, Path(path).name, current_item, manifest
        )
        if (
            link_response["status"] != 200
            or link_response["text"] != current_item["topk_expected"]
        ):
            failed = new_row(args, "core", "gc_lease_setup", "single", 1, item)
            failed.update({
                "status": "FAIL",
                "outcome": "version_link_compute_failed",
                "failure_reason": f"compute after compaction failed: HTTP {link_response['status']}",
                "volume_id": volume_id,
                "generation_after": previous_gen,
            })
            rows.append(failed)
            return
        current = get_versions(base, volume_id)[1] or current
        historical = sorted(
            int(v["generation"]) for v in current.get("versions", []) if not v.get("current")
        )
        eligible = historical[:-4] if len(historical) > 4 else []
        if len(eligible) >= args.gc_targets:
            break

    if len(eligible) < args.gc_targets:
        skipped = new_row(args, "core", "gc_lease_setup", "single", 1, item)
        skipped.update({
            "status": "SKIPPED",
            "outcome": "insufficient_generations",
            "failure_reason": f"only {len(eligible)} eligible generations after 10 compaction cycles",
            "volume_id": volume_id,
            "generation_after": previous_gen,
            "active_versions": len(current.get("versions", [])) if current else "",
        })
        rows.append(skipped)
        return

    targets = eligible[:args.gc_targets]
    leases = {}
    for generation in targets:
        response = version_action(
            base, volume_id,
            {"action": "lease", "generation": str(generation), "ttl": "10m"},
        )
        if response["status"] == 200:
            try:
                data = json.loads(response["body"])
                leases[generation] = int(data["lease"])
            except Exception:
                pass
    if len(leases) != len(targets):
        fail = new_row(args, "core", "gc_lease_setup", "single", 1, item)
        fail.update({
            "status": "FAIL",
            "outcome": "lease_acquisition_failed",
            "failure_reason": f"acquired {len(leases)}/{len(targets)} leases",
            "volume_id": volume_id,
        })
        rows.append(fail)
        return

    gc = version_action(base, volume_id, {"retention": "0s"})
    reclaimed = (json.loads(gc["body"] or b"{}").get("reclaimed") or []) if gc["status"] == 200 else []
    versions = get_versions(base, volume_id)[1] or {}
    by_generation = {int(v["generation"]): v for v in versions.get("versions", [])}
    for generation in targets:
        item_version = by_generation.get(generation)
        pinned = (
            generation in by_generation
            and int(item_version.get("leases", 0)) > 0
            and not any(str(path).endswith(f".g{generation}") for path in reclaimed)
        )
        row = new_row(args, "core", "gc_pinned", "single", max(1, targets.index(generation) + 1), item)
        row.update({
            "http_status": gc["status"],
            "latency_ms": f"{gc['latency_ms']:.3f}",
            "expected_result": f"generation {generation} remains pinned",
            "observed_result": json.dumps({"reclaimed": reclaimed, "leases": item_version.get("leases") if item_version else 0}),
            "generation_before": generation,
            "generation_after": versions.get("generation", ""),
            "active_versions": len(versions.get("versions", [])),
            "volume_id": volume_id,
            "status": "PASS" if pinned else "FAIL",
            "outcome": "version_pinned" if pinned else "unexpected_reclaim",
        })
        if not pinned:
            row["failure_reason"] = f"leased generation {generation} was not preserved"
        rows.append(row)

    for index, generation in enumerate(targets, start=1):
        release = version_action(base, volume_id, {"action": "release", "lease": str(leases[generation])})
        gc = version_action(base, volume_id, {"retention": "0s"})
        reclaimed = (json.loads(gc["body"] or b"{}").get("reclaimed") or []) if gc["status"] == 200 else []
        versions = get_versions(base, volume_id)[1] or {}
        present = any(int(v["generation"]) == generation for v in versions.get("versions", []))
        removed = any(str(path).endswith(f".g{generation}") for path in reclaimed)
        ok = release["status"] == 200 and not present and removed
        row = new_row(args, "core", "gc_released", "single", index, item)
        row.update({
            "http_status": gc["status"],
            "latency_ms": f"{gc['latency_ms']:.3f}",
            "expected_result": f"generation {generation} reclaimed",
            "observed_result": json.dumps({"reclaimed": reclaimed, "present": present}),
            "generation_before": generation,
            "generation_after": versions.get("generation", ""),
            "active_versions": len(versions.get("versions", [])),
            "volume_id": volume_id,
            "status": "PASS" if ok else "FAIL",
            "outcome": "version_reclaimed" if ok else "unexpected_presence",
        })
        if not ok:
            row["failure_reason"] = f"released generation {generation} was not reclaimed (present={present}, removed={removed})"
        rows.append(row)


def run_core(args, manifest, rows):
    single_a = manifest["files"]["single_a"]
    single_b = manifest["files"]["single_b"]
    multi_a = manifest["files"]["multi_a"]
    multi_b = manifest["files"]["multi_b"]

    stable_single = "/e6/files/stable-single.bin"
    stable_multi = "/e6/files/stable-multi.bin"
    force_upload(args, single_a["path"], stable_single)
    force_upload(args, multi_a["path"], stable_multi)

    # Stable L2 snapshot reads.
    for mode, path, item in (("single", stable_single, single_a), ("multi", stable_multi, multi_a)):
        for rep in range(1, args.reps + 1):
            response = compute_request(
                args, manifest, path, item["chunk_count"],
                {"consistency": "l2", "schedule_policy": "csd-load-failover"},
            )
            row = new_row(args, "core", f"stable_{mode}", mode, rep, item)
            apply_response(row, response)
            row["expected_result"] = item["topk_expected"]
            status, outcome, reason = judge_exact(response, item["topk_expected"], require_snapshot=True)
            if response["status"] == 200 and row["stale_chunks"] not in ("", "0"):
                status, outcome, reason = "FAIL", "stale_chunks_on_stable", f"stale_chunks={row['stale_chunks']}"
            if response["status"] == 200 and row["consistency_level"] != "L2":
                status, outcome, reason = "FAIL", "level_not_l2", f"level={row['consistency_level']}"
            row.update({"status": status, "outcome": outcome, "failure_reason": reason})
            rows.append(row)

    preferred_agent = choose_preferred_agent(args, manifest)
    # Stale failure and retry matrix for single and multi-chunk files.
    run_stale_pair(args, manifest, rows, "single", stable_single, single_a, preferred_agent)
    run_stale_pair(args, manifest, rows, "multi", stable_multi, multi_a, preferred_agent)

    # Concurrent overwrite and delete windows.
    run_overwrite(args, manifest, rows, "single", "/e6/files/overwrite-single.bin", single_a, single_b, args.reps)
    run_overwrite(args, manifest, rows, "multi", "/e6/files/overwrite-multi.bin", multi_a, multi_b, args.reps)
    run_delete(args, manifest, rows, "single", "/e6/files/delete-single.bin", single_a, args.reps)
    run_delete(args, manifest, rows, "multi", "/e6/files/delete-multi.bin", multi_a, args.reps)

    # Compaction and version lease/GC.
    run_compaction(args, manifest, rows, "/e6/files/compaction-multi.bin", multi_a, multi_b, args.reps)
    run_gc_lease(args, manifest, rows, "/e6/files/gc-lease.bin", single_a, args.reps)

    # Exact partial-needle lag is not exposed by the public volume API; record it explicitly.
    for rep in range(1, args.reps + 1):
        row = new_row(args, "core", "replica_lag_partial", "multi", rep, multi_a)
        row.update({
            "expected_result": multi_a["topk_expected"],
            "status": "SKIPPED",
            "outcome": "skipped_not_injectable",
            "failure_reason": "selective single-replica needle lag cannot be injected safely through the public volume API; the not_found retry path is covered by unit tests and replica_unavailable is executed separately",
        })
        rows.append(row)


def ensure_stable_multi(args, manifest):
    item = manifest["files"]["multi_a"]
    ensure_file(args, item, "/e6/files/stable-multi.bin")
    return item, "/e6/files/stable-multi.bin"


def run_agent_exit(args, manifest, rows):
    item, path = ensure_stable_multi(args, manifest)
    for rep in range(1, args.reps + 1):
        response = compute_request(
            args, manifest, path, 8,
            {"consistency": "l2", "schedule_policy": "csd-load-failover"},
        )
        row = new_row(args, "agent-exit", "agent_exit", "multi", rep, item)
        apply_response(row, response)
        row["expected_result"] = item["topk_expected"]
        row["failed_target"] = args.failed_agent
        if response["status"] == 200 and response["text"] == item["topk_expected"]:
            row["status"] = "PASS"
            row["outcome"] = "snapshot_a_after_failover" if int(row["retries"] or 0) > 0 else "snapshot_a_healthy_replica"
        elif response["status"] in (404, 409, 500, 503):
            row["status"] = "PASS"
            row["outcome"] = "explicit_failure"
        else:
            row["status"] = "FAIL"
            row["outcome"] = "unexpected_response"
            row["failure_reason"] = f"unsafe or incorrect response: HTTP {response['status']}"
        rows.append(row)


def run_replica_unavailable(args, manifest, rows):
    item, path = ensure_stable_multi(args, manifest)
    for rep in range(1, args.reps + 1):
        response = compute_request(
            args, manifest, path, 8,
            {"consistency": "l2", "schedule_policy": "csd-load-failover"},
        )
        row = new_row(args, "replica-unavailable", "replica_unavailable", "multi", rep, item)
        apply_response(row, response)
        row["expected_result"] = item["topk_expected"]
        row["failed_target"] = args.failed_agent
        if response["status"] == 200 and response["text"] == item["topk_expected"]:
            row["status"] = "PASS"
            row["outcome"] = "snapshot_a_after_replica_failover" if int(row["retries"] or 0) > 0 else "snapshot_a_available_replica"
        elif response["status"] in (404, 409, 500, 503):
            row["status"] = "PASS"
            row["outcome"] = "explicit_failure"
        else:
            row["status"] = "FAIL"
            row["outcome"] = "unexpected_response"
            row["failure_reason"] = f"unsafe or incorrect response: HTTP {response['status']}"
        rows.append(row)


def run_mixed_version(args, manifest, rows):
    item, path = ensure_stable_multi(args, manifest)
    if not args.legacy_ready:
        for rep in range(1, args.reps + 1):
            row = new_row(args, "mixed-version", "mixed_version", "multi", rep, item, legacy=True)
            row.update({
                "expected_result": item["topk_expected"],
                "status": "SKIPPED",
                "outcome": "skipped_legacy_agent_unavailable",
                "failure_reason": "legacy agent did not become ready with the current xclbin",
            })
            rows.append(row)
        return

    for rep in range(1, args.reps + 1):
        for level in ("l2", "l1"):
            extra = {
                "consistency": level,
                "schedule_policy": "csd-load",
            }
            if level == "l2":
                extra["on_stale"] = "fail"
            response = compute_request(args, manifest, path, 8, extra)
            row = new_row(args, "mixed-version", f"mixed_version_{level}", "multi", rep, item, legacy=True)
            apply_response(row, response)
            row["expected_result"] = item["topk_expected"]
            if response["status"] == 200 and response["text"] == item["topk_expected"]:
                row["status"] = "PASS"
                if level == "l1" and (row["consistency_level"] == "L0" or row["stale_chunks"] not in ("", "0")):
                    row["outcome"] = "l1_degraded_marked"
                else:
                    row["outcome"] = "snapshot_a_compatible"
            elif response["status"] in (404, 409, 500, 503):
                row["status"] = "PASS"
                row["outcome"] = "explicit_failure"
            else:
                row["status"] = "FAIL"
                row["outcome"] = "unexpected_response"
                row["failure_reason"] = f"mixed-version returned unsafe result HTTP {response['status']}"
            rows.append(row)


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
        choices=("core", "agent-exit", "replica-unavailable", "mixed-version"),
        required=True,
    )
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--filer", default="http://192.168.0.9:8888")
    parser.add_argument("--master", default="http://192.168.0.9:9333")
    parser.add_argument(
        "--weed-bin",
        type=Path,
        default=Path("/home/tan/new_workspace/tmpbuild/weed_e6_static"),
    )
    parser.add_argument("--volume-urls", default="http://192.168.0.10:8080,http://192.168.0.11:8080")
    parser.add_argument("--agents", default="http://192.168.0.10:18090,http://192.168.0.11:18090")
    parser.add_argument("--failed-agent", default="192.168.0.10")
    parser.add_argument("--legacy-ready", type=int, choices=(0, 1), default=0)
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--gc-targets", type=int, default=3)
    parser.add_argument("--replication", default="002")
    parser.add_argument("--code-commit", default="working-tree")
    parser.add_argument("--agent-commit", default="working-tree-build")
    parser.add_argument("--agent-sha256", default="")
    parser.add_argument("--legacy-agent-sha256", default="")
    parser.add_argument("--xclbin-sha256", default="")
    parser.add_argument(
        "--topology",
        default="tan09-master+filer+storage;tan10-smartssd;tan11-smartssd",
    )
    args = parser.parse_args()
    if args.reps < 1 or args.gc_targets < 1:
        raise SystemExit("--reps and --gc-targets must be >= 1")
    args.volume_urls = [value.strip() for value in args.volume_urls.split(",") if value.strip()]
    args.agents = [value.strip() for value in args.agents.split(",") if value.strip()]
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))

    rows = []
    if args.phase == "core":
        run_core(args, manifest, rows)
    elif args.phase == "agent-exit":
        run_agent_exit(args, manifest, rows)
    elif args.phase == "replica-unavailable":
        run_replica_unavailable(args, manifest, rows)
    else:
        run_mixed_version(args, manifest, rows)

    write_rows(args.output, rows)
    failures = [row for row in rows if row["status"] == "FAIL"]
    print(
        f"[E6] phase={args.phase} rows={len(rows)} failures={len(failures)} "
        f"skipped={sum(row['status'] == 'SKIPPED' for row in rows)}",
        flush=True,
    )
    if failures:
        for row in failures[:10]:
            print(
                f"[E6] FAIL scenario={row['scenario']} rep={row['repetition']} "
                f"http={row['http_status']} {row['failure_reason']}",
                flush=True,
            )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
