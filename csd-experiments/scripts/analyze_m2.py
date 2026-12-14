#!/usr/bin/env python3
"""Summarize M2 bandwidth sensitivity with diverse, color-consistent figures."""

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
SERIES_COLOR = {
    "Host C++": "#3B6EA8",
    "CPU Script": "#E28E2B",
    "P2P SmartSSD": "#3A9B63",
    "Measured": "#8C6BB1",
    "Configured": "#94A3B8",
}
FONT = "Arial, Helvetica, sans-serif"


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
        candidate = factor * base
        if candidate >= value:
            return candidate
    return 10 * base


def svg_start(width, height, title, subtitle):
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        f'<text x="{width/2}" y="38" text-anchor="middle" font-size="25" '
        f'font-weight="600" font-family="{FONT}" fill="#1F2937">'
        f'{escape(title)}</text>',
        f'<text x="{width/2}" y="64" text-anchor="middle" font-size="14" '
        f'font-family="{FONT}" fill="#5B6573">{escape(subtitle)}</text>',
    ]


def draw_legend(parts, x, y, entries):
    for index, (label, color) in enumerate(entries):
        item_x = x + index * 250
        parts.append(
            f'<rect x="{item_x}" y="{y-13}" width="18" height="14" rx="3" '
            f'fill="{color}"/>'
        )
        parts.append(
            f'<text x="{item_x+26}" y="{y}" font-size="14" font-family="{FONT}" '
            f'fill="#374151">{escape(label)}</text>'
        )


def draw_line_legend(parts, x, y, entries):
    for index, (label, color) in enumerate(entries):
        item_x = x + index * 250
        parts.append(
            f'<line x1="{item_x}" y1="{y-6}" x2="{item_x+22}" y2="{y-6}" '
            f'stroke="{color}" stroke-width="2.4"/>'
        )
        parts.append(
            f'<circle cx="{item_x+11}" cy="{y-6}" r="4" fill="{color}" '
            'stroke="#FFFFFF" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{item_x+30}" y="{y}" font-size="13" '
            f'font-family="{FONT}" fill="#374151">{escape(label)}</text>'
        )


def write_line_svg(path, title, labels, series, y_label, ranges):
    width, height = 1200, 700
    left, right, top, bottom = 100, 55, 105, 145
    plot_width = width - left - right
    plot_height = height - top - bottom
    maximum = nice_max(max(
        [value for values in series.values() for value in values] + [1e-9]
    ))
    parts = svg_start(
        width, height, title,
        "Median lines with 5th-95th percentile whiskers; five repetitions under a shared limit",
    )
    for tick in range(6):
        value = maximum * tick / 5
        y = top + plot_height - plot_height * tick / 5
        parts.append(
            f'<line x1="{left}" y1="{y:.1f}" x2="{width-right}" y2="{y:.1f}" '
            'stroke="#E5E7EB" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{left-13}" y="{y+5:.1f}" text-anchor="end" font-size="13" '
            f'font-family="{FONT}" fill="#4B5563">{value:.2f}</text>'
        )
    x_step = plot_width / max(len(labels) - 1, 1)
    for index, label in enumerate(labels):
        x = left + index * x_step
        parts.append(
            f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" '
            f'y2="{top+plot_height}" stroke="#F1F5F9" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{x:.1f}" y="{top+plot_height+30}" text-anchor="middle" '
            f'font-size="14" font-family="{FONT}" fill="#374151">{escape(label)}</text>'
        )
    for name, values in series.items():
        color = SERIES_COLOR.get(name, "#6B7280")
        points = []
        for index, value in enumerate(values):
            x = left + index * x_step
            y = top + plot_height - plot_height * value / maximum
            points.append((x, y, value))
        for index, (x, _, _) in enumerate(points):
            low, high = ranges[name][index]
            y_low = top + plot_height - plot_height * low / maximum
            y_high = top + plot_height - plot_height * high / maximum
            parts.append(
                f'<line x1="{x:.1f}" y1="{y_low:.1f}" x2="{x:.1f}" '
                f'y2="{y_high:.1f}" stroke="#222222" stroke-width="1.0"/>'
            )
            parts.append(
                f'<line x1="{x-5:.1f}" y1="{y_low:.1f}" x2="{x+5:.1f}" '
                f'y2="{y_low:.1f}" stroke="#222222" stroke-width="1.0"/>'
                f'<line x1="{x-5:.1f}" y1="{y_high:.1f}" x2="{x+5:.1f}" '
                f'y2="{y_high:.1f}" stroke="#222222" stroke-width="1.0"/>'
            )
        parts.append(
            f'<polyline fill="none" stroke="{color}" stroke-width="3.5" '
            f'stroke-linejoin="round" points="'
            f'{" ".join(f"{x:.1f},{y:.1f}" for x, y, _ in points)}"/>'
        )
        for index, (x, y, value) in enumerate(points):
            parts.append(
                f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5.5" fill="{color}" '
                f'stroke="#FFFFFF" stroke-width="1.5">'
                f'<title>{escape(name)}, {escape(labels[index])}: '
                f'{value:.3f} s</title></circle>'
            )
    draw_line_legend(
        parts,
        235,
        height - 52,
        [(name, SERIES_COLOR.get(name, "#6B7280")) for name in series],
    )
    parts.append("</svg>")
    path.write_text("\n".join(parts) + "\n")


