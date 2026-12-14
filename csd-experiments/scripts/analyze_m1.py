#!/usr/bin/env python3
"""Summarize M1 and generate simple publication-ready SVG figures."""

import argparse
import csv
import math
import statistics
from collections import defaultdict
from pathlib import Path
from xml.sax.saxutils import escape

from paper_figure_style import apply_paper_style


PATH_LABEL = {"host": "Host C++", "cpu": "CPU Script", "p2p": "P2P SmartSSD"}
PATH_COLOR = {"host": "#4477AA", "cpu": "#EE7733", "p2p": "#228833"}
STAGE_COLOR = {"download": "#4477AA", "compute": "#EE7733"}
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


def legend(parts, x, y, entries):
    for index, (label, color) in enumerate(entries):
        item_x = x + index * 185
        parts.append(
            f'<rect x="{item_x}" y="{y-11}" width="15" height="12" '
            f'fill="{color}"/>'
        )
        parts.append(
            f'<text x="{item_x+21}" y="{y}" font-size="10.5" '
            f'font-family="{FONT}" fill="#222222">{escape(label)}</text>'
        )


def format_bytes(value):
    if value >= 1024 ** 3:
        return f"{value / 1024**3:.1f} GiB"
    if value >= 1024 ** 2:
        return f"{value / 1024**2:.1f} MiB"
    if value >= 1024:
        return f"{value / 1024:.1f} KiB"
    return f"{value:.0f} B"


def write_grouped_latency(path, sizes, medians, ranges):
    width, height = 1100, 650
    left, right, top, bottom = 82, 30, 75, 92
    plot_width = width - left - right
    plot_height = height - top - bottom
    paths = ("host", "cpu", "p2p")
    maximum = nice_max(max(medians[size][p] / 1000 for size in sizes for p in paths))
    parts = svg_start(width, height, "End-to-end image-retrieval latency")
    for tick in range(6):
        value = maximum * tick / 5
        y = top + plot_height - plot_height * tick / 5
        parts.append(
            f'<line x1="{left}" y1="{y:.1f}" x2="{width-right}" y2="{y:.1f}" '
            'stroke="#E5E7EB" stroke-width="0.9"/>'
        )
        parts.append(
            f'<text x="{left-10}" y="{y+4:.1f}" text-anchor="end" font-size="10" '
            f'font-family="{FONT}" fill="#333333">{value:.1f}</text>'
        )
    parts.append(
        f'<line x1="{left}" y1="{top+plot_height}" x2="{width-right}" '
        f'y2="{top+plot_height}" stroke="#222222" stroke-width="1.1"/>'
    )
    parts.append(
        f'<text x="23" y="{height/2}" text-anchor="middle" font-size="11" '
        f'font-family="{FONT}" fill="#222222" transform="rotate(-90 23 {height/2})">'
        'Latency (s)</text>'
    )
    group_width = plot_width / len(sizes)
    bar_width = 50
    gap = 7
    for group_index, size in enumerate(sizes):
        center = left + group_width * (group_index + 0.5)
        total_width = len(paths) * bar_width + (len(paths) - 1) * gap
        start_x = center - total_width / 2
        for path_index, path_name in enumerate(paths):
            value = medians[size][path_name] / 1000
            low, high = ranges[size][path_name]
            bar_height = plot_height * value / maximum
            x = start_x + path_index * (bar_width + gap)
            y = top + plot_height - bar_height
            y_low = top + plot_height - plot_height * low / maximum
            y_high = top + plot_height - plot_height * high / maximum
            whisker_x = x + bar_width / 2
            parts.append(
                f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_width}" '
                f'height="{bar_height:.1f}" fill="{PATH_COLOR[path_name]}">'
                f'<title>{PATH_LABEL[path_name]}, {size} MiB: {value:.3f} s</title>'
                '</rect>'
            )
            parts.append(
                f'<line x1="{whisker_x:.1f}" y1="{y_low:.1f}" '
                f'x2="{whisker_x:.1f}" y2="{y_high:.1f}" '
                'stroke="#222222" stroke-width="1"/>'
                f'<line x1="{whisker_x-5:.1f}" y1="{y_low:.1f}" '
                f'x2="{whisker_x+5:.1f}" y2="{y_low:.1f}" '
                'stroke="#222222" stroke-width="1"/>'
                f'<line x1="{whisker_x-5:.1f}" y1="{y_high:.1f}" '
                f'x2="{whisker_x+5:.1f}" y2="{y_high:.1f}" '
                'stroke="#222222" stroke-width="1"/>'
            )
            parts.append(
                f'<text x="{whisker_x:.1f}" y="{y_high-6:.1f}" text-anchor="middle" '
                f'font-size="9.5" font-family="{FONT}" fill="#222222">{value:.2f}</text>'
            )
        parts.append(
            f'<text x="{center:.1f}" y="{top+plot_height+27}" text-anchor="middle" '
            f'font-size="11" font-family="{FONT}" fill="#111111">{size} MiB</text>'
        )
        parts.append(
            f'<text x="{center:.1f}" y="{top+plot_height+45}" text-anchor="middle" '
            f'font-size="9.5" font-family="{FONT}" fill="#555555">'
            f'{int(size * 1024 * 1024 / 4096):,} images</text>'
        )
    legend(parts, width - 515, 48, [(PATH_LABEL[p], PATH_COLOR[p]) for p in paths])
    parts.append("</svg>")
    path.write_text(apply_paper_style("\n".join(parts) + "\n"))


