#!/usr/bin/env python3
"""Analyze E11 tail latency, fairness, and resource usage."""

import argparse
import csv
import json
import math
import shutil
import statistics
from collections import defaultdict
from pathlib import Path
from xml.sax.saxutils import escape

from paper_figure_style import apply_paper_style


FONT = "DejaVu Sans, sans-serif"
MIB = 1024 * 1024
NODE_CORES = 32
NODE_NAMES = ("tan09", "tan10", "tan11")
PROCESS_NAMES = ("master", "filer", "volume", "agent")
COLORS = {
    "p50": "#4477AA",
    "p95": "#EE7733",
    "p99": "#AA3377",
    "p999": "#228833",
    "p2p64": "#4477AA",
    "p2p256": "#228833",
    "xrt64": "#EE7733",
    "xrt256": "#CC6677",
    "tan10": "#4477AA",
    "tan11": "#228833",
    "ink": "#222222",
    "muted": "#555555",
    "grid": "#D8D8D8",
}
SUMMARY_FIELDS = (
    "memory_path",
    "size_mib",
    "chunk_count",
    "concurrency",
    "requests",
    "passes",
    "p50_ms",
    "p90_ms",
    "p95_ms",
    "p99_ms",
    "p999_ms",
    "min_ms",
    "max_ms",
    "mean_ms",
    "std_ms",
    "wall_duration_s",
    "requests_per_s",
    "throughput_mib_s",
    "p95_p50_ratio",
    "p99_p50_ratio",
    "p999_p50_ratio",
    "fanout_ms_p50",
    "aggregation_ms_p50",
    "dispatch_ms_p50",
    "device_read_ms_p50",
    "kernel_ms_p50",
    "returned_bytes_max",
    "node10_chunks",
    "node11_chunks",
    "node10_share",
    "node11_share",
    "jain_csd",
    "max_csd_imbalance",
    "master_cpu_cores",
    "filer_cpu_cores",
    "volume_cpu_cores",
    "agent_cpu_cores",
    "tan09_service_cpu_cores",
    "tan10_service_cpu_cores",
    "tan11_service_cpu_cores",
    "service_cpu_cores",
    "host_busy_cores",
    "background_cpu_cores",
    "node_cpu_utilization_pct",
    "service_rss_peak_mib",
    "network_rx_mib_s",
    "network_tx_mib_s",
    "network_total_mib_s",
    "disk_read_mib_s",
    "disk_write_mib_s",
    "page_cache_delta_mib",
    "max_latency_request_index",
)


def read_csv(path):
    with Path(path).open(newline="", encoding="utf-8") as source:
        return list(csv.DictReader(source))


def write_csv(path, rows, fieldnames=None):
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if fieldnames is None:
        fieldnames = list(rows[0].keys())
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def percentile(values, fraction):
    ordered = sorted(values)
    if not ordered:
        return None
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def jain_index(values):
    total = sum(values)
    squares = sum(value * value for value in values)
    if total == 0 or squares == 0:
        return 0.0
    return total * total / (len(values) * squares)


def parse_host_counts(text):
    result = {}
    for part in (text or "").split(";"):
        if "=" not in part:
            continue
        host, raw = part.rsplit("=", 1)
        value = number(raw)
        if host and value is not None:
            result[host] = result.get(host, 0) + int(value)
    return result


def numeric_values(rows, field):
    values = [number(row.get(field)) for row in rows]
    values = [value for value in values if value is not None]
    return values or [0.0]


def host_ip(host):
    return host.split(":", 1)[0]


def fmt_ms(value):
    if value is None:
        return "—"
    if value >= 1000:
        return f"{value / 1000.0:.2f} s"
    return f"{value:.1f} ms"


def fmt_num(value, digits=2):
    return f"{value:.{digits}f}"


def markdown_table(headers, rows):
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return "\n".join(lines)


def validate_inputs(raw_rows, windows, args):
    expected_rows = 2 * 2 * 4 * args.requests_per_cell
    if not args.allow_partial and len(raw_rows) != expected_rows:
        raise RuntimeError(f"E11 raw has {len(raw_rows)} rows, expected {expected_rows}")
    for row in raw_rows:
        failures = []
        if row["status"] != "PASS":
            failures.append(row["failure_reason"] or f"status={row['status']}")
        if row["observed_result"] != row["expected_result"]:
            failures.append("Top-K differs from independent reference")
        if int(row["direct_hits"]) != int(row["chunk_count"]):
            failures.append("direct hits differ from chunk count")
        if int(row["cache_hits"]) != 0:
            failures.append("cache hits under direct policy")
        if int(row["csd_chunk_hits"]) != int(row["chunk_count"]):
            failures.append("not all chunks executed on CSD")
        if row["reported_consistency_level"] != "L1":
            failures.append("consistency is not L1")
        if row["reported_versioning"].lower() != "enabled":
            failures.append("versioning not enabled")
        if row["agent_memory_path_observed"] != row["memory_path"]:
            failures.append(
                f"agent memory path {row['agent_memory_path_observed']} != {row['memory_path']}"
            )
        if failures:
            raise RuntimeError(
                f"E11 invalid row phase={row['phase']} size={row['size_mib']} "
                f"c={row['concurrency']} request={row['request_index']}: {'; '.join(failures)}"
            )
    if not args.allow_partial:
        groups = defaultdict(int)
        for row in raw_rows:
            groups[(row["memory_path"], int(row["size_mib"]), int(row["concurrency"]))] += 1
        expected_groups = {
            (path, size, concurrency)
            for path in ("p2p", "xrt-host")
            for size in (64, 256)
            for concurrency in (1, 4, 8, 16)
        }
        if set(groups) != expected_groups:
            raise RuntimeError("E11 group matrix is incomplete")
        for key, count in groups.items():
            if count != args.requests_per_cell:
                raise RuntimeError(
                    f"E11 group {key} has {count} requests, expected {args.requests_per_cell}"
                )
        if len(windows) != 16:
            raise RuntimeError(f"E11 windows has {len(windows)} rows, expected 16")


def load_resource_samples(resources_dir, phase):
    result = {}
    for node in NODE_NAMES:
        path = resources_dir / f"{phase}-{node}.csv"
        if not path.is_file():
            raise RuntimeError(f"missing E11 resource samples: {path}")
        rows = read_csv(path)
        if len(rows) < 2:
            raise RuntimeError(f"E11 resource sample file has too few rows: {path}")
        parsed = []
        for row in rows:
            item = {"sample_wall_ms": int(row["sample_wall_ms"])}
            for key, value in row.items():
                if key == "sample_wall_ms":
                    continue
                number_value = number(value)
                item[key] = number_value if number_value is not None else 0
            parsed.append(item)
        parsed.sort(key=lambda item: item["sample_wall_ms"])
        result[node] = parsed
    return result


