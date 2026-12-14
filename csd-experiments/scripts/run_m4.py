#!/usr/bin/env python3
"""Run M4 real-application motivation experiments for image retrieval.

The experiment compares three paths over the same held-out CIFAR-10 queries:

* Python Host: download the complete gallery and run the reference search;
* C++ Host: download the complete gallery and run the optimized host helper;
* FPGA Near-Storage: read each chunk with O_DIRECT and execute
  ``real_image_topk`` on SmartSSD.

The gallery is explicitly placed on the CSD volume with the filer ``dataNode``
parameter. Every near-storage request is accepted only when all chunks report
direct reads and zero cache hits.
"""

import argparse
import csv
import hashlib
import json
import os
import random
import statistics
import struct
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import cifar10_image_search_experiment as image  # noqa: E402
import image_search_experiment as uploader  # noqa: E402
import run_m1 as experiment_core  # noqa: E402


PATHS = ("python_host", "cpp_host", "fpga_near_storage")
PATH_LABEL = {
    "python_host": "Python Host",
    "cpp_host": "Optimized C++ Host",
    "fpga_near_storage": "FPGA Near-Storage",
}


class Tee:
    def __init__(self, *streams):
        self.streams = streams

    def write(self, value):
        for stream in self.streams:
            stream.write(value)
            stream.flush()
        return len(value)

    def flush(self):
        for stream in self.streams:
            stream.flush()


def sha256_file(path):
    return experiment_core.sha256_file(Path(path))


def percentile(values, fraction):
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * fraction
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def metadata(filer, remote_path):
    url = (
        filer.rstrip("/")
        + "/"
        + remote_path.lstrip("/")
        + "?metadata=true&resolveManifest=true"
    )
    with urllib.request.urlopen(url, timeout=30) as response:
        data = json.load(response)
    return data.get("chunks") or [], data


def fetch_json(url):
    with urllib.request.urlopen(url, timeout=30) as response:
        return json.load(response)


def upload_gallery(filer, source, remote_path, data_node, replication):
    query = urllib.parse.urlencode({
        "dataNode": data_node,
        "replication": replication,
    })
    url = filer.rstrip("/") + "/" + remote_path.lstrip("/") + "?" + query
    result = uploader.upload_file(
        str(source), url, content_type="image/x-cifar10-rgb32"
    )
    print(f"[upload] {remote_path}: {result}")


def write_int32_query(path, values):
    path.write_bytes(struct.pack("<%di" % len(values), *values))


def parse_hits(text):
    return image.parse_hits(text)


