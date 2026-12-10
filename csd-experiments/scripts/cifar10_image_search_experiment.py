#!/usr/bin/env python3
"""Real natural-image top-k search on CIFAR-10 for the SmartSSD operator.

The input is the public uoft-cs/cifar10 test split downloaded from Hugging Face
as a Parquet file. Each image is converted into a 4096-byte SeaweedFS record:

  3072 RGB bytes | 1 class label | 1023 zero padding bytes

The query is a held-out image. The host sends only a 48-feature descriptor; the
operator scans the stored RGB records, computes the same descriptor, and returns
the local top-k. The filer merges per-chunk top-k lists for multi-chunk files.
"""

import argparse
import base64
import csv
import io
import os
import statistics
import struct
import sys
import time
import urllib.parse

try:
    import pyarrow.parquet as pq
except ImportError as exc:
    raise SystemExit(
        "pyarrow is required to read the CIFAR-10 Parquet shard; "
        "install it locally and add it to PYTHONPATH"
    ) from exc

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import image_search_experiment as base  # noqa: E402

IMAGE_SIDE = 32
CHANNELS = 3
PIXEL_BYTES = IMAGE_SIDE * IMAGE_SIDE * CHANNELS
GRID_SIDE = 4
CELL_SIDE = IMAGE_SIDE // GRID_SIDE
COLOR_DIMS = GRID_SIDE * GRID_SIDE * CHANNELS
EDGE_DIMS = GRID_SIDE * GRID_SIDE * 2
HIST_SIDE = 4
HIST_DIMS = HIST_SIDE * HIST_SIDE * HIST_SIDE
DESCRIPTOR_DIMS = COLOR_DIMS + EDGE_DIMS + HIST_DIMS
RECORD_SIZE = 4096

CIFAR_CLASSES = (
    "airplane", "automobile", "bird", "cat", "deer",
    "dog", "frog", "horse", "ship", "truck",
)