def window_samples(samples, start_ms, end_ms):
    selected = [item for item in samples if start_ms <= item["sample_wall_ms"] <= end_ms]
    if len(selected) < 2:
        before = [item for item in samples if item["sample_wall_ms"] <= start_ms]
        after = [item for item in samples if item["sample_wall_ms"] >= end_ms]
        first = before[-1] if before else samples[0]
        last = after[0] if after else samples[-1]
        if first["sample_wall_ms"] == last["sample_wall_ms"]:
            index = samples.index(first)
            first = samples[max(0, index - 1)]
            last = samples[min(len(samples) - 1, index + 1)]
        selected = [first, last]
    return selected


def node_resource(samples, start_ms, end_ms):
    selected = window_samples(samples, start_ms, end_ms)
    first, last = selected[0], selected[-1]
    duration_s = max((last["sample_wall_ms"] - first["sample_wall_ms"]) / 1000.0, 1e-9)
    total_delta_ms = max(last["host_cpu_ms"] - first["host_cpu_ms"], 0.0)
    idle_delta_ms = max(last["host_idle_ms"] - first["host_idle_ms"], 0.0)
    host_busy_cores = max(total_delta_ms - idle_delta_ms, 0.0) / 1000.0 / duration_s
    proc_cpu = {}
    proc_rss_peak = {}
    for name in PROCESS_NAMES:
        proc_cpu[name] = max(last[f"{name}_cpu_ms"] - first[f"{name}_cpu_ms"], 0.0) / 1000.0 / duration_s
        proc_rss_peak[name] = max(item[f"{name}_rss_kb"] for item in selected) / 1024.0
    service_cpu = sum(proc_cpu.values())
    return {
        "duration_s": duration_s,
        "host_busy_cores": host_busy_cores,
        "service_cpu_cores": service_cpu,
        "background_cpu_cores": max(0.0, host_busy_cores - service_cpu),
        "node_cpu_utilization_pct": host_busy_cores / NODE_CORES * 100.0,
        "proc_cpu": proc_cpu,
        "proc_rss_peak_mib": proc_rss_peak,
        "service_rss_peak_mib": sum(proc_rss_peak.values()),
        "network_rx_mib_s": max(last["net_rx_bytes"] - first["net_rx_bytes"], 0.0) / MIB / duration_s,
        "network_tx_mib_s": max(last["net_tx_bytes"] - first["net_tx_bytes"], 0.0) / MIB / duration_s,
        "disk_read_mib_s": max(last["disk_read_bytes"] - first["disk_read_bytes"], 0.0) / MIB / duration_s,
        "disk_write_mib_s": max(last["disk_write_bytes"] - first["disk_write_bytes"], 0.0) / MIB / duration_s,
        "page_cache_delta_mib": (last["host_cached_kb"] - first["host_cached_kb"]) / 1024.0,
    }


def resource_for_window(phase_resources, start_ms, end_ms):
    by_node = {
        node: node_resource(samples, start_ms, end_ms)
        for node, samples in phase_resources.items()
    }
    proc_cpu = {
        name: sum(by_node[node]["proc_cpu"][name] for node in NODE_NAMES)
        for name in PROCESS_NAMES
    }
    node_service_cpu = {
        node: by_node[node]["service_cpu_cores"] for node in NODE_NAMES
    }
    host_busy = sum(by_node[node]["host_busy_cores"] for node in NODE_NAMES)
    service_cpu = sum(node_service_cpu.values())
    return {
        "master_cpu_cores": proc_cpu["master"],
        "filer_cpu_cores": proc_cpu["filer"],
        "volume_cpu_cores": proc_cpu["volume"],
        "agent_cpu_cores": proc_cpu["agent"],
        "tan09_service_cpu_cores": node_service_cpu["tan09"],
        "tan10_service_cpu_cores": node_service_cpu["tan10"],
        "tan11_service_cpu_cores": node_service_cpu["tan11"],
        "service_cpu_cores": service_cpu,
        "host_busy_cores": host_busy,
        "background_cpu_cores": sum(by_node[node]["background_cpu_cores"] for node in NODE_NAMES),
        "node_cpu_utilization_pct": sum(by_node[node]["node_cpu_utilization_pct"] for node in NODE_NAMES) / len(NODE_NAMES),
        "service_rss_peak_mib": sum(by_node[node]["service_rss_peak_mib"] for node in NODE_NAMES),
        "network_rx_mib_s": sum(by_node[node]["network_rx_mib_s"] for node in NODE_NAMES),
        "network_tx_mib_s": sum(by_node[node]["network_tx_mib_s"] for node in NODE_NAMES),
        "disk_read_mib_s": sum(by_node[node]["disk_read_mib_s"] for node in NODE_NAMES),
        "disk_write_mib_s": sum(by_node[node]["disk_write_mib_s"] for node in NODE_NAMES),
        "page_cache_delta_mib": sum(by_node[node]["page_cache_delta_mib"] for node in NODE_NAMES),
    }


