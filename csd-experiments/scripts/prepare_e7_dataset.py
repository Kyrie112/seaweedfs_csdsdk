#!/usr/bin/env python3
"""Prepare deterministic E7 CIFAR-10 payloads and aligned SmartSSD layouts."""

import argparse
import base64
import hashlib
import json
import os
import struct
import subprocess
from pathlib import Path


MIB = 1024 * 1024
ALIGNMENT = 512
HEADER_SIZE = 20
SIZES_MIB = (4, 16, 64, 256)


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def copy_prefix(source, target, length):
    remaining = length
    with source.open("rb") as src, target.open("wb") as dst:
        while remaining:
            block = src.read(min(1024 * 1024, remaining))
            if not block:
                raise RuntimeError(f"{source} is shorter than {length} bytes")
            dst.write(block)
            remaining -= len(block)
        dst.flush()
        os.fsync(dst.fileno())


def run_host_reference(binary, payload, query, k):
    completed = subprocess.run(
        [str(binary), str(payload), str(query), str(k), "1"],
        check=True,
        capture_output=True,
        text=True,
    )
    for line in completed.stdout.splitlines():
        if line.startswith("result="):
            return line.split("=", 1)[1].strip()
    raise RuntimeError(
        f"host reference produced no result for {payload}: {completed.stdout!r}"
    )


def prepare_local(args):
    source_dir = args.source_dir.resolve()
    work_dir = args.work_dir.resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    m1_manifest = json.loads(
        (source_dir / "manifest.json").read_text(encoding="utf-8")
    )
    query_file = source_dir / "query.int32.bin"
    query_base64 = m1_manifest["query_base64"]
    query_raw = base64.b64decode(query_base64, validate=True)
    if query_file.read_bytes() != query_raw:
        raise RuntimeError("query.int32.bin does not match manifest query_base64")

    four_mib = work_dir / "e7-payload-4MiB.bin"
    copy_prefix(source_dir / "cifar10_16MiB.bin", four_mib, 4 * MIB)
    datasets = []
    for size_mib in SIZES_MIB:
        key = str(size_mib)
        if size_mib == 4:
            payload = four_mib
            expected_in_manifest = None
        else:
            payload = source_dir / f"cifar10_{size_mib}MiB.bin"
            entry = m1_manifest["files"][key]
            expected_in_manifest = entry["expected_result"]
        if payload.stat().st_size != size_mib * MIB:
            raise RuntimeError(f"unexpected payload size for {payload}")
        expected = run_host_reference(
            args.host_bench, payload, query_file, m1_manifest["topk"]
        )
        if expected_in_manifest and expected != expected_in_manifest:
            raise RuntimeError(
                f"reference mismatch for {size_mib} MiB: "
                f"{expected!r} != {expected_in_manifest!r}"
            )
        datasets.append({
            "size_mib": size_mib,
            "payload_size": size_mib * MIB,
            "source_path": str(payload),
            "payload_sha256": sha256_file(payload),
            "expected_result": expected,
        })

    manifest = {
        "dataset": "CIFAR-10",
        "record_size": m1_manifest["record_size"],
        "topk": m1_manifest["topk"],
        "query_base64": query_base64,
        "query_sha256": hashlib.sha256(query_raw).hexdigest(),
        "datasets": datasets,
    }
    args.output.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(
        f"[prepare-e7] local manifest: {len(datasets)} payloads, "
        f"query_sha256={manifest['query_sha256']}"
    )


def write_aligned_layout(source, target, payload_size):
    cookie = 0xE7000000 + (payload_size // MIB)
    needle_id = payload_size // MIB
    header = struct.pack(">IQII", cookie, needle_id, HEADER_SIZE + payload_size, payload_size)
    target.parent.mkdir(parents=True, exist_ok=True)
    with source.open("rb") as src, target.open("wb") as dst:
        dst.write(b"\x00" * (ALIGNMENT - HEADER_SIZE))
        dst.write(header)
        payload_offset = ALIGNMENT
        remaining = payload_size
        while remaining:
            block = src.read(min(1024 * 1024, remaining))
            if not block:
                raise RuntimeError(f"{source} ended before {payload_size} bytes")
            dst.write(block)
            remaining -= len(block)
        dst.flush()
        os.fsync(dst.fileno())
    return {
        "layout": "aligned",
        "path": str(target),
        "payload_offset": payload_offset,
        "read_offset": payload_offset,
        "read_size": payload_size,
        "payload_shift": 0,
        "file_size": target.stat().st_size,
        "file_sha256": sha256_file(target),
        "cookie": cookie,
        "needle_id": needle_id,
    }


def prepare_remote(args):
    local_manifest = json.loads(args.local_manifest.read_text(encoding="utf-8"))
    source_dir = args.source_dir.resolve()
    data_dir = args.data_dir.resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    remote_payloads = {
        16: source_dir / "e7-payload-16MiB.bin",
        64: source_dir / "e7-payload-64MiB.bin",
        256: source_dir / "e7-payload-256MiB.bin",
    }
    four_mib = data_dir / "e7-payload-4MiB.bin"
    copy_prefix(remote_payloads[16], four_mib, 4 * MIB)
    remote_payloads[4] = four_mib

    datasets = []
    for item in local_manifest["datasets"]:
        size_mib = int(item["size_mib"])
        payload = remote_payloads[size_mib]
        if sha256_file(payload) != item["payload_sha256"]:
            raise RuntimeError(f"payload sha256 mismatch on remote for {size_mib} MiB")
        target = data_dir / f"e7-{size_mib}MiB-aligned.bin"
        layout = write_aligned_layout(payload, target, item["payload_size"])
        record = {
            "size_mib": size_mib,
            "payload_size": item["payload_size"],
            "payload_sha256": item["payload_sha256"],
            "expected_result": item["expected_result"],
        }
        record.update(layout)
        datasets.append(record)

    manifest = {
        "dataset": local_manifest["dataset"],
        "record_size": local_manifest["record_size"],
        "topk": local_manifest["topk"],
        "query_base64": local_manifest["query_base64"],
        "query_sha256": local_manifest["query_sha256"],
        "datasets": datasets,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"[prepare-e7] remote layouts: {len(datasets)} in {data_dir}")


def main():
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    local = subparsers.add_parser("local")
    local.add_argument("--source-dir", type=Path, required=True)
    local.add_argument("--work-dir", type=Path, required=True)
    local.add_argument("--host-bench", type=Path, required=True)
    local.add_argument("--output", type=Path, required=True)

    remote = subparsers.add_parser("remote")
    remote.add_argument("--source-dir", type=Path, required=True)
    remote.add_argument("--data-dir", type=Path, required=True)
    remote.add_argument("--local-manifest", type=Path, required=True)
    remote.add_argument("--output", type=Path, required=True)

    args = parser.parse_args()
    if args.command == "local":
        prepare_local(args)
    else:
        prepare_remote(args)


if __name__ == "__main__":
    main()