def descriptor(record):
    color = [0] * COLOR_DIMS
    edge = [0] * EDGE_DIMS
    histogram = [0] * HIST_DIMS
    luma = [0] * (IMAGE_SIDE * IMAGE_SIDE)
    for y in range(IMAGE_SIDE):
        cell_y = y // CELL_SIDE
        for x in range(IMAGE_SIDE):
            cell_x = x // CELL_SIDE
            cell = cell_y * GRID_SIDE + cell_x
            pixel = (y * IMAGE_SIDE + x) * CHANNELS
            r, g, b = record[pixel:pixel + 3]
            color[cell * CHANNELS] += r
            color[cell * CHANNELS + 1] += g
            color[cell * CHANNELS + 2] += b
            luma[y * IMAGE_SIDE + x] = (77 * r + 150 * g + 29 * b) >> 8
            histogram[((r >> 6) << 4) | ((g >> 6) << 2) | (b >> 6)] += 1

    pixels_per_cell = CELL_SIDE * CELL_SIDE
    out = [value // pixels_per_cell for value in color]
    for y in range(IMAGE_SIDE - 1):
        for x in range(IMAGE_SIDE - 1):
            cell = (y // CELL_SIDE) * GRID_SIDE + x // CELL_SIDE
            value = luma[y * IMAGE_SIDE + x]
            edge[cell * 2] += abs(value - luma[y * IMAGE_SIDE + x + 1])
            edge[cell * 2 + 1] += abs(value - luma[(y + 1) * IMAGE_SIDE + x])
    out.extend(value // pixels_per_cell for value in edge)
    out.extend(value * 4 for value in histogram)
    return out


def distance(left, right):
    return sum(abs(a - b) for a, b in zip(left, right))


def brute_force_payload(payload, query_descriptor, k):
    """Recompute descriptors from downloaded records and rank them on the host."""
    scored = []
    for index in range(len(payload) // RECORD_SIZE):
        record = payload[index * RECORD_SIZE:(index + 1) * RECORD_SIZE]
        scored.append((index, distance(query_descriptor, descriptor(record))))
    scored.sort(key=lambda hit: (hit[1], hit[0]))
    return scored[:k]


def encode_descriptor(values):
    return base64.b64encode(
        struct.pack("<%di" % DESCRIPTOR_DIMS, *values)
    ).decode()


def parse_hits(text):
    text = text.strip()
    if not text:
        return []
    return [
        tuple(int(value) for value in entry.split(":", 1))
        for entry in text.split(",")
    ]


def load_cifar_rows(path, limit):
    parquet = pq.ParquetFile(path)
    images = []
    labels = []
    for row_group in range(parquet.metadata.num_row_groups):
        table = parquet.read_row_group(
            row_group, columns=["img", "label"]
        ).to_pylist()
        for row in table:
            images.append(row["img"]["bytes"])
            labels.append(int(row["label"]))
            if len(images) >= limit:
                return images, labels
    return images, labels


def decode_rgb(png_bytes):
    image = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    if image.size != (IMAGE_SIDE, IMAGE_SIDE):
        image = image.resize((IMAGE_SIDE, IMAGE_SIDE), Image.BILINEAR)
    raw = image.tobytes()
    if len(raw) != PIXEL_BYTES:
        raise ValueError("decoded image has %d RGB bytes, want %d" %
                         (len(raw), PIXEL_BYTES))
    return raw


def to_record(rgb, label):
    if len(rgb) != PIXEL_BYTES:
        raise ValueError("invalid RGB payload length")
    return rgb + bytes((label & 0xFF,)) + bytes(RECORD_SIZE - PIXEL_BYTES - 1)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--filer", default="http://192.168.0.9:8888")
    parser.add_argument("--data", required=True,
                        help="CIFAR-10 test Parquet shard")
    parser.add_argument("--work", default="/tmp/cifar10-csd")
    parser.add_argument("--images", type=int, default=5000,
                        help="gallery size; 5000 creates a multi-chunk file")
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--reps", type=int, default=5)
    parser.add_argument("--query-offset", type=int, default=0,
                        help="held-out query after the gallery")
    parser.add_argument("--precision-queries", type=int, default=20)
    parser.add_argument("--csv", default=None)
    args = parser.parse_args()

    os.makedirs(args.work, exist_ok=True)
    gallery_path = os.path.join(args.work, "cifar10_gallery.bin")
    upload_path = "/data/cifar10_real_gallery.bin"
    compute_base = args.filer + upload_path + "?compute=real_image_topk"

    needed = args.images + max(1, args.query_offset + 1, args.precision_queries)
    print("[data] loading CIFAR-10 test rows from %s" % args.data)
    png_images, labels = load_cifar_rows(args.data, needed)
    if len(png_images) < args.images + 1:
        print("dataset has too few rows: %d" % len(png_images), file=sys.stderr)
        return 2

    records = []
    gallery_labels = []
    with open(gallery_path, "wb") as handle:
        for index in range(args.images):
            rgb = decode_rgb(png_images[index])
            label = labels[index]
            handle.write(to_record(rgb, label))
            records.append(rgb)
            gallery_labels.append(label)
    payload = open(gallery_path, "rb").read()
    print("[data] gallery: %d real RGB images, %.2f MiB" %
          (args.images, len(payload) / float(1 << 20)))

    gallery_descriptors = [
        descriptor(payload[index * RECORD_SIZE:(index + 1) * RECORD_SIZE])
        for index in range(args.images)
    ]

    def rank(query_descriptor):
        scored = [
            (index, distance(query_descriptor, value))
            for index, value in enumerate(gallery_descriptors)
        ]
        return sorted(scored, key=lambda hit: (hit[1], hit[0]))

    query_index = args.images + args.query_offset
    query_rgb = decode_rgb(png_images[query_index])
    query_label = labels[query_index]
    query_descriptor = descriptor(to_record(query_rgb, query_label))
    query_encoded = encode_descriptor(query_descriptor)
    truth = rank(query_descriptor)[:args.k]
    class_name = CIFAR_CLASSES[query_label]
    print("[ref] held-out image #%d (%s), top-%d: %s" %
          (query_index, class_name, args.k, truth))

    print("[up] uploading %s" % upload_path)
    print("     " + base.upload_file(
        gallery_path, args.filer + upload_path,
        content_type="image/x-cifar10-rgb32",
    ))

    rows = []
    latencies = []
    for rep in range(1, args.reps + 1):
        url = (compute_base + "&k=%d&rec=%d&q=%s" %
               (args.k, RECORD_SIZE, urllib.parse.quote(query_encoded)))
        body, headers, elapsed_ms = base.http_get(url)
        text = body.decode().strip()
        hits = parse_hits(text)
        exact = hits == truth
        same_class = sum(
            1 for index, _ in hits if gallery_labels[index] == query_label
        )
        latencies.append(elapsed_ms)
        rows.append({
            "phase": "near-storage",
            "rep": rep,
            "k": args.k,
            "latency_ms": "%.2f" % elapsed_ms,
            "bytes_returned": len(body),
            "chunks": headers.get("X-Compute-Chunks", ""),
            "device_read_ms": headers.get("X-Compute-Device-Read-Ms", ""),
            "kernel_ms": headers.get("X-Compute-Kernel-Ms", ""),
            "exact": int(exact),
            "same_class": same_class,
            "hits": text,
        })
        print("[run] rep=%d %.2f ms chunks=%s exact=%s same_class=%d/%d %s" %
              (rep, elapsed_ms, headers.get("X-Compute-Chunks", "?"),
               exact, same_class, args.k, text))

    raw_body, _, download_ms = base.http_get(args.filer + upload_path)
    started = time.perf_counter()
    local_hits = brute_force_payload(raw_body, query_descriptor, args.k)
    compute_ms = (time.perf_counter() - started) * 1000.0
    baseline_ms = download_ms + compute_ms
    print("[py-base] download %.2f MiB in %.2f ms, client search %.2f ms, "
          "total %.2f ms" %
          (len(raw_body) / float(1 << 20), download_ms, compute_ms,
           baseline_ms))
    rows.append({
        "phase": "download+python-reference-search",
        "rep": 1,
        "k": args.k,
        "latency_ms": "%.2f" % baseline_ms,
        "bytes_returned": len(raw_body),
        "chunks": "",
        "device_read_ms": "%.2f" % download_ms,
        "kernel_ms": "%.2f" % compute_ms,
        "exact": int(local_hits == truth),
        "same_class": sum(
            1 for index, _ in local_hits
            if gallery_labels[index] == query_label
        ),
        "hits": ",".join("%d:%d" % hit for hit in local_hits),
    })

    precision_values = []
    for offset in range(args.precision_queries):
        index = args.images + offset
        if index >= len(png_images):
            break
        rgb = decode_rgb(png_images[index])
        query = descriptor(to_record(rgb, labels[index]))
        hits = rank(query)[:args.k]
        precision_values.append(sum(
            1 for hit_index, _ in hits
            if gallery_labels[hit_index] == labels[index]
        ) / float(args.k))
    mean_precision = statistics.mean(precision_values) if precision_values else 0.0

    exact_runs = sum(
        1 for row in rows
        if row["phase"] == "near-storage" and row["exact"] == 1
    )
    returned = int(rows[0]["bytes_returned"])
    print()
    print("[sum] near-storage median %.2f ms, returned %d bytes" %
          (statistics.median(latencies), returned))
    print("[sum] baseline %.2f ms, transferred %d bytes" %
          (baseline_ms, len(raw_body)))
    print("[sum] traffic reduction %.6f%% (%.1fx)" %
          (100.0 * (1 - returned / float(len(raw_body))),
           len(raw_body) / float(max(returned, 1))))
    print("[sum] exactness %d/%d" % (exact_runs, len(latencies)))
    print("[sum] mean precision@%d over %d held-out natural images: %.3f" %
          (args.k, len(precision_values), mean_precision))

    rows.append({
        "phase": "precision@%d-%d-queries" % (args.k, len(precision_values)),
        "rep": 1,
        "k": args.k,
        "latency_ms": "",
        "bytes_returned": "",
        "chunks": "",
        "device_read_ms": "",
        "kernel_ms": "",
        "exact": "",
        "same_class": "%.3f" % mean_precision,
        "hits": "",
    })

    if args.csv:
        os.makedirs(os.path.dirname(args.csv), exist_ok=True)
        with open(args.csv, "w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        print("[sum] CSV written to %s" % args.csv)

    if exact_runs != len(latencies):
        print("[sum] FAIL: real-image operator disagrees with reference",
              file=sys.stderr)
        return 1
    print("[sum] PASS: CIFAR-10 top-k is exact")
    return 0


if __name__ == "__main__":
    sys.exit(main())
