#!/usr/bin/env python3
"""Summarize M1 and generate publication-oriented SVG figures."""

import argparse
import csv
import math
import statistics
from collections import defaultdict
from pathlib import Path
from xml.sax.saxutils import escape

from paper_figure_style import apply_paper_style

PATH_LABEL = {
    "host": "Host C++",
    "cpu": "CPU Script",
    "p2p": "P2P SmartSSD",
}
PATH_COLOR = {
    "host": "#3B6EA8",
    "cpu": "#E28E2B",
    "p2p": "#3A9B63",
}
STAGE_COLOR = {
    "download": "#3B6EA8",
    "host_compute": "#E28E2B",
}
METRIC_COLOR = {
    "cpu_dispatch": "#E28E2B",
    "p2p_dispatch": "#3A9B63",
    "p2p_read": "#8C6BB1",
    "p2p_kernel": "#D35D6E",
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


def legend(parts, x, y, entries):
    for index, (label, color) in enumerate(entries):
        item_x = x + index * 230
        parts.append(
            f'<rect x="{item_x}" y="{y-13}" width="18" height="14" rx="3" '
            f'fill="{color}"/>'
        )
        parts.append(
            f'<text x="{item_x+26}" y="{y}" font-size="14" '
            f'font-family="{FONT}" fill="#374151">{escape(label)}</text>'
        )


def write_grouped_latency(path, sizes, labels, medians, ranges):
    width, height = 1180, 720
    left, right, top, bottom = 92, 45, 105, 130
    plot_width = width - left - right
    plot_height = height - top - bottom
    paths = [p for p in ("host", "cpu", "p2p") if p in medians[sizes[0]]]
    maximum = nice_max(max(medians[size][p] / 1000 for size in sizes for p in paths))
    parts = svg_start(
        width,
        height,
        "End-to-end latency of CIFAR-10 image retrieval",
        "Median bars with 5th-95th percentile whiskers; five warm requests; exact Top-5",
    )
    for tick in range(1, 6):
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
    parts.append(
        f'<line x1="{left}" y1="{top+plot_height}" x2="{width-right}" '
        f'y2="{top+plot_height}" stroke="#374151" stroke-width="1.3"/>'
    )
    parts.append(
        f'<text x="24" y="{height/2}" text-anchor="middle" font-size="15" '
        f'font-family="{FONT}" fill="#374151" transform="rotate(-90 24 {height/2})">'
        'Latency (s)</text>'
    )
    group_width = plot_width / len(sizes)
    bar_width = min(58, group_width * 0.22)
    gap = 8
    for size_index, size in enumerate(sizes):
        center = left + group_width * (size_index + 0.5)
        total_width = len(paths) * bar_width + (len(paths) - 1) * gap
        start_x = center - total_width / 2
        for path_index, path_name in enumerate(paths):
            value = medians[size][path_name] / 1000
            bar_height = plot_height * value / maximum
            x = start_x + path_index * (bar_width + gap)
            y = top + plot_height - bar_height
            low, high = ranges[size][path_name]
            y_low = top + plot_height - plot_height * low / maximum
            y_high = top + plot_height - plot_height * high / maximum
            whisker_x = x + bar_width / 2
            parts.append(
                f'<line x1="{whisker_x:.1f}" y1="{y_low:.1f}" '
                f'x2="{whisker_x:.1f}" y2="{y_high:.1f}" '
                'stroke="#222222" stroke-width="1.1"/>'
            )
            parts.append(
                f'<line x1="{whisker_x-6:.1f}" y1="{y_low:.1f}" '
                f'x2="{whisker_x+6:.1f}" y2="{y_low:.1f}" '
                'stroke="#222222" stroke-width="1.1"/>'
                f'<line x1="{whisker_x-6:.1f}" y1="{y_high:.1f}" '
                f'x2="{whisker_x+6:.1f}" y2="{y_high:.1f}" '
                'stroke="#222222" stroke-width="1.1"/>'
            )
            parts.append(
                f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_width:.1f}" '
                f'height="{bar_height:.1f}" rx="4" fill="{PATH_COLOR[path_name]}">'
                f'<title>{escape(PATH_LABEL[path_name])}, {size} MiB: '
                f'{value:.3f} s</title></rect>'
            )
            parts.append(
                f'<text x="{x+bar_width/2:.1f}" y="{y_high-8:.1f}" text-anchor="middle" '
                f'font-size="11.5" font-family="{FONT}" fill="#374151">{value:.2f}</text>'
            )
        parts.append(
            f'<text x="{center:.1f}" y="{top+plot_height+30}" text-anchor="middle" '
            f'font-size="15" font-family="{FONT}" fill="#111827">{size} MiB</text>'
        )
        parts.append(
            f'<text x="{center:.1f}" y="{top+plot_height+49}" text-anchor="middle" '
            f'font-size="12" font-family="{FONT}" fill="#6B7280">'
            f'{int(size * 1024 * 1024 / 4096):,} images</text>'
        )
    legend(
        parts,
        260,
        height - 48,
        [(PATH_LABEL[p], PATH_COLOR[p]) for p in paths],
    )
    parts.append("</svg>")
    path.write_text("\n".join(parts) + "\n")


