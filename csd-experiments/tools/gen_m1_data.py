#!/usr/bin/env python3
"""Generate deterministic, incompressible rawsum64 inputs."""

import argparse
import random
import sys
from array import array
from pathlib import Path

MASK64 = (1 << 64) - 1
BLOCK_BYTES = 1 << 20


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("size_mib", type=int)
    parser.add_argument("--seed", type=int, default=20261210)
    args = parser.parse_args()

    byte_count = args.size_mib * 1024 * 1024
    # Vary the stream by size while keeping every run reproducible.
    rng = random.Random(args.seed ^ (args.size_mib << 32))
    total = 0
    remaining = byte_count
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("wb") as output:
        while remaining:
            count = min(BLOCK_BYTES, remaining)
            block = rng.randbytes(count)
            output.write(block)
            words = array("Q")
            words.frombytes(block[: count // 8 * 8])
            if sys.byteorder != "little":
                words.byteswap()
            total = (total + sum(words)) & MASK64
            if count % 8:
                tail = block[count // 8 * 8 :]
                for index, value in enumerate(tail):
                    total = (total + (value << (8 * index))) & MASK64
            remaining -= count

    expected = Path(str(args.output) + ".expected")
    expected.write_text(f"{total}\n")
    print(f"{args.output} bytes={byte_count} expected={total}")


if __name__ == "__main__":
    main()
