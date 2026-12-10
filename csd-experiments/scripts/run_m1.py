#!/usr/bin/env python3
"""Run M1 data-movement cost decomposition experiments."""

import argparse
import csv
import hashlib
import json
import random
import shutil
import subprocess
import tempfile
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


def run(cmd, check=True):
    return subprocess.run(cmd, check=check, text=True, capture_output=True)


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def upload(filer, source, remote_path):
    url = filer.rstrip("/") + "/" + remote_path.lstrip("/")
    result = run([
        "curl", "-sS", "-o", "/dev/null", "-w", "%{http_code}",
        "-F", f"file=@{source}", url,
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
    return len(data.get("chunks") or [])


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


def curl_timed(url, output):
    headers_path = output.with_name(output.name + ".headers")
    for path in (output, headers_path):
        path.unlink(missing_ok=True)
    started = time.perf_counter()
    result = run([
        "curl", "-sS", "--max-time", "600",
        "-D", str(headers_path),
        "-o", str(output),
        "-w", "%{http_code} %{size_download}",
        url,
    ], check=False)
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    parts = result.stdout.strip().split()
    status = int(parts[0]) if len(parts) >= 1 and parts[0].isdigit() else 0
    size = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
    headers = parse_last_response_headers(headers_path) if headers_path.exists() else {}
    return status, size, elapsed_ms, headers, result.stderr.strip()


def int_header(headers, name):
    value = headers.get(name.lower(), "")
    try:
        return int(value)
    except (TypeError, ValueError):
        return ""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--host-filer", required=True)
    parser.add_argument("--cpu-filer", required=True)
    parser.add_argument("--p2p-filer", default="")
    parser.add_argument("--host-bin", type=Path, required=True)
    parser.add_argument("--reps", type=int, default=5)
    parser.add_argument("--sizes", default="16,64,176,256")
    parser.add_argument("--paths", default="host,cpu,p2p")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--code-commit", default="")
    parser.add_argument("--agent-sha256", default="")
    parser.add_argument("--xclbin-sha256", default="")
    parser.add_argument("--work-dir", type=Path)
    parser.add_argument("--topology", default="tan10-cpu;tan11-smartssd")
    args = parser.parse_args()

    sizes = [int(value) for value in args.sizes.split(",") if value]
    paths = [value for value in args.paths.split(",") if value]
    if "p2p" in paths and not args.p2p_filer:
        raise SystemExit("--p2p-filer is required when path p2p is enabled")
    if any(path not in {"host", "cpu", "p2p"} for path in paths):
        raise SystemExit("--paths accepts only host,cpu,p2p")

    experiment_date = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows = []
    work = Path(tempfile.mkdtemp(prefix="seaweed-m1-", dir=args.work_dir))
    try:
        for size in sizes:
            source = args.data_dir / f"rawsum_{size}MiB.bin"
            expected = source.with_name(source.name + ".expected").read_text().strip()
            dataset_sha256 = sha256_file(source)
            remote_path = f"m1/rawsum_{size}MiB.bin"
            upload(args.cpu_filer, source, remote_path)
            if "p2p" in paths:
                upload(args.p2p_filer, source, remote_path)
            cpu_chunks = metadata(args.cpu_filer, remote_path)
            p2p_chunks = metadata(args.p2p_filer, remote_path) if "p2p" in paths else ""

            # Warm each path once. The recorded cache_state is therefore
            # "warm" for all paths; P2P must still bypass page cache and report
            # O_DIRECT hits for every chunk.
            for path in paths:
                filer = {
                    "host": args.host_filer,
                    "cpu": args.cpu_filer,
                    "p2p": args.p2p_filer,
                }[path]
                url = filer.rstrip("/") + "/" + remote_path.lstrip("/")
                if path != "host":
                    url += "?compute=rawsum64"
                warm_file = work / f"warm_{path}_{size}"
                status, _, _, warm_headers, warm_error = curl_timed(url, warm_file)
                if status != 200:
                    raise RuntimeError(
                        f"warmup {path} {size}MiB failed with HTTP {status}: {warm_error}"
                    )
                if path == "p2p":
                    direct_hits = int_header(warm_headers, "x-compute-direct-hits")
                    cache_hits = int_header(warm_headers, "x-compute-cache-hits")
                    if direct_hits != p2p_chunks or cache_hits != 0:
                        raise RuntimeError(
                            "P2P warmup did not use O_DIRECT for every chunk: "
                            f"direct_hits={direct_hits}, cache_hits={cache_hits}, "
                            f"chunks={p2p_chunks}"
                        )

            rng = random.Random(20261210 + size)
            rng_seed = 20261210 + size
            for rep in range(1, args.reps + 1):
                order = list(paths)
                rng.shuffle(order)
                for position, path in enumerate(order, start=1):
                    download = work / f"download_{path}_{size}_{rep}.bin"
                    response = work / f"response_{path}_{size}_{rep}.txt"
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
                    if path == "host":
                        url = args.host_filer.rstrip() + "/" + remote_path.lstrip("/")
                        status, downloaded, download_ms, headers, curl_error = curl_timed(
                            url, download
                        )
                        started = time.perf_counter()
                        host_run = run([str(args.host_bin), str(download)], check=False)
                        compute_ms = (time.perf_counter() - started) * 1000.0
                        observed = host_run.stdout.strip() if host_run.returncode == 0 else ""
                        latency_ms = download_ms + compute_ms
                        returned = len(observed.encode()) + (1 if observed else 0)
                        if host_run.returncode != 0:
                            failure_reason = host_run.stderr.strip() or "host sum failed"
                    else:
                        filer = args.cpu_filer if path == "cpu" else args.p2p_filer
                        url = (
                            filer.rstrip()
                            + "/"
                            + remote_path.lstrip("/")
                            + "?compute=rawsum64"
                        )
                        status, returned, latency_ms, headers, curl_error = curl_timed(
                            url, response
                        )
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
                        p2p_direct_ok = direct_hits == p2p_chunks and cache_hits == 0
                        ok = int(ok and p2p_direct_ok)
                        if not p2p_direct_ok:
                            failure_reason = (
                                "P2P direct-read acceptance failed: "
                                f"direct_hits={direct_hits}, cache_hits={cache_hits}, "
                                f"chunks={p2p_chunks}"
                            )
                    if not ok and not failure_reason:
                        failure_reason = curl_error or f"result mismatch or HTTP {status}"
                    rows.append({
                        "experiment_id": "M1",
                        "date": experiment_date,
                        "code_commit": args.code_commit,
                        "agent_sha256": args.agent_sha256,
                        "xclbin_sha256": args.xclbin_sha256,
                        "size_mib": size,
                        "dataset_sha256": dataset_sha256,
                        "path": path,
                        "rep": rep,
                        "order_position": position,
                        "rng_seed": rng_seed,
                        "cache_state": "warm",
                        "concurrency": 1,
                        "cpu_limit": "unlimited",
                        "bandwidth_limit": "unlimited",
                        "topology": args.topology,
                        "http": status,
                        "chunk_count": cpu_chunks if path != "p2p" else p2p_chunks,
                        "download_ms": (
                            f"{download_ms:.3f}" if download_ms != "" else ""
                        ),
                        "compute_ms": (
                            f"{compute_ms:.3f}" if compute_ms != "" else ""
                        ),
                        "latency_ms": f"{latency_ms:.3f}",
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
            # Bound peak local storage: keep at most the current size's host
            # downloads and responses.
            for temporary in work.glob(f"*_{size}*"):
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
