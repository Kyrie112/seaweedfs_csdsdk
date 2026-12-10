#!/usr/bin/env python3
"""Generate deterministic rawsum64 inputs without requiring numpy.

Each output is a sequence of little-endian uint64 words:
- first 16 words are deterministic 32-bit values (to discourage gzip);
- remaining words are word_index % 1000.
"""

import argparse
import random
import struct
from array import array
from pathlib import Path

MASK64 = (1 << 64) - 1
PATTERN = 1000


def pattern_sum(words: int) -> int:
    cycles, remainder = divmod(words, PATTERN)
    return cycles * (PATTERN - 1) * PATTERN // 2 + remainder * (remainder - 1) // 2


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("size_mib", type=int)
    parser.add_argument("--seed", type=int, default=20261210)
    args = parser.parse_args()

    words = args.size_mib * 1024 * 1024 // 8
    rng = random.Random(args.seed)
    prefix = [rng.randrange(1 << 32) for _ in range(min(16, words))]

    total = pattern_sum(words)
    for i, value in enumerate(prefix):
        total += value - (i % PATTERN)
    total &= MASK64

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("wb") as f:
        remaining = words
        if prefix:
            block = array("Q", prefix)
            if __import__("sys").byteorder != "little":
                block.byteswap()
            block.tofile(f)
            remaining -= len(prefix)
        chunk_words = 1 << 20
        index = len(prefix)
        while remaining:
            count = min(chunk_words, remaining)
            block = array("Q", ((index + i) % PATTERN for i in range(count)))
            if __import__("sys").byteorder != "little":
                block.byteswap()
            block.tofile(f)
            index += count
            remaining -= count

    expected = Path(str(args.output) + ".expected")
    expected.write_text(f"{total}\n")
    print(f"{args.output} bytes={args.size_mib * 1024 * 1024} expected={total}")


if __name__ == "__main__":
    main()
