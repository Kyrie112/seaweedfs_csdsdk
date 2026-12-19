#!/usr/bin/env python3
"""Prepare deterministic E4 CIFAR-10 prefixes and independent references."""

import argparse
import base64
import hashlib
import json
import struct
import subprocess
from pathlib import Path


MIB = 1024 * 1024
RECORD_SIZE = 4096
TOPK = 5
CHUNK_SIZE_MIB = 8

# Chunk count -> (source file size in MiB, file size in MiB).  Data is always a
# prefix of the same deterministic CIFAR-10 stream; the 64/256 MiB inputs are
# reused directly from the M1 corpus.
LAYOUT = {
    1: (16, 4),
    4: (64, 32),
    8: (64, 64),
    16: (176, 128),
    32: (256, 256),
}


def sha256_prefix(path, length):
    digest = hashlib.sha256()
    remaining = length
    with Path(path).open("rb") as source:
        while remaining:
            block = source.read(min(1024 * 1024, remaining))
            if not block:
                raise RuntimeError(f"{path} is shorter than {length} bytes")
            digest.update(block)
            remaining -= len(block)
    return digest.hexdigest()


def copy_prefix(source, target, length):
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    remaining = length
    with Path(source).open("rb") as src, temporary.open("wb") as dst:
        while remaining:
            block = src.read(min(1024 * 1024, remaining))
            if not block:
                raise RuntimeError(f"{source} is shorter than {length} bytes")
            dst.write(block)
            remaining -= len(block)
        dst.flush()
    temporary.replace(target)


def sum64_file(path):
    total = 0
    carry = b""
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(8 * 1024 * 1024), b""):
            data = carry + block
            full = len(data) // 8 * 8
            for (word,) in struct.iter_unpack("<Q", data[:full]):
                total = (total + word) & ((1 << 64) - 1)
            carry = data[full:]
    if carry:
        value = int.from_bytes(carry + b"\x00" * (8 - len(carry)), "little")
        total = (total + value) & ((1 << 64) - 1)
    return str(total)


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


def run_sum_reference(binary, payload):
    completed = subprocess.run(
        [str(binary), str(payload)],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-dir", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--host-topk", type=Path, required=True)
    parser.add_argument("--host-sum", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    source_dir = args.source_dir.resolve()
    work_dir = args.work_dir.resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    source_manifest = json.loads((source_dir / "manifest.json").read_text(encoding="utf-8"))
    query_file = source_dir / "query.int32.bin"
    query_raw = base64.b64decode(source_manifest["query_base64"], validate=True)
    if query_file.read_bytes() != query_raw:
        raise RuntimeError("query.int32.bin does not match the source manifest")

    files = {}
    for chunks, (source_size, size_mib) in LAYOUT.items():
        source = source_dir / f"cifar10_{source_size}MiB.bin"
        size_bytes = size_mib * MIB
        if source.stat().st_size < size_bytes:
            raise RuntimeError(f"{source} is too small for {size_mib} MiB")

        if source_size == size_mib:
            payload = source
        else:
            payload = work_dir / f"cifar10_{size_mib}MiB.bin"
            expected_hash = sha256_prefix(source, size_bytes)
            if not payload.exists() or payload.stat().st_size != size_bytes or sha256_prefix(payload, size_bytes) != expected_hash:
                copy_prefix(source, payload, size_bytes)

        digest = sha256_prefix(payload, size_bytes)
        sum_expected = sum64_file(payload)
        host_sum = run_sum_reference(args.host_sum, payload)
        if sum_expected != host_sum:
            raise RuntimeError(f"Sum reference mismatch for {size_mib} MiB: {sum_expected} != {host_sum}")
        topk_expected = run_topk_reference(args.host_topk, payload, query_file, TOPK)

        files[str(chunks)] = {
            "chunk_count": chunks,
            "size_mib": size_mib,
            "bytes": size_bytes,
            "records": size_bytes // RECORD_SIZE,
            "sha256": digest,
            "path": str(payload),
            "sum64_expected": sum_expected,
            "topk_expected": topk_expected,
        }
        print(
            f"[prepare-e4] chunks={chunks} size={size_mib}MiB "
            f"records={size_bytes // RECORD_SIZE} sha256={digest[:12]}"
        )

    manifest = {
        "dataset": "CIFAR-10 deterministic prefix corpus",
        "record_size": RECORD_SIZE,
        "topk": TOPK,
        "chunk_size_mib": CHUNK_SIZE_MIB,
        "query_base64": source_manifest["query_base64"],
        "query_sha256": hashlib.sha256(query_raw).hexdigest(),
        "files": files,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"[prepare-e4] manifest={args.output} files={len(files)}")


if __name__ == "__main__":
    raise SystemExit(main())