def write_host_stacked(path, sizes, host):
    width, height = 1040, 620
    left, right, top, bottom = 82, 30, 75, 82
    plot_width = width - left - right
    plot_height = height - top - bottom
    maximum = nice_max(max(host[size]["download"] + host[size]["compute"] for size in sizes))
    parts = svg_start(width, height, "Host image-retrieval cost breakdown")
    for tick in range(6):
        value = maximum * tick / 5
        y = top + plot_height - plot_height * tick / 5
        parts.append(
            f'<line x1="{left}" y1="{y:.1f}" x2="{width-right}" y2="{y:.1f}" '
            'stroke="#E5E7EB" stroke-width="0.9"/>'
        )
        parts.append(
            f'<text x="{left-10}" y="{y+4:.1f}" text-anchor="end" font-size="10" '
            f'font-family="{FONT}" fill="#333333">{value:.1f}</text>'
        )
    parts.append(
        f'<line x1="{left}" y1="{top+plot_height}" x2="{width-right}" '
        f'y2="{top+plot_height}" stroke="#222222" stroke-width="1.1"/>'
    )
    parts.append(
        f'<text x="23" y="{height/2}" text-anchor="middle" font-size="11" '
        f'font-family="{FONT}" fill="#222222" transform="rotate(-90 23 {height/2})">'
        'Time (s)</text>'
    )
    group_width = plot_width / len(sizes)
    bar_width = 76
    for index, size in enumerate(sizes):
        center = left + group_width * (index + 0.5)
        x = center - bar_width / 2
        download = host[size]["download"]
        compute = host[size]["compute"]
        total = download + compute
        download_height = plot_height * download / maximum
        compute_height = plot_height * compute / maximum
        y_download = top + plot_height - download_height
        y_compute = y_download - compute_height
        parts.append(
            f'<rect x="{x:.1f}" y="{y_download:.1f}" width="{bar_width}" '
            f'height="{download_height:.1f}" fill="{STAGE_COLOR["download"]}">'
            f'<title>Download: {download:.3f} s</title></rect>'
        )
        parts.append(
            f'<rect x="{x:.1f}" y="{y_compute:.1f}" width="{bar_width}" '
            f'height="{compute_height:.1f}" fill="{STAGE_COLOR["compute"]}">'
            f'<title>Host retrieval: {compute:.3f} s</title></rect>'
        )
        parts.append(
            f'<text x="{center:.1f}" y="{y_compute-7:.1f}" text-anchor="middle" '
            f'font-size="10" font-family="{FONT}" fill="#222222">{total:.2f} s</text>'
        )
        parts.append(
            f'<text x="{center:.1f}" y="{top+plot_height+28}" text-anchor="middle" '
            f'font-size="11" font-family="{FONT}" fill="#111111">{size} MiB</text>'
        )
    legend(
        parts,
        width - 350,
        48,
        [("Download", STAGE_COLOR["download"]), ("Host retrieval", STAGE_COLOR["compute"])],
    )
    parts.append("</svg>")
    path.write_text(apply_paper_style("\n".join(parts) + "\n"))


