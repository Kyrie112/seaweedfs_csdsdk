#!/usr/bin/env python3
"""Run M2 network-bandwidth sensitivity with real image retrieval."""

import argparse
import csv
import hashlib
import json
import random
import shutil
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


BANDWIDTH_BPS = {
    "1000": 125_000_000,
    "100": 12_500_000,
    "50": 6_250_000,
    "20": 2_500_000,
    "10": 1_250_000,
}


def run(cmd, check=True):
    return subprocess.run(cmd, check=check, text=True, capture_output=True)


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def upload(filer, source, remote_path, content_type):
    url = filer.rstrip("/") + "/" + remote_path.lstrip("/")
    result = run([
        "curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}",
        "-F", f"file=@{source};type={content_type}", url,
    ])
    if result.stdout.strip() != "201":
        raise RuntimeError(f"upload {source} returned {result.stdout}")


def metadata(filer, remote_path):
    url = (
        filer.rstrip("/")
        + "/"
        + remote_path.lstrip("/")
        + "?metadata=true&resolveManifest=true"
    )
    with urllib.request.urlopen(url, timeout=10) as response:
        data = json.load(response)
    return data.get("chunks") or []


def parse_last_response_headers(path):
    headers = {}
    with path.open("r", encoding="iso-8859-1") as source:
        for raw_line in source:
            line = raw_line.rstrip("\r\n")
            if line.startswith("HTTP/"):
                headers = {}
            elif ":" in line:
                name, value = line.split(":", 1)
                headers[name.strip().lower()] = value.strip()
    return headers


def curl_timed(url, output, limit_bytes):
    headers_path = output.with_name(output.name + ".headers")
    for path in (output, headers_path):
        path.unlink(missing_ok=True)
    cmd = ["curl", "-sS", "--max-time", "1200"]
    if limit_bytes:
        cmd += ["--limit-rate", str(limit_bytes)]
    cmd += [
        "-D", str(headers_path),
        "-o", str(output),
        "-w", "%{http_code} %{size_download} %{time_total} %{speed_download}",
        url,
    ]
    started = time.perf_counter()
    result = run(cmd, check=False)
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    parts = result.stdout.strip().split()
    status = int(parts[0]) if len(parts) >= 1 and parts[0].isdigit() else 0
    size = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
    time_total = float(parts[2]) if len(parts) >= 3 else 0.0
    speed_download = float(parts[3]) if len(parts) >= 4 else 0.0
    headers = parse_last_response_headers(headers_path) if headers_path.exists() else {}
    return (
        status, size, elapsed_ms, headers, result.stderr.strip(),
        time_total, speed_download,
    )


def int_header(headers, name):
    value = headers.get(name.lower(), "")
    try:
        return int(value)
    except (TypeError, ValueError):
        return ""


def parse_host_result(stdout):
    for line in stdout.splitlines():
        if line.startswith("result="):
            return line[len("result="):].strip()
    return ""