def write_host_stacked(path, sizes, host):
    width, height = 1160, 590
    left, right, top, bottom = 145, 185, 122, 95
    plot_width = width - left - right
    row_gap = 32
    bar_height = 38
    maximum = nice_max(max(host[size]["download"] + host[size]["compute"] for size in sizes))
    parts = svg_start(
        width,
        height,
        "Host path cost decomposition",
        "Input download and local C++ retrieval are additive stages",
    )
    legend(
        parts,
        640,
        92,
        [
            ("Download", STAGE_COLOR["download"]),
            ("Host retrieval", STAGE_COLOR["host_compute"]),
        ],
    )
    for tick in range(6):
        value = maximum * tick / 5
        x = left + plot_width * tick / 5
        parts.append(
            f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" '
            f'y2="{top + len(sizes) * (bar_height + row_gap)}" '
            'stroke="#E5E7EB" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{x:.1f}" y="{top-16}" text-anchor="middle" font-size="13" '
            f'font-family="{FONT}" fill="#4B5563">{value:.2f}</text>'
        )
    for index, size in enumerate(sizes):
        y = top + index * (bar_height + row_gap)
        download = host[size]["download"]
        compute = host[size]["compute"]
        total = download + compute
        download_width = plot_width * download / maximum
        compute_width = plot_width * compute / maximum
        parts.append(
            f'<text x="{left-14}" y="{y+bar_height/2+5:.1f}" text-anchor="end" '
            f'font-size="15" font-family="{FONT}" fill="#111827">{size} MiB</text>'
        )
        parts.append(
            f'<rect x="{left}" y="{y}" width="{download_width:.1f}" '
            f'height="{bar_height}" fill="{STAGE_COLOR["download"]}">'
            f'<title>Download: {download:.3f} s</title></rect>'
        )
        parts.append(
            f'<rect x="{left+download_width:.1f}" y="{y}" '
            f'width="{compute_width:.1f}" height="{bar_height}" '
            f'fill="{STAGE_COLOR["host_compute"]}">'
            f'<title>Host retrieval: {compute:.3f} s</title></rect>'
        )
        parts.append(
            f'<text x="{left+download_width+compute_width+10:.1f}" '
            f'y="{y+bar_height/2+5:.1f}" font-size="13" font-family="{FONT}" '
            f'fill="#374151">{download:.2f} + {compute:.2f} = '
            f'{total:.2f} s</text>'
        )
    parts.append(
        f'<text x="{left+plot_width/2}" y="{height-30}" text-anchor="middle" '
        f'font-size="15" font-family="{FONT}" fill="#374151">Stage duration (s)</text>'
    )
    parts.append("</svg>")
    path.write_text("\n".join(parts) + "\n")