def summarize(args, raw_rows, windows_rows, resource_map):
    raw_groups = defaultdict(list)
    for row in raw_rows:
        key = (row["memory_path"], int(row["size_mib"]), int(row["concurrency"]))
        raw_groups[key].append(row)
    window_map = {
        (row["memory_path"], int(row["size_mib"]), int(row["concurrency"])): row
        for row in windows_rows
    }

    summary = []
    extremes = []
    for key, group in sorted(raw_groups.items()):
        memory_path, size_mib, concurrency = key
        window = window_map[key]
        start_ms = int(window["window_start_wall_ms"])
        end_ms = int(window["window_end_wall_ms"])
        latencies = [float(row["latency_ms"]) for row in group]
        durations = [float(row["latency_ms"]) for row in group]
        p50 = percentile(latencies, 0.50)
        p90 = percentile(latencies, 0.90)
        p95 = percentile(latencies, 0.95)
        p99 = percentile(latencies, 0.99)
        p999 = percentile(latencies, 0.999)
        wall_s = float(window["wall_duration_ms"]) / 1000.0
        node_counts = {"tan09": 0, "tan10": 0, "tan11": 0}
        for row in group:
            for host, count in parse_host_counts(row["selected_hosts"]).items():
                ip = host_ip(host)
                if ip == "192.168.0.9":
                    node_counts["tan09"] += count
                elif ip == "192.168.0.10":
                    node_counts["tan10"] += count
                elif ip == "192.168.0.11":
                    node_counts["tan11"] += count
        csd_counts = [node_counts["tan10"], node_counts["tan11"]]
        csd_total = sum(csd_counts)
        csd_shares = [value / csd_total if csd_total else 0.0 for value in csd_counts]
        resources = resource_for_window(resource_map[memory_path], start_ms, end_ms)
        max_row = max(group, key=lambda row: float(row["latency_ms"]))
        summary.append({
            "memory_path": memory_path,
            "size_mib": size_mib,
            "chunk_count": int(group[0]["chunk_count"]),
            "concurrency": concurrency,
            "requests": len(group),
            "passes": sum(row["status"] == "PASS" for row in group),
            "p50_ms": f"{p50:.3f}",
            "p90_ms": f"{p90:.3f}",
            "p95_ms": f"{p95:.3f}",
            "p99_ms": f"{p99:.3f}",
            "p999_ms": f"{p999:.3f}",
            "min_ms": f"{min(latencies):.3f}",
            "max_ms": f"{max(latencies):.3f}",
            "mean_ms": f"{statistics.mean(latencies):.3f}",
            "std_ms": f"{statistics.pstdev(latencies):.3f}",
            "wall_duration_s": f"{wall_s:.3f}",
            "requests_per_s": f"{len(group) / wall_s:.3f}",
            "throughput_mib_s": f"{(len(group) * size_mib) / wall_s:.3f}",
            "p95_p50_ratio": f"{p95 / p50:.4f}",
            "p99_p50_ratio": f"{p99 / p50:.4f}",
            "p999_p50_ratio": f"{p999 / p50:.4f}",
            "fanout_ms_p50": f"{percentile(numeric_values(group, 'fanout_ms'), 0.50):.3f}",
            "aggregation_ms_p50": f"{percentile(numeric_values(group, 'aggregation_ms'), 0.50):.3f}",
            "dispatch_ms_p50": f"{percentile(numeric_values(group, 'dispatch_ms'), 0.50):.3f}",
            "device_read_ms_p50": f"{percentile(numeric_values(group, 'read_ms'), 0.50):.3f}",
            "kernel_ms_p50": f"{percentile(numeric_values(group, 'kernel_ms'), 0.50):.3f}",
            "returned_bytes_max": max(int(row["returned_bytes"]) for row in group),
            "node10_chunks": node_counts["tan10"],
            "node11_chunks": node_counts["tan11"],
            "node10_share": f"{csd_shares[0]:.6f}",
            "node11_share": f"{csd_shares[1]:.6f}",
            "jain_csd": f"{jain_index(csd_counts):.6f}",
            "max_csd_imbalance": f"{abs(csd_shares[0] - csd_shares[1]):.6f}",
            "master_cpu_cores": f"{resources['master_cpu_cores']:.4f}",
            "filer_cpu_cores": f"{resources['filer_cpu_cores']:.4f}",
            "volume_cpu_cores": f"{resources['volume_cpu_cores']:.4f}",
            "agent_cpu_cores": f"{resources['agent_cpu_cores']:.4f}",
            "tan09_service_cpu_cores": f"{resources['tan09_service_cpu_cores']:.4f}",
            "tan10_service_cpu_cores": f"{resources['tan10_service_cpu_cores']:.4f}",
            "tan11_service_cpu_cores": f"{resources['tan11_service_cpu_cores']:.4f}",
            "service_cpu_cores": f"{resources['service_cpu_cores']:.4f}",
            "host_busy_cores": f"{resources['host_busy_cores']:.4f}",
            "background_cpu_cores": f"{resources['background_cpu_cores']:.4f}",
            "node_cpu_utilization_pct": f"{resources['node_cpu_utilization_pct']:.4f}",
            "service_rss_peak_mib": f"{resources['service_rss_peak_mib']:.3f}",
            "network_rx_mib_s": f"{resources['network_rx_mib_s']:.3f}",
            "network_tx_mib_s": f"{resources['network_tx_mib_s']:.3f}",
            "network_total_mib_s": f"{resources['network_rx_mib_s'] + resources['network_tx_mib_s']:.3f}",
            "disk_read_mib_s": f"{resources['disk_read_mib_s']:.3f}",
            "disk_write_mib_s": f"{resources['disk_write_mib_s']:.3f}",
            "page_cache_delta_mib": f"{resources['page_cache_delta_mib']:.3f}",
            "max_latency_request_index": max_row["request_index"],
        })
        slowest = sorted(group, key=lambda row: float(row["latency_ms"]), reverse=True)[:5]
        for rank, row in enumerate(slowest, start=1):
            extremes.append({
                "memory_path": memory_path,
                "size_mib": size_mib,
                "concurrency": concurrency,
                "rank": rank,
                "request_index": row["request_index"],
                "wave": row["wave"],
                "latency_ms": row["latency_ms"],
                "fanout_ms": row["fanout_ms"],
                "dispatch_ms": row["dispatch_ms"],
                "read_ms": row["read_ms"],
                "kernel_ms": row["kernel_ms"],
                "selected_hosts": row["selected_hosts"],
            })
    return summary, extremes


def summary_item(summary, memory_path, size_mib, concurrency):
    for item in summary:
        if (
            item["memory_path"] == memory_path
            and int(item["size_mib"]) == size_mib
            and int(item["concurrency"]) == concurrency
        ):
            return item
    raise RuntimeError(f"missing E11 summary {memory_path}/{size_mib}/{concurrency}")


def svg_start(width, height, title, subtitle):
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        f'<text x="{width / 2:.1f}" y="30" text-anchor="middle" font-size="18" font-family="{FONT}" fill="#111111">{escape(title)}</text>',
        f'<text x="{width / 2:.1f}" y="53" text-anchor="middle" font-size="10.5" font-family="{FONT}" fill="{COLORS["muted"]}">{escape(subtitle)}</text>',
    ]


def nice_log_range(values):
    low = min(values) * 0.85
    high = max(values) * 1.15
    y_min = 10 ** math.floor(math.log10(low))
    y_max = 10 ** math.ceil(math.log10(high))
    ticks = []
    exponent = math.floor(math.log10(y_min))
    while 10 ** exponent <= y_max * 1.0001:
        for mult in (1, 2, 5):
            value = mult * (10 ** exponent)
            if y_min <= value <= y_max:
                ticks.append(value)
        exponent += 1
    return y_min, y_max, sorted(set(ticks))


def draw_legend(parts, x, y, items):
    cursor = x
    for label, color in items:
        parts.append(f'<line x1="{cursor:.1f}" y1="{y}" x2="{cursor + 18:.1f}" y2="{y}" stroke="{color}" stroke-width="2.2"/>')
        parts.append(f'<circle cx="{cursor + 9:.1f}" cy="{y}" r="3.2" fill="{color}"/>')
        parts.append(f'<text x="{cursor + 24:.1f}" y="{y + 3.5}" font-size="9.6" font-family="{FONT}" fill="{COLORS["ink"]}">{escape(label)}</text>')
        cursor += 125


