#!/usr/bin/env python3
"""Run E3 host-versus-near-storage CPU and bandwidth stress experiments.

The resource limits in E3 are applied to the client/host side:

* CPU: unlimited, 2-core affinity, 1-core affinity, and 1-core with busy-loop
  contention pinned to the same core;
* network: unlimited, 100/50/20/10 Mbps client download limit via curl.

The CPU Script, P2P direct and P2P auto paths execute on the storage nodes and
therefore expose whether moving computation and the response off the host
removes the resource bottleneck.
"""

import argparse
import csv
import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


CPU_LEVELS = ("unlimited", "2core", "1core", "1core+burn")
BANDWIDTH_ORDER = ("unlimited", "100Mbps", "50Mbps", "20Mbps", "10Mbps")
BANDWIDTH_BPS = {
    "100Mbps": 12_500_000,
    "50Mbps": 6_250_000,
    "20Mbps": 2_500_000,
    "10Mbps": 1_250_000,
}
CHUNK_MIB = 16
TOP_K = 5
RECORD_SIZE = 4096
CONTENT_TYPE = "image/x-cifar10-rgb32"
FIELDS = (
    "experiment_id",
    "run_group",
    "phase",
    "date",
    "code_commit",
    "agent_sha256",
    "xclbin_sha256",
    "dataset_sha256",
    "query_descriptor_sha256",
    "size_mib",
    "record_count",
    "chunk_count",
    "replication",
    "topology",
    "resource_limit_target",
    "cpu_limit",
    "cpu_cpuset",
    "child_cpuset",
    "cpu_capacity_probe_ms",
    "burner_count",
    "client_loadavg",
    "bandwidth_limit",
    "limit_bytes_per_sec",
    "measured_download_mbps",
    "path",
    "cache_policy",
    "cache_state",
    "concurrency",
    "repetition",
    "order_position",
    "rng_seed",
    "http",
    "download_ms",
    "compute_ms",
    "latency_ms",
    "read_ms",
    "kernel_ms",
    "dispatch_ms",
    "downloaded_bytes",
    "compute_payload_bytes",
    "returned_bytes",
    "direct_hits",
    "cache_hits",
    "execution_mode",
    "expected_result",
    "observed_result",
    "status",
    "failure_reason",
)