def bandwidth_label(value):
    return "unlimited" if value == "unlimited" else f"{value}Mbps"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--host-filer", required=True)
    parser.add_argument("--cpu-filer", required=True)
    parser.add_argument("--p2p-filer", default="")
    parser.add_argument("--host-bin", type=Path, required=True)
    parser.add_argument("--size", type=int, default=176)
    parser.add_argument("--bandwidths", default="unlimited,1000,100,50,20,10")
    parser.add_argument("--reps", type=int, default=5)
    parser.add_argument("--paths", default="host,cpu,p2p")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--code-commit", default="")
    parser.add_argument("--agent-sha256", default="")
    parser.add_argument("--xclbin-sha256", default="")
    parser.add_argument("--work-dir", type=Path)
    parser.add_argument("--topology", default="tan10-cpu;tan11-smartssd")
    parser.add_argument("--content-type", default="image/x-cifar10-rgb32")
    args = parser.parse_args()

    manifest = json.loads(args.manifest.read_text())
    paths = [value for value in args.paths.split(",") if value]
    bandwidths = [value for value in args.bandwidths.split(",") if value]
    if "p2p" in paths and not args.p2p_filer:
        raise SystemExit("--p2p-filer is required when path p2p is enabled")
    if any(path not in {"host", "cpu", "p2p"} for path in paths):
        raise SystemExit("--paths accepts only host,cpu,p2p")
    for value in bandwidths:
        if value != "unlimited" and value not in BANDWIDTH_BPS:
            raise SystemExit(f"unsupported bandwidth {value}")

    file_meta = manifest["files"][str(args.size)]
    source = Path(file_meta["path"])
    expected = str(file_meta["expected_result"]).strip()
    dataset_sha256 = sha256_file(source)
    if dataset_sha256 != file_meta["sha256"]:
        raise RuntimeError(f"dataset checksum mismatch: {source}")

    query_path = args.manifest.parent / "query.int32.bin"
    query_encoded = urllib.parse.quote(manifest["query_base64"], safe="")
    query_sha256 = sha256_file(query_path)
    k = int(manifest["topk"])
    record_size = int(manifest["record_size"])
    remote_path = f"m2/cifar10_{args.size}MiB.bin"
    compute_query = (
        f"?compute=real_image_topk&k={k}&rec={record_size}&q={query_encoded}"
    )

    upload(args.cpu_filer, source, remote_path, args.content_type)
    if "p2p" in paths:
        upload(args.p2p_filer, source, remote_path, args.content_type)
    cpu_chunks = metadata(args.cpu_filer, remote_path)
    p2p_chunks = metadata(args.p2p_filer, remote_path) if "p2p" in paths else []

    experiment_date = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows = []
    work = Path(tempfile.mkdtemp(prefix="seaweed-m2-image-", dir=args.work_dir))
    try:
        for bandwidth_index, bandwidth in enumerate(bandwidths):
            limit_bytes = BANDWIDTH_BPS.get(bandwidth)
            label = bandwidth_label(bandwidth)
            print(f"[bandwidth] {label} limit_bytes_per_sec={limit_bytes or 0}")

            for path in paths:
                filer = {
                    "host": args.host_filer,
                    "cpu": args.cpu_filer,
                    "p2p": args.p2p_filer,
                }[path]
                url = filer.rstrip("/") + "/" + remote_path.lstrip("/")
                if path != "host":
                    url += compute_query
                warm_file = work / f"warm_{bandwidth}_{path}"
                status, _, _, warm_headers, warm_error, _, _ = curl_timed(
                    url, warm_file, limit_bytes
                )
                if status != 200:
                    raise RuntimeError(
                        f"warmup {label} {path} failed with HTTP {status}: {warm_error}"
                    )
                if path == "p2p":
                    direct_hits = int_header(warm_headers, "x-compute-direct-hits")
                    cache_hits = int_header(warm_headers, "x-compute-cache-hits")
                    if direct_hits != len(p2p_chunks) or cache_hits != 0:
                        raise RuntimeError(
                            "P2P warmup did not use O_DIRECT for every chunk: "
                            f"direct_hits={direct_hits}, cache_hits={cache_hits}, "
                            f"chunks={len(p2p_chunks)}"
                        )
                print(f"[warmup] {label} {path} PASS")

            rng = random.Random(20261215 + args.size + bandwidth_index)
            for rep in range(1, args.reps + 1):
                order = list(paths)
                rng.shuffle(order)
                for position, path in enumerate(order, start=1):
                    download = work / f"download_{bandwidth}_{path}_{rep}.bin"
                    response = work / f"response_{bandwidth}_{path}_{rep}.txt"
                    failure_reason = ""
                    downloaded = ""
                    compute_payload = ""
                    direct_hits = ""
                    cache_hits = ""
                    read_ms = ""
                    kernel_ms = ""
                    dispatch_ms = ""
                    download_ms = ""
                    compute_ms = ""
                    measured_download_mbps = ""
                    if path == "host":
                        url = args.host_filer.rstrip() + "/" + remote_path.lstrip("/")
                        (
                            status, downloaded, download_ms, headers, curl_error,
                            time_total, speed_download,
                        ) = curl_timed(url, download, limit_bytes)
                        measured_download_mbps = (
                            downloaded * 8.0 / max(time_total, 1e-9) / 1e6
                        )
                        started = time.perf_counter()
                        host_run = run([
                            str(args.host_bin), str(download), str(query_path),
                            str(k), "1",
                        ], check=False)
                        compute_ms = (time.perf_counter() - started) * 1000.0
                        observed = (
                            parse_host_result(host_run.stdout)
                            if host_run.returncode == 0 else ""
                        )
                        latency_ms = download_ms + compute_ms
                        returned = len(observed.encode()) + (1 if observed else 0)
                        if host_run.returncode != 0:
                            failure_reason = (
                                host_run.stderr.strip() or "host image search failed"
                            )
                    else:
                        filer = args.cpu_filer if path == "cpu" else args.p2p_filer
                        url = (
                            filer.rstrip()
                            + "/"
                            + remote_path.lstrip("/")
                            + compute_query
                        )
                        (
                            status, returned, latency_ms, headers, curl_error,
                            time_total, speed_download,
                        ) = curl_timed(url, response, limit_bytes)
                        observed = (
                            response.read_text().strip() if response.exists() else ""
                        )
                        read_ms = int_header(headers, "x-compute-device-read-ms")
                        kernel_ms = int_header(headers, "x-compute-kernel-ms")
                        dispatch_ms = int_header(headers, "x-compute-dispatch-ms")
                        compute_payload = int_header(headers, "x-compute-payload-bytes")
                        direct_hits = int_header(headers, "x-compute-direct-hits")
                        cache_hits = int_header(headers, "x-compute-cache-hits")
                    ok = int(status == 200 and observed == expected)
                    if path == "p2p" and status == 200:
                        p2p_direct_ok = (
                            direct_hits == len(p2p_chunks) and cache_hits == 0
                        )
                        ok = int(ok and p2p_direct_ok)
                        if not p2p_direct_ok:
                            failure_reason = (
                                "P2P direct-read acceptance failed: "
                                f"direct_hits={direct_hits}, cache_hits={cache_hits}, "
                                f"chunks={len(p2p_chunks)}"
                            )
                    if not ok and not failure_reason:
                        failure_reason = curl_error or f"result mismatch or HTTP {status}"
                    rows.append({
                        "experiment_id": "M2",
                        "benchmark": "cifar10_real_image_topk",
                        "operator": "real_image_topk",
                        "date": experiment_date,
                        "code_commit": args.code_commit,
                        "agent_sha256": args.agent_sha256,
                        "xclbin_sha256": args.xclbin_sha256,
                        "size_mib": args.size,
                        "record_count": file_meta["records"],
                        "record_size": record_size,
                        "topk": k,
                        "query_descriptor_sha256": query_sha256,
                        "dataset_sha256": dataset_sha256,
                        "path": path,
                        "bandwidth_limit": label,
                        "limit_bytes_per_sec": limit_bytes or 0,
                        "rep": rep,
                        "order_position": position,
                        "rng_seed": 20261215 + args.size + bandwidth_index,
                        "cache_state": "warm",
                        "concurrency": 1,
                        "cpu_limit": "unlimited",
                        "topology": args.topology,
                        "http": status,
                        "chunk_count": len(cpu_chunks) if path != "p2p" else len(p2p_chunks),
                        "download_ms": (
                            f"{download_ms:.3f}" if download_ms != "" else ""
                        ),
                        "compute_ms": (
                            f"{compute_ms:.3f}" if compute_ms != "" else ""
                        ),
                        "latency_ms": f"{latency_ms:.3f}",
                        "curl_time_total_s": f"{time_total:.6f}",
                        "curl_speed_download_bps": f"{speed_download:.3f}",
                        "measured_download_mbps": (
                            f"{measured_download_mbps:.6f}"
                            if measured_download_mbps != "" else ""
                        ),
                        "read_ms": read_ms,
                        "kernel_ms": kernel_ms,
                        "dispatch_ms": dispatch_ms,
                        "downloaded_bytes": downloaded,
                        "compute_payload_bytes": compute_payload,
                        "returned_bytes": returned,
                        "direct_hits": direct_hits,
                        "cache_hits": cache_hits,
                        "expected": expected,
                        "observed": observed,
                        "status": "PASS" if ok else "FAIL",
                        "failure_reason": failure_reason,
                    })
                    print(
                        f"[run] {label} {path} rep={rep} "
                        f"latency_ms={latency_ms:.3f} status={'PASS' if ok else 'FAIL'}"
                    )
            for temporary in work.glob(f"*{bandwidth}*"):
                temporary.unlink(missing_ok=True)

        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("w", newline="") as output:
            writer = csv.DictWriter(
                output, fieldnames=rows[0].keys(), lineterminator="\n"
            )
            writer.writeheader()
            writer.writerows(rows)
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
