#!/usr/bin/env python3
"""Prepare the E11 64/256 MiB CIFAR-10 galleries and independent Top-5 references."""

import argparse
import base64
import hashlib
import json
import subprocess
from pathlib import Path


MIB = 1024 * 1024
RECORD_SIZE = 4096
TOPK = 5
CHUNK_SIZE_MIB = 8
SIZES_MIB = (64, 256)


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def verify_prefix(canonical, candidate, length):
    with Path(canonical).open("rb") as full, Path(candidate).open("rb") as part:
        remaining = length
        while remaining:
            expected = full.read(min(1024 * 1024, remaining))
            actual = part.read(len(expected))
            if not expected or actual != expected:
                raise RuntimeError(f"{candidate} is not an exact {length}-byte prefix")
            remaining -= len(expected)
        if part.read(1):
            raise RuntimeError(f"{candidate} is longer than {length} bytes")


def host_expected(host_bin, gallery, query):
    completed = subprocess.run(
        [str(host_bin), str(gallery), str(query), str(TOPK), "1"],
        check=True,
        capture_output=True,
        text=True,
    )
    for line in completed.stdout.splitlines():
        if line.startswith("result="):
            return line.split("=", 1)[1].strip()
    raise RuntimeError(f"host reference returned no result for {gallery}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--canonical",
        type=Path,
        default=Path("/home/tan/new_workspace/tmpbuild/m1_image_data/cifar10_256MiB.bin"),
    )
    parser.add_argument(
        "--sixty-four",
        type=Path,
        default=Path("/home/tan/new_workspace/tmpbuild/m1_image_data/cifar10_64MiB.bin"),
    )
    parser.add_argument(
        "--query",
        type=Path,
        default=Path("/home/tan/new_workspace/tmpbuild/m1_image_data/query.int32.bin"),
    )
    parser.add_argument(
        "--host-bin",
        type=Path,
        default=Path(
            "/home/tan/new_workspace/seaweedfs_csdsdk/smartssd/build/"
            "real_image_topk_host_bench"
        ),
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    canonical_bytes = max(SIZES_MIB) * MIB
    if args.canonical.stat().st_size != canonical_bytes:
        raise SystemExit(f"E11 canonical gallery must be {max(SIZES_MIB)} MiB")
    if args.sixty_four.stat().st_size != 64 * MIB:
        raise SystemExit("E11 64 MiB gallery has an unexpected size")
    if args.query.stat().st_size != 144 * 4:
        raise SystemExit("E11 query must contain 144 int32 values")
    if not args.host_bin.is_file():
        raise SystemExit(f"host reference binary not found: {args.host_bin}")
    verify_prefix(args.canonical, args.sixty_four, 64 * MIB)

    paths = {64: args.sixty_four, 256: args.canonical}
    datasets = []
    for size_mib in SIZES_MIB:
        path = paths[size_mib]
        size_bytes = size_mib * MIB
        expected = host_expected(args.host_bin, path, args.query)
        datasets.append({
            "size_mib": size_mib,
            "bytes": size_bytes,
            "records": size_bytes // RECORD_SIZE,
            "chunk_count": size_bytes // (CHUNK_SIZE_MIB * MIB),
            "path": str(path),
            "sha256": sha256_file(path),
            "expected_result": expected,
        })
        print(
            f"[prepare-e11] size={size_mib}MiB chunks={datasets[-1]['chunk_count']} "
            f"expected={expected}",
            flush=True,
        )

    manifest = {
        "dataset": "CIFAR-10 deterministic prefix corpus",
        "canonical_path": str(args.canonical),
        "canonical_sha256": sha256_file(args.canonical),
        "query_path": str(args.query),
        "query_base64": base64.b64encode(args.query.read_bytes()).decode(),
        "query_sha256": sha256_file(args.query),
        "record_size": RECORD_SIZE,
        "topk": TOPK,
        "chunk_size_mib": CHUNK_SIZE_MIB,
        "datasets": datasets,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(f"[prepare-e11] wrote {args.output}", flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
