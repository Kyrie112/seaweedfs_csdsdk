#!/usr/bin/env python3
"""Prepare the canonical eight-point CIFAR-10 prefix series for E9."""

import argparse
import hashlib
import json
import base64
import shutil
import subprocess
from pathlib import Path


MIB = 1024 * 1024
SIZES_MIB = (4, 8, 16, 32, 64, 128, 176, 256)
CHUNK_SIZE_MIB = 8
RECORD_SIZE = 4096


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def verify_prefix(source, prefix, length):
    remaining = length
    with Path(source).open("rb") as full, Path(prefix).open("rb") as part:
        while remaining:
            expected = full.read(min(1024 * 1024, remaining))
            actual = part.read(len(expected))
            if not expected or actual != expected:
                raise RuntimeError(
                    f"{prefix} is not an exact {length}-byte prefix of {source}"
                )
            remaining -= len(expected)
        if part.read(1):
            raise RuntimeError(f"{prefix} is longer than {length} bytes")


def copy_prefix(source, target, length):
    target.parent.mkdir(parents=True, exist_ok=True)
    with Path(source).open("rb") as src, target.open("wb") as dst:
        remaining = length
        while remaining:
            block = src.read(min(1024 * 1024, remaining))
            if not block:
                raise RuntimeError(f"{source} is shorter than {length} bytes")
            dst.write(block)
            remaining -= len(block)
        dst.flush()


def host_expected(host_bin, gallery, query, k):
    completed = subprocess.run(
        [str(host_bin), str(gallery), str(query), str(k), "1"],
        check=True,
        capture_output=True,
        text=True,
    )
    for line in completed.stdout.splitlines():
        if line.startswith("result="):
            return line.split("=", 1)[1].strip()
    raise RuntimeError(f"host binary returned no result for {gallery}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--canonical",
        type=Path,
        default=Path("/home/tan/new_workspace/tmpbuild/m1_image_data/cifar10_256MiB.bin"),
    )
    parser.add_argument(
        "--query",
        type=Path,
        default=Path("/home/tan/new_workspace/tmpbuild/m1_image_data/query.int32.bin"),
    )
    parser.add_argument(
        "--work",
        type=Path,
        default=Path("/home/tan/new_workspace/tmpbuild/e9_image_data"),
    )
    parser.add_argument(
        "--host-bin",
        type=Path,
        default=Path("/home/tan/new_workspace/seaweedfs_csdsdk/smartssd/build/real_image_topk_host_bench"),
    )
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--k", type=int, default=5)
    args = parser.parse_args()

    if args.canonical.stat().st_size != 256 * MIB:
        raise SystemExit("E9 canonical gallery must be exactly 256 MiB")
    if args.query.stat().st_size != 144 * 4:
        raise SystemExit("E9 query descriptor must be 144 int32 values")
    if not args.host_bin.is_file():
        raise SystemExit(f"host binary not found: {args.host_bin}")
    args.work.mkdir(parents=True, exist_ok=True)

    candidates = {
        4: Path("/home/tan/new_workspace/tmpbuild/e4_image_data/cifar10_4MiB.bin"),
        16: Path("/home/tan/new_workspace/tmpbuild/m1_image_data/cifar10_16MiB.bin"),
        32: Path("/home/tan/new_workspace/tmpbuild/e4_image_data/cifar10_32MiB.bin"),
        64: Path("/home/tan/new_workspace/tmpbuild/m1_image_data/cifar10_64MiB.bin"),
        128: Path("/home/tan/new_workspace/tmpbuild/e4_image_data/cifar10_128MiB.bin"),
        176: Path("/home/tan/new_workspace/tmpbuild/m1_image_data/cifar10_176MiB.bin"),
        256: args.canonical,
    }
    eight_mib = args.work / "cifar10_8MiB.bin"
    if not eight_mib.exists() or eight_mib.stat().st_size != 8 * MIB:
        copy_prefix(args.canonical, eight_mib, 8 * MIB)
    candidates[8] = eight_mib

    records = []
    for size_mib in SIZES_MIB:
        path = candidates[size_mib]
        expected_size = size_mib * MIB
        if not path.is_file() or path.stat().st_size != expected_size:
            raise SystemExit(f"missing or invalid E9 gallery: {path}")
        verify_prefix(args.canonical, path, expected_size)
        expected = host_expected(args.host_bin, path, args.query, args.k)
        records.append({
            "size_mib": size_mib,
            "bytes": expected_size,
            "records": expected_size // RECORD_SIZE,
            "path": str(path),
            "sha256": sha256_file(path),
            "expected_result": expected,
            "configured_chunk_size_mib": CHUNK_SIZE_MIB,
            "expected_chunks": (expected_size + CHUNK_SIZE_MIB * MIB - 1)
            // (CHUNK_SIZE_MIB * MIB),
        })
        print(
            f"[prepare-e9] size={size_mib}MiB chunk_count={records[-1]['expected_chunks']} "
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
        "topk": args.k,
        "configured_chunk_size_mib": CHUNK_SIZE_MIB,
        "datasets": records,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"[prepare-e9] wrote {args.output} with {len(records)} scale points")


if __name__ == "__main__":
    main()
