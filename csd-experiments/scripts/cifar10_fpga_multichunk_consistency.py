#!/usr/bin/env python3
"""Multi-chunk consistency test for the dual-FPGA real-image top-k path."""

import argparse
import csv
import json
import os
import subprocess
import sys
import threading
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cifar10_fpga_consistency_experiment as consistency  # noqa: E402
import cifar10_image_search_experiment as cifar  # noqa: E402
import image_search_experiment as base  # noqa: E402


def arm_all(agents):
    armed = {}
    for agent in agents:
        status, body, _, _ = consistency.http_call(
            agent + "/v1/fault?mode=mutate-on-read&count=1", method="POST")
        armed[agent] = {"http": status, "body": body}
    return armed


def stats_for(agents):
    output = {}
    for agent in agents:
        status, body, _, _ = consistency.http_call(agent + "/v1/stats")
        output[agent] = json.loads(body) if status == 200 else {"error": body}
    return output


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--filer", default="http://192.168.0.9:8888")
    parser.add_argument("--agents",
                        default="http://192.168.0.11:18090,http://192.168.0.9:18090")
    parser.add_argument("--data", required=True)
    parser.add_argument("--work", default="/tmp/cifar10-fpga-multichunk")
    parser.add_argument("--images", type=int, default=20000)
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--min-chunks", type=int, default=2)
    parser.add_argument("--ssh-key", default="")
    parser.add_argument("--down-host", default="192.168.0.9")
    parser.add_argument("--agent-pattern", default="./bin/csd_agent")
    parser.add_argument("--csv", default=None)
    args = parser.parse_args()

    agents = [value.strip() for value in args.agents.split(",") if value.strip()]
    os.makedirs(args.work, exist_ok=True)
    upload_path = "/data/cifar10_multichunk_consistency.bin"
    gallery_a = os.path.join(args.work, "gallery_a.bin")
    gallery_b = os.path.join(args.work, "gallery_b.bin")

    print("[data] loading 2 × %d CIFAR-10 training images" % args.images)
    png, labels = cifar.load_cifar_rows(args.data, args.images * 2 + 1)
    if len(png) < args.images * 2 + 1:
        raise SystemExit("dataset does not contain enough rows")
    payload_a = consistency.build_gallery(
        gallery_a, png[:args.images], labels[:args.images])
    payload_b = consistency.build_gallery(
        gallery_b, png[args.images:args.images * 2],
        labels[args.images:args.images * 2])

    query = cifar.descriptor(
        cifar.to_record(cifar.decode_rgb(png[0]), labels[0]))
    query_encoded = cifar.encode_descriptor(query)
    truth_a = consistency.rank(query, consistency.descriptors(payload_a), args.k)
    truth_b = consistency.rank(query, consistency.descriptors(payload_b), args.k)
    url = consistency.query_url(args.filer, upload_path, args.k, query_encoded)

    rows = []

    def record(scenario, status, body, headers, latency, verdict, detail,
               matches=""):
        rows.append({
            "scenario": scenario,
            "http": status,
            "latency_ms": f"{latency:.2f}",
            "chunks": headers.get("X-Compute-Chunks", ""),
            "consistency_level": headers.get("X-Compute-Consistency-Level", ""),
            "snapshot": headers.get("X-Compute-Snapshot", ""),
            "stale_chunks": headers.get("X-Compute-Stale-Chunks", ""),
            "retry_reason": headers.get("X-Compute-Retry-Reason", ""),
            "matches": matches,
            "verdict": verdict,
            "detail": detail[:350],
        })
        print(f"[{scenario}] http={status} chunks={headers.get('X-Compute-Chunks','?')} "
              f"verdict={verdict} ({detail})")

    print("[up] uploading snapshot A (%d bytes)" % len(payload_a))
    base.upload_file(gallery_a, args.filer + upload_path,
                     content_type="image/x-cifar10-rgb32")

    stable_latencies = []
    observed_chunks = 0
    for rep in range(1, args.reps + 1):
        status, body, headers, latency = consistency.http_call(url, timeout=300)
        hits = consistency.parse_hits(status, body)
        chunks = int(headers.get("X-Compute-Chunks", "0") or 0)
        observed_chunks = max(observed_chunks, chunks)
        ok = status == 200 and hits == truth_a and chunks >= args.min_chunks
        stable_latencies.append(latency)
        record("A-stable-multichunk", status, body, headers, latency,
               "PASS" if ok else "FAIL", "snapshot A and chunks>=%d" % args.min_chunks,
               "A" if hits == truth_a else "none")

    print("[B] starting multi-chunk compute, then uploading snapshot B")
    concurrent = {}

    def run_compute():
        concurrent["value"] = consistency.http_call(url, timeout=600)

    worker = threading.Thread(target=run_compute)
    worker.start()
    time.sleep(0.03)
    upload_start = time.perf_counter()
    base.upload_file(gallery_b, args.filer + upload_path,
                     content_type="image/x-cifar10-rgb32")
    upload_ms = (time.perf_counter() - upload_start) * 1000.0
    worker.join()
    status, body, headers, latency = concurrent["value"]
    hits = consistency.parse_hits(status, body)
    matches_a = status == 200 and hits == truth_a
    matches_b = status == 200 and hits == truth_b
    ok = matches_a or matches_b or status in (409, 500)
    record("B-concurrent-overwrite", status, body, headers, latency,
           "PASS" if ok else "FAIL",
           "upload_ms=%.2f; result must be complete A, complete B, or explicit failure" %
           upload_ms, "A" if matches_a else ("B" if matches_b else "none"))

    status, body, headers, latency = consistency.http_call(url, timeout=300)
    hits = consistency.parse_hits(status, body)
    ok = status == 200 and hits == truth_b
    record("B2-stable-B", status, body, headers, latency,
           "PASS" if ok else "FAIL", "snapshot B", "B" if ok else "none")

    base.upload_file(gallery_a, args.filer + upload_path,
                     content_type="image/x-cifar10-rgb32")
    status, body, headers, latency = consistency.http_call(url, timeout=300)
    hits = consistency.parse_hits(status, body)
    ok = status == 200 and hits == truth_a
    record("C-restored-A", status, body, headers, latency,
           "PASS" if ok else "FAIL", "snapshot A", "A" if ok else "none")

    before_stats = stats_for(agents)
    armed = arm_all(agents)
    status, body, headers, latency = consistency.http_call(
        url + "&on_stale=fail", timeout=300)
    fail_ok = status == 409 and headers.get("X-Compute-Error-Class") == "stale_range"
    record("D1-multichunk-stale-fail", status, body, headers, latency,
           "PASS" if fail_ok else "FAIL",
           "armed=" + json.dumps(armed), "")

    armed = arm_all(agents)
    status, body, headers, latency = consistency.http_call(url, timeout=600)
    hits = consistency.parse_hits(status, body)
    retry_ok = status == 200 and hits == truth_a
    record("D2-multichunk-stale-retry", status, body, headers, latency,
           "PASS" if retry_ok else "FAIL",
           "armed=" + json.dumps(armed), "A" if retry_ok else "none")
    after_stats = stats_for(agents)

    if args.ssh_key:
        print("[F] stopping agent on %s: %s" %
              (args.down_host, args.agent_pattern))
        command = [
            "ssh", "-i", args.ssh_key, "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=no",
            "dess@" + args.down_host,
            "pkill -f '%s' || true" % args.agent_pattern,
        ]
        subprocess.run(command, check=False)
        time.sleep(1)
        status, body, headers, latency = consistency.http_call(url, timeout=600)
        hits = consistency.parse_hits(status, body)
        matches_a = status == 200 and hits == truth_a
        safe = matches_a or status != 200
        record("F-one-fpga-agent-down", status, body, headers, latency,
               "PASS" if safe else "FAIL",
               "success must be exact A; explicit failure is also safe",
               "A" if matches_a else "none")
    else:
        record("F-one-fpga-agent-down", "", "", {}, 0.0, "SKIPPED",
               "no SSH key supplied", "")

    record("G-agent-stats-before", 200, json.dumps(before_stats), {}, 0.0,
           "INFO", "counters before stale injection", "")
    record("G-agent-stats-after", 200, json.dumps(after_stats), {}, 0.0,
           "INFO", "counters after stale injection", "")

    if args.csv:
        os.makedirs(os.path.dirname(args.csv), exist_ok=True)
        with open(args.csv, "w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        print("[sum] CSV written to %s" % args.csv)

    failures = [row for row in rows if row["verdict"] == "FAIL"]
    stable_latencies.sort()
    median = stable_latencies[len(stable_latencies) // 2]
    print("[sum] rows=%d failures=%d observed_chunks=%d stable_median=%.2f ms" %
          (len(rows), len(failures), observed_chunks, median))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
