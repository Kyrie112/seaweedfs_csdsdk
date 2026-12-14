#!/usr/bin/env python3
"""Summarize M3 CPU-pressure results and generate a simple latency figure."""

import argparse
import csv
import math
import statistics
from collections import defaultdict
from pathlib import Path
from xml.sax.saxutils import escape


LEVEL_ORDER = {"unlimited": 0, "2core": 1, "1core": 2, "1core+burn": 3}
LEVEL_LABEL = {
    "unlimited": "Unlimited",
    "2core": "2 Core",
    "1core": "1 Core",
    "1core+burn": "1 Core + Burn",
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


def write_latency(path, levels, medians, ranges, paths):
    width, height = 1100, 650
    left, right, top, bottom = 82, 30, 75, 92
    plot_width = width - left - right
    plot_height = height - top - bottom
    maximum = nice_max(max(
        medians[level][path] / 1000 for level in levels for path in paths
    ))
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        f'<text x="{width/2}" y="31" text-anchor="middle" font-weight="bold" '
        f'font-size="18" font-family="{FONT}" fill="#111111">'
        'Image-retrieval latency under CPU constraints</text>',
    ]
    for tick in range(6):
        value = maximum * tick / 5
        y = top + plot_height - plot_height * tick / 5
        parts.append(
            f'<line x1="{left}" y1="{y:.1f}" x2="{width-right}" y2="{y:.1f}" '
            'stroke="#D8D8D8" stroke-width="0.9"/>'
            f'<text x="{left-10}" y="{y+4:.1f}" text-anchor="end" font-size="10" '
            f'font-family="{FONT}" fill="#333333">{value:.1f}</text>'
        )
    parts.append(
        f'<line x1="{left}" y1="{top+plot_height}" x2="{width-right}" '
        f'y2="{top+plot_height}" stroke="#222222" stroke-width="1.1"/>'
        f'<text x="23" y="{height/2}" text-anchor="middle" font-size="11" '
        f'font-family="{FONT}" fill="#222222" transform="rotate(-90 23 {height/2})">'
        'Latency (s)</text>'
    )
    group_width = plot_width / len(levels)
    bar_width = 50
    gap = 7
    for group_index, level in enumerate(levels):
        center = left + group_width * (group_index + 0.5)
        total_width = len(paths) * bar_width + (len(paths) - 1) * gap
        start_x = center - total_width / 2
        for path_index, path_name in enumerate(paths):
            value = medians[level][path_name] / 1000
            low, high = ranges[level][path_name]
            bar_height = plot_height * value / maximum
            x = start_x + path_index * (bar_width + gap)
            y = top + plot_height - bar_height
            y_low = top + plot_height - plot_height * low / maximum
            y_high = top + plot_height - plot_height * high / maximum
            whisker_x = x + bar_width / 2
            parts.append(
                f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_width}" '
                f'height="{bar_height:.1f}" fill="{PATH_COLOR[path_name]}">'
                f'<title>{PATH_LABEL[path_name]}, {LEVEL_LABEL[level]}: '
                f'{value:.3f} s</title></rect>'
                f'<line x1="{whisker_x:.1f}" y1="{y_low:.1f}" '
                f'x2="{whisker_x:.1f}" y2="{y_high:.1f}" '
                'stroke="#222222" stroke-width="1"/>'
                f'<line x1="{whisker_x-5:.1f}" y1="{y_low:.1f}" '
                f'x2="{whisker_x+5:.1f}" y2="{y_low:.1f}" '
                'stroke="#222222" stroke-width="1"/>'
                f'<line x1="{whisker_x-5:.1f}" y1="{y_high:.1f}" '
                f'x2="{whisker_x+5:.1f}" y2="{y_high:.1f}" '
                'stroke="#222222" stroke-width="1"/>'
                f'<text x="{whisker_x:.1f}" y="{y_high-6:.1f}" '
                f'text-anchor="middle" font-size="9.5" font-family="{FONT}" '
                f'fill="#222222">{value:.2f}</text>'
            )
        parts.append(
            f'<text x="{center:.1f}" y="{top+plot_height+28}" '
            f'text-anchor="middle" font-size="10.5" font-family="{FONT}" '
            f'fill="#111111">{escape(LEVEL_LABEL[level])}</text>'
        )
    legend_x = width - 510
    for index, path_name in enumerate(paths):
        x = legend_x + index * 175
        parts.append(
            f'<rect x="{x}" y="607" width="15" height="12" '
            f'fill="{PATH_COLOR[path_name]}"/>'
            f'<text x="{x+21}" y="619" font-size="10.5" font-family="{FONT}" '
            f'fill="#222222">{PATH_LABEL[path_name]}</text>'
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
        groups[(row["cpu_config"], row["path"])].append(row)

    levels = sorted(
        {row["cpu_config"] for row in rows},
        key=lambda value: LEVEL_ORDER.get(value, 99),
    )
    paths = [path for path in ("host", "cpu", "p2p") if any(r["path"] == path for r in rows)]
    medians = defaultdict(dict)
    summary_rows = []
    for level in levels:
        for path in paths:
            group = groups[(level, path)]
            latencies = [number(row["latency_ms"]) for row in group]
            latencies = [value for value in latencies if value is not None]
            median_latency = statistics.median(latencies)
            medians[level][path] = median_latency
            mean = statistics.mean(latencies)
            cv = statistics.pstdev(latencies) / mean * 100 if mean else 0
            summary_rows.append({
                "cpu_config": level,
                "cpu_affinity": group[0]["cpu_affinity"],
                "burner_count": group[0]["burner_count"],
                "node_loadavg": group[0]["node_loadavg"],
                "path": path,
                "runs": len(group),
                "passes": sum(row["status"] == "PASS" for row in group),
                "median_latency_ms": f"{median_latency:.3f}",
                "p05_latency_ms": f"{percentile(latencies, 0.05):.3f}",
                "p95_latency_ms": f"{percentile(latencies, 0.95):.3f}",
                "latency_cv_percent": f"{cv:.3f}",
                "median_download_ms": median_metric(group, "download_ms"),
                "median_host_compute_ms": median_metric(group, "compute_ms"),
                "median_client_cpu_ms": median_metric(group, "client_cpu_ms"),
                "median_dispatch_ms_sum_chunks": median_metric(group, "dispatch_ms"),
                "median_device_read_ms_sum_chunks": median_metric(group, "read_ms"),
                "median_kernel_ms_sum_chunks": median_metric(group, "kernel_ms"),
                "median_returned_bytes": median_metric(group, "returned_bytes"),
                "median_chunk_count": median_metric(group, "chunk_count"),
                "median_direct_hits": median_metric(group, "direct_hits"),
                "median_cache_hits": median_metric(group, "cache_hits"),
            })
    for row in summary_rows:
        level = row["cpu_config"]
        host = medians[level].get("host")
        latency = float(row["median_latency_ms"])
        row["speedup_vs_host"] = f"{host / latency:.3f}" if host else ""
        row["degradation_vs_unlimited"] = (
            f"{latency / medians['unlimited'][row['path']]:.3f}"
            if row["path"] in medians["unlimited"] else ""
        )

    args.summary.parent.mkdir(parents=True, exist_ok=True)
    with args.summary.open("w", newline="") as output:
        writer = csv.DictWriter(
            output, fieldnames=summary_rows[0].keys(), lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(summary_rows)

    config_rows = []
    for level in levels:
        sample = groups[(level, paths[0])][0]
        config_rows.append({
            "cpu_config": level,
            "cpu_affinity": sample["cpu_affinity"],
            "role_affinity": sample["role_affinity"],
            "burner_count": sample["burner_count"],
            "node_loadavg": sample["node_loadavg"],
        })
    with (args.summary.parent / "cpu-config.csv").open("w", newline="") as output:
        writer = csv.DictWriter(
            output, fieldnames=config_rows[0].keys(), lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(config_rows)

    if args.figures_dir:
        args.figures_dir.mkdir(parents=True, exist_ok=True)
        ranges = {
            level: {
                path: (
                    float(next(
                        row for row in summary_rows
                        if row["cpu_config"] == level and row["path"] == path
                    )["p05_latency_ms"]) / 1000,
                    float(next(
                        row for row in summary_rows
                        if row["cpu_config"] == level and row["path"] == path
                    )["p95_latency_ms"]) / 1000,
                )
                for path in paths
            }
            for level in levels
        }
        write_latency(
            args.figures_dir / "m3_latency_vs_cpu.svg",
            levels,
            medians,
            ranges,
            paths,
        )


if __name__ == "__main__":
    main()
