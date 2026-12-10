#!/usr/bin/env python3
"""Consistency experiment for the FPGA CIFAR-10 top-k operator.

Scenarios:
  A. stable gallery returns the expected snapshot result
  B. a new gallery version is uploaded while compute is running
  C. the agent reports stale_range and the filer either retries or fails clearly
  D. historical data versions survive while leased and are reclaimable after release
"""

import argparse
import csv
import json
import os
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

try:
    import pyarrow.parquet as pq  # noqa: F401
except ImportError as exc:
    raise SystemExit(
        "pyarrow is required; add the workspace-local dependency to PYTHONPATH"
    ) from exc

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cifar10_image_search_experiment as cifar  # noqa: E402
import image_search_experiment as base  # noqa: E402


def http_call(url, method="GET", timeout=120):
    request = urllib.request.Request(url, data=b"" if method != "GET" else None,
                                     method=method)
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode().strip(), \
                dict(response.headers), (time.perf_counter() - started) * 1000.0
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode().strip(), \
            dict(err.headers), (time.perf_counter() - started) * 1000.0


def descriptors(payload):
    return [
        cifar.descriptor(payload[i * cifar.RECORD_SIZE:(i + 1) * cifar.RECORD_SIZE])
        for i in range(len(payload) // cifar.RECORD_SIZE)
    ]


def rank(query, gallery_descriptors, k):
    hits = [
        (index, cifar.distance(query, descriptor))
        for index, descriptor in enumerate(gallery_descriptors)
    ]
    hits.sort(key=lambda hit: (hit[1], hit[0]))
    return hits[:k]


def build_gallery(path, png_images, labels):
    with open(path, "wb") as handle:
        for png, label in zip(png_images, labels):
            handle.write(cifar.to_record(cifar.decode_rgb(png), label))
    return open(path, "rb").read()


def query_url(filer, path, k, query_encoded, extra=""):
    return (f"{filer}{path}?compute=real_image_topk&k={k}"
            f"&rec={cifar.RECORD_SIZE}&q={urllib.parse.quote(query_encoded)}{extra}")


def parse_hits(status, body):
    return cifar.parse_hits(body) if status == 200 else []


def parse_volume_ids(master_status, target_url):
    nodes = [
        node
        for dc in master_status.get("Topology", {}).get("DataCenters", [])
        for rack in dc.get("Racks", [])
        for node in rack.get("DataNodes", [])
    ]
    target = next((node for node in nodes if node.get("Url") == target_url), None)
    if not target:
        return []
    raw = target.get("VolumeIds", "")
    ids = set()
    for token in raw.split():
        if "-" in token:
            left, right = token.split("-", 1)
            ids.update(range(int(left), int(right) + 1))
        elif token:
            ids.add(int(token))
    return sorted(ids)


def find_versioned_volume(volume_base, volume_id=None):
    best = None
    candidates = [volume_id] if volume_id is not None else range(1, 33)
    for volume_id in candidates:
        status, body, _, _ = http_call(
            f"{volume_base}/compute/versions?volume={volume_id}", timeout=10)
        if status != 200:
            continue
        data = json.loads(body)
        if data.get("versions") and (best is None or len(data["versions"]) > len(best[1])):
            best = (volume_id, data)
    return best


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--filer", default="http://192.168.0.9:8888")
    parser.add_argument("--master", default="http://192.168.0.9:9333")
    parser.add_argument("--agent", default="http://192.168.0.11:18090")
    parser.add_argument("--volume", default="http://192.168.0.11:8080")
    parser.add_argument("--volume-id", type=int, default=1)
    parser.add_argument("--data", required=True)
    parser.add_argument("--work", default="/tmp/cifar10-fpga-consistency")
    parser.add_argument("--images", type=int, default=5000)
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--reps", type=int, default=3)
    parser.add_argument("--csv", default=None)
    args = parser.parse_args()

    os.makedirs(args.work, exist_ok=True)
    upload_path = "/data/cifar10_consistency.bin"
    gallery_a = os.path.join(args.work, "gallery_a.bin")
    gallery_b = os.path.join(args.work, "gallery_b.bin")

    print("[data] loading two CIFAR-10 gallery snapshots")
    png, labels = cifar.load_cifar_rows(args.data, args.images * 2 + 1)
    payload_a = build_gallery(
        gallery_a, png[:args.images], labels[:args.images])
    payload_b = build_gallery(
        gallery_b, png[args.images:args.images * 2],
        labels[args.images:args.images * 2])
    query_rgb = cifar.decode_rgb(png[0])
    query_descriptor = cifar.descriptor(cifar.to_record(query_rgb, labels[0]))
    query_encoded = cifar.encode_descriptor(query_descriptor)
    truth_a = rank(query_descriptor, descriptors(payload_a), args.k)
    truth_b = rank(query_descriptor, descriptors(payload_b), args.k)

    rows = []

    def record(scenario, status, body, headers, latency, verdict, detail,
               matches=""):
        rows.append({
            "scenario": scenario,
            "http": status,
            "latency_ms": f"{latency:.2f}",
            "consistency_level": headers.get("X-Compute-Consistency-Level", ""),
            "snapshot": headers.get("X-Compute-Snapshot", ""),
            "stale_chunks": headers.get("X-Compute-Stale-Chunks", ""),
            "retry_reason": headers.get("X-Compute-Retry-Reason", ""),
            "matches": matches,
            "verdict": verdict,
            "detail": detail[:300],
        })

    print("[up] uploading snapshot A")
    base.upload_file(gallery_a, args.filer + upload_path,
                     content_type="image/x-cifar10-rgb32")
    url = query_url(args.filer, upload_path, args.k, query_encoded)

    # Warm the P2P path before measuring the stable baseline.
    http_call(url)
    stable_latencies = []
    for rep in range(1, args.reps + 1):
        status, body, headers, latency = http_call(url)
        hits = parse_hits(status, body)
        match = status == 200 and hits == truth_a
        stable_latencies.append(latency)
        record("A-stable", status, body, headers, latency,
               "PASS" if match else "FAIL", "baseline snapshot A",
               "A" if match else "none")
        print(f"[A] rep={rep} http={status} match={match} {latency:.2f} ms")

    print("[B] starting compute, then uploading snapshot B during the request")
    concurrent = {}

    def run_concurrent():
        concurrent["result"] = http_call(url)

    worker = threading.Thread(target=run_concurrent)
    worker.start()
    time.sleep(0.03)
    upload_started = time.perf_counter()
    base.upload_file(gallery_b, args.filer + upload_path,
                     content_type="image/x-cifar10-rgb32")
    upload_ms = (time.perf_counter() - upload_started) * 1000.0
    worker.join()
    status, body, headers, latency = concurrent["result"]
    hits = parse_hits(status, body)
    matches_a = status == 200 and hits == truth_a
    matches_b = status == 200 and hits == truth_b
    concurrent_verdict = "PASS" if matches_a or matches_b or status == 409 else "FAIL"
    matches = "A" if matches_a else ("B" if matches_b else "none")
    record("B-concurrent-overwrite", status, body, headers, latency,
           concurrent_verdict,
           f"upload_ms={upload_ms:.2f}; answer must match A or B",
           matches)
    print(f"[B] http={status} answer={matches} upload={upload_ms:.2f} ms "
          f"request={latency:.2f} ms")

    status, body, headers, latency = http_call(url)
    hits = parse_hits(status, body)
    b_ok = status == 200 and hits == truth_b
    record("B2-stable-after-update", status, body, headers, latency,
           "PASS" if b_ok else "FAIL", "baseline snapshot B",
           "B" if b_ok else "none")
    print(f"[B2] stable after overwrite: http={status} match_B={b_ok}")

    print("[restore] uploading snapshot A again")
    base.upload_file(gallery_a, args.filer + upload_path,
                     content_type="image/x-cifar10-rgb32")
    status, body, headers, latency = http_call(url)
    hits = parse_hits(status, body)
    restore_ok = status == 200 and hits == truth_a
    record("C-restored-A", status, body, headers, latency,
           "PASS" if restore_ok else "FAIL", "snapshot A restored",
           "A" if restore_ok else "none")

    print("[fault] arming one-shot mutate-on-read with on_stale=fail")
    status_arm, body_arm, _, _ = http_call(
        args.agent + "/v1/fault?mode=mutate-on-read&count=1", method="POST")
    fail_url = url + "&on_stale=fail"
    status, body, headers, latency = http_call(fail_url)
    fail_ok = status == 409 and headers.get("X-Compute-Error-Class") == "stale_range"
    record("D1-mid-read-stale-fail", status, body, headers, latency,
           "PASS" if fail_ok else "FAIL",
           "explicit stale_range required; arm=" + body_arm,
           "")
    print(f"[D1] arm={status_arm} http={status} "
          f"class={headers.get('X-Compute-Error-Class','')}")

    print("[fault] arming one-shot mutate-on-read with default retry")
    http_call(args.agent + "/v1/fault?mode=mutate-on-read&count=1", method="POST")
    status, body, headers, latency = http_call(url)
    hits = parse_hits(status, body)
    retry_ok = status == 200 and hits == truth_a
    record("D2-mid-read-stale-retry", status, body, headers, latency,
           "PASS" if retry_ok else "FAIL",
           "default policy must retry and return snapshot A",
           "A" if retry_ok else "none")
    print(f"[D2] http={status} match_A={retry_ok} "
          f"retry={headers.get('X-Compute-Retry-Reason','')!r}")

    stats_status, stats_body, _, _ = http_call(args.agent + "/v1/stats")
    stats = json.loads(stats_body) if stats_status == 200 else {}
    record("D3-agent-stats", stats_status, stats_body, {}, 0.0,
           "INFO", "stale and header-check counters", "")

    print("[versions] creating multiple historical generations")
    for i in range(3):
        base.upload_file(gallery_b, args.filer + upload_path,
                         content_type="image/x-cifar10-rgb32")
        http_call(url)
        base.upload_file(gallery_a, args.filer + upload_path,
                         content_type="image/x-cifar10-rgb32")
        http_call(url)
        http_call(args.master + "/vol/vacuum?garbageThreshold=0",
                  method="POST", timeout=180)
        http_call(url)

    version_info = find_versioned_volume(args.volume, args.volume_id)
    if not version_info:
        record("E-versions", "", "", {}, 0.0, "SKIPPED",
               "no retained versions found", "")
        version_ok = False
    else:
        volume_id, before = version_info
        versions = before.get("versions", [])
        historical = [v for v in versions if not v.get("current")]
        current = next((v for v in versions if v.get("current")), None)
        if not historical:
            record("E-versions", 200, json.dumps(before), {}, 0.0,
                   "FAIL", f"volume={volume_id}; no historical generation", "")
            version_ok = False
        else:
            generation = historical[0]["generation"]
            lease_url = (f"{args.volume}/compute/versions?volume={volume_id}"
                         f"&action=lease&generation={generation}&ttl=60s")
            status_lease, body_lease, _, _ = http_call(lease_url, method="POST")
            lease_id = json.loads(body_lease).get("lease", "")
            http_call(
                f"{args.volume}/compute/versions?volume={volume_id}&retention=0s",
                method="POST")
            _, leased_body, _, _ = http_call(
                f"{args.volume}/compute/versions?volume={volume_id}")
            leased_data = json.loads(leased_body)
            retained_while_leased = any(
                v.get("generation") == generation
                for v in leased_data.get("versions", []))
            record("E1-lease-blocks-gc", status_lease,
                   json.dumps(leased_data), {}, 0.0,
                   "PASS" if retained_while_leased else "FAIL",
                   f"volume={volume_id} generation={generation} lease={lease_id}",
                   "")
            if lease_id:
                http_call(
                    f"{args.volume}/compute/versions?volume={volume_id}"
                    f"&action=release&lease={lease_id}", method="POST")
            http_call(
                f"{args.volume}/compute/versions?volume={volume_id}&retention=0s",
                method="POST")
            _, after_body, _, _ = http_call(
                f"{args.volume}/compute/versions?volume={volume_id}")
            after = json.loads(after_body)
            current_ok = int(after.get("generation", -1)) == int(
                before.get("generation", -2))
            old_removed = not any(
                v.get("generation") == generation
                for v in after.get("versions", []))
            version_ok = current_ok and old_removed
            record("E2-release-and-gc", 200, json.dumps(after), {}, 0.0,
                   "PASS" if version_ok else "FAIL",
                   f"current generation must survive; old generation {generation} must be reclaimed",
                   "")

    status, body, headers, latency = http_call(url)
    hits = parse_hits(status, body)
    final_ok = status == 200 and hits == truth_a
    record("F-final-A", status, body, headers, latency,
           "PASS" if final_ok else "FAIL", "cluster remains usable", 
           "A" if final_ok else "none")

    if args.csv:
        os.makedirs(os.path.dirname(args.csv), exist_ok=True)
        with open(args.csv, "w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        print(f"[sum] CSV written to {args.csv}")

    failures = [row for row in rows if row["verdict"] == "FAIL"]
    print()
    print(f"[sum] rows={len(rows)} failures={len(failures)} "
          f"stable_median={sorted(stable_latencies)[len(stable_latencies)//2]:.2f} ms")
    print(f"[sum] agent stale_ranges={stats.get('stale_ranges')} "
          f"header_checks={stats.get('header_checks')}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
