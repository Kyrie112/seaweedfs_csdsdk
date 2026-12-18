#!/usr/bin/env python3
"""Run the E1 functional-correctness and semantic-equivalence experiment.

The matrix covers file, object, unified-API and logical-block entry points over
1/4/16/22 chunks, compressible and non-compressible data, aligned and shifted
payload layouts, plus explicit error injection.
"""

import argparse
from array import array
import base64
import csv
import hashlib
import json
import os
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import cifar10_image_search_experiment as image_op  # noqa: E402


MIB = 1024 * 1024
RECORD_SIZE = 4096
CHUNK_COUNTS = (1, 4, 16, 22)
COMPRESSION_MODES = ("uncompressed", "compressed")
ALIGNMENT_MODES = ("aligned", "unaligned")
TOPK = 5


FIELDS = (
    "experiment_id",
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
    "cpu_limit",
    "bandwidth_limit",
    "cache_state",
    "path",
    "interface",
    "operator",
    "case_id",
    "remote_path",
    "compression",
    "alignment",
    "spacer_bytes",
    "concurrency",
    "repetition",
    "expected_result",
    "observed_result",
    "http_status",
    "latency_ms",
    "read_ms",
    "kernel_ms",
    "aggregation_ms",
    "returned_bytes",
    "chunks_reported",
    "direct_hits",
    "cache_hits",
    "execution_mode",
    "error_class",
    "retry_reason",
    "stale_chunks",
    "status",
    "failure_reason",
)


