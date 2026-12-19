#!/usr/bin/env python3
"""Prepare deterministic E6 single/multi-chunk snapshots A and B."""

import argparse
import base64
import hashlib
import json
import os
import subprocess
from pathlib import Path


MIB = 1024 * 1024
RECORD_SIZE = 4096
TOPK = 5


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def copy_slice(source, target, offset, length):
    source = Path(source)
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.stat().st_size < offset + length:
        raise RuntimeError(f"{source} is too short for slice [{offset}, {offset + length})")
    temporary = target.with_suffix(target.suffix + ".tmp")
    remaining = length
    with source.open("rb") as src, temporary.open("wb") as dst:
        src.seek(offset)
        while remaining:
            block = src.read(min(1024 * 1024, remaining))
            if not block:
                raise RuntimeError(f"unexpected EOF while slicing {source}")
            dst.write(block)
            remaining -= len(block)
        dst.flush()
        os.fsync(dst.fileno())
    temporary.replace(target)


def run_topk_reference(binary, payload, query, topk):
    completed = subprocess.run(
        [str(binary), str(payload), str(query), str(topk), "1"],
        check=True,
        capture_output=True,
        text=True,
    )
    for line in completed.stdout.splitlines():
        if line.startswith("result="):
            return line.split("=", 1)[1].strip()
    raise RuntimeError(f"host Top-K produced no result for {payload}: {completed.stdout!r}")


def item(path, size_mib, chunk_count, expected):
    return {
        "path": str(Path(path).resolve()),
        "size_mib": size_mib,
        "bytes": size_mib * MIB,
        "records": size_mib * MIB // RECORD_SIZE,
        "chunk_count": chunk_count,
        "sha256": sha256_file(path),
        "topk_expected": expected,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-dir", type=Path, required=True)
    parser.add_argument("--e4-manifest", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--host-topk", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    source_dir = args.source_dir.resolve()
    work_dir = args.work_dir.resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    e4_manifest = json.loads(args.e4_manifest.read_text(encoding="utf-8"))
    query_file = source_dir / "query.int32.bin"
    query_raw = base64.b64decode(e4_manifest["query_base64"], validate=True)
    if query_file.read_bytes() != query_raw:
        raise RuntimeError("query.int32.bin does not match the E4 manifest")

    single_a = Path(e4_manifest["files"]["1"]["path"])
    multi_a = Path(e4_manifest["files"]["8"]["path"])
    single_b = work_dir / "cifar10_4MiB_B.bin"
    multi_b = work_dir / "cifar10_64MiB_B.bin"

    copy_slice(source_dir / "cifar10_16MiB.bin", single_b, 8 * MIB, 4 * MIB)
    copy_slice(source_dir / "cifar10_176MiB.bin", multi_b, 16 * MIB, 64 * MIB)

    expected = {
        "single_a": run_topk_reference(args.host_topk, single_a, query_file, TOPK),
        "single_b": run_topk_reference(args.host_topk, single_b, query_file, TOPK),
        "multi_a": run_topk_reference(args.host_topk, multi_a, query_file, TOPK),
        "multi_b": run_topk_reference(args.host_topk, multi_b, query_file, TOPK),
    }
    if expected["single_a"] == expected["single_b"]:
        raise RuntimeError("single A/B Top-K references are identical; choose a different B slice")
    if expected["multi_a"] == expected["multi_b"]:
        raise RuntimeError("multi A/B Top-K references are identical; choose a different B slice")

    manifest = {
        "dataset": "CIFAR-10 deterministic A/B snapshots",
        "record_size": RECORD_SIZE,
        "topk": TOPK,
        "query_base64": e4_manifest["query_base64"],
        "query_sha256": e4_manifest["query_sha256"],
        "files": {
            "single_a": item(single_a, 4, 1, expected["single_a"]),
            "single_b": item(single_b, 4, 1, expected["single_b"]),
            "multi_a": item(multi_a, 64, 8, expected["multi_a"]),
            "multi_b": item(multi_b, 64, 8, expected["multi_b"]),
        },
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for key in ("single_a", "single_b", "multi_a", "multi_b"):
        print(f"[prepare-e6] {key}: {manifest['files'][key]['topk_expected']}")
    print(f"[prepare-e6] manifest={args.output}")


if __name__ == "__main__":
    raise SystemExit(main())
