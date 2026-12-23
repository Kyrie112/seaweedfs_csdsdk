#!/usr/bin/env python3
"""Sample E11 process, node, memory, network and disk resources locally."""

import argparse
import csv
import os
import re
import signal
import time
from pathlib import Path


CLK_TCK = os.sysconf("SC_CLK_TCK")
NVME_CONTROLLER_RE = re.compile(r"^nvme\d+c\d+n\d+$")
NVME_NAMESPACE_RE = re.compile(r"^nvme\d+n\d+$")
PROCESS_NAMES = ("master", "filer", "volume", "agent")
FIELDS = [
    "sample_wall_ms",
    "sample_monotonic_ms",
    "host_cpu_ms",
    "host_idle_ms",
    "host_busy_cores",
    "host_cached_kb",
    "host_memavail_kb",
    "host_load1",
    "net_rx_bytes",
    "net_tx_bytes",
    "disk_read_bytes",
    "disk_write_bytes",
]
for name in PROCESS_NAMES:
    FIELDS.extend((f"{name}_pid", f"{name}_alive", f"{name}_cpu_ms", f"{name}_rss_kb"))


running = True


def stop_handler(_signum, _frame):
    global running
    running = False


def proc_cpu_and_rss(pid):
    stat_path = Path(f"/proc/{pid}/stat")
    try:
        stat_text = stat_path.read_text()
        close = stat_text.rfind(")")
        fields = stat_text[close + 2 :].split()
        cpu_ms = (int(fields[11]) + int(fields[12])) * 1000.0 / CLK_TCK
    except (OSError, IndexError, ValueError):
        return 0, 0.0, 0
    rss_kb = 0
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                rss_kb = int(line.split()[1])
                break
    except (OSError, ValueError):
        return 0, 0.0, 0
    return 1, cpu_ms, rss_kb


def read_processes(root):
    result = {}
    for name in PROCESS_NAMES:
        pid = 0
        alive = 0
        cpu_ms = 0.0
        rss_kb = 0
        try:
            pid = int((Path(root) / "run" / f"{name}.pid").read_text().strip())
        except (OSError, ValueError):
            pid = 0
        if pid > 0:
            alive, cpu_ms, rss_kb = proc_cpu_and_rss(pid)
        result[name] = (pid if alive else 0, alive, cpu_ms, rss_kb)
    return result


def read_host_cpu(hz):
    try:
        line = Path("/proc/stat").read_text().splitlines()[0]
        values = [int(value) for value in line.split()[1:]]
        total_ms = sum(values) * 1000.0 / hz
        idle_ms = (values[3] + values[4]) * 1000.0 / hz
        return total_ms, idle_ms
    except (OSError, IndexError, ValueError):
        return 0.0, 0.0


def read_meminfo():
    cached_kb = 0
    available_kb = 0
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("Cached:"):
                cached_kb = int(line.split()[1])
            elif line.startswith("MemAvailable:"):
                available_kb = int(line.split()[1])
    except (OSError, ValueError):
        pass
    return cached_kb, available_kb


def read_network():
    rx_bytes = 0
    tx_bytes = 0
    try:
        lines = Path("/proc/net/dev").read_text().splitlines()[2:]
        for line in lines:
            iface, raw = line.split(":", 1)
            if iface.strip() == "lo":
                continue
            fields = raw.split()
            rx_bytes += int(fields[0])
            tx_bytes += int(fields[8])
    except (OSError, IndexError, ValueError):
        pass
    return rx_bytes, tx_bytes


def read_disk():
    controller_lines = []
    namespace_lines = []
    try:
        for line in Path("/proc/diskstats").read_text().splitlines():
            fields = line.split()
            if len(fields) < 10:
                continue
            if NVME_CONTROLLER_RE.match(fields[2]):
                controller_lines.append(fields)
            elif NVME_NAMESPACE_RE.match(fields[2]):
                namespace_lines.append(fields)
    except (OSError, IndexError, ValueError):
        pass
    selected = controller_lines or namespace_lines
    read_bytes = sum(int(fields[5]) * 512 for fields in selected)
    write_bytes = sum(int(fields[9]) * 512 for fields in selected)
    return read_bytes, write_bytes


def sample(root, hz):
    host_cpu_ms, host_idle_ms = read_host_cpu(hz)
    cached_kb, available_kb = read_meminfo()
    net_rx, net_tx = read_network()
    disk_read, disk_write = read_disk()
    processes = read_processes(root)
    try:
        load1 = os.getloadavg()[0]
    except OSError:
        load1 = 0.0
    row = {
        "sample_wall_ms": int(time.time() * 1000),
        "sample_monotonic_ms": int(time.monotonic() * 1000),
        "host_cpu_ms": f"{host_cpu_ms:.1f}",
        "host_idle_ms": f"{host_idle_ms:.1f}",
        "host_busy_cores": 0.0,
        "host_cached_kb": cached_kb,
        "host_memavail_kb": available_kb,
        "host_load1": f"{load1:.4f}",
        "net_rx_bytes": net_rx,
        "net_tx_bytes": net_tx,
        "disk_read_bytes": disk_read,
        "disk_write_bytes": disk_write,
    }
    for name in PROCESS_NAMES:
        pid, alive, cpu_ms, rss_kb = processes[name]
        row[f"{name}_pid"] = pid
        row[f"{name}_alive"] = alive
        row[f"{name}_cpu_ms"] = f"{cpu_ms:.1f}"
        row[f"{name}_rss_kb"] = rss_kb
    return row


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--interval", type=float, default=0.5)
    args = parser.parse_args()

    signal.signal(signal.SIGTERM, stop_handler)
    signal.signal(signal.SIGINT, stop_handler)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    hz = float(CLK_TCK)
    with args.output.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        output.flush()
        while running:
            started = time.monotonic()
            writer.writerow(sample(args.root, hz))
            output.flush()
            delay = max(0.05, args.interval - (time.monotonic() - started))
            time.sleep(delay)


if __name__ == "__main__":
    main()