def request(url, method="GET", data=None, headers=None, timeout=900):
    req = urllib.request.Request(
        url, data=data, method=method, headers=headers or {}
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            body = response.read()
            status = response.status
            response_headers = {
                key.lower(): value for key, value in response.headers.items()
            }
    except urllib.error.HTTPError as error:
        body = error.read()
        status = error.code
        response_headers = {
            key.lower(): value for key, value in error.headers.items()
        }
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    return status, response_headers, body, elapsed_ms


def int_header(headers, name):
    value = headers.get(name.lower(), "")
    try:
        return int(value)
    except (TypeError, ValueError):
        return ""


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sum64(data):
    if len(data) % 8 != 0:
        raise ValueError("sum64 reference requires a multiple of 8 bytes")
    words = array("Q")
    words.frombytes(data)
    if sys.byteorder != "little":
        words.byteswap()
    return str(sum(words) & ((1 << 64) - 1))


def upload_bytes(
    filer,
    remote_path,
    filename,
    payload,
    content_type,
    data_node,
    replication,
):
    boundary = "----e1correctnessboundary"
    body = b"".join([
        f"--{boundary}\r\n".encode(),
        (
            'Content-Disposition: form-data; name="file"; filename="%s"\r\n'
            % filename
        ).encode(),
        f"Content-Type: {content_type}\r\n\r\n".encode(),
        payload,
        f"\r\n--{boundary}--\r\n".encode(),
    ])
    query = urllib.parse.urlencode({
        "dataNode": data_node,
        "replication": replication,
    })
    url = filer.rstrip("/") + "/" + remote_path.lstrip("/") + "?" + query
    status, headers, response, elapsed = request(
        url,
        method="POST",
        data=body,
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
    )
    return status, headers, response, elapsed


def upload_or_raise(
    filer,
    remote_path,
    filename,
    payload,
    content_type,
    data_node,
    replication,
):
    status, _, body, _ = upload_bytes(
        filer, remote_path, filename, payload, content_type, data_node, replication
    )
    if status not in (200, 201):
        raise RuntimeError(
            f"upload {remote_path} failed: HTTP {status}: "
            f"{body.decode(errors='replace')[:300]}"
        )


def metadata(filer, remote_path):
    url = (
        filer.rstrip("/")
        + "/"
        + remote_path.lstrip("/")
        + "?metadata=true&resolveManifest=true"
    )
    status, _, body, _ = request(url)
    if status != 200:
        raise RuntimeError(
            f"metadata {remote_path} failed: HTTP {status}: "
            f"{body.decode(errors='replace')[:300]}"
        )
    return json.loads(body)


def ensure_bucket(s3, bucket):
    url = s3.rstrip("/") + "/" + bucket
    status, _, body, _ = request(url, method="PUT", data=b"")
    if status not in (200, 201, 409):
        raise RuntimeError(
            f"create S3 bucket failed: HTTP {status}: "
            f"{body.decode(errors='replace')[:300]}"
        )


def format_value(value):
    if value is None:
        return ""
    return str(value)


def base_row(args, **values):
    row = {field: "" for field in FIELDS}
    row.update({
        "experiment_id": "E1",
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "code_commit": args.code_commit,
        "agent_commit": args.agent_commit,
        "agent_binary_sha256": args.agent_binary_sha256,
        "xclbin_sha256": args.xclbin_sha256,
        "replication": args.replication,
        "topology": args.topology,
        "cpu_limit": "unlimited",
        "bandwidth_limit": "unlimited",
        "cache_state": "warm",
        "concurrency": 1,
        "repetition": 1,
    })
    row.update({key: format_value(value) for key, value in values.items()})
    return row


def routes_for_case(args, case):
    file_path = case["file_path"]
    key = case["object_key"]
    block_name = case["block_name"]
    operator = case["operator"]
    params = case["params"]

    if operator == "real_image_topk":
        common_params = {
            "k": str(params["k"]),
            "rec": str(params["rec"]),
            "q": params["q"],
        }
    else:
        common_params = {}

    compute_query = urllib.parse.urlencode(
        {"compute": operator, **common_params}
    )
    routes = [
        (
            "file_native",
            "file",
            args.filer.rstrip() + "/" + file_path.lstrip("/") + "?" + compute_query,
            {},
        ),
        (
            "file_unified",
            "unified",
            args.filer.rstrip()
            + "/api/compute/file/"
            + file_path.lstrip("/")
            + "?"
            + compute_query,
            {},
        ),
        (
            "object_unified",
            "unified",
            args.filer.rstrip()
            + f"/api/compute/object/{args.bucket}/{key}?{compute_query}",
            {},
        ),
        (
            "s3_query",
            "object",
            args.s3.rstrip()
            + f"/{args.bucket}/{key}?"
            + urllib.parse.urlencode({"x-compute": operator, **common_params}),
            {},
        ),
        (
            "s3_header",
            "object",
            args.s3.rstrip()
            + f"/{args.bucket}/{key}"
            + ("?" + urllib.parse.urlencode(common_params) if common_params else ""),
            {"X-SeaweedFS-Compute": operator},
        ),
        (
            "block_unified",
            "block",
            args.filer.rstrip()
            + f"/api/compute/block/{block_name}?{compute_query}",
            {},
        ),
    ]
    return routes


def class_sum_cases(args):
    max_size = max(CHUNK_COUNTS) * MIB
    sources = {
        "uncompressed": hashlib.shake_256(
            b"E1-rawsum64-uncompressible-v1"
        ).digest(max_size),
        "compressed": (
            b"E1-RAWSUM64-COMPRESSIBLE-PATTERN-0123456789ABCDEF\n"
            * ((max_size // 16) + 2)
        )[:max_size],
    }
    cases = []
    for compression in COMPRESSION_MODES:
        content_type = "text/plain" if compression == "compressed" else "image/x-e1-rawsum"
        for alignment in ALIGNMENT_MODES:
            for chunks in CHUNK_COUNTS:
                size = chunks * MIB - (24 if alignment == "unaligned" else 0)
                data = sources[compression][:size]
                case_id = f"sum-{compression}-{alignment}-{chunks}c"
                cases.append({
                    "case_id": case_id,
                    "operator": "rawsum64",
                    "compression": compression,
                    "alignment": alignment,
                    "chunks": chunks,
                    "payload": data,
                    "content_type": content_type,
                    "expected": sum64(data),
                    "dataset_sha256": sha256_bytes(data),
                    "file_size": len(data),
                    "params": {},
                    "file_path": f"/e1/files/{case_id}.bin",
                    "object_key": f"{case_id}.bin",
                    "block_name": f"{case_id}.bin",
                    "spacer_bytes": (chunks * 53 + 37) if alignment == "unaligned" else 0,
                })
    return cases


def synthetic_record(index):
    colors = []
    for cell in range(16):
        red = (index * 13 + cell * 29 + 7) & 0xFF
        green = (index * 31 + cell * 17 + 11) & 0xFF
        blue = (index * 47 + cell * 23 + 19) & 0xFF
        colors.append(bytes((red, green, blue)))
    rows = bytearray()
    for cell_y in range(4):
        row = b"".join(
            colors[cell_y * 4 + cell_x] * 8 for cell_x in range(4)
        )
        rows.extend(row * 8)
    record = bytearray(rows)
    record.append(index % 10)
    record.extend(bytes(RECORD_SIZE - len(record)))
    return bytes(record)


def topk_references(gallery, query_descriptor, record_count, k=TOPK):
    wanted = {chunks * MIB // RECORD_SIZE for chunks in CHUNK_COUNTS}
    best = []
    result = {}
    for index in range(record_count):
        record = gallery[index * RECORD_SIZE:(index + 1) * RECORD_SIZE]
        distance = image_op.distance(query_descriptor, image_op.descriptor(record))
        candidate = (distance, index)
        if len(best) == k and candidate >= best[-1]:
            pass
        else:
            position = len(best)
            while position > 0 and candidate < best[position - 1]:
                position -= 1
            best.insert(position, candidate)
            if len(best) > k:
                best.pop()
        if index + 1 in wanted:
            result[index + 1] = ",".join(
                f"{hit_index}:{hit_distance}"
                for hit_distance, hit_index in best
            )
    return result


def load_query_descriptor(args):
    if args.query_base64:
        encoded = args.query_base64
    else:
        manifest = json.loads(Path(args.cifar_manifest).read_text())
        encoded = manifest["query_base64"]
    raw = base64.b64decode(encoded, validate=True)
    values = list(struct.unpack("<%di" % image_op.DESCRIPTOR_DIMS, raw))
    return values, encoded


def class_topk_cases(args):
    max_size = max(CHUNK_COUNTS) * MIB
    actual = Path(args.cifar_gallery).read_bytes()[:max_size]
    if len(actual) != max_size:
        raise RuntimeError(
            f"CIFAR gallery is {len(actual)} bytes, need {max_size}"
        )
    max_records = max_size // RECORD_SIZE
    synthetic = b"".join(synthetic_record(i) for i in range(max_records))
    query_values, query_base64 = load_query_descriptor(args)
    references = {
        "uncompressed": topk_references(actual, query_values, max_records),
        "compressed": topk_references(synthetic, query_values, max_records),
    }
    galleries = {"uncompressed": actual, "compressed": synthetic}
    cases = []
    for compression in COMPRESSION_MODES:
        content_type = "text/plain" if compression == "compressed" else "image/x-cifar10-rgb32"
        for alignment in ALIGNMENT_MODES:
            for chunks in CHUNK_COUNTS:
                size = chunks * MIB
                records = size // RECORD_SIZE
                data = galleries[compression][:size]
                case_id = f"topk-{compression}-{alignment}-{chunks}c"
                cases.append({
                    "case_id": case_id,
                    "operator": "real_image_topk",
                    "compression": compression,
                    "alignment": alignment,
                    "chunks": chunks,
                    "payload": data,
                    "content_type": content_type,
                    "expected": references[compression][records],
                    "dataset_sha256": sha256_bytes(data),
                    "file_size": len(data),
                    "params": {
                        "k": TOPK,
                        "rec": RECORD_SIZE,
                        "q": query_base64,
                    },
                    "file_path": f"/e1/files/{case_id}.bin",
                    "object_key": f"{case_id}.bin",
                    "block_name": f"{case_id}.bin",
                    "spacer_bytes": (chunks * 37 + 19) if alignment == "unaligned" else 0,
                })
    return cases, query_base64, references


def spacer_bytes(case):
    count = case["spacer_bytes"]
    if count <= 0:
        return b""
    source = hashlib.shake_256(case["case_id"].encode()).digest(count)
    return source


def upload_case_copies(args, case):
    spacer = spacer_bytes(case)
    if spacer:
        upload_or_raise(
            args.filer,
            f"/e1/spacers/{case['case_id']}.pad",
            f"{case['case_id']}.pad",
            spacer,
            "image/x-e1-spacer",
            args.data_node,
            args.replication,
        )
        upload_or_raise(
            args.filer,
            f"/buckets/{args.bucket}/_spacers/{case['case_id']}.pad",
            f"{case['case_id']}.pad",
            spacer,
            "image/x-e1-spacer",
            args.data_node,
            args.replication,
        )
        upload_or_raise(
            args.filer,
            f"/blocks/_spacers/{case['case_id']}.pad",
            f"{case['case_id']}.pad",
            spacer,
            "image/x-e1-spacer",
            args.data_node,
            args.replication,
        )

    uploads = (
        (case["file_path"], case["file_path"]),
        (f"/buckets/{args.bucket}/{case['object_key']}", case["file_path"]),
        (f"/blocks/{case['block_name']}", case["file_path"]),
    )
    for remote_path, _ in uploads:
        upload_or_raise(
            args.filer,
            remote_path,
            Path(remote_path).name,
            case["payload"],
            case["content_type"],
            args.data_node,
            args.replication,
        )
        body = metadata(args.filer, remote_path)
        actual_chunks = len(body.get("chunks") or [])
        if actual_chunks != case["chunks"]:
            raise RuntimeError(
                f"{remote_path}: got {actual_chunks} chunks, "
                f"expected {case['chunks']}"
            )


def classify_success(case, status, headers, body, elapsed):
    observed = body.decode(errors="replace").strip()
    chunks_reported = int_header(headers, "x-compute-chunks")
    direct_hits = int_header(headers, "x-compute-direct-hits")
    cache_hits = int_header(headers, "x-compute-cache-hits")
    expected_direct = case["chunks"] if case["compression"] == "uncompressed" else 0
    if direct_hits == case["chunks"] and cache_hits == 0:
        execution_mode = "csd-direct"
    elif direct_hits == 0 and cache_hits == 0:
        execution_mode = "cpu-script-fallback"
    else:
        execution_mode = "mixed-or-invalid"
    failures = []
    if status != 200:
        failures.append(f"HTTP {status}: {observed[:180]}")
    if observed != case["expected"]:
        failures.append(
            f"result mismatch: observed={observed[:120]!r} "
            f"expected={case['expected'][:120]!r}"
        )
    if chunks_reported != case["chunks"]:
        failures.append(
            f"chunk header mismatch: got {chunks_reported}, want {case['chunks']}"
        )
    if direct_hits != expected_direct or cache_hits != 0:
        failures.append(
            "execution-path mismatch: "
            f"direct={direct_hits}, cache={cache_hits}, "
            f"expected_direct={expected_direct}"
        )
    return observed, chunks_reported, direct_hits, cache_hits, execution_mode, failures


def test_case(args, case):
    print(f"[case] {case['case_id']} operator={case['operator']}")
    upload_case_copies(args, case)
    rows = []
    for path_name, iface, url, headers in routes_for_case(args, case):
        status, response_headers, body, elapsed = request(url, headers=headers)
        observed, chunks, direct_hits, cache_hits, execution_mode, failures = (
            classify_success(case, status, response_headers, body, elapsed)
        )
        rows.append(base_row(
            args,
            dataset_sha256=case["dataset_sha256"],
            file_size=case["file_size"],
            chunk_count=case["chunks"],
            path=path_name,
            interface=iface,
            operator=case["operator"],
            case_id=case["case_id"],
            remote_path=case["file_path"],
            compression=case["compression"],
            alignment=case["alignment"],
            spacer_bytes=case["spacer_bytes"],
            expected_result=case["expected"],
            observed_result=observed,
            http_status=status,
            latency_ms=f"{elapsed:.3f}",
            read_ms=int_header(response_headers, "x-compute-device-read-ms"),
            kernel_ms=int_header(response_headers, "x-compute-kernel-ms"),
            aggregation_ms="",
            returned_bytes=len(body),
            chunks_reported=chunks,
            direct_hits=direct_hits,
            cache_hits=cache_hits,
            execution_mode=execution_mode,
            error_class=response_headers.get("x-compute-error-class", ""),
            retry_reason=response_headers.get("x-compute-retry-reason", ""),
            stale_chunks=response_headers.get("x-compute-stale-chunks", ""),
            status="PASS" if not failures else "FAIL",
            failure_reason="; ".join(failures),
        ))
        state = rows[-1]["status"]
        print(
            f"  {path_name:14s} http={status} mode={execution_mode} "
            f"chunks={chunks} direct={direct_hits} {state}"
        )
    return rows


def error_row(
    args,
    case_id,
    path_name,
    iface,
    operator,
    remote_path,
    expected,
    status,
    headers,
    body,
    elapsed,
    status_ok,
    failure="",
):
    observed = body.decode(errors="replace").strip()
    return base_row(
        args,
        path=path_name,
        interface=iface,
        operator=operator,
        case_id=case_id,
        remote_path=remote_path,
        compression="error",
        alignment="error",
        spacer_bytes=0,
        expected_result=expected,
        observed_result=observed[:500],
        http_status=status,
        latency_ms=f"{elapsed:.3f}",
        read_ms=int_header(headers, "x-compute-device-read-ms"),
        kernel_ms=int_header(headers, "x-compute-kernel-ms"),
        returned_bytes=len(body),
        chunks_reported=int_header(headers, "x-compute-chunks"),
        direct_hits=int_header(headers, "x-compute-direct-hits"),
        cache_hits=int_header(headers, "x-compute-cache-hits"),
        execution_mode="error-path",
        error_class=headers.get("x-compute-error-class", ""),
        retry_reason=headers.get("x-compute-retry-reason", ""),
        stale_chunks=headers.get("x-compute-stale-chunks", ""),
        status="PASS" if status_ok else "FAIL",
        failure_reason=failure,
    )


def arm_agent_fault(agent, mode="mutate-on-read", count=1):
    url = agent.rstrip("/") + f"/v1/fault?mode={mode}&count={count}"
    status, _, body, _ = request(url, method="POST", data=b"")
    if status != 200:
        raise RuntimeError(f"arm agent fault failed: HTTP {status}: {body!r}")
    return json.loads(body)


def agent_stats(agent):
    status, _, body, _ = request(agent.rstrip("/") + "/v1/stats")
    if status != 200:
        raise RuntimeError(f"agent stats failed: HTTP {status}: {body!r}")
    return json.loads(body)


def run_topk_errors(args):
    path = "/e1/files/topk-uncompressed-aligned-1c.bin"
    url = args.filer.rstrip() + path + "?compute=real_image_topk&k=5&rec=4096"
    status, headers, body, elapsed = request(url)
    ok = 400 <= status <= 599
    row = error_row(
        args,
        "topk-missing-query",
        "file_native",
        "file",
        "real_image_topk",
        path,
        "explicit 4xx/5xx for missing q",
        status,
        headers,
        body,
        elapsed,
        ok,
        "" if ok else f"missing q returned HTTP {status}",
    )
    print(f"[error] topk-missing-query http={status} {row['status']}")
    return [row]


def run_errors(args):
    if args.mode == "errors-topk":
        return run_topk_errors(args)

    rows = []
    valid_path = "/e1/files/error-valid.bin"
    valid_payload = hashlib.shake_256(b"E1-valid-error-base").digest(MIB)
    upload_or_raise(
        args.filer,
        valid_path,
        "error-valid.bin",
        valid_payload,
        "image/x-e1-rawsum",
        args.data_node,
        args.replication,
    )
    expected_sum = sum64(valid_payload)

    cases = [
        (
            "missing-target",
            "GET",
            args.filer.rstrip() + "/api/compute/file/e1/errors/does-not-exist.bin?compute=rawsum64",
            {},
            404,
        ),
        (
            "directory-target",
            "GET",
            args.filer.rstrip() + "/api/compute/file/e1/files?compute=rawsum64",
            {},
            400,
        ),
        (
            "missing-operation",
            "GET",
            args.filer.rstrip() + "/api/compute/file/e1/files/error-valid.bin",
            {},
            400,
        ),
        (
            "unknown-operator",
            "GET",
            args.filer.rstrip() + "/e1/files/error-valid.bin?compute=e1_unknown_operator",
            {},
            None,
        ),
        (
            "invalid-operation-name",
            "GET",
            args.filer.rstrip() + "/e1/files/error-valid.bin?compute=bad%21name",
            {},
            None,
        ),
        (
            "head-method",
            "HEAD",
            args.filer.rstrip() + "/e1/files/error-valid.bin?compute=rawsum64",
            {},
            None,
        ),
    ]
    for case_id, method, url, headers, expected_http in cases:
        status, response_headers, body, elapsed = request(
            url, method=method, headers=headers
        )
        observed = body.decode(errors="replace").strip()
        expected_text = (
            f"HTTP {expected_http}"
            if expected_http is not None
            else "explicit 4xx/5xx"
        )
        if expected_http is not None:
            ok = status == expected_http
        else:
            ok = 400 <= status <= 599 and observed != expected_sum
        rows.append(error_row(
            args,
            case_id,
            case_id,
            "unified" if "/api/compute/" in url else "file",
            "rawsum64",
            valid_path,
            expected_text,
            status,
            response_headers,
            body,
            elapsed,
            ok,
            "" if ok else f"expected {expected_text}, got HTTP {status}",
        ))
        print(
            f"[error] {case_id:24s} http={status} "
            f"{rows[-1]['status']}"
        )

    empty_path = "/e1/errors/empty.bin"
    upload_status, _, upload_body, _ = upload_bytes(
        args.filer,
        empty_path,
        "empty.bin",
        b"",
        "image/x-e1-empty",
        args.data_node,
        args.replication,
    )
    if upload_status in (200, 201):
        empty_url = args.filer.rstrip() + empty_path + "?compute=rawsum64"
        status, headers, body, elapsed = request(empty_url)
        ok = 400 <= status <= 599
        rows.append(error_row(
            args,
            "empty-file",
            "file_native",
            "file",
            "rawsum64",
            empty_path,
            "compute rejected with explicit 4xx/5xx",
            status,
            headers,
            body,
            elapsed,
            ok,
            "" if ok else "empty file was accepted for compute",
        ))
    else:
        ok = 400 <= upload_status <= 599
        rows.append(error_row(
            args,
            "empty-file-upload",
            "file_upload",
            "file",
            "rawsum64",
            empty_path,
            "upload rejected with explicit 4xx/5xx",
            upload_status,
            {},
            upload_body,
            0.0,
            ok,
            "" if ok else f"unexpected upload status {upload_status}",
        ))
    print(f"[error] empty-file http={rows[-1]['http_status']} {rows[-1]['status']}")

    short_size = 4 * MIB - 1
    short_payload = hashlib.shake_256(b"E1-short-tail").digest(short_size)
    short_path = "/e1/errors/short-tail.bin"
    upload_or_raise(
        args.filer,
        short_path,
        "short-tail.bin",
        short_payload,
        "image/x-e1-rawsum",
        args.data_node,
        args.replication,
    )
    short_meta = metadata(args.filer, short_path)
    short_chunks = len(short_meta.get("chunks") or [])
    short_url = args.filer.rstrip() + short_path + "?compute=rawsum64"
    status, headers, body, elapsed = request(short_url)
    ok = short_chunks == 4 and status == 400
    rows.append(error_row(
        args,
        "short-tail-partial-word",
        "file_native",
        "file",
        "rawsum64",
        short_path,
        "HTTP 400: 4-chunk file whose last chunk is not a multiple of 8 bytes",
        status,
        headers,
        body,
        elapsed,
        ok,
        "" if ok else f"short-tail guard returned HTTP {status} with {short_chunks} chunks",
    ))
    print(
        f"[error] short-tail-partial-word chunks={short_chunks} "
        f"http={status} {rows[-1]['status']}"
    )

    before = agent_stats(args.agent)
    arm_agent_fault(args.agent)
    fault_url = args.filer.rstrip() + valid_path + "?compute=rawsum64&on_stale=fail"
    status, headers, body, elapsed = request(fault_url)
    observed = body.decode(errors="replace").strip()
    ok = status == 409 and observed != expected_sum
    rows.append(error_row(
        args,
        "corrupted-range-on-stale-fail",
        "file_native",
        "file",
        "rawsum64",
        valid_path,
        "HTTP 409 with stale_range",
        status,
        headers,
        body,
        elapsed,
        ok,
        "" if ok else f"expected explicit HTTP 409, got {status}",
    ))
    print(f"[error] corrupted-range http={status} {rows[-1]['status']}")

    arm_agent_fault(args.agent)
    retry_url = args.filer.rstrip() + valid_path + "?compute=rawsum64"
    status, headers, body, elapsed = request(retry_url)
    observed = body.decode(errors="replace").strip()
    retry_reason = headers.get("x-compute-retry-reason", "")
    ok = status == 200 and observed == expected_sum and retry_reason == "stale_range"
    rows.append(error_row(
        args,
        "corrupted-range-retry-recovered",
        "file_native",
        "file",
        "rawsum64",
        valid_path,
        f"HTTP 200, result={expected_sum}, retry_reason=stale_range",
        status,
        headers,
        body,
        elapsed,
        ok,
        "" if ok else f"retry returned HTTP {status}, reason={retry_reason!r}",
    ))
    after = agent_stats(args.agent)
    print(
        f"[error] corrupted-retry http={status} reason={retry_reason!r} "
        f"stale_delta={after.get('stale_ranges', 0) - before.get('stale_ranges', 0)} "
        f"{rows[-1]['status']}"
    )
    return rows


def write_rows(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("sum", "topk", "errors", "errors-topk"), required=True)
    parser.add_argument("--filer", default="http://192.168.0.9:8888")
    parser.add_argument("--s3", default="http://127.0.0.1:18333")
    parser.add_argument("--agent", default="http://192.168.0.11:18090")
    parser.add_argument("--bucket", default="e1bucket")
    parser.add_argument("--data-node", default="192.168.0.11:8080")
    parser.add_argument("--replication", default="000")
    parser.add_argument("--partial", type=Path, required=True)
    parser.add_argument(
        "--cifar-gallery",
        type=Path,
        default=Path("/home/tan/new_workspace/tmpbuild/m1_image_data/cifar10_64MiB.bin"),
    )
    parser.add_argument(
        "--cifar-manifest",
        type=Path,
        default=Path("/home/tan/new_workspace/tmpbuild/m1_image_data/manifest.json"),
    )
    parser.add_argument("--query-base64", default="")
    parser.add_argument("--code-commit", default="")
    parser.add_argument("--agent-commit", default="")
    parser.add_argument("--agent-binary-sha256", default="")
    parser.add_argument("--xclbin-sha256", default="")
    parser.add_argument(
        "--topology",
        default="tan09-master+filer+storage;tan10-storage;tan11-smartssd",
    )
    args = parser.parse_args()

    if args.mode == "sum":
        ensure_bucket(args.s3, args.bucket)
        cases = class_sum_cases(args)
    elif args.mode == "topk":
        ensure_bucket(args.s3, args.bucket)
        cases, _, references = class_topk_cases(args)
        reference_path = args.partial.with_name("references-topk.txt")
        reference_path.write_text(
            "\n".join(
                f"chunks={chunks} result={value}"
                for chunks, value in sorted(references["uncompressed"].items())
            )
            + "\n"
        )
    else:
        rows = run_errors(args)
        write_rows(args.partial, rows)
        failures = [row for row in rows if row["status"] != "PASS"]
        print(f"[result] errors={len(rows)} failures={len(failures)}")
        return 1 if failures else 0

    rows = []
    for case in cases:
        rows.extend(test_case(args, case))
    write_rows(args.partial, rows)
    failures = [row for row in rows if row["status"] != "PASS"]
    print(
        f"[result] mode={args.mode} cases={len(cases)} rows={len(rows)} "
        f"failures={len(failures)}"
    )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
