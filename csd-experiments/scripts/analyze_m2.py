#!/usr/bin/env python3
"""Summarize M2 bandwidth sensitivity and generate dependency-free SVG plots."""

import argparse
import csv
import math
import statistics
from collections import defaultdict
from pathlib import Path
from xml.sax.saxutils import escape


BANDWIDTH_ORDER = {
    "unlimited": 0,
    "1000Mbps": 1,
    "100Mbps": 2,
    "50Mbps": 3,
    "20Mbps": 4,
    "10Mbps": 5,
}
PATH_LABEL = {"host": "Host C++", "cpu": "CPU Script", "p2p": "P2P SmartSSD"}
COLORS = {"host": "#4c78a8", "cpu": "#f58518", "p2p": "#54a24b"}


def number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def percentile(values, fraction):
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * fraction
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def median_metric(rows, field):
    values = [number(row.get(field, "")) for row in rows]
    values = [value for value in values if value is not None]
    return statistics.median(values) if values else None


def write_line_svg(path, title, labels, series, y_label):
    width, height = 1200, 700
    left, right, top, bottom = 100, 45, 75, 165
    plot_width = width - left - right
    plot_height = height - top - bottom
    all_values = [value for values in series.values() for value in values]
    maximum = max(all_values + [1e-9])
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="white"/>',
        f'<text x="{width/2}" y="36" text-anchor="middle" font-size="24" '
        f'font-family="sans-serif">{escape(title)}</text>',
        f'<text x="24" y="{height/2}" text-anchor="middle" font-size="16" '
        f'font-family="sans-serif" transform="rotate(-90 24 {height/2})">'
        f'{escape(y_label)}</text>',
    ]
    for tick in range(6):
        value = maximum * tick / 5
        y = top + plot_height - plot_height * tick / 5
        parts.append(
            f'<line x1="{left}" y1="{y:.1f}" x2="{width-right}" y2="{y:.1f}" '
            'stroke="#dddddd"/>'
        )
        parts.append(
            f'<text x="{left-12}" y="{y+5:.1f}" text-anchor="end" font-size="13" '
            f'font-family="sans-serif">{value:.3g}</text>'
        )
    x_step = plot_width / max(len(labels) - 1, 1)
    for index, label in enumerate(labels):
        x = left + index * x_step
        parts.append(
            f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" '
            f'y2="{top+plot_height}" stroke="#eeeeee"/>'
        )
        parts.append(
            f'<text x="{x:.1f}" y="{top+plot_height+30}" text-anchor="middle" '
            f'font-size="14" font-family="sans-serif">{escape(label)}</text>'
        )
    for series_index, (name, values) in enumerate(series.items()):
        color = list(COLORS.values())[series_index % len(COLORS)]
        points = []
        for index, value in enumerate(values):
            x = left + index * x_step
            y = top + plot_height - plot_height * value / maximum
            points.append((x, y))
        if len(points) > 1:
            parts.append(
                f'<polyline fill="none" stroke="{color}" stroke-width="3" '
                f'points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in points)}"/>'
            )
        for index, (x, y) in enumerate(points):
            parts.append(
                f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="{color}">'
                f'<title>{escape(name)} {escape(labels[index])}: {values[index]:.3f}</title>'
                '</circle>'
            )
    legend_y = height - 72
    for index, name in enumerate(series):
        x = 130 + index * 300
        color = list(COLORS.values())[index % len(COLORS)]
        parts.append(
            f'<rect x="{x}" y="{legend_y-13}" width="18" height="14" fill="{color}"/>'
        )
        parts.append(
            f'<text x="{x+26}" y="{legend_y}" font-size="15" '
            f'font-family="sans-serif">{escape(name)}</text>'
        )
    parts.append("</svg>")
    path.write_text("\n".join(parts) + "\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--raw", type=Path, required=True)
    parser.add_argument("--summary", type=Path, required=True)
    parser.add_argument("--figures-dir", type=Path)
    args = parser.parse_args()

    with args.raw.open(newline="") as source:
        rows = list(csv.DictReader(source))
    groups = defaultdict(list)
    for row in rows:
        groups[(row["bandwidth_limit"], row["path"])].append(row)

    bandwidths = sorted(
        {row["bandwidth_limit"] for row in rows},
        key=lambda value: BANDWIDTH_ORDER.get(value, 99),
    )
    paths = [path for path in ("host", "cpu", "p2p") if any(r["path"] == path for r in rows)]
    medians = defaultdict(dict)
    summary_rows = []
    for bandwidth in bandwidths:
        for path in paths:
            group = groups[(bandwidth, path)]
            latencies = [number(row["latency_ms"]) for row in group]
            latencies = [value for value in latencies if value is not None]
            median_latency = statistics.median(latencies)
            medians[bandwidth][path] = median_latency
            mean = statistics.mean(latencies)
            cv = statistics.pstdev(latencies) / mean * 100 if mean else 0
            configured_bps = number(group[0]["limit_bytes_per_sec"]) or 0
            measured_mbps = median_metric(group, "measured_download_mbps")
            summary_rows.append({
                "bandwidth_limit": bandwidth,
                "limit_bytes_per_sec": int(configured_bps),
                "path": path,
                "runs": len(group),
                "passes": sum(row["status"] == "PASS" for row in group),
                "median_latency_ms": f"{median_latency:.3f}",
                "p05_latency_ms": f"{percentile(latencies, 0.05):.3f}",
                "p95_latency_ms": f"{percentile(latencies, 0.95):.3f}",
                "latency_cv_percent": f"{cv:.3f}",
                "median_download_ms": median_metric(group, "download_ms"),
                "median_host_compute_ms": median_metric(group, "compute_ms"),
                "median_dispatch_ms_sum_chunks": median_metric(group, "dispatch_ms"),
                "median_device_read_ms_sum_chunks": median_metric(group, "read_ms"),
                "median_kernel_ms_sum_chunks": median_metric(group, "kernel_ms"),
                "median_measured_download_mbps": measured_mbps,
                "median_returned_bytes": median_metric(group, "returned_bytes"),
                "median_chunk_count": median_metric(group, "chunk_count"),
                "median_direct_hits": median_metric(group, "direct_hits"),
                "median_cache_hits": median_metric(group, "cache_hits"),
            })

    unlimited = medians["unlimited"]
    for row in summary_rows:
        bandwidth = row["bandwidth_limit"]
        host = medians[bandwidth].get("host")
        latency = float(row["median_latency_ms"])
        row["speedup_vs_host"] = f"{host / latency:.3f}" if host else ""
        row["increase_vs_unlimited"] = (
            f"{latency / medians['unlimited'][row['path']]:.3f}"
            if row["path"] in medians["unlimited"] else ""
        )
        configured_mbps = int(row["limit_bytes_per_sec"]) * 8 / 1e6
        measured = row["median_measured_download_mbps"]
        row["limit_effectiveness"] = (
            f"{float(measured) / configured_mbps:.4f}"
            if measured is not None and configured_mbps > 0 else ""
        )

    args.summary.parent.mkdir(parents=True, exist_ok=True)
    with args.summary.open("w", newline="") as output:
        writer = csv.DictWriter(
            output, fieldnames=summary_rows[0].keys(), lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(summary_rows)

    if args.figures_dir:
        args.figures_dir.mkdir(parents=True, exist_ok=True)
        latency_series = {}
        speedup_series = {}
        measured_series = {}
        for path in paths:
            latency_series[PATH_LABEL[path]] = [
                medians[bandwidth][path] / 1000 for bandwidth in bandwidths
            ]
            if path != "host":
                speedup_series[PATH_LABEL[path]] = [
                    medians[bandwidth]["host"] / medians[bandwidth][path]
                    for bandwidth in bandwidths
                ]
        for bandwidth in bandwidths:
            measured = median_metric(groups[(bandwidth, "host")], "measured_download_mbps")
            measured_series.setdefault("Host measured download", []).append(measured or 0)
        write_line_svg(
            args.figures_dir / "m2_latency_vs_bandwidth.svg",
            "M2 image retrieval latency under client downlink limits",
            bandwidths,
            latency_series,
            "Seconds",
        )
        write_line_svg(
            args.figures_dir / "m2_speedup_vs_bandwidth.svg",
            "M2 speedup versus Host C++",
            bandwidths,
            speedup_series,
            "Speedup (x)",
        )
        write_line_svg(
            args.figures_dir / "m2_measured_bandwidth.svg",
            "M2 measured Host download bandwidth",
            bandwidths,
            measured_series,
            "Mbps",
        )


if __name__ == "__main__":
    main()
