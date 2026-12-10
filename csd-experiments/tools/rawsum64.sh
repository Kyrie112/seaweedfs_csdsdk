#!/usr/bin/env bash
# CPU-script baseline for M1.
#
# SeaweedFS writes the needle payload to a temporary file and invokes this
# script there. rawsum64_host is built from host_rawsum64.cpp and implements
# little-endian uint64 wraparound, including values above 2^63.
set -euo pipefail

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
exec "$SCRIPT_DIR/rawsum64_host" "$1"