def write_grouped_speedup(path, bandwidths, speedups):
    width, height = 1200, 700
    left, right, top, bottom = 95, 50, 110, 135
    plot_width = width - left - right
    plot_height = height - top - bottom
    series = [
        ("CPU Script", speedups["cpu"], SERIES_COLOR["CPU Script"]),
        ("P2P SmartSSD", speedups["p2p"], SERIES_COLOR["P2P SmartSSD"]),
    ]
    maximum = nice_max(max(value for _, values, _ in series for value in values))
    parts = svg_start(
        width, height,
        "Speedup over Host C++ under bandwidth limits",
        "Larger values indicate greater benefit from avoiding full-gallery transfer",
    )
    for tick in range(6):
        value = maximum * tick / 5
        y = top + plot_height - plot_height * tick / 5
        parts.append(
            f'<line x1="{left}" y1="{y:.1f}" x2="{width-right}" y2="{y:.1f}" '
            'stroke="#E5E7EB" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{left-13}" y="{y+5:.1f}" text-anchor="end" font-size="13" '
            f'font-family="{FONT}" fill="#4B5563">{value:.0f}</text>'
        )
    parts.append(
        f'<line x1="{left}" y1="{top+plot_height}" x2="{width-right}" '
        f'y2="{top+plot_height}" stroke="#374151" stroke-width="1.2"/>'
    )
    group_width = plot_width / len(bandwidths)
    bar_width = 52
    gap = 9
    for group_index, bandwidth in enumerate(bandwidths):
        center = left + group_width * (group_index + 0.5)
        total_width = len(series) * bar_width + (len(series) - 1) * gap
        start_x = center - total_width / 2
        for series_index, (name, values, color) in enumerate(series):
            value = values[group_index]
            bar_height = plot_height * value / maximum
            x = start_x + series_index * (bar_width + gap)
            y = top + plot_height - bar_height
            parts.append(
                f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_width}" '
                f'height="{bar_height:.1f}" rx="4" fill="{color}">'
                f'<title>{name}, {bandwidth}: {value:.2f}x</title></rect>'
            )
            parts.append(
                f'<text x="{x+bar_width/2:.1f}" y="{y-8:.1f}" text-anchor="middle" '
                f'font-size="11.5" font-family="{FONT}" fill="#374151">'
                f'{value:.1f}x</text>'
            )
        parts.append(
            f'<text x="{center:.1f}" y="{top+plot_height+31}" text-anchor="middle" '
            f'font-size="14" font-family="{FONT}" fill="#111827">'
            f'{escape(bandwidth)}</text>'
        )
    draw_legend(
        parts,
        330,
        height - 47,
        [(name, color) for name, _, color in series],
    )
    parts.append("</svg>")
    path.write_text("\n".join(parts) + "\n")


