#!/usr/bin/env python3
"""Prepare the E10 64 MiB gallery and eight exact 8 MiB chunks for ablation."""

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
SLICE_COUNT = 8


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def copy_slice(source, target, offset, length):
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    with Path(source).open("rb") as src, temporary.open("wb") as dst:
        src.seek(offset)
        remaining = length
        while remaining:
            block = src.read(min(1024 * 1024, remaining))
            if not block:
                raise RuntimeError(f"{source} ended before slice at {offset}")
            dst.write(block)
            remaining -= len(block)
        dst.flush()
    temporary.replace(target)


def verify_slice(source, slice_path, offset, length):
    with Path(source).open("rb") as full, Path(slice_path).open("rb") as part:
        full.seek(offset)
        remaining = length
        while remaining:
            expected = full.read(min(1024 * 1024, remaining))
            actual = part.read(len(expected))
            if not expected or actual != expected:
                raise RuntimeError(
                    f"{slice_path} is not the exact byte slice [{offset}, {offset + length})"
                )
            remaining -= len(expected)
        if part.read(1):
            raise RuntimeError(f"{slice_path} is longer than {length} bytes")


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


def shift_partial(text, base):
    hits = []
    for item in text.split(","):
        index_text, distance_text = item.split(":", 1)
        hits.append((int(index_text) + base, int(distance_text)))
    return hits


def merge_shifted(partials, records_per_slice, k):
    candidates = []
    for slice_index, text in enumerate(partials):
        candidates.extend(shift_partial(text, slice_index * records_per_slice))
    candidates.sort(key=lambda hit: (hit[1], hit[0]))
    return ",".join(f"{index}:{distance}" for index, distance in candidates[:k])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--canonical",
        type=Path,
        default=Path("/home/tan/new_workspace/tmpbuild/m1_image_data/cifar10_64MiB.bin"),
    )
    parser.add_argument(
        "--query",
        type=Path,
        default=Path("/home/tan/new_workspace/tmpbuild/m1_image_data/query.int32.bin"),
    )
    parser.add_argument(
        "--work",
        type=Path,
        default=Path("/home/tan/new_workspace/tmpbuild/e10_image_data"),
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
    parser.add_argument("--k", type=int, default=TOPK)
    args = parser.parse_args()

    expected_bytes = SLICE_COUNT * CHUNK_SIZE_MIB * MIB
    if args.canonical.stat().st_size != expected_bytes:
        raise SystemExit(f"E10 canonical gallery must be exactly 64 MiB: {args.canonical}")
    if args.query.stat().st_size != 144 * 4:
        raise SystemExit(f"E10 query must contain 144 int32 values: {args.query}")
    if not args.host_bin.is_file():
        raise SystemExit(f"host reference binary not found: {args.host_bin}")
    args.work.mkdir(parents=True, exist_ok=True)

    slice_bytes = CHUNK_SIZE_MIB * MIB
    slice_records = slice_bytes // RECORD_SIZE
    full_expected = host_expected(args.host_bin, args.canonical, args.query, args.k)

    slices = []
    partials = []
    for index in range(SLICE_COUNT):
        offset = index * slice_bytes
        path = args.work / f"cifar10_slice_{index}_8MiB.bin"
        expected_sha = None
        if path.exists() and path.stat().st_size == slice_bytes:
            verify_slice(args.canonical, path, offset, slice_bytes)
            expected_sha = sha256_file(path)
        if expected_sha is None:
            copy_slice(args.canonical, path, offset, slice_bytes)
            verify_slice(args.canonical, path, offset, slice_bytes)

        partial = host_expected(args.host_bin, path, args.query, args.k)
        partials.append(partial)
        slices.append({
            "index": index,
            "offset": offset,
            "records": slice_records,
            "bytes": slice_bytes,
            "path": str(path),
            "sha256": sha256_file(path),
            "expected_result": partial,
        })
        print(
            f"[prepare-e10] slice={index} offset={offset} sha256={slices[-1]['sha256'][:12]} "
            f"expected={partial}",
            flush=True,
        )

    merged = merge_shifted(partials, slice_records, args.k)
    if merged != full_expected:
        raise RuntimeError(
            f"client merge over eight slices {merged!r} != full gallery {full_expected!r}"
        )

    manifest = {
        "dataset": "CIFAR-10 deterministic 64 MiB prefix corpus",
        "canonical_path": str(args.canonical),
        "canonical_sha256": sha256_file(args.canonical),
        "query_path": str(args.query),
        "query_base64": base64.b64encode(args.query.read_bytes()).decode(),
        "query_sha256": sha256_file(args.query),
        "record_size": RECORD_SIZE,
        "topk": args.k,
        "chunk_size_mib": CHUNK_SIZE_MIB,
        "full": {
            "bytes": expected_bytes,
            "records": expected_bytes // RECORD_SIZE,
            "chunk_count": SLICE_COUNT,
            "path": str(args.canonical),
            "sha256": sha256_file(args.canonical),
            "expected_result": full_expected,
        },
        "slices": slices,
        "slices_merged_expected_result": merged,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(
        f"[prepare-e10] full_result={full_expected} slices_verified={len(slices)} "
        f"manifest={args.output}",
        flush=True,
    )


if __name__ == "__main__":
    raise SystemExit(main())
