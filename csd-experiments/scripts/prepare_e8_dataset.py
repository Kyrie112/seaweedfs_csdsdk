#!/usr/bin/env python3
"""Prepare CIFAR-10 train galleries and held-out test queries for E8."""

import argparse
import hashlib
import json
import struct
import sys
from pathlib import Path


DEPS_DIR = Path("/home/tan/new_workspace/.deps")
if DEPS_DIR.exists():
    sys.path.insert(0, str(DEPS_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import cifar10_image_search_experiment as image  # noqa: E402


MIB = 1024 * 1024
GALLERY_SIZES = (1000, 5000, 10000)
TOP_K_VALUES = (1, 5, 20)


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def format_hits(ranked):
    return ",".join(f"{index}:{distance}" for distance, index in ranked)


def write_query(path, descriptor):
    path.write_bytes(struct.pack("<%di" % len(descriptor), *descriptor))


def build_galleries(train_images, train_labels, work_dir):
    paths = {size: work_dir / f"gallery_train_{size}.bin" for size in GALLERY_SIZES}
    handles = {size: path.open("wb") for size, path in paths.items()}
    records = []
    try:
        for index, (png, label) in enumerate(zip(train_images, train_labels)):
            if index >= max(GALLERY_SIZES):
                break
            record = image.to_record(image.decode_rgb(png), label)
            records.append(record)
            for size, handle in handles.items():
                if index < size:
                    handle.write(record)
        for handle in handles.values():
            handle.flush()
    finally:
        for handle in handles.values():
            handle.close()
    return records, paths


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--train", type=Path, required=True)
    parser.add_argument("--test", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--queries", type=int, default=20)
    args = parser.parse_args()
    if args.queries < 20:
        raise SystemExit("E8 requires at least 20 held-out queries")

    args.work.mkdir(parents=True, exist_ok=True)
    args.output.parent.mkdir(parents=True, exist_ok=True)

    print(f"[prepare-e8] loading {max(GALLERY_SIZES)} train images from {args.train}")
    train_images, train_labels = image.load_cifar_rows(
        str(args.train), max(GALLERY_SIZES)
    )
    if len(train_images) < max(GALLERY_SIZES):
        raise SystemExit(
            f"training parquet has {len(train_images)} rows, need {max(GALLERY_SIZES)}"
        )
    print(f"[prepare-e8] loading {args.queries} held-out test images from {args.test}")
    test_images, test_labels = image.load_cifar_rows(str(args.test), args.queries)
    if len(test_images) < args.queries:
        raise SystemExit(
            f"test parquet has {len(test_images)} rows, need {args.queries}"
        )

    records, gallery_paths = build_galleries(train_images, train_labels, args.work)
    print("[prepare-e8] computing gallery descriptors for independent reference")
    gallery_descriptors = [image.descriptor(record) for record in records]

    galleries = {}
    for size in GALLERY_SIZES:
        path = gallery_paths[size]
        galleries[str(size)] = {
            "path": str(path),
            "images": size,
            "bytes": path.stat().st_size,
            "records": size,
            "sha256": sha256_file(path),
        }

    queries = []
    for query_position, (png, label) in enumerate(zip(test_images, test_labels)):
        record = image.to_record(image.decode_rgb(png), label)
        descriptor = image.descriptor(record)
        descriptor_path = args.work / f"query_{query_position}.int32.bin"
        write_query(descriptor_path, descriptor)
        expected_by_gallery = {}
        precision_by_gallery = {}
        for size in GALLERY_SIZES:
            ranked = sorted(
                (
                    (image.distance(descriptor, gallery_descriptors[index]), index)
                    for index in range(size)
                ),
                key=lambda hit: (hit[0], hit[1]),
            )[:max(TOP_K_VALUES)]
            expected = {}
            precision = {}
            for k in TOP_K_VALUES:
                expected[str(k)] = format_hits(ranked[:k])
                precision[str(k)] = sum(
                    1 for _, index in ranked[:k] if train_labels[index] == label
                ) / float(k)
            expected_by_gallery[str(size)] = expected
            precision_by_gallery[str(size)] = precision
        queries.append({
            "index": query_position,
            "label": label,
            "descriptor_path": str(descriptor_path),
            "descriptor_base64": image.encode_descriptor(descriptor),
            "descriptor": descriptor,
            "expected": expected_by_gallery,
            "precision": precision_by_gallery,
        })

    manifest = {
        "dataset": "CIFAR-10",
        "split": {"gallery": "train", "queries": "test"},
        "train_parquet": str(args.train),
        "train_parquet_sha256": sha256_file(args.train),
        "test_parquet": str(args.test),
        "test_parquet_sha256": sha256_file(args.test),
        "record_size": image.RECORD_SIZE,
        "descriptor_dimensions": image.DESCRIPTOR_DIMS,
        "gallery_sizes": list(GALLERY_SIZES),
        "top_k_values": list(TOP_K_VALUES),
        "galleries": galleries,
        "query_count": len(queries),
        "queries": queries,
    }
    args.output.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    print(
        f"[prepare-e8] galleries={len(galleries)} queries={len(queries)} "
        f"manifest={args.output}"
    )


if __name__ == "__main__":
    main()