def write_small_multiples(path, sizes, labels, metrics):
    width, height = 1200, 780
    panel_specs = [
        ("CPU dispatch", "cpu_dispatch", "Sum of chunk dispatch (s)"),
        ("P2P dispatch", "p2p_dispatch", "Sum of chunk dispatch (s)"),
        ("P2P device read", "p2p_read", "Sum of chunk reads (s)"),
        ("P2P kernel", "p2p_kernel", "Sum of chunk kernels (s)"),
    ]
    panels = [
        (70, 112, 500, 245),
        (630, 112, 500, 245),
        (70, 430, 500, 245),
        (630, 430, 500, 245),
    ]
    parts = svg_start(
        width,
        height,
        "Near-storage stage work by gallery size",
        "Each point is a sum over concurrently processed chunks; it is not wall-clock latency",
    )
    for (panel_title, key, y_label), (x, y, w, h) in zip(panel_specs, panels):
        color = METRIC_COLOR[key]
        values = metrics[key]
        maximum = nice_max(max(values))
        parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" '
                     'fill="#FBFCFE" stroke="#E5E7EB"/>')
        parts.append(
            f'<text x="{x+15}" y="{y+25}" font-size="16" font-weight="600" '
            f'font-family="{FONT}" fill="{color}">{escape(panel_title)}</text>'
        )
        parts.append(
            f'<text x="{x+w-15}" y="{y+25}" text-anchor="end" font-size="11.5" '
            f'font-family="{FONT}" fill="#6B7280">chunk-sum</text>'
        )
        px, py = x + 48, y + 45
        pw, ph = w - 72, h - 88
        for tick in range(1, 4):
            value = maximum * tick / 3
            yy = py + ph - ph * tick / 3
            parts.append(
                f'<line x1="{px}" y1="{yy:.1f}" x2="{px+pw}" y2="{yy:.1f}" '
                'stroke="#E5E7EB" stroke-width="1"/>'
            )
            parts.append(
                f'<text x="{px-8}" y="{yy+4:.1f}" text-anchor="end" font-size="10.5" '
                f'font-family="{FONT}" fill="#6B7280">{value:.2f}</text>'
            )
        points = []
        for idx, value in enumerate(values):
            xx = px + pw * idx / max(len(values) - 1, 1)
            yy = py + ph - ph * value / maximum
            points.append((xx, yy, value))
        parts.append(
            f'<polyline fill="none" stroke="{color}" stroke-width="3" '
            f'points="{" ".join(f"{xx:.1f},{yy:.1f}" for xx,yy,_ in points)}"/>'
        )
        for idx, (xx, yy, value) in enumerate(points):
            parts.append(
                f'<circle cx="{xx:.1f}" cy="{yy:.1f}" r="5" fill="{color}">'
                f'<title>{escape(panel_title)}, {sizes[idx]} MiB: {value:.3f} s</title>'
                '</circle>'
            )
            parts.append(
                f'<text x="{xx:.1f}" y="{yy-9:.1f}" text-anchor="middle" '
                f'font-size="10" font-family="{FONT}" fill="#4B5563">{value:.2f}</text>'
            )
            parts.append(
                f'<text x="{xx:.1f}" y="{py+ph+20}" text-anchor="middle" '
                f'font-size="11" font-family="{FONT}" fill="#374151">{sizes[idx]}</text>'
            )
        parts.append(
            f'<text x="{x+w/2}" y="{y+h-8}" text-anchor="middle" font-size="11.5" '
            f'font-family="{FONT}" fill="#6B7280">{escape(y_label)}</text>'
        )
    parts.append(
        f'<text x="{width/2}" y="{height-28}" text-anchor="middle" font-size="12" '
        f'font-family="{FONT}" fill="#6B7280">Gallery size labels on the x-axis are MiB</text>'
    )
    parts.append("</svg>")
    path.write_text("\n".join(parts) + "\n")


def format_bytes(value):
    if value >= 1024 ** 3:
        return f"{value / 1024**3:.1f} GiB"
    if value >= 1024 ** 2:
        return f"{value / 1024**2:.1f} MiB"
    if value >= 1024:
        return f"{value / 1024:.1f} KiB"
    return f"{value:.0f} B"


