#!/usr/bin/env python3
"""Prepare deterministic E2 real-image datasets and agent-layout files.

The E2 microbenchmark keeps the payload identical across layouts and changes
only where that payload begins inside the file:

* aligned: a valid 20-byte needle header ends immediately before an aligned
  payload (payload offset 512, payload shift 0);
* needle: the valid header starts at byte 0 and the payload starts at byte 20;
  trailing bytes expose the full 512-byte aligned read window.
"""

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
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def copy_prefix(source, target, length):
    remaining = length
    with source.open("rb") as src, target.open("wb") as dst:
        while remaining:
            chunk = src.read(min(1024 * 1024, remaining))
            if not chunk:
                raise RuntimeError(f"{source} is shorter than {length} bytes")
            dst.write(chunk)
            remaining -= len(chunk)
        dst.flush()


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

    four_mib = work_dir / "e2-payload-4MiB.bin"
    copy_prefix(source_dir / "cifar10_16MiB.bin", four_mib, 4 * MIB)

    datasets = []
    for size_mib in SIZES_MIB:
        key = str(size_mib)
        if size_mib == 4:
            payload = four_mib
            expected_in_manifest = None
        else:
            entry = m1_manifest["files"][key]
            payload = source_dir / f"cifar10_{size_mib}MiB.bin"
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
        f"[prepare-e2] local manifest: {len(datasets)} payloads, "
        f"query_sha256={manifest['query_sha256']}"
    )


def header_bytes(cookie, needle_id, payload_size):
    total_size = HEADER_SIZE + payload_size
    return struct.pack(">IQII", cookie, needle_id, total_size, payload_size)


def write_layout(source, target, payload_size, layout):
    cookie = 0xE2000000 + (payload_size // MIB)
    needle_id = payload_size // MIB
    header = header_bytes(cookie, needle_id, payload_size)
    target.parent.mkdir(parents=True, exist_ok=True)
    remaining = payload_size
    with source.open("rb") as src, target.open("wb") as dst:
        if layout == "aligned":
            dst.write(b"\x00" * (ALIGNMENT - HEADER_SIZE))
            dst.write(header)
            payload_offset = ALIGNMENT
        elif layout == "needle":
            dst.write(header)
            payload_offset = HEADER_SIZE
        else:
            raise RuntimeError(f"unknown layout: {layout}")

        while remaining:
            chunk = src.read(min(1024 * 1024, remaining))
            if not chunk:
                raise RuntimeError(f"{source} ended before {payload_size} bytes")
            dst.write(chunk)
            remaining -= len(chunk)

        if layout == "needle":
            aligned_end = (
                (payload_offset + payload_size + ALIGNMENT - 1)
                // ALIGNMENT
                * ALIGNMENT
            )
            dst.write(b"\x00" * (aligned_end - payload_offset - payload_size))
        dst.flush()
        os.fsync(dst.fileno())

    read_size = (
        payload_size
        if layout == "aligned"
        else (payload_offset + payload_size + ALIGNMENT - 1)
        // ALIGNMENT
        * ALIGNMENT
    )
    return {
        "layout": layout,
        "path": str(target),
        "payload_offset": payload_offset,
        "read_offset": 0 if layout == "needle" else payload_offset,
        "read_size": read_size,
        "payload_shift": payload_offset - (0 if layout == "needle" else payload_offset),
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
        16: source_dir / "e2-payload-16MiB.bin",
        64: source_dir / "e2-payload-64MiB.bin",
        256: source_dir / "e2-payload-256MiB.bin",
    }
    prepared = []
    for item in local_manifest["datasets"]:
        size_mib = int(item["size_mib"])
        if size_mib == 4:
            payload = data_dir / "e2-payload-4MiB.bin"
            copy_prefix(remote_payloads[16], payload, 4 * MIB)
        else:
            payload = remote_payloads[size_mib]
        if sha256_file(payload) != item["payload_sha256"]:
            raise RuntimeError(f"payload sha256 mismatch on remote for {size_mib} MiB")

        record = {
            "size_mib": size_mib,
            "payload_size": item["payload_size"],
            "payload_sha256": item["payload_sha256"],
            "expected_result": item["expected_result"],
            "layouts": {},
        }
        for layout in ("aligned", "needle"):
            target = data_dir / f"e2-{size_mib}MiB-{layout}.bin"
            record["layouts"][layout] = write_layout(
                payload, target, item["payload_size"], layout
            )
        prepared.append(record)

    manifest = {
        "dataset": local_manifest["dataset"],
        "record_size": local_manifest["record_size"],
        "topk": local_manifest["topk"],
        "query_base64": local_manifest["query_base64"],
        "query_sha256": local_manifest["query_sha256"],
        "datasets": prepared,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(
        f"[prepare-e2] remote files: {len(prepared) * 2} layouts in {data_dir}"
    )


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
    raise SystemExit(main())
