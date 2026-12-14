#!/usr/bin/env python3
"""Summarize M2 and generate simple publication-ready SVG figures."""

import argparse
import csv
import math
import statistics
from collections import defaultdict
from pathlib import Path
from xml.sax.saxutils import escape

from paper_figure_style import apply_paper_style


BANDWIDTH_ORDER = {
    "unlimited": 0,
    "1000Mbps": 1,
    "100Mbps": 2,
    "50Mbps": 3,
    "20Mbps": 4,
    "10Mbps": 5,
}
PATH_LABEL = {"host": "Host C++", "cpu": "CPU Script", "p2p": "P2P SmartSSD"}
PATH_COLOR = {"host": "#4477AA", "cpu": "#EE7733", "p2p": "#228833"}
FONT = "DejaVu Sans, sans-serif"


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


def nice_max(value):
    if value <= 0:
        return 1.0
    exponent = math.floor(math.log10(value))
    base = 10 ** exponent
    for factor in (1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
        if factor * base >= value:
            return factor * base
    return 10 * base


def svg_start(width, height, title):
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        f'<text x="{width/2}" y="31" text-anchor="middle" font-weight="bold" '
        f'font-size="18" font-family="{FONT}" fill="#111111">'
        f'{escape(title)}</text>',
    ]


def draw_line_legend(parts, x, y, entries):
    for index, (label, color) in enumerate(entries):
        item_x = x + index * 185
        parts.append(
            f'<line x1="{item_x}" y1="{y-4}" x2="{item_x+20}" y2="{y-4}" '
            f'stroke="{color}" stroke-width="2"/>'
        )
        parts.append(
            f'<circle cx="{item_x+10}" cy="{y-4}" r="3.5" fill="{color}"/>'
        )
        parts.append(
            f'<text x="{item_x+27}" y="{y}" font-size="10.5" '
            f'font-family="{FONT}" fill="#222222">{escape(label)}</text>'
        )


def write_line(path, title, labels, series, colors, y_label, ranges=None):
    width, height = 1100, 650
    left, right, top, bottom = 90, 35, 75, 90
    plot_width = width - left - right
    plot_height = height - top - bottom
    maximum = nice_max(max(
        [value for values in series.values() for value in values] + [1e-9]
    ))
    parts = svg_start(width, height, title)
    for tick in range(6):
        value = maximum * tick / 5
        y = top + plot_height - plot_height * tick / 5
        parts.append(
            f'<line x1="{left}" y1="{y:.1f}" x2="{width-right}" y2="{y:.1f}" '
            'stroke="#E5E7EB" stroke-width="0.9"/>'
        )
        parts.append(
            f'<text x="{left-10}" y="{y+4:.1f}" text-anchor="end" font-size="10" '
            f'font-family="{FONT}" fill="#333333">{value:.2f}</text>'
        )
    parts.append(
        f'<line x1="{left}" y1="{top+plot_height}" x2="{width-right}" '
        f'y2="{top+plot_height}" stroke="#222222" stroke-width="1.1"/>'
    )
    parts.append(
        f'<text x="23" y="{height/2}" text-anchor="middle" font-size="11" '
        f'font-family="{FONT}" fill="#222222" transform="rotate(-90 23 {height/2})">'
        f'{escape(y_label)}</text>'
    )
    x_step = plot_width / max(len(labels) - 1, 1)
    for index, label in enumerate(labels):
        x = left + index * x_step
        parts.append(
            f'<text x="{x:.1f}" y="{top+plot_height+29}" text-anchor="middle" '
            f'font-size="10.5" font-family="{FONT}" fill="#222222">'
            f'{escape(label)}</text>'
        )
    for name, values in series.items():
        color = colors[name]
        points = []
        for index, value in enumerate(values):
            x = left + index * x_step
            y = top + plot_height - plot_height * value / maximum
            points.append((x, y, value))
        if ranges is not None:
            for index, (x, _, _) in enumerate(points):
                low, high = ranges[name][index]
                y_low = top + plot_height - plot_height * low / maximum
                y_high = top + plot_height - plot_height * high / maximum
                parts.append(
                    f'<line x1="{x:.1f}" y1="{y_low:.1f}" x2="{x:.1f}" '
                    f'y2="{y_high:.1f}" stroke="#222222" stroke-width="1"/>'
                    f'<line x1="{x-5:.1f}" y1="{y_low:.1f}" '
                    f'x2="{x+5:.1f}" y2="{y_low:.1f}" '
                    'stroke="#222222" stroke-width="1"/>'
                    f'<line x1="{x-5:.1f}" y1="{y_high:.1f}" '
                    f'x2="{x+5:.1f}" y2="{y_high:.1f}" '
                    'stroke="#222222" stroke-width="1"/>'
                )
        parts.append(
            f'<polyline fill="none" stroke="{color}" stroke-width="2" '
            f'points="{" ".join(f"{x:.1f},{y:.1f}" for x, y, _ in points)}"/>'
        )
        for index, (x, y, value) in enumerate(points):
            parts.append(
                f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4.2" fill="{color}" '
                f'stroke="#FFFFFF" stroke-width="1">'
                f'<title>{escape(name)}, {escape(labels[index])}: '
                f'{value:.3f}</title></circle>'
            )
    draw_line_legend(
        parts,
        width - 565,
        49,
        [(name, colors[name]) for name in series],
    )
    parts.append("</svg>")
    path.write_text(apply_paper_style("\n".join(parts) + "\n"))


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
        latency_series = {
            PATH_LABEL[path]: [
                medians[bandwidth][path] / 1000 for bandwidth in bandwidths
            ]
            for path in paths
        }
        summary_by = {
            (row["bandwidth_limit"], row["path"]): row for row in summary_rows
        }
        latency_ranges = {
            PATH_LABEL[path]: [
                (
                    float(summary_by[(bandwidth, path)]["p05_latency_ms"]) / 1000,
                    float(summary_by[(bandwidth, path)]["p95_latency_ms"]) / 1000,
                )
                for bandwidth in bandwidths
            ]
            for path in paths
        }
        write_line(
            args.figures_dir / "m2_latency_vs_bandwidth.svg",
            "Latency under client downlink limits",
            bandwidths,
            latency_series,
            {PATH_LABEL[p]: PATH_COLOR[p] for p in paths},
            "Latency (s)",
            latency_ranges,
        )
        speedup_series = {
            PATH_LABEL[path]: [
                medians[bandwidth]["host"] / medians[bandwidth][path]
                for bandwidth in bandwidths
            ]
            for path in ("cpu", "p2p")
        }
        write_line(
            args.figures_dir / "m2_speedup_vs_bandwidth.svg",
            "Speedup relative to Host C++",
            bandwidths,
            speedup_series,
            {PATH_LABEL[p]: PATH_COLOR[p] for p in ("cpu", "p2p")},
            "Speedup (x)",
        )
        (args.figures_dir / "m2_measured_bandwidth.svg").unlink(missing_ok=True)


if __name__ == "__main__":
    main()