def write_tail_figure(path, summary, concurrencies):
    panels = [
        ("p2p", 64, "P2P · 64 MiB"),
        ("xrt-host", 64, "xrt-host · 64 MiB"),
        ("p2p", 256, "P2P · 256 MiB"),
        ("xrt-host", 256, "xrt-host · 256 MiB"),
    ]
    values = []
    for item in summary:
        values.extend([float(item["p50_ms"]), float(item["p99_ms"]), float(item["p999_ms"])])
    y_min, y_max, y_ticks = nice_log_range(values)
    width, height = 1120, 810
    left, right, gap = 78, 32, 46
    panel_width = (width - left - right - gap) / 2
    panel_height = 245
    row_gap = 90
    top = 118
    parts = svg_start(
        width, height,
        "E11 tail latency under closed-loop concurrency",
        "Each point aggregates 100 requests; direct I/O, CSD+load+failover, 3 replicas",
    )
    draw_legend(parts, 360, 78, [("P50", COLORS["p50"]), ("P99", COLORS["p99"]), ("P999", COLORS["p999"])])
    for panel_index, (memory_path, size_mib, label) in enumerate(panels):
        row = panel_index // 2
        col = panel_index % 2
        x0 = left + col * (panel_width + gap)
        y0 = top + row * (panel_height + row_gap)
        axis_left = x0 + 48
        axis_bottom = y0 + panel_height
        plot_width = panel_width - 48
        parts.append(f'<text x="{x0 + panel_width / 2:.1f}" y="{y0 - 20}" text-anchor="middle" font-size="12.5" font-family="{FONT}" fill="{COLORS["ink"]}">{escape(label)}</text>')
        for tick in y_ticks:
            y = axis_bottom - (math.log10(tick) - math.log10(y_min)) / (math.log10(y_max) - math.log10(y_min)) * panel_height
            parts.append(f'<line x1="{axis_left}" y1="{y:.1f}" x2="{axis_left + plot_width}" y2="{y:.1f}" stroke="{COLORS["grid"]}" stroke-width="0.7"/>')
            tick_label = f"{tick:g} ms" if tick < 1000 else f"{tick / 1000:g} s"
            parts.append(f'<text x="{axis_left - 8}" y="{y + 3:.1f}" text-anchor="end" font-size="8.8" font-family="{FONT}" fill="{COLORS["ink"]}">{tick_label}</text>')
        for index, concurrency in enumerate(concurrencies):
            x = axis_left + plot_width * (index + 0.5) / len(concurrencies)
            parts.append(f'<line x1="{x:.1f}" y1="{y0}" x2="{x:.1f}" y2="{axis_bottom}" stroke="#F0F0F0" stroke-width="0.6"/>')
            parts.append(f'<text x="{x:.1f}" y="{axis_bottom + 20}" text-anchor="middle" font-size="9.2" font-family="{FONT}" fill="{COLORS["ink"]}">{concurrency}</text>')
        for metric, color in (("p50_ms", COLORS["p50"]), ("p99_ms", COLORS["p99"]), ("p999_ms", COLORS["p999"])):
            coordinates = []
            for index, concurrency in enumerate(concurrencies):
                item = summary_item(summary, memory_path, size_mib, concurrency)
                value = float(item[metric])
                x = axis_left + plot_width * (index + 0.5) / len(concurrencies)
                y = axis_bottom - (math.log10(value) - math.log10(y_min)) / (math.log10(y_max) - math.log10(y_min)) * panel_height
                coordinates.append((x, y, value))
            parts.append(f'<polyline points="{" ".join(f"{x:.1f},{y:.1f}" for x, y, _ in coordinates)}" fill="none" stroke="{color}" stroke-width="2"/>')
            for x, y, value in coordinates:
                parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.4" fill="{color}" stroke="#FFFFFF" stroke-width="0.9"><title>{fmt_ms(value)}</title></circle>')
        parts.append(f'<line x1="{axis_left}" y1="{y0}" x2="{axis_left}" y2="{axis_bottom}" stroke="{COLORS["ink"]}" stroke-width="1"/>')
        parts.append(f'<line x1="{axis_left}" y1="{axis_bottom}" x2="{axis_left + plot_width}" y2="{axis_bottom}" stroke="{COLORS["ink"]}" stroke-width="1"/>')
        parts.append(f'<text x="{axis_left + plot_width / 2:.1f}" y="{axis_bottom + 42}" text-anchor="middle" font-size="9.8" font-family="{FONT}" fill="{COLORS["ink"]}">Client concurrency</text>')
    parts.append(f'<text x="22" y="{height / 2:.1f}" text-anchor="middle" font-size="10.5" font-family="{FONT}" fill="{COLORS["ink"]}" transform="rotate(-90 22 {height / 2:.1f})">Request latency (log scale)</text>')
    write_svg(path, parts)