def write_transfer_log(path, sizes, transfer):
    width, height = 1200, 740
    left, right, top, bottom = 155, 185, 118, 105
    plot_width = width - left - right
    paths = ("host", "cpu", "p2p")
    values = [transfer[size][p] for size in sizes for p in paths]
    log_min, log_max = 0.0, 9.0
    bar_height = 18
    row_gap = 8
    group_gap = 22
    parts = svg_start(
        width,
        height,
        "External data volume per image-retrieval request",
        "Horizontal logarithmic axis; Top-K responses remain visible near the byte scale",
    )
    tick_bytes = [1, 100, 10_000, 1_000_000, 100_000_000, 1_000_000_000]
    for tick in tick_bytes:
        x = left + plot_width * (math.log10(tick) - log_min) / (log_max - log_min)
        parts.append(
            f'<line x1="{x:.1f}" y1="{top-12}" x2="{x:.1f}" '
            f'y2="{height-bottom}" stroke="#E5E7EB" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{x:.1f}" y="{top-22}" text-anchor="middle" font-size="12" '
            f'font-family="{FONT}" fill="#4B5563">{format_bytes(tick)}</text>'
        )
    y = top + 8
    group_centers = {}
    for size in sizes:
        group_start = y
        for path_name in paths:
            value = max(transfer[size][path_name], 1)
            x_end = left + plot_width * (
                math.log10(value) - log_min
            ) / (log_max - log_min)
            parts.append(
                f'<rect x="{left}" y="{y}" width="{x_end-left:.1f}" '
                f'height="{bar_height}" rx="4" fill="{PATH_COLOR[path_name]}">'
                f'<title>{escape(PATH_LABEL[path_name])}, {size} MiB: '
                f'{format_bytes(transfer[size][path_name])}</title></rect>'
            )
            parts.append(
                f'<text x="{x_end+8:.1f}" y="{y+13:.1f}" font-size="11.5" '
                f'font-family="{FONT}" fill="#374151">'
                f'{format_bytes(transfer[size][path_name])}</text>'
            )
            y += bar_height + row_gap
        group_centers[size] = (group_start + y - row_gap) / 2
        y += group_gap
    for size, center in group_centers.items():
        parts.append(
            f'<text x="{left-22}" y="{center+5:.1f}" text-anchor="end" '
            f'font-size="14" font-weight="600" font-family="{FONT}" '
            f'fill="#111827">{size} MiB</text>'
        )
    legend(
        parts,
        300,
        height - 42,
        [(PATH_LABEL[p], PATH_COLOR[p]) for p in paths],
    )
    parts.append(
        f'<text x="{width/2}" y="{height-12}" text-anchor="middle" font-size="12" '
        f'font-family="{FONT}" fill="#6B7280">Values below 1 KiB are exact Top-K response bytes</text>'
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
        groups[(int(row["size_mib"]), row["path"])].append(row)

    medians = defaultdict(dict)
    summary_rows = []
    for (size, path), group_rows in sorted(groups.items()):
        latencies = [number(row["latency_ms"]) for row in group_rows]
        latencies = [value for value in latencies if value is not None]
        median_latency = statistics.median(latencies)
        medians[size][path] = median_latency
        mean = statistics.mean(latencies)
        cv = statistics.pstdev(latencies) / mean * 100 if len(latencies) > 1 and mean else 0
        returned = median_metric(group_rows, "returned_bytes")
        summary_rows.append({
            "size_mib": size,
            "benchmark": group_rows[0].get("benchmark", ""),
            "operator": group_rows[0].get("operator", ""),
            "record_count": median_metric(group_rows, "record_count"),
            "topk": median_metric(group_rows, "topk"),
            "path": path,
            "runs": len(group_rows),
            "passes": sum(row["status"] == "PASS" for row in group_rows),
            "median_latency_ms": f"{median_latency:.3f}",
            "p05_latency_ms": f"{percentile(latencies, 0.05):.3f}",
            "p95_latency_ms": f"{percentile(latencies, 0.95):.3f}",
            "latency_cv_percent": f"{cv:.3f}",
            "throughput_mib_s": f"{size / (median_latency / 1000):.3f}",
            "median_download_ms": median_metric(group_rows, "download_ms"),
            "median_host_compute_ms": median_metric(group_rows, "compute_ms"),
            "median_dispatch_ms_sum_chunks": median_metric(group_rows, "dispatch_ms"),
            "median_device_read_ms_sum_chunks": median_metric(group_rows, "read_ms"),
            "median_kernel_ms_sum_chunks": median_metric(group_rows, "kernel_ms"),
            "median_chunk_count": median_metric(group_rows, "chunk_count"),
            "median_returned_bytes": returned,
            "input_output_ratio": (
                f"{size * 1024 * 1024 / returned:.1f}" if returned else ""
            ),
            "median_direct_hits": median_metric(group_rows, "direct_hits"),
            "median_cache_hits": median_metric(group_rows, "cache_hits"),
        })
    for row in summary_rows:
        host = medians[int(row["size_mib"])].get("host")
        row["speedup_vs_host"] = (
            f"{host / float(row['median_latency_ms']):.3f}" if host else "1.000"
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
        labels = [f"{size} MiB" for size in sizes]

        def selected(path_name, size):
            return next(
                row for row in summary_rows
                if int(row["size_mib"]) == size and row["path"] == path_name
            )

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
        metrics = {
            "cpu_dispatch": [
                float(selected("cpu", size)["median_dispatch_ms_sum_chunks"]) / 1000
                for size in sizes
            ],
            "p2p_dispatch": [
                float(selected("p2p", size)["median_dispatch_ms_sum_chunks"]) / 1000
                for size in sizes
            ],
            "p2p_read": [
                float(selected("p2p", size)["median_device_read_ms_sum_chunks"]) / 1000
                for size in sizes
            ],
            "p2p_kernel": [
                float(selected("p2p", size)["median_kernel_ms_sum_chunks"]) / 1000
                for size in sizes
            ],
        }

        latency_ranges = {
            size: {
                path_name: (
                    float(selected(path_name, size)["p05_latency_ms"]) / 1000,
                    float(selected(path_name, size)["p95_latency_ms"]) / 1000,
                )
                for path_name in ("host", "cpu", "p2p")
            }
            for size in sizes
        }
        write_grouped_latency(
            args.figures_dir / "m1_end_to_end_latency.svg",
            sizes, labels, medians, latency_ranges,
        )
        write_host_stacked(
            args.figures_dir / "m1_host_stage_breakdown.svg", sizes, host,
        )
        write_small_multiples(
            args.figures_dir / "m1_near_storage_stage_metrics.svg",
            sizes, labels, metrics,
        )
        write_transfer_log(
            args.figures_dir / "m1_transfer_volume.svg", sizes, transfer,
        )
        (args.figures_dir / "m1_stage_breakdown.svg").unlink(missing_ok=True)
        for figure in args.figures_dir.glob("*.svg"):
            figure.write_text(apply_paper_style(figure.read_text()))


if __name__ == "__main__":
    main()