def write_transfer_grouped(path, sizes, transfer):
    width, height = 1100, 650
    left, right, top, bottom = 92, 30, 75, 82
    plot_width = width - left - right
    plot_height = height - top - bottom
    paths = ("host", "cpu", "p2p")
    log_min, log_max = 0.0, 9.0
    parts = svg_start(width, height, "External data volume per request")
    ticks = [1, 100, 10_000, 1_000_000, 100_000_000, 1_000_000_000]
    for value in ticks:
        y = top + plot_height - plot_height * (
            math.log10(value) - log_min
        ) / (log_max - log_min)
        parts.append(
            f'<line x1="{left}" y1="{y:.1f}" x2="{width-right}" y2="{y:.1f}" '
            'stroke="#E5E7EB" stroke-width="0.9"/>'
        )
        parts.append(
            f'<text x="{left-10}" y="{y+4:.1f}" text-anchor="end" font-size="10" '
            f'font-family="{FONT}" fill="#333333">{format_bytes(value)}</text>'
        )
    parts.append(
        f'<line x1="{left}" y1="{top+plot_height}" x2="{width-right}" '
        f'y2="{top+plot_height}" stroke="#222222" stroke-width="1.1"/>'
    )
    parts.append(
        f'<text x="23" y="{height/2}" text-anchor="middle" font-size="11" '
        f'font-family="{FONT}" fill="#222222" transform="rotate(-90 23 {height/2})">'
        'External bytes (log scale)</text>'
    )
    group_width = plot_width / len(sizes)
    bar_width = 50
    gap = 7
    for group_index, size in enumerate(sizes):
        center = left + group_width * (group_index + 0.5)
        total_width = len(paths) * bar_width + (len(paths) - 1) * gap
        start_x = center - total_width / 2
        for path_index, path_name in enumerate(paths):
            value = max(transfer[size][path_name], 1)
            x = start_x + path_index * (bar_width + gap)
            top_y = top + plot_height - plot_height * (
                math.log10(value) - log_min
            ) / (log_max - log_min)
            bar_height = top + plot_height - top_y
            parts.append(
                f'<rect x="{x:.1f}" y="{top_y:.1f}" width="{bar_width}" '
                f'height="{bar_height:.1f}" fill="{PATH_COLOR[path_name]}">'
                f'<title>{PATH_LABEL[path_name]}, {size} MiB: '
                f'{format_bytes(transfer[size][path_name])}</title></rect>'
            )
            parts.append(
                f'<text x="{x+bar_width/2:.1f}" y="{top_y-6:.1f}" '
                f'text-anchor="middle" font-size="9" font-family="{FONT}" '
                f'fill="#222222">{format_bytes(transfer[size][path_name])}</text>'
            )
        parts.append(
            f'<text x="{center:.1f}" y="{top+plot_height+27}" text-anchor="middle" '
            f'font-size="11" font-family="{FONT}" fill="#111111">{size} MiB</text>'
        )
    legend(parts, width - 510, 48, [(PATH_LABEL[p], PATH_COLOR[p]) for p in paths])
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
        groups[(int(row["size_mib"]), row["path"])].append(row)

    medians = defaultdict(dict)
    summary_rows = []
    for (size, path), group in sorted(groups.items()):
        latencies = [number(row["latency_ms"]) for row in group]
        latencies = [value for value in latencies if value is not None]
        median_latency = statistics.median(latencies)
        medians[size][path] = median_latency
        mean = statistics.mean(latencies)
        cv = statistics.pstdev(latencies) / mean * 100 if mean else 0
        returned = median_metric(group, "returned_bytes")
        summary_rows.append({
            "size_mib": size,
            "benchmark": group[0].get("benchmark", ""),
            "operator": group[0].get("operator", ""),
            "record_count": median_metric(group, "record_count"),
            "topk": median_metric(group, "topk"),
            "path": path,
            "runs": len(group),
            "passes": sum(row["status"] == "PASS" for row in group),
            "median_latency_ms": f"{median_latency:.3f}",
            "p05_latency_ms": f"{percentile(latencies, 0.05):.3f}",
            "p95_latency_ms": f"{percentile(latencies, 0.95):.3f}",
            "latency_cv_percent": f"{cv:.3f}",
            "throughput_mib_s": f"{size / (median_latency / 1000):.3f}",
            "median_download_ms": median_metric(group, "download_ms"),
            "median_host_compute_ms": median_metric(group, "compute_ms"),
            "median_dispatch_ms_sum_chunks": median_metric(group, "dispatch_ms"),
            "median_device_read_ms_sum_chunks": median_metric(group, "read_ms"),
            "median_kernel_ms_sum_chunks": median_metric(group, "kernel_ms"),
            "median_chunk_count": median_metric(group, "chunk_count"),
            "median_returned_bytes": returned,
            "input_output_ratio": (
                f"{size * 1024 * 1024 / returned:.1f}" if returned else ""
            ),
            "median_direct_hits": median_metric(group, "direct_hits"),
            "median_cache_hits": median_metric(group, "cache_hits"),
        })
    for row in summary_rows:
        host = medians[int(row["size_mib"])].get("host")
        row["speedup_vs_host"] = (
            f"{host / float(row['median_latency_ms']):.3f}" if host else ""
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
        sizes = sorted({int(row["size_mib"]) for row in rows})

        def selected(path_name, size):
            return next(
                row for row in summary_rows
                if int(row["size_mib"]) == size and row["path"] == path_name
            )

        ranges = {
            size: {
                path_name: (
                    float(selected(path_name, size)["p05_latency_ms"]) / 1000,
                    float(selected(path_name, size)["p95_latency_ms"]) / 1000,
                )
                for path_name in ("host", "cpu", "p2p")
            }
            for size in sizes
        }
        host = {
            size: {
                "download": float(selected("host", size)["median_download_ms"]) / 1000,
                "compute": float(selected("host", size)["median_host_compute_ms"]) / 1000,
            }
            for size in sizes
        }
        transfer = {
            size: {
                "host": size * 1024 * 1024
                + float(selected("host", size)["median_returned_bytes"]),
                "cpu": float(selected("cpu", size)["median_returned_bytes"]),
                "p2p": float(selected("p2p", size)["median_returned_bytes"]),
            }
            for size in sizes
        }
        write_grouped_latency(
            args.figures_dir / "m1_end_to_end_latency.svg", sizes, medians, ranges,
        )
        write_host_stacked(
            args.figures_dir / "m1_host_stage_breakdown.svg", sizes, host,
        )
        write_transfer_grouped(
            args.figures_dir / "m1_transfer_volume.svg", sizes, transfer,
        )
        (args.figures_dir / "m1_near_storage_stage_metrics.svg").unlink(missing_ok=True)
        (args.figures_dir / "m1_stage_breakdown.svg").unlink(missing_ok=True)


if __name__ == "__main__":
    main()