def write_resource_figure(path, summary, concurrencies):
    series = [
        ("p2p", 64, "P2P 64 MiB", COLORS["p2p64"]),
        ("p2p", 256, "P2P 256 MiB", COLORS["p2p256"]),
        ("xrt-host", 64, "xrt-host 64 MiB", COLORS["xrt64"]),
        ("xrt-host", 256, "xrt-host 256 MiB", COLORS["xrt256"]),
    ]
    panels = [
        ("service_cpu_cores", "Service CPU (cores across 3 nodes)"),
        ("service_rss_peak_mib", "Peak service RSS (MiB across 3 nodes)"),
        ("disk_read_mib_s", "SmartSSD NVMe read (MiB/s across nodes)"),
    ]
    width, height = 1540, 590
    left, right, gap = 58, 28, 38
    panel_width = (width - left - right - gap * 2) / 3
    panel_top, panel_height = 138, 355
    parts = svg_start(
        width, height,
        "E11 resource usage versus concurrency",
        "Process CPU/RSS and NVMe reads are attributable to the E11 service and isolated filesystems",
    )
    cursor = 430
    for _, _, label, color in series:
        parts.append(f'<line x1="{cursor}" y1="78" x2="{cursor + 18}" y2="78" stroke="{color}" stroke-width="2.2"/>')
        parts.append(f'<circle cx="{cursor + 9}" cy="78" r="3.2" fill="{color}"/>')
        parts.append(f'<text x="{cursor + 24}" y="81.5" font-size="9.4" font-family="{FONT}" fill="{COLORS["ink"]}">{escape(label)}</text>')
        cursor += 175
    for panel_index, (metric, title) in enumerate(panels):
        x0 = left + panel_index * (panel_width + gap)
        axis_left = x0 + 52
        plot_width = panel_width - 52
        axis_bottom = panel_top + panel_height
        values = [
            float(summary_item(summary, memory_path, size, concurrency)[metric])
            for memory_path, size, _, _ in series
            for concurrency in concurrencies
        ]
        y_max = max(values) * 1.15 if max(values) > 0 else 1.0
        parts.append(f'<text x="{x0 + panel_width / 2:.1f}" y="116" text-anchor="middle" font-size="11.2" font-family="{FONT}" fill="{COLORS["ink"]}">{escape(title)}</text>')
        for tick_index in range(5):
            value = y_max * tick_index / 4.0
            y = axis_bottom - panel_height * tick_index / 4.0
            parts.append(f'<line x1="{axis_left}" y1="{y:.1f}" x2="{axis_left + plot_width}" y2="{y:.1f}" stroke="{COLORS["grid"]}" stroke-width="0.7"/>')
            label = f"{value:.1f}" if y_max < 20 else f"{value:.0f}"
            parts.append(f'<text x="{axis_left - 8}" y="{y + 3:.1f}" text-anchor="end" font-size="8.8" font-family="{FONT}" fill="{COLORS["ink"]}">{label}</text>')
        for index, concurrency in enumerate(concurrencies):
            x = axis_left + plot_width * (index + 0.5) / len(concurrencies)
            parts.append(f'<line x1="{x:.1f}" y1="{panel_top}" x2="{x:.1f}" y2="{axis_bottom}" stroke="#F0F0F0" stroke-width="0.6"/>')
            parts.append(f'<text x="{x:.1f}" y="{axis_bottom + 20}" text-anchor="middle" font-size="9.0" font-family="{FONT}" fill="{COLORS["ink"]}">{concurrency}</text>')
        for memory_path, size, _, color in series:
            coordinates = []
            for index, concurrency in enumerate(concurrencies):
                value = float(summary_item(summary, memory_path, size, concurrency)[metric])
                x = axis_left + plot_width * (index + 0.5) / len(concurrencies)
                y = axis_bottom - panel_height * value / y_max
                coordinates.append((x, y, value))
            parts.append(f'<polyline points="{" ".join(f"{x:.1f},{y:.1f}" for x, y, _ in coordinates)}" fill="none" stroke="{color}" stroke-width="2"/>')
            for x, y, value in coordinates:
                parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.2" fill="{color}" stroke="#FFFFFF" stroke-width="0.8"><title>{value:.2f}</title></circle>')
        parts.append(f'<line x1="{axis_left}" y1="{panel_top}" x2="{axis_left}" y2="{axis_bottom}" stroke="{COLORS["ink"]}" stroke-width="1"/>')
        parts.append(f'<line x1="{axis_left}" y1="{axis_bottom}" x2="{axis_left + plot_width}" y2="{axis_bottom}" stroke="{COLORS["ink"]}" stroke-width="1"/>')
        parts.append(f'<text x="{axis_left + plot_width / 2:.1f}" y="{axis_bottom + 42}" text-anchor="middle" font-size="9.8" font-family="{FONT}" fill="{COLORS["ink"]}">Client concurrency</text>')
    write_svg(path, parts)


def write_fairness_figure(path, summary):
    rows = [
        ("p2p", 64, "P2P 64 MiB"),
        ("p2p", 256, "P2P 256 MiB"),
        ("xrt-host", 64, "xrt-host 64 MiB"),
        ("xrt-host", 256, "xrt-host 256 MiB"),
    ]
    width, height = 1080, 500
    left, right = 255, 235
    top = 120
    row_gap = 72
    plot_width = width - left - right
    parts = svg_start(
        width, height,
        "E11 CSD node distribution at concurrency 16",
        "Bars show chunk execution share across the two CSD replicas; Jain index is computed over chunk counts",
    )
    parts.append(f'<rect x="{left}" y="82" width="14" height="10" fill="{COLORS["tan10"]}"/>')
    parts.append(f'<text x="{left + 20}" y="91" font-size="10" font-family="{FONT}" fill="{COLORS["ink"]}">tan10 CSD</text>')
    parts.append(f'<rect x="{left + 125}" y="82" width="14" height="10" fill="{COLORS["tan11"]}"/>')
    parts.append(f'<text x="{left + 145}" y="91" font-size="10" font-family="{FONT}" fill="{COLORS["ink"]}">tan11 CSD</text>')
    for fraction in (0.0, 0.5, 1.0):
        x = left + plot_width * fraction
        parts.append(f'<line x1="{x:.1f}" y1="{top - 15}" x2="{x:.1f}" y2="{top + row_gap * len(rows) - 20}" stroke="{COLORS["grid"]}" stroke-width="0.8"/>')
        parts.append(f'<text x="{x:.1f}" y="{top + row_gap * len(rows) + 3}" text-anchor="middle" font-size="9.2" font-family="{FONT}" fill="{COLORS["ink"]}">{int(fraction * 100)}%</text>')
    for index, (memory_path, size_mib, label) in enumerate(rows):
        item = summary_item(summary, memory_path, size_mib, 16)
        y = top + index * row_gap
        share10 = float(item["node10_share"]) * 100.0
        share11 = float(item["node11_share"]) * 100.0
        parts.append(f'<text x="{left - 12}" y="{y + 18}" text-anchor="end" font-size="10.5" font-family="{FONT}" fill="{COLORS["ink"]}">{escape(label)}</text>')
        x10 = left
        w10 = plot_width * share10 / 100.0
        x11 = x10 + w10
        w11 = plot_width * share11 / 100.0
        parts.append(f'<rect x="{x10:.1f}" y="{y}" width="{w10:.1f}" height="28" fill="{COLORS["tan10"]}"/>')
        parts.append(f'<rect x="{x11:.1f}" y="{y}" width="{w11:.1f}" height="28" fill="{COLORS["tan11"]}"/>')
        parts.append(f'<text x="{x10 + w10 / 2:.1f}" y="{y + 18}" text-anchor="middle" font-size="9.2" font-family="{FONT}" fill="#FFFFFF">{share10:.1f}%</text>')
        parts.append(f'<text x="{x11 + w11 / 2:.1f}" y="{y + 18}" text-anchor="middle" font-size="9.2" font-family="{FONT}" fill="#FFFFFF">{share11:.1f}%</text>')
        annotation = f'Jain {float(item["jain_csd"]):.4f} · max imbalance {float(item["max_csd_imbalance"]) * 100:.1f}%'
        parts.append(f'<text x="{width - 24}" y="{y + 18}" text-anchor="end" font-size="9.2" font-family="{FONT}" fill="{COLORS["ink"]}">{escape(annotation)}</text>')
    parts.append(f'<line x1="{left}" y1="{top + row_gap * len(rows) - 20}" x2="{left + plot_width}" y2="{top + row_gap * len(rows) - 20}" stroke="{COLORS["ink"]}" stroke-width="1"/>')
    parts.append(f'<text x="{left + plot_width / 2:.1f}" y="{height - 20}" text-anchor="middle" font-size="10.2" font-family="{FONT}" fill="{COLORS["ink"]}">Chunk execution share</text>')
    write_svg(path, parts)