def python_search(payload, query_descriptor, k):
    scored = []
    for index in range(len(payload) // image.RECORD_SIZE):
        record = payload[index * image.RECORD_SIZE:(index + 1) * image.RECORD_SIZE]
        scored.append((index, image.distance(query_descriptor, image.descriptor(record))))
    scored.sort(key=lambda hit: (hit[1], hit[0]))
    return scored[:k]


def format_hits(hits):
    return ",".join("%d:%d" % hit for hit in hits)


def parse_host_result(stdout):
    return experiment_core.parse_host_result(stdout)


def int_header(headers, name):
    return experiment_core.int_header(headers, name)


def make_row(
    parameters,
    path,
    cache_state,
    query,
    repetition,
    expected,
    observed,
    latency_ms,
    returned_bytes,
    status,
    failure_reason="",
    download_ms="",
    read_ms="",
    kernel_ms="",
    dispatch_ms="",
    direct_hits="",
    cache_hits="",
    chunks="",
):
    hits = parse_hits(observed)
    precision = (
        sum(
            1
            for index, _ in hits
            if parameters["gallery_labels"][index] == query["label"]
        )
        / float(parameters["k"])
        if hits
        else ""
    )
    exact = int(observed == expected)
    if exact == 0 and not failure_reason:
        failure_reason = "observed Top-K differs from reference"
    row = {
        "experiment_id": "M4",
        "date": parameters["date"],
        "code_commit": parameters["code_commit"],
        "agent_sha256": parameters["agent_sha256"],
        "xclbin_sha256": parameters["xclbin_sha256"],
        "dataset_sha256": parameters["dataset_sha256"],
        "file_size": parameters["file_size"],
        "chunk_count": parameters["chunk_count"],
        "replication": parameters["replication"],
        "topology": parameters["topology"],
        "cpu_limit": "unlimited",
        "bandwidth_limit": "unlimited",
        "cache_state": cache_state,
        "path": path,
        "execution_path": (
            "fpga-real-image-topk"
            if path == "fpga_near_storage"
            else path.replace("_", "-")
        ),
        "query_index": query["index"],
        "query_label": query["label"],
        "concurrency": 1,
        "repetition": repetition,
        "expected_result": expected,
        "observed_result": observed,
        "latency_ms": f"{latency_ms:.3f}",
        "download_ms": (
            f"{download_ms:.3f}" if isinstance(download_ms, float) else download_ms
        ),
        "read_ms": read_ms,
        "kernel_ms": kernel_ms,
        "aggregation_ms": "",
        "dispatch_ms_sum_chunks": dispatch_ms,
        "returned_bytes": returned_bytes,
        "direct_hits": direct_hits,
        "cache_hits": cache_hits,
        "precision_at_5": f"{precision:.3f}" if precision != "" else "",
        "status": "PASS" if status and exact else "FAIL",
        "failure_reason": failure_reason,
    }
    return row


def run_python_host(args, query, payload_path, parameters, cache_state, repetition):
    downloaded = parameters["work"] / f"python_{cache_state}_{repetition}.bin"
    status, size, download_ms, _, error = experiment_core.curl_timed(
        args.filer.rstrip() + "/" + parameters["remote_path"].lstrip("/"),
        downloaded,
    )
    started = time.perf_counter()
    payload = downloaded.read_bytes() if status == 200 else b""
    hits = python_search(payload, query["descriptor"], args.k) if payload else []
    compute_ms = (time.perf_counter() - started) * 1000.0
    observed = format_hits(hits) if status == 200 else ""
    expected = query["expected"]
    failure = ""
    if status != 200:
        failure = error or f"gallery download returned HTTP {status}"
    return make_row(
        parameters,
        "python_host",
        cache_state,
        query,
        repetition,
        expected,
        observed,
        download_ms + compute_ms,
        size,
        status == 200,
        failure,
        download_ms=download_ms,
        kernel_ms=f"{compute_ms:.3f}",
    )


def run_cpp_host(args, query, parameters, cache_state, repetition):
    downloaded = parameters["work"] / f"cpp_{cache_state}_{repetition}.bin"
    status, size, download_ms, _, error = experiment_core.curl_timed(
        args.filer.rstrip() + "/" + parameters["remote_path"].lstrip("/"),
        downloaded,
    )
    if status != 200:
        return make_row(
            parameters,
            "cpp_host",
            cache_state,
            query,
            repetition,
            query["expected"],
            "",
            download_ms,
            size,
            False,
            error or f"gallery download returned HTTP {status}",
            download_ms=download_ms,
        )
    started = time.perf_counter()
    result = experiment_core.run([
        str(args.host_bin),
        str(downloaded),
        str(query["descriptor_path"]),
        str(args.k),
        "1",
    ], check=False)
    compute_ms = (time.perf_counter() - started) * 1000.0
    observed = parse_host_result(result.stdout) if result.returncode == 0 else ""
    failure = "" if result.returncode == 0 else (
        result.stderr.strip() or "optimized C++ host helper failed"
    )
    return make_row(
        parameters,
        "cpp_host",
        cache_state,
        query,
        repetition,
        query["expected"],
        observed,
        download_ms + compute_ms,
        size,
        result.returncode == 0,
        failure,
        download_ms=download_ms,
        kernel_ms=f"{compute_ms:.3f}",
    )


def run_fpga(args, query, parameters, cache_state, repetition):
    compute_query = urllib.parse.urlencode({
        "compute": "real_image_topk",
        "k": args.k,
        "rec": image.RECORD_SIZE,
        "q": query["encoded"],
    })
    response_path = parameters["work"] / f"fpga_{cache_state}_{repetition}.txt"
    status, returned, elapsed_ms, headers, error = experiment_core.curl_timed(
        args.filer.rstrip()
        + "/"
        + parameters["remote_path"].lstrip("/")
        + "?"
        + compute_query,
        response_path,
    )
    observed = response_path.read_text().strip() if response_path.exists() else ""
    chunks = int_header(headers, "x-compute-chunks")
    direct_hits = int_header(headers, "x-compute-direct-hits")
    cache_hits = int_header(headers, "x-compute-cache-hits")
    read_ms = int_header(headers, "x-compute-device-read-ms")
    kernel_ms = int_header(headers, "x-compute-kernel-ms")
    dispatch_ms = int_header(headers, "x-compute-dispatch-ms")
    direct_ok = direct_hits == parameters["chunk_count"] and cache_hits == 0
    failure = ""
    if status != 200:
        failure = error or f"near-storage compute returned HTTP {status}"
    elif not direct_ok:
        failure = (
            "FPGA direct-read acceptance failed: "
            f"direct_hits={direct_hits}, cache_hits={cache_hits}, "
            f"chunks={parameters['chunk_count']}"
        )
    return make_row(
        parameters,
        "fpga_near_storage",
        cache_state,
        query,
        repetition,
        query["expected"],
        observed,
        elapsed_ms,
        returned,
        status == 200 and direct_ok,
        failure,
        read_ms=read_ms,
        kernel_ms=kernel_ms,
        dispatch_ms=dispatch_ms,
        direct_hits=direct_hits,
        cache_hits=cache_hits,
        chunks=chunks,
    )


def run_path(args, path, query, parameters, cache_state, repetition):
    print(
        f"[run] state={cache_state} path={path} query={query['index']} "
        f"rep={repetition}"
    )
    if path == "python_host":
        return run_python_host(
            args, query, parameters["gallery_path"], parameters, cache_state, repetition
        )
    if path == "cpp_host":
        return run_cpp_host(args, query, parameters, cache_state, repetition)
    return run_fpga(args, query, parameters, cache_state, repetition)


def summarize(rows):
    groups = {}
    for row in rows:
        groups.setdefault((row["cache_state"], row["path"]), []).append(row)
    summary = []
    for (cache_state, path), group in sorted(groups.items()):
        latencies = [float(row["latency_ms"]) for row in group]
        returned = [float(row["returned_bytes"]) for row in group]
        precision = [
            float(row["precision_at_5"])
            for row in group
            if row["precision_at_5"] != ""
        ]
        summary.append({
            "cache_state": cache_state,
            "path": path,
            "execution_path": group[0]["execution_path"],
            "queries": len({row["query_index"] for row in group}),
            "runs": len(group),
            "passes": sum(row["status"] == "PASS" for row in group),
            "median_latency_ms": f"{statistics.median(latencies):.3f}",
            "mean_latency_ms": f"{statistics.mean(latencies):.3f}",
            "p05_latency_ms": f"{percentile(latencies, 0.05):.3f}",
            "p95_latency_ms": f"{percentile(latencies, 0.95):.3f}",
            "median_returned_bytes": f"{statistics.median(returned):.0f}",
            "mean_precision_at_5": (
                f"{statistics.mean(precision):.6f}" if precision else ""
            ),
            "exact_rate": f"{sum(r['status'] == 'PASS' for r in group) / len(group):.6f}",
        })
    warm = {row["path"]: float(row["median_latency_ms"]) for row in summary
            if row["cache_state"] == "warm"}
    reference = warm.get("cpp_host")
    for row in summary:
        if row["cache_state"] == "warm" and reference:
            row["speedup_vs_cpp_host"] = (
                f"{reference / float(row['median_latency_ms']):.3f}"
            )
        else:
            row["speedup_vs_cpp_host"] = ""
    return summary


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--filer", default="http://192.168.0.9:8888")
    parser.add_argument(
        "--data",
        type=Path,
        default=Path("/home/tan/new_workspace/datasets/cifar10/hf/cifar10-test.parquet"),
    )
    parser.add_argument(
        "--work", type=Path, default=Path("/tmp/seaweed-m4-image")
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=SCRIPT_DIR.parent / "results" / "m4",
    )
    parser.add_argument("--images", type=int, default=5000)
    parser.add_argument("--queries", type=int, default=20)
    parser.add_argument("--query-offset", type=int, default=0)
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument(
        "--host-bin",
        type=Path,
        default=SCRIPT_DIR.parent.parent / "smartssd" / "build"
        / "real_image_topk_host_bench",
    )
    parser.add_argument("--data-node", default="192.168.0.11:8080")
    parser.add_argument("--csd-volume", default="http://192.168.0.11:8080")
    parser.add_argument("--replication", default="000")
    parser.add_argument("--topology", default="tan09-master+filer+storage;tan10-storage;tan11-smartssd")
    parser.add_argument("--code-commit", default="")
    parser.add_argument("--agent-sha256", default="")
    parser.add_argument("--xclbin-sha256", default="")
    parser.add_argument("--random-seed", type=int, default=20261217)
    args = parser.parse_args()
    if args.reps < 3:
        raise SystemExit("M4 requires at least 3 repetitions")
    if args.queries < 20:
        raise SystemExit("M4 requires at least 20 queries")

    args.output_dir.mkdir(parents=True, exist_ok=True)
    args.work.mkdir(parents=True, exist_ok=True)
    log_path = args.output_dir / "run.log"
    log_handle = log_path.open("w", encoding="utf-8")
    original_stdout = sys.stdout
    sys.stdout = Tee(original_stdout, log_handle)
    try:
        return execute(args)
    finally:
        sys.stdout = original_stdout
        log_handle.close()


def execute(args):
    status = fetch_json(args.csd_volume.rstrip("/") + "/compute/status")
    if not status.get("csd_enabled"):
        raise SystemExit(f"CSD is not enabled on {args.csd_volume}: {status}")
    print(f"[csd] {status}")

    needed = args.images + args.query_offset + args.queries
    print(f"[data] loading {needed} CIFAR-10 rows from {args.data}")
    png_images, labels = image.load_cifar_rows(str(args.data), needed)
    if len(png_images) < needed:
        raise SystemExit(f"dataset has {len(png_images)} rows, need {needed}")

    gallery_path = args.work / f"cifar10_{args.images}.bin"
    records = []
    descriptors = []
    gallery_labels = []
    with gallery_path.open("wb") as handle:
        for index in range(args.images):
            record = image.to_record(image.decode_rgb(png_images[index]), labels[index])
            handle.write(record)
            records.append(record)
            gallery_labels.append(labels[index])
            descriptors.append(image.descriptor(record))
    file_size = gallery_path.stat().st_size
    dataset_sha256 = sha256_file(gallery_path)

    queries = []
    for offset in range(args.queries):
        index = args.images + args.query_offset + offset
        record = image.to_record(image.decode_rgb(png_images[index]), labels[index])
        query_descriptor = image.descriptor(record)
        ranked = sorted(
            (
                (gallery_index, image.distance(query_descriptor, value))
                for gallery_index, value in enumerate(descriptors)
            ),
            key=lambda hit: (hit[1], hit[0]),
        )
        expected = format_hits(ranked[:args.k])
        descriptor_path = args.work / f"query_{index}.int32.bin"
        write_int32_query(descriptor_path, query_descriptor)
        queries.append({
            "index": index,
            "label": labels[index],
            "descriptor": query_descriptor,
            "descriptor_path": descriptor_path,
            "encoded": image.encode_descriptor(query_descriptor),
            "expected": expected,
            "precision": sum(
                1 for gallery_index, _ in ranked[:args.k]
                if gallery_labels[gallery_index] == labels[index]
            ) / float(args.k),
        })

    remote_path = f"/m4/cifar10_real_gallery_{args.images}.bin"
    upload_gallery(
        args.filer, gallery_path, remote_path, args.data_node, args.replication
    )
    chunks, metadata_body = metadata(args.filer, remote_path)
    if not chunks:
        raise SystemExit("uploaded gallery has no chunks")
    print(f"[data] {len(chunks)} chunks, {file_size / (1 << 20):.3f} MiB")

    (args.output_dir / "dataset-manifest.json").write_text(
        json.dumps({
            "dataset": "CIFAR-10 test Parquet",
            "source": str(args.data),
            "source_sha256": sha256_file(args.data),
            "gallery_sha256": dataset_sha256,
            "file_size": file_size,
            "record_size": image.RECORD_SIZE,
            "images": args.images,
            "topk": args.k,
            "queries": [
                {
                    "index": query["index"],
                    "label": query["label"],
                    "expected_result": query["expected"],
                    "precision_at_5": query["precision"],
                }
                for query in queries
            ],
            "remote_path": remote_path,
            "data_node": args.data_node,
            "replication": args.replication,
            "chunks": chunks,
            "metadata": metadata_body,
        }, indent=2, ensure_ascii=False)
        + "\n"
    )
    (args.output_dir / "reference-result.txt").write_text(
        "\n".join(
            f"query={q['index']} label={q['label']} "
            f"precision_at_5={q['precision']:.3f} result={q['expected']}"
            for q in queries
        )
        + "\n"
    )

    parameters = {
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "code_commit": args.code_commit,
        "agent_sha256": args.agent_sha256,
        "xclbin_sha256": args.xclbin_sha256,
        "dataset_sha256": dataset_sha256,
        "file_size": file_size,
        "chunk_count": len(chunks),
        "replication": args.replication,
        "topology": args.topology,
        "work": args.work,
        "remote_path": remote_path,
        "gallery_path": gallery_path,
        "gallery_labels": gallery_labels,
        "k": args.k,
    }
    (args.output_dir / "parameters.env").write_text(
        "\n".join([
            "experiment_id=M4",
            f"date_utc={parameters['date']}",
            f"code_commit={args.code_commit}",
            f"agent_sha256={args.agent_sha256}",
            f"xclbin_sha256={args.xclbin_sha256}",
            f"dataset_sha256={dataset_sha256}",
            f"file_size={file_size}",
            f"chunk_count={len(chunks)}",
            f"replication={args.replication}",
            f"topology={args.topology}",
            "record_size=4096",
            f"images={args.images}",
            f"queries={args.queries}",
            f"topk={args.k}",
            "cpu_limit=unlimited",
            "bandwidth_limit=unlimited",
            "cache_states=cold,warm",
            "concurrency=1",
            f"measurement_repetitions={args.reps}",
            f"data_node={args.data_node}",
            f"csd_status={json.dumps(status, separators=(',', ':'))}",
        ])
        + "\n"
    )

    rows = []
    cold_query = queries[0]
    cold_order = list(PATHS)
    random.Random(args.random_seed).shuffle(cold_order)
    for path in cold_order:
        rows.append(run_path(args, path, cold_query, parameters, "cold", 0))

    rng = random.Random(args.random_seed)
    for path in copy_order(PATHS, rng):
        run_path(args, path, queries[0], parameters, "warmup", 0)

    for repetition in range(1, args.reps + 1):
        for query_position, query in enumerate(queries):
            order = copy_order(PATHS, rng)
            print(
                f"[query] {query_position + 1}/{len(queries)} "
                f"index={query['index']} order={','.join(order)}"
            )
            for path in order:
                rows.append(
                    run_path(args, path, query, parameters, "warm", repetition)
                )

    fieldnames = list(rows[0].keys())
    with (args.output_dir / "raw.csv").open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)

    summary = summarize(rows)
    fieldnames = list(summary[0].keys())
    with (args.output_dir / "summary.csv").open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(summary)

    failures = [row for row in rows if row["status"] != "PASS"]
    print("\n[summary]")
    for row in summary:
        print(
            f"  {row['cache_state']:6s} {row['path']:18s} "
            f"median={float(row['median_latency_ms']):.3f} ms "
            f"p95={float(row['p95_latency_ms']):.3f} ms "
            f"passes={row['passes']}/{row['runs']} "
            f"precision@5={row['mean_precision_at_5']}"
        )
    if failures:
        print(f"[result] FAIL: {len(failures)} rows failed", file=sys.stderr)
        return 1
    print("[result] PASS: all M4 rows are exact and accepted")
    return 0


def copy_order(values, rng):
    result = list(values)
    rng.shuffle(result)
    return result


if __name__ == "__main__":
    raise SystemExit(main())