def run(cmd, check=True, timeout=None):
    return subprocess.run(
        cmd,
        check=check,
        text=True,
        capture_output=True,
        timeout=timeout,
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


def compress_cpus(cpus):
    values = sorted(int(cpu) for cpu in cpus)
    if not values:
        return ""
    ranges = []
    start = previous = values[0]
    for value in values[1:]:
        if value == previous + 1:
            previous = value
            continue
        ranges.append(str(start) if start == previous else f"{start}-{previous}")
        start = previous = value
    ranges.append(str(start) if start == previous else f"{start}-{previous}")
    return ",".join(ranges)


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


def curl_timed(url, output, limit_bytes):
    output = Path(output)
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
    return {
        "status": status,
        "size": size,
        "elapsed_ms": elapsed_ms,
        "headers": headers,
        "error": result.stderr.strip(),
        "time_total": time_total,
        "speed_download": speed_download,
    }


def metadata(filer, remote_path):
    url = (
        filer.rstrip("/")
        + "/"
        + remote_path.lstrip("/")
        + "?metadata=true&resolveManifest=true"
    )
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")


def upload_file(filer, source, remote_path, size_mib, replication="000"):
    expected_chunks = (size_mib + CHUNK_MIB - 1) // CHUNK_MIB
    status, data = metadata(filer, remote_path)
    chunks = data.get("chunks") or []
    file_size = data.get("file_size") or data.get("FileSize") or data.get("size")
    try:
        file_size = int(file_size)
    except (TypeError, ValueError):
        file_size = None
    if (
        status == 200
        and len(chunks) == expected_chunks
        and (
            file_size is None
            or file_size == Path(source).stat().st_size
        )
    ):
        return chunks

    url = (
        filer.rstrip("/")
        + "/"
        + remote_path.lstrip("/")
        + "?"
        + urllib.parse.urlencode({"replication": replication})
    )
    result = run([
        "curl", "-sS", "--max-time", "1200",
        "-o", "/dev/null", "-w", "%{http_code}",
        "-F", f"file=@{source};type={CONTENT_TYPE}",
        url,
    ])
    if result.stdout.strip() not in ("200", "201"):
        raise RuntimeError(
            f"upload {source} -> {url} returned HTTP {result.stdout.strip()}: "
            f"{result.stderr[:300]}"
        )
    status, data = metadata(filer, remote_path)
    chunks = data.get("chunks") or []
    if status != 200 or len(chunks) != expected_chunks:
        raise RuntimeError(
            f"metadata {remote_path} returned HTTP {status} with "
            f"{len(chunks)} chunks, expected {expected_chunks}"
        )
    return chunks


class ClientCpuController:
    """Apply host-side CPU affinity and contention without privileged cgroups."""

    def __init__(self, burner_count):
        self.original = tuple(sorted(os.sched_getaffinity(0)))
        self.burner_count = burner_count
        self.burners = []
        self.current_level = None

    def _stop_burners(self):
        for process in self.burners:
            try:
                process.terminate()
            except ProcessLookupError:
                pass
        for process in self.burners:
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
        self.burners = []

    def _run_capacity_probe(self):
        code = (
            "x=1\n"
            "for i in range(1500000):\n"
            "    x=(x*1664525+1013904223)&0xffffffff\n"
        )
        workers = [
            subprocess.Popen(
                [sys.executable, "-c", code],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            for _ in range(4)
        ]
        started = time.perf_counter()
        for worker in workers:
            worker.wait()
        return (time.perf_counter() - started) * 1000.0

    def configure(self, level):
        if level not in CPU_LEVELS:
            raise ValueError(f"unknown CPU level: {level}")
        self._stop_burners()
        if level == "unlimited":
            target = self.original
        elif level == "2core":
            target = self.original[:2]
        else:
            target = self.original[:1]
        os.sched_setaffinity(0, set(target))

        if level == "1core+burn":
            burner_code = (
                "import os\n"
                "parent=os.getppid()\n"
                "while os.getppid()==parent:\n"
                "    for _ in range(100000):\n"
                "        pass\n"
            )
            self.burners = [
                subprocess.Popen(
                    [sys.executable, "-c", burner_code],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                for _ in range(self.burner_count)
            ]
            time.sleep(0.2)

        child = run([
            sys.executable, "-c",
            "import os; print(','.join(map(str, sorted(os.sched_getaffinity(0)))))",
        ])
        probe_ms = self._run_capacity_probe()
        loadavg = " ".join(f"{value:.2f}" for value in os.getloadavg())
        state = {
            "cpu_limit": level,
            "cpu_cpuset": compress_cpus(target),
            "child_cpuset": compress_cpus(
                int(value) for value in child.stdout.strip().split(",") if value
            ),
            "cpu_capacity_probe_ms": f"{probe_ms:.3f}",
            "burner_count": len(self.burners),
            "client_loadavg": loadavg,
        }
        self.current_level = level
        return state

    def restore(self):
        self._stop_burners()
        try:
            os.sched_setaffinity(0, set(self.original))
        finally:
            self.current_level = None


def dataset_info(manifest, size_mib):
    item = manifest["files"][str(size_mib)]
    source = Path(item["path"])
    if not source.exists():
        raise RuntimeError(f"missing dataset: {source}")
    return {
        "size_mib": int(size_mib),
        "source": source,
        "expected": str(item["expected_result"]).strip(),
        "record_count": int(item["records"]),
        "sha256": str(item["sha256"]).strip(),
        "remote_path": f"e3/cifar10_{size_mib}MiB.bin",
        "expected_chunks": (int(size_mib) + CHUNK_MIB - 1) // CHUNK_MIB,
    }


def prepare_phase_datasets(args, sizes, query, manifest):
    result = {}
    for size_mib in sorted(sizes):
        info = dataset_info(manifest, size_mib)
        if sha256_file(info["source"]) != info["sha256"]:
            raise RuntimeError(f"checksum mismatch: {info['source']}")
        cpu_chunks = upload_file(
            args.cpu_filer, info["source"], info["remote_path"], size_mib
        )
        p2p_chunks = upload_file(
            args.p2p_filer, info["source"], info["remote_path"], size_mib
        )
        result[size_mib] = {
            **info,
            "cpu_chunks": cpu_chunks,
            "p2p_chunks": p2p_chunks,
            "compute_query": (
                f"?compute=real_image_topk&k={manifest['topk']}"
                f"&rec={manifest['record_size']}&q={query}"
            ),
        }
    return result


def service_base(path, args):
    if path == "host":
        return args.host_filer
    if path == "cpu":
        return args.cpu_filer
    return args.p2p_filer


def request_url(args, path, info):
    base = service_base(path, args)
    return base.rstrip("/") + "/" + info["remote_path"].lstrip("/") + (
        info["compute_query"] if path != "host" else ""
    )


def validate_compute(path, info, headers, status, observed):
    chunks = len(info["p2p_chunks"] if path in ("p2p", "auto") else info["cpu_chunks"])
    direct_hits = int_header(headers, "x-compute-direct-hits")
    cache_hits = int_header(headers, "x-compute-cache-hits")
    failures = []
    if status != 200:
        failures.append(f"HTTP {status}")
    if observed != info["expected"]:
        failures.append("Top-K result differs from independent reference")

    if path == "p2p":
        if direct_hits != chunks or cache_hits != 0:
            failures.append(
                f"p2p acceptance failed: direct={direct_hits}, "
                f"cache={cache_hits}, chunks={chunks}"
            )
        mode = "fpga-p2p-direct"
    elif path == "auto":
        if (
            not isinstance(direct_hits, int)
            or not isinstance(cache_hits, int)
            or direct_hits + cache_hits != chunks
            or direct_hits + cache_hits <= 0
        ):
            failures.append(
                f"auto acceptance failed: direct={direct_hits}, "
                f"cache={cache_hits}, chunks={chunks}"
            )
        if direct_hits == chunks:
            mode = "fpga-auto-direct"
        elif cache_hits == chunks:
            mode = "fpga-auto-cache"
        else:
            mode = "fpga-auto-mixed"
    elif path == "cpu":
        cpu_direct = direct_hits if isinstance(direct_hits, int) else 0
        cpu_cache = cache_hits if isinstance(cache_hits, int) else 0
        if cpu_direct != 0 or cpu_cache != 0:
            failures.append(
                f"CPU Script unexpectedly hit CSD counters: "
                f"direct={direct_hits}, cache={cache_hits}"
            )
        mode = "cpu-script"
    else:
        mode = "optimized-cpp-host"
    return chunks, direct_hits, cache_hits, mode, failures


def execute_measurement(args, cpu_state, info, path, limit_bytes, output_dir):
    url = request_url(args, path, info)
    download = output_dir / f"{path}_{info['size_mib']}_{time.monotonic_ns()}.bin"
    headers_path = download.with_name(download.name + ".headers")
    result = {"path": path}
    try:
        if path == "host":
            response = curl_timed(url, download, limit_bytes)
            result["http"] = response["status"]
            downloaded = response["size"]
            download_ms = response["elapsed_ms"]
            result["downloaded_bytes"] = downloaded
            result["download_ms"] = f"{download_ms:.3f}"
            result["measured_download_mbps"] = (
                f"{downloaded * 8.0 / max(response['time_total'], 1e-9) / 1e6:.6f}"
                if downloaded else ""
            )
            if response["status"] != 200:
                raise RuntimeError(
                    response["error"] or f"host download returned HTTP {response['status']}"
                )
            started = time.perf_counter()
            host_run = run([
                str(args.host_bin), str(download), str(args.query_path),
                str(manifest_topk(args)), "1",
            ], check=False)
            compute_ms = (time.perf_counter() - started) * 1000.0
            observed = (
                parse_host_result(host_run.stdout)
                if host_run.returncode == 0 else ""
            )
            result["compute_ms"] = f"{compute_ms:.3f}"
            result["latency_ms"] = f"{download_ms + compute_ms:.3f}"
            result["returned_bytes"] = (
                len(observed.encode()) + 1 if observed else 0
            )
            direct_hits = cache_hits = ""
            execution_mode = "optimized-cpp-host"
            failures = []
            if host_run.returncode != 0:
                failures.append(host_run.stderr.strip() or "host Top-K failed")
            if observed != info["expected"]:
                failures.append("Top-K result differs from independent reference")
            result.update({
                "observed": observed,
                "direct_hits": direct_hits,
                "cache_hits": cache_hits,
                "execution_mode": execution_mode,
                "failures": failures,
            })
            return result

        response = curl_timed(url, download, limit_bytes)
        result["http"] = response["status"]
        result["latency_ms"] = f"{response['elapsed_ms']:.3f}"
        result["downloaded_bytes"] = ""
        result["download_ms"] = ""
        result["compute_ms"] = ""
        result["returned_bytes"] = response["size"]
        result["compute_payload_bytes"] = int_header(
            response["headers"], "x-compute-payload-bytes"
        )
        result["read_ms"] = int_header(
            response["headers"], "x-compute-device-read-ms"
        )
        result["kernel_ms"] = int_header(response["headers"], "x-compute-kernel-ms")
        result["dispatch_ms"] = int_header(
            response["headers"], "x-compute-dispatch-ms"
        )
        observed = (
            download.read_text(errors="replace").strip()
            if download.exists() else ""
        )
        chunks, direct_hits, cache_hits, mode, failures = validate_compute(
            path, info, response["headers"], response["status"], observed
        )
        if response["error"]:
            failures.append(response["error"])
        result.update({
            "observed": observed,
            "direct_hits": direct_hits,
            "cache_hits": cache_hits,
            "execution_mode": mode,
            "failures": failures,
        })
        return result
    finally:
        download.unlink(missing_ok=True)
        headers_path.unlink(missing_ok=True)


def manifest_topk(args):
    return int(args._manifest["topk"])


def make_row(args, info, path, cpu_state, bandwidth, limit_bytes, repetition,
             position, seed, result):
    failures = list(result.get("failures", []))
    if not failures:
        expected = info["expected"]
        observed = result.get("observed", "")
        if observed != expected:
            failures.append("Top-K result differs from independent reference")
    return {
        "experiment_id": "E3",
        "run_group": args._group,
        "phase": args.phase,
        "date": args._date,
        "code_commit": args.code_commit,
        "agent_sha256": args.agent_sha256,
        "xclbin_sha256": args.xclbin_sha256,
        "dataset_sha256": info["sha256"],
        "query_descriptor_sha256": args.query_sha256,
        "size_mib": info["size_mib"],
        "record_count": info["record_count"],
        "chunk_count": len(
            info["p2p_chunks"] if path in ("p2p", "auto") else info["cpu_chunks"]
        ),
        "replication": "000",
        "topology": args.topology,
        "resource_limit_target": "client_host",
        "cpu_limit": cpu_state["cpu_limit"],
        "cpu_cpuset": cpu_state["cpu_cpuset"],
        "child_cpuset": cpu_state["child_cpuset"],
        "cpu_capacity_probe_ms": cpu_state["cpu_capacity_probe_ms"],
        "burner_count": cpu_state["burner_count"],
        "client_loadavg": cpu_state["client_loadavg"],
        "bandwidth_limit": bandwidth,
        "limit_bytes_per_sec": limit_bytes or 0,
        "measured_download_mbps": result.get("measured_download_mbps", ""),
        "path": path,
        "cache_policy": {
            "host": "host_cpp",
            "cpu": "cpu_script",
            "p2p": "direct",
            "auto": "auto",
        }[path],
        "cache_state": "warm",
        "concurrency": 1,
        "repetition": repetition,
        "order_position": position,
        "rng_seed": seed,
        "http": result.get("http", ""),
        "download_ms": result.get("download_ms", ""),
        "compute_ms": result.get("compute_ms", ""),
        "latency_ms": result.get("latency_ms", ""),
        "read_ms": result.get("read_ms", ""),
        "kernel_ms": result.get("kernel_ms", ""),
        "dispatch_ms": result.get("dispatch_ms", ""),
        "downloaded_bytes": result.get("downloaded_bytes", ""),
        "compute_payload_bytes": result.get("compute_payload_bytes", ""),
        "returned_bytes": result.get("returned_bytes", ""),
        "direct_hits": result.get("direct_hits", ""),
        "cache_hits": result.get("cache_hits", ""),
        "execution_mode": result.get("execution_mode", ""),
        "expected_result": info["expected"],
        "observed_result": result.get("observed", ""),
        "status": "PASS" if not failures else "FAIL",
        "failure_reason": "; ".join(failures),
    }


def run_case(args, controller, cpu_state, group, size_mib, cpu, bandwidth, info):
    args._group = group
    paths = args._paths
    rng_seed = stable_seed((20261218, group, size_mib, cpu, bandwidth))
    rng = random.Random(rng_seed)
    limit_bytes = BANDWIDTH_BPS.get(bandwidth)
    first = True
    rows = []

    for rep in range(1, args.reps + 1):
        order = list(paths)
        rng.shuffle(order)
        for position, path in enumerate(order, start=1):
            if first:
                warmup = execute_measurement(
                    args, cpu_state, info, path, limit_bytes, args._work
                )
                if warmup["failures"]:
                    raise RuntimeError(
                        f"warmup failed group={group} path={path}: "
                        f"{warmup['failures']}"
                    )
            result = execute_measurement(
                args, cpu_state, info, path, limit_bytes, args._work
            )
            row = make_row(
                args, info, path, cpu_state, bandwidth, limit_bytes, rep,
                position, rng_seed, result,
            )
            rows.append(row)
            print(
                f"[E3] group={group} size={size_mib}MiB cpu={cpu} "
                f"bw={bandwidth} path={path} rep={rep} "
                f"latency_ms={row['latency_ms']} mode={row['execution_mode']} "
                f"{row['status']}",
                flush=True,
            )
        first = False
    return rows


def write_rows(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", choices=("direct", "auto"), required=True)
    parser.add_argument("--mode", choices=("all", "grid", "scale", "stress"), default="all")
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--host-filer", required=True)
    parser.add_argument("--cpu-filer", required=True)
    parser.add_argument("--p2p-filer", required=True)
    parser.add_argument("--host-bin", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, default=Path("/tmp/seaweed-e3"))
    parser.add_argument("--reps", type=int, default=5)
    parser.add_argument("--burners", type=int, default=8)
    parser.add_argument("--cpu-levels", default="unlimited,2core,1core,1core+burn")
    parser.add_argument("--bandwidths", default="unlimited,100Mbps,50Mbps,20Mbps,10Mbps")
    parser.add_argument("--code-commit", default="working-tree")
    parser.add_argument("--agent-sha256", default="")
    parser.add_argument("--xclbin-sha256", default="")
    parser.add_argument("--query-base64", default="")
    parser.add_argument("--topology", default="tan10-cpu-cluster;tan11-smartssd-cluster")
    args = parser.parse_args()
    if args.reps < 1:
        raise SystemExit("--reps must be >= 1")
    if args.phase == "direct":
        args._paths = ("host", "cpu", "p2p")
    else:
        args._paths = ("auto",)

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    args._manifest = manifest
    args._date = datetime.now(timezone.utc).isoformat(timespec="seconds")
    args._work = args.work_dir / f"work-{os.getpid()}"
    args._work.mkdir(parents=True, exist_ok=True)
    args.query_path = args.manifest.parent / "query.int32.bin"
    query_base64 = args.query_base64 or manifest["query_base64"]
    query_encoded = urllib.parse.quote(query_base64, safe="")
    args.query_sha256 = sha256_file(args.query_path)

    sizes = (
        {16}
        if args.mode == "grid"
        else {64}
        if args.mode == "stress"
        else {16, 64, 176, 256}
    )
    datasets = prepare_phase_datasets(args, sizes, query_encoded, manifest)
    cpu_levels = [value for value in args.cpu_levels.split(",") if value]
    bandwidths = [value for value in args.bandwidths.split(",") if value]
    for level in cpu_levels:
        if level not in CPU_LEVELS:
            raise SystemExit(f"unknown CPU level: {level}")
    for bandwidth in bandwidths:
        if bandwidth != "unlimited" and bandwidth not in BANDWIDTH_BPS:
            raise SystemExit(f"unknown bandwidth: {bandwidth}")

    controller = ClientCpuController(args.burners)
    rows = []
    try:
        if args.mode in ("all", "grid"):
            cpu_order = list(cpu_levels)
            random.Random(20261218).shuffle(cpu_order)
            for cpu in cpu_order:
                cpu_state = controller.configure(cpu)
                bw_order = list(bandwidths)
                random.Random(20261218 + sum(ord(c) for c in cpu)).shuffle(bw_order)
                for bandwidth in bw_order:
                    rows.extend(run_case(
                        args, controller, cpu_state, "grid", 16, cpu,
                        bandwidth, datasets[16],
                    ))
                controller._stop_burners()

        if args.mode in ("all", "scale"):
            cpu_state = controller.configure("unlimited")
            for size_mib in (16, 64, 176, 256):
                rows.extend(run_case(
                    args, controller, cpu_state, "scale", size_mib,
                    "unlimited", "unlimited", datasets[size_mib],
                ))
            controller._stop_burners()

        if args.mode in ("all", "stress"):
            cpu_state = controller.configure("1core+burn")
            rows.extend(run_case(
                args, controller, cpu_state, "stress", 64,
                "1core+burn", "10Mbps", datasets[64],
            ))
            controller._stop_burners()
    finally:
        controller.restore()
        shutil.rmtree(args._work, ignore_errors=True)

    write_rows(args.output, rows)
    failures = [row for row in rows if row["status"] != "PASS"]
    print(
        f"[E3] phase={args.phase} rows={len(rows)} failures={len(failures)}",
        flush=True,
    )
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