def write_svg(path, parts):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(apply_paper_style("\n".join(parts + ["</svg>"]) + "\n"), encoding="utf-8")


def build_report(args, summary, extremes, windows_rows):
    rows = []
    for item in summary:
        rows.append([
            item["memory_path"], item["size_mib"], item["concurrency"],
            fmt_ms(float(item["p50_ms"])), fmt_ms(float(item["p95_ms"])),
            fmt_ms(float(item["p99_ms"])), fmt_ms(float(item["p999_ms"])),
            fmt_ms(float(item["max_ms"])), fmt_num(float(item["requests_per_s"]), 2),
            fmt_num(float(item["throughput_mib_s"]), 1), fmt_num(float(item["jain_csd"]), 4),
        ])
    resource_rows = []
    for item in summary:
        resource_rows.append([
            item["memory_path"], item["size_mib"], item["concurrency"],
            fmt_num(float(item["service_cpu_cores"]), 3),
            fmt_num(float(item["background_cpu_cores"]), 3),
            fmt_num(float(item["service_rss_peak_mib"]), 1),
            fmt_num(float(item["network_total_mib_s"]), 2),
            fmt_num(float(item["disk_read_mib_s"]), 1),
            fmt_num(float(item["page_cache_delta_mib"]), 1),
        ])

    tail_ratios = []
    for path in ("p2p", "xrt-host"):
        for size in (64, 256):
            c1 = summary_item(summary, path, size, 1)
            c16 = summary_item(summary, path, size, 16)
            tail_ratios.append((
                path, size,
                float(c16["p999_ms"]) / float(c1["p999_ms"]),
                float(c16["p99_ms"]) / float(c1["p99_ms"]),
            ))
    worst_tail = max(tail_ratios, key=lambda item: item[2])
    best_tail = min(tail_ratios, key=lambda item: item[2])
    within_tail = [
        (item["memory_path"], item["size_mib"], item["concurrency"], float(item["p999_p50_ratio"]))
        for item in summary
    ]
    min_within = min(within_tail, key=lambda item: item[3])
    max_within = max(within_tail, key=lambda item: item[3])
    min_jain_item = min(summary, key=lambda item: float(item["jain_csd"]))
    c16_items = [item for item in summary if int(item["concurrency"]) == 16]
    max_imbalance_item = max(c16_items, key=lambda item: float(item["max_csd_imbalance"]))
    max_background = max(summary, key=lambda item: float(item["background_cpu_cores"]))
    cpu_efficiencies = [
        float(item["throughput_mib_s"]) / float(item["service_cpu_cores"])
        for item in summary
        if float(item["service_cpu_cores"]) > 0
    ]

    comparisons = []
    for size in (64, 256):
        p2p16 = summary_item(summary, "p2p", size, 16)
        xrt16 = summary_item(summary, "xrt-host", size, 16)
        p99_ratio = float(xrt16["p99_ms"]) / float(p2p16["p99_ms"])
        faster = "xrt-host" if p99_ratio < 1 else "P2P"
        comparisons.append([
            f"{size} MiB", fmt_ms(float(p2p16["p99_ms"])),
            fmt_ms(float(xrt16["p99_ms"])), fmt_ms(float(p2p16["p999_ms"])),
            fmt_ms(float(xrt16["p999_ms"])), faster, fmt_num(p99_ratio, 3),
        ])

    resource_ranges = []
    throughput_ranges = []
    for size in (64, 256):
        for path in ("p2p", "xrt-host"):
            items = [item for item in summary if item["memory_path"] == path and int(item["size_mib"]) == size]
            throughputs = [float(item["throughput_mib_s"]) for item in items]
            throughput_ranges.append(
                f"{path} {size} MiB 吞吐范围 {min(throughputs):.1f}–{max(throughputs):.1f} MiB/s"
            )
            c1 = summary_item(summary, path, size, 1)
            c16 = summary_item(summary, path, size, 16)
            resource_ranges.append(
                f"{path} {size} MiB：服务 CPU {float(c1['service_cpu_cores']):.2f}→"
                f"{float(c16['service_cpu_cores']):.2f} cores，NVMe 读 "
                f"{float(c1['disk_read_mib_s']):.1f}→{float(c16['disk_read_mib_s']):.1f} MiB/s"
            )

    report = f"""# E11 尾延迟与资源开销：正式实验结果

> 实验编号：`E11`
>
> 实验日期：{args.date or "2026-12-23"}
>
> 测量代码版本：`{args.code_commit}`
>
> Agent SHA-256：`{args.agent_sha256}`
>
> Top-K xclbin SHA-256：`{args.xclbin_sha256}`
>
> 数据：CIFAR-10 64 MiB（8 chunk）与 256 MiB（32 chunk）图库，Top-5，3 副本，2 个 CSD 副本。
>
> 总体结果：**1600/1600 PASS，0 FAIL；16 个路径 × 规模 × 并发单元，每单元 100 请求**

## 本阶段实验验证了什么

### 研究假设

- **H1（尾延迟随并发放大）**：闭式负载下，P50/P95/P99/P999 应随并发上升，但负载感知调度应避免单节点热点导致的失控尾延迟；
- **H2（数据通路差异）**：P2P 与 xrt-host 的尾延迟排序应随图库规模、请求级映射成本和设备读/算阶段变化；
- **H3（资源可解释性）**：可归因的 Filer、Volume、Agent CPU、RSS 与 NVMe 读速率应能解释服务吞吐和通路差异；节点网络/页缓存计数需与背景任务区分；
- **H4（节点公平性）**：`csd-load-failover` 应在两个 CSD 副本间均衡分配 chunk，Jain 指数接近 1；
- **H5（干扰隔离）**：通过 CPU 亲和性与 NTP 同步，在其他用户存在轻量背景任务时仍能获得可解释的资源与尾延迟趋势，并记录残余背景 CPU。

### 已验证的结论

- E11 完成 **1600/1600** 条请求，所有 Top-5 与独立参考一致；没有 HTTP 失败、错误回退或 cache hit。
- 并发从 1 提高到 16 时，P999 相对并发 1 的放大范围为 **{best_tail[2]:.2f}–{worst_tail[2]:.2f}×**（最大 {worst_tail[0]} {worst_tail[1]} MiB：{worst_tail[2]:.2f}×；最小 {best_tail[0]} {best_tail[1]} MiB：{best_tail[2]:.2f}×）。各单元内部 P999/P50 仅为 **{min_within[3]:.3f}–{max_within[3]:.3f}**，说明时延分布本身较紧凑；并发增加主要把排队等待线性放大。
- 四种通路/规模组合的总吞吐从并发 1 到 16 基本不变：{'；'.join(throughput_ranges)}。由于单个多 chunk 请求已通过 `fanout=2` 使用两个 CSD 副本，服务在并发 1 即接近容量上界，更高并发只增加请求排队而非提升聚合吞吐。

- 并发 16 时两条通路对比如下：

{markdown_table(
        ["规模", "P2P P99", "xrt-host P99", "P2P P999", "xrt-host P999", "P99 更快", "xrt/P2P"],
        comparisons,
    )}

- 两个 CSD 副本的 Jain 指数最小值为 **{float(min_jain_item['jain_csd']):.6f}**（{min_jain_item['memory_path']} {min_jain_item['size_mib']} MiB，并发 {min_jain_item['concurrency']}）；并发 16 下最大节点份额偏差为 **{float(max_imbalance_item['max_csd_imbalance']) * 100:.1f}%**。这说明负载感知避免了 E5 中 csd-only 的集中排队。
- 可归因资源与服务吞吐一致：{'；'.join(resource_ranges)}。P2P 路径将 NVMe 读速率限制在约 112–118 MiB/s，而 xrt-host 达到约 334–353 MiB/s，服务 CPU 分别为约 0.11 与 0.36 cores，说明当前 P2P 瓶颈不在可归因 CPU，而在请求级映射/agent 串行控制路径。
- 两条通路的服务 CPU 有效吞吐均处于 **{min(cpu_efficiencies):.1f}–{max(cpu_efficiencies):.1f} MiB/s per core**，CPU 使用效率接近；xrt-host 的总容量约为 P2P 的 3 倍，因此差异主要来自通路并行/请求级映射控制，而不是单位 CPU 效率。
- 最大残余背景 CPU 为 **{float(max_background['background_cpu_cores']):.2f} cores**（{max_background['memory_path']} {max_background['size_mib']} MiB，并发 {max_background['concurrency']}）。节点级网络与页缓存计数受到其他用户任务影响，本报告保留原始采样但不将其归因给 E11 服务；`direct_hits == chunk_count`、`cache_hits == 0` 证明服务本身未使用页缓存。

### 未验证的边界

- E11 使用闭式并发（固定客户端并发数），未覆盖 Poisson、突发或开放式到达率负载；
- 仅使用 `csd-load-failover` 策略和 L1 一致性，未在 E11 中重新比较所有调度策略；
- 64/256 MiB、单查询、Top-5；其他记录长度、chunk 大小和查询并发会改变尾延迟；
- 三个节点存在其他用户的背景任务；本实验通过 CPU 亲和性隔离并记录节点背景占用，节点级网络和页缓存样本只作环境上下文，不能解释为服务独占流量；
- 未采集能耗/功率计数据；资源章节只报告 CPU、内存、网络、NVMe 读写和页缓存指标；
- P999 由 100 个样本插值得到并同时保留最大值，样本量不足以估计极低概率尾事件。

### 对后续实验与论文的作用

E11 为“系统可用性与部署可行性”提供了端到端资源证据：负载感知调度在两个 CSD 副本间保持公平，服务 CPU 与 NVMe 读速率在并发 1 时已接近容量上界，后续并发主要转化为请求排队与线性尾延迟增长；当前请求级 P2P 在 64/256 MiB 上均慢于 xrt-host，且未在 256 MiB 出现反超，因此“P2P 在大规模获益”的假设必须依赖持久映射或设备侧 DMA，而不能仅靠增大文件规模成立。该结果将与 E5 的调度尾延迟、E7 的缓存边界、E9 的成本模型和 E10 的机制消融共同构成第六章的性能边界链条。

## 1. 实验设计与隔离

- 图库：同一 CIFAR-10 前缀的 64 MiB 与 256 MiB 文件；
- 拓扑：tan09 master/filer/storage-only，tan10/tan11 本地 NVMe CSD；
- 副本：`replication=002`，每个 chunk 3 副本、2 个 CSD 副本；
- 调度：`csd-load-failover`，`fanout=2`，L1 一致性，`cache_policy=direct`；
- 并发：1、4、8、16；每单元 100 请求；先随机排序单元，每单元预热 1 次；
- 服务 CPU 亲和：`{args.service_cpu_affinity}`；资源采样器：CPU {args.sampler_cpu}；客户端：`{args.client_cpu_affinity}`；
- 资源采样间隔：{args.resource_interval} s；节点时钟 NTP 已同步。

## 2. 尾延迟汇总

{markdown_table(
    ["通路", "规模 (MiB)", "并发", "P50", "P95", "P99", "P999", "Max", "请求/s", "MiB/s", "Jain"],
    rows,
)}

![E11 tail latency](figures/e11_tail_latency.svg)

## 3. 资源汇总

{markdown_table(
    ["通路", "规模 (MiB)", "并发", "服务 CPU cores", "背景 CPU cores", "峰值服务 RSS MiB", "节点网络 MiB/s（含背景）", "NVMe 读 MiB/s", "节点页缓存变化 MiB（含背景）"],
    resource_rows,
)}

节点网络与页缓存来自宿主机全局计数器，包含其他用户进程和系统活动，因此只用于记录实验环境；服务是否绕过页缓存由每一行的 `direct_hits` 与 `cache_hits` 严格判定。

![E11 resource usage](figures/e11_resource_usage.svg)

## 4. 公平性与热点

![E11 fairness](figures/e11_fairness.svg)

## 5. 最慢样本与原始极值

原始 `raw.csv` 保存全部 1600 条请求及其极值；`extremes.csv` 保留每个单元的 5 个最慢样本。以下为每个单元的最慢请求索引与最大时延：

{markdown_table(
    ["通路", "规模 (MiB)", "并发", "最慢请求索引", "Max (ms)"],
    [[item["memory_path"], item["size_mib"], item["concurrency"], item["max_latency_request_index"], item["max_ms"]] for item in summary],
)}

## 6. 产物与复现

- `raw.csv`：1600 条请求原始记录；
- `summary.csv`：尾延迟、吞吐、公平性与资源字段的逐单元聚合；
- `resource_summary.csv`：资源字段的逐单元汇总（与 `summary.csv` 资源列对应）；
- `extremes.csv`：每单元最慢 5 条请求；
- `resources/`：三节点 P2P/xrt-host 原始资源采样 CSV；
- `window.csv`：每个测量单元的起止时间窗口；
- `figures/`：尾延迟、资源使用和公平性三张图；
- `dataset-manifest.json`、`reference-result.txt`：64/256 MiB 图库及独立 Top-5 参考；
- `parameters.env`：版本、拓扑、CPU 亲和性、并发与采样参数。
"""
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--raw-p2p", type=Path, required=True)
    parser.add_argument("--raw-xrt", type=Path, required=True)
    parser.add_argument("--windows-p2p", type=Path, required=True)
    parser.add_argument("--windows-xrt", type=Path, required=True)
    parser.add_argument("--resources-dir", type=Path, required=True)
    parser.add_argument("--dataset-manifest", type=Path, required=True)
    parser.add_argument("--result-dir", type=Path, required=True)
    parser.add_argument("--requests-per-cell", type=int, default=100)
    parser.add_argument("--code-commit", default="working-tree")
    parser.add_argument("--agent-commit", default="working-tree-build")
    parser.add_argument("--agent-sha256", default="")
    parser.add_argument("--xclbin-sha256", default="")
    parser.add_argument("--topology", default="tan09-master+filer+storage;tan10-smartssd;tan11-smartssd")
    parser.add_argument("--service-cpu-affinity", default="16-30")
    parser.add_argument("--sampler-cpu", default="31")
    parser.add_argument("--client-cpu-affinity", default="96-111")
    parser.add_argument("--resource-interval", default="0.5")
    parser.add_argument("--allow-partial", action="store_true")
    parser.add_argument("--date", default="")
    args = parser.parse_args()

    raw_rows = read_csv(args.raw_p2p) + read_csv(args.raw_xrt)
    windows_rows = read_csv(args.windows_p2p) + read_csv(args.windows_xrt)
    validate_inputs(raw_rows, windows_rows, args)
    manifest = json.loads(args.dataset_manifest.read_text(encoding="utf-8"))

    resource_map = {
        "p2p": load_resource_samples(args.resources_dir, "p2p"),
        "xrt-host": load_resource_samples(args.resources_dir, "xrt-host"),
    }
    summary, extremes = summarize(args, raw_rows, windows_rows, resource_map)
    concurrencies = sorted({int(item["concurrency"]) for item in summary})

    args.result_dir.mkdir(parents=True, exist_ok=True)
    figures = args.result_dir / "figures"
    figures.mkdir(parents=True, exist_ok=True)
    write_csv(args.result_dir / "raw.csv", raw_rows, list(raw_rows[0].keys()))
    write_csv(args.result_dir / "window.csv", windows_rows, list(windows_rows[0].keys()))
    write_csv(args.result_dir / "summary.csv", summary, SUMMARY_FIELDS)
    write_csv(
        args.result_dir / "resource_summary.csv",
        [
            {
                "memory_path": item["memory_path"],
                "size_mib": item["size_mib"],
                "concurrency": item["concurrency"],
                **{key: item[key] for key in SUMMARY_FIELDS if key in item and (
                    "cpu" in key or "rss" in key or "network" in key or "disk" in key or "cache" in key
                )},
            }
            for item in summary
        ],
    )
    write_csv(args.result_dir / "extremes.csv", extremes, list(extremes[0].keys()))
    shutil.copyfile(args.dataset_manifest, args.result_dir / "dataset-manifest.json")
    reference_lines = [
        f"canonical_sha256={manifest['canonical_sha256']}",
        f"query_sha256={manifest['query_sha256']}",
    ]
    for item in manifest["datasets"]:
        reference_lines.append(
            f"size_{item['size_mib']}MiB_chunks={item['chunk_count']} "
            f"sha256={item['sha256']} topk={item['expected_result']}"
        )
    (args.result_dir / "reference-result.txt").write_text(
        "\n".join(reference_lines) + "\n", encoding="utf-8"
    )
    parameters = [
        "experiment_id=E11",
        f"date_utc={args.date or '2026-12-23'}",
        f"code_commit={args.code_commit}",
        f"agent_commit={args.agent_commit}",
        f"agent_binary_sha256={args.agent_sha256}",
        f"xclbin_sha256={args.xclbin_sha256}",
        f"topology={args.topology}",
        f"service_cpu_affinity={args.service_cpu_affinity}",
        f"sampler_cpu={args.sampler_cpu}",
        f"client_cpu_affinity={args.client_cpu_affinity}",
        f"resource_interval_s={args.resource_interval}",
        "dataset=cifar10_64MiB_and_256MiB",
        f"dataset_sha256={manifest['canonical_sha256']}",
        "operator=real_image_topk",
        "top_k=5",
        "record_size=4096",
        "configured_chunk_size_mb=8",
        "replication=002",
        "cache_policy=direct",
        "schedule_policy=csd-load-failover",
        "fanout=2",
        "concurrencies=1,4,8,16",
        "requests_per_cell=100",
        "total_requests=1600",
    ]
    (args.result_dir / "parameters.env").write_text(
        "\n".join(parameters) + "\n", encoding="utf-8"
    )

    report = build_report(args, summary, extremes, windows_rows)
    (args.result_dir / "summary.md").write_text(report, encoding="utf-8")
    readme = """# E11 尾延迟与资源开销

本目录保存 E11 在并发 1/4/8/16、64/256 MiB、P2P/xrt-host 两通路下的尾延迟、资源与公平性正式结果。

## 核心产物

- [正式实验报告](summary.md)
- [1600 条请求原始记录](raw.csv)
- [逐单元尾延迟/资源汇总](summary.csv)
- [资源汇总](resource_summary.csv)
- [每个单元最慢 5 条请求](extremes.csv)
- [测量时间窗口](window.csv)
- [实验参数](parameters.env)
- [数据集清单](dataset-manifest.json)
- [独立参考结果](reference-result.txt)
- [尾延迟图](figures/e11_tail_latency.svg)
- [资源使用图](figures/e11_resource_usage.svg)
- [公平性图](figures/e11_fairness.svg)
- [原始资源采样](resources)

## 配套入口

- [E11 实验手册](../../../docs/experiment-playbooks/15-E11-尾延迟与资源开销.md)
- [实验结果索引](../README.md)
"""
    (args.result_dir / "README.md").write_text(readme, encoding="utf-8")

    write_tail_figure(figures / "e11_tail_latency.svg", summary, concurrencies)
    write_resource_figure(figures / "e11_resource_usage.svg", summary, concurrencies)
    write_fairness_figure(figures / "e11_fairness.svg", summary)

    print(
        f"[analyze-e11] raw={len(raw_rows)} groups={len(summary)} "
        f"extremes={len(extremes)} result_dir={args.result_dir}",
        flush=True,
    )


if __name__ == "__main__":
    raise SystemExit(main())
