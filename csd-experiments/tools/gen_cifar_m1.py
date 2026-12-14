#!/usr/bin/env python3
"""Build deterministic CIFAR-10 galleries and exact image-retrieval truth.

Each gallery record is 4096 bytes:
  3072 RGB bytes | one class label | 1023 zero padding bytes.

Images are selected from the real CIFAR-10 train/test Parquet shards. If a
requested gallery is larger than the distinct image pool, the pool is repeated
deterministically; record indices remain distinct and the retrieval truth is
computed over the resulting file.
"""

import argparse
import base64
import hashlib
import io
import json
import os
import struct
import sys
from pathlib import Path


def enable_workspace_deps():
    try:
        import pyarrow  # noqa: F401
        return
    except ImportError:
        deps = Path(__file__).resolve().parents[3] / ".deps"
        if deps.is_dir():
            sys.path.insert(0, str(deps))


enable_workspace_deps()
try:
    import pyarrow.parquet as pq
except ImportError as exc:
    raise SystemExit("pyarrow is required; set PYTHONPATH to a pyarrow install") from exc

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import cifar10_image_search_experiment as image_op  # noqa: E402


def load_rows(path):
    parquet = pq.ParquetFile(path)
    images = []
    labels = []
    for row_group in range(parquet.metadata.num_row_groups):
        rows = parquet.read_row_group(row_group, columns=["img", "label"]).to_pylist()
        for row in rows:
            images.append(row["img"]["bytes"])
            labels.append(int(row["label"]))
    return images, labels


def decode_rgb(png_bytes):
    image = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    if image.size != (image_op.IMAGE_SIDE, image_op.IMAGE_SIDE):
        image = image.resize(
            (image_op.IMAGE_SIDE, image_op.IMAGE_SIDE), Image.BILINEAR
        )
    payload = image.tobytes()
    if len(payload) != image_op.PIXEL_BYTES:
        raise ValueError(f"decoded {len(payload)} RGB bytes")
    return payload


def update_topk(best, index, distance, k):
    hit = (distance, index)
    if len(best) == k and hit >= (best[-1][0], best[-1][1]):
        return
    position = len(best)
    while position > 0 and hit < (best[position - 1][0], best[position - 1][1]):
        position -= 1
    best.insert(position, hit)
    if len(best) > k:
        best.pop()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--train-parquet", required=True, type=Path)
    parser.add_argument("--test-parquet", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--sizes-mib", default="16,64,176,256")
    parser.add_argument("--topk", type=int, default=5)
    args = parser.parse_args()

    sizes = [int(value) for value in args.sizes_mib.split(",") if value]
    args.output_dir.mkdir(parents=True, exist_ok=True)

    train_images, train_labels = load_rows(args.train_parquet)
    test_images, test_labels = load_rows(args.test_parquet)
    images = train_images + test_images
    labels = train_labels + test_labels
    if not images or not test_images:
        raise SystemExit("CIFAR-10 shards are empty")

    # The query is held out from the gallery. Its RGB payload is converted into
    # the same descriptor the host, CPU helper and FPGA execute.
    query_png = test_images[-1]
    query_rgb = decode_rgb(query_png)
    query_record = image_op.to_record(query_rgb, test_labels[-1])
    query_descriptor = image_op.descriptor(query_record)
    query_b64 = image_op.encode_descriptor(query_descriptor)
    query_path = args.output_dir / "query.int32.bin"
    with query_path.open("wb") as output:
        output.write(struct.pack("<%di" % len(query_descriptor), *query_descriptor))

    pool = []
    for index, (png, label) in enumerate(zip(images, labels)):
        if index == len(images) - 1:
            continue
        pool.append(image_op.to_record(decode_rgb(png), label))

    manifest = {
        "dataset": "CIFAR-10",
        "train_parquet_sha256": hashlib.sha256(
            args.train_parquet.read_bytes()
        ).hexdigest(),
        "test_parquet_sha256": hashlib.sha256(
            args.test_parquet.read_bytes()
        ).hexdigest(),
        "source_images": len(images),
        "distinct_pool_images": len(pool),
        "query_source": {
            "split": "test",
            "index": len(test_images) - 1,
            "label": test_labels[-1],
        },
        "query_descriptor_dims": len(query_descriptor),
        "query_base64": query_b64,
        "record_size": image_op.RECORD_SIZE,
        "topk": args.topk,
        "files": {},
    }

    for size_mib in sizes:
        record_count = size_mib * 1024 * 1024 // image_op.RECORD_SIZE
        gallery_path = args.output_dir / f"cifar10_{size_mib}MiB.bin"
        best = []
        digest = hashlib.sha256()
        with gallery_path.open("wb") as output:
            for record_index in range(record_count):
                record = pool[record_index % len(pool)]
                output.write(record)
                digest.update(record)
                descriptor = image_op.descriptor(record)
                distance = image_op.distance(query_descriptor, descriptor)
                update_topk(best, record_index, distance, args.topk)
        expected = ",".join(f"{index}:{distance}" for distance, index in best)
        (gallery_path.with_name(gallery_path.name + ".expected")).write_text(
            expected + "\n"
        )
        manifest["files"][str(size_mib)] = {
            "path": str(gallery_path),
            "bytes": gallery_path.stat().st_size,
            "records": record_count,
            "sha256": digest.hexdigest(),
            "expected_result": expected,
        }
        print(
            f"size={size_mib}MiB records={record_count} "
            f"sha256={digest.hexdigest()} top{args.topk}={expected}"
        )

    (args.output_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"
    )
    print(f"query_descriptor={query_b64}")
    print(f"manifest={args.output_dir / 'manifest.json'}")


if __name__ == "__main__":
    main()