def write_bandwidth_dumbbell(path, bandwidths, measured_by_bw):
    width, height = 1200, 680
    left, right, top, bottom = 165, 285, 118, 95
    plot_width = width - left - right
    log_min, log_max = 0.0, math.log10(1200)
    parts = svg_start(
        width, height,
        "Configured versus measured Host downlink bandwidth",
        "Logarithmic scale; 1000 Mbps is bounded by the approximately 1 Gbps physical link",
    )
    for tick in (1, 10, 100, 1000):
        x = left + plot_width * (math.log10(tick) - log_min) / (log_max - log_min)
        parts.append(
            f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" '
            f'y2="{height-bottom}" stroke="#E5E7EB" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{x:.1f}" y="{top-20}" text-anchor="middle" font-size="13" '
            f'font-family="{FONT}" fill="#4B5563">{tick} Mbps</text>'
        )
    row_gap = 62
    for index, bandwidth in enumerate(bandwidths):
        center_y = top + index * row_gap + 25
        measured = measured_by_bw[bandwidth]
        configured = number(bandwidth.replace("Mbps", "")) if bandwidth != "unlimited" else None
        measured_x = left + plot_width * (
            math.log10(max(measured, 1)) - log_min
        ) / (log_max - log_min)
        if configured is not None:
            configured_x = left + plot_width * (
                math.log10(configured) - log_min
            ) / (log_max - log_min)
            parts.append(
                f'<line x1="{configured_x:.1f}" y1="{center_y-7}" '
                f'x2="{measured_x:.1f}" y2="{center_y+7}" '
                'stroke="#94A3B8" stroke-width="2.5"/>'
            )
            parts.append(
                f'<circle cx="{configured_x:.1f}" cy="{center_y-7}" r="6" '
                f'fill="{SERIES_COLOR["Configured"]}" stroke="#FFFFFF" stroke-width="1.5">'
                f'<title>Configured: {configured} Mbps</title></circle>'
            )
        parts.append(
            f'<circle cx="{measured_x:.1f}" cy="{center_y+7}" r="7" '
            f'fill="{SERIES_COLOR["Measured"]}" stroke="#FFFFFF" stroke-width="1.5">'
            f'<title>Measured: {measured:.3f} Mbps</title></circle>'
        )
        parts.append(
            f'<text x="{left-18}" y="{center_y+5}" text-anchor="end" font-size="14" '
            f'font-family="{FONT}" fill="#111827">{escape(bandwidth)}</text>'
        )
        target_text = f"{configured} Mbps" if configured is not None else "unbounded"
        parts.append(
            f'<text x="{width-right+18}" y="{center_y+5}" font-size="13" '
            f'font-family="{FONT}" fill="#374151">{measured:.2f} Mbps / '
            f'{target_text}</text>'
        )
    draw_legend(
        parts,
        250,
        height - 43,
        [
            ("Configured", SERIES_COLOR["Configured"]),
            ("Measured", SERIES_COLOR["Measured"]),
        ],
    )
    parts.append(
        f'<text x="{left+plot_width/2}" y="{height-18}" text-anchor="middle" '
        f'font-size="13" font-family="{FONT}" fill="#6B7280">Downlink bandwidth (Mbps)</text>'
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
    measured_by_bw = {}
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
            if path == "host":
                measured_by_bw[bandwidth] = measured_mbps or 0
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
        speedups = {
            path: [
                medians[bandwidth]["host"] / medians[bandwidth][path]
                for bandwidth in bandwidths
            ]
            for path in ("cpu", "p2p")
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
        write_line_svg(
            args.figures_dir / "m2_latency_vs_bandwidth.svg",
            "Image-retrieval latency under client downlink limits",
            bandwidths,
            latency_series,
            "Seconds",
            latency_ranges,
        )
        write_grouped_speedup(
            args.figures_dir / "m2_speedup_vs_bandwidth.svg",
            bandwidths,
            speedups,
        )
        write_bandwidth_dumbbell(
            args.figures_dir / "m2_measured_bandwidth.svg",
            bandwidths,
            measured_by_bw,
        )
        for figure in args.figures_dir.glob("*.svg"):
            figure.write_text(apply_paper_style(figure.read_text()))


if __name__ == "__main__":
    main()
