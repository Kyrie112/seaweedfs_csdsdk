#!/usr/bin/env python3
"""Summarize M1 CSV output and generate dependency-free SVG figures."""

import argparse
import csv
import math
import statistics
from collections import defaultdict
from pathlib import Path
from xml.sax.saxutils import escape


PATH_LABEL = {"host": "Host C++", "cpu": "CPU Script", "p2p": "P2P Near-Storage"}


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


def write_svg(path, title, labels, series, y_label, log_scale=False):
    width, height = 1200, 680
    left, right, top, bottom = 95, 35, 70, 150
    plot_width = width - left - right
    plot_height = height - top - bottom
    maximum_raw = max(
        (
            sum(stage[1] for item in values for stage in item[1])
            for values in series.values()
        ),
        default=1,
    )
    maximum_raw = max(maximum_raw, 1)
    scale = (lambda value: math.log10(value + 1)) if log_scale else (lambda value: value)
    maximum = scale(maximum_raw)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="white"/>',
        f'<text x="{width/2}" y="34" text-anchor="middle" font-size="24" '
        f'font-family="sans-serif">{escape(title)}</text>',
        f'<text x="22" y="{height/2}" text-anchor="middle" font-size="16" '
        f'font-family="sans-serif" transform="rotate(-90 22 {height/2})">'
        f'{escape(y_label)}</text>',
    ]
    for tick in range(6):
        scaled_value = maximum * tick / 5
        value = (10 ** scaled_value - 1) if log_scale else scaled_value
        y = top + plot_height - plot_height * tick / 5
        parts.append(
            f'<line x1="{left}" y1="{y:.1f}" x2="{width-right}" y2="{y:.1f}" '
            'stroke="#dddddd" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{left-12}" y="{y+5:.1f}" text-anchor="end" '
            f'font-size="13" font-family="sans-serif">{value:.2g}</text>'
        )
    group_width = plot_width / max(len(labels), 1)
    bar_width = min(48, group_width / (len(series) + 1))
    palette = ["#4c78a8", "#f58518", "#54a24b", "#b279a2"]
    for label_index, label in enumerate(labels):
        center = left + group_width * (label_index + 0.5)
        for series_index, (name, all_values) in enumerate(series.items()):
            x = center + (series_index - (len(series) - 1) / 2) * bar_width
            cursor = top + plot_height
            for stage_index, (stage_name, value) in enumerate(
                all_values[label_index][1]
            ):
                segment = plot_height * scale(value) / maximum
                cursor -= segment
                parts.append(
                    f'<rect x="{x-bar_width/2:.1f}" y="{cursor:.1f}" '
                    f'width="{bar_width:.1f}" height="{segment:.1f}" '
                    f'fill="{palette[stage_index % len(palette)]}">'
                    f'<title>{escape(name)} {escape(stage_name)}: {value:.2f}</title>'
                    '</rect>'
                )
        parts.append(
            f'<text x="{center:.1f}" y="{top+plot_height+28}" text-anchor="middle" '
            f'font-size="15" font-family="sans-serif">{escape(label)}</text>'
        )
    legend_x = 120
    legend_y = height - 55
    stage_names = []
    for values in series.values():
        for _, stages in values:
            for stage_name, _ in stages:
                if stage_name not in stage_names:
                    stage_names.append(stage_name)
    for index, name in enumerate(stage_names):
        x = legend_x + (index % 3) * 300
        y = legend_y + (index // 3) * 26
        parts.append(
            f'<rect x="{x}" y="{y-12}" width="18" height="14" '
            f'fill="{palette[index % len(palette)]}"/>'
        )
        parts.append(
            f'<text x="{x+25}" y="{y}" font-size="14" '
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
        latency_series = {}
        transfer_series = {}
        for path in ("host", "cpu", "p2p"):
            if not any(row["path"] == path for row in rows):
                continue
            latency_values = []
            transfer_values = []
            for size in sizes:
                selected = next(
                    row for row in summary_rows
                    if int(row["size_mib"]) == size and row["path"] == path
                )
                latency = float(selected["median_latency_ms"]) / 1000
                latency_values.append((labels[sizes.index(size)], [(PATH_LABEL[path], latency)]))
                returned_mib = float(selected["median_returned_bytes"] or 0) / 1024 / 1024
                external_mib = size + returned_mib if path == "host" else returned_mib
                transfer_values.append((
                    labels[sizes.index(size)],
                    [("External bytes", external_mib)],
                ))
            latency_series[PATH_LABEL[path]] = latency_values
            transfer_series[PATH_LABEL[path]] = transfer_values

        def selected(path, size):
            return next(
                row for row in summary_rows
                if int(row["size_mib"]) == size and row["path"] == path
            )

        def series_for(path, field):
            return [
                (
                    label,
                    [(
                        f"{PATH_LABEL[path]} {field.replace('_', ' ')}",
                        float(selected(path, size)[field] or 0) / 1000,
                    )],
                )
                for size, label in zip(sizes, labels)
            ]

        # Host download and compute are additive. Near-storage header values are
        # sums over concurrently processed chunks; dispatch also encloses the
        # device call, so these metrics must be shown separately, not stacked.
        host_stage_series = {
            "Download": series_for("host", "median_download_ms"),
            "Host compute": series_for("host", "median_host_compute_ms"),
        }
        near_stage_series = {
            "CPU dispatch": series_for("cpu", "median_dispatch_ms_sum_chunks"),
            "P2P dispatch": series_for("p2p", "median_dispatch_ms_sum_chunks"),
            "P2P device read": series_for("p2p", "median_device_read_ms_sum_chunks"),
            "P2P kernel": series_for("p2p", "median_kernel_ms_sum_chunks"),
        }
        write_svg(
            args.figures_dir / "m1_end_to_end_latency.svg",
            "M1 CIFAR-10 image retrieval end-to-end latency",
            labels,
            latency_series,
            "Seconds",
        )
        write_svg(
            args.figures_dir / "m1_host_stage_breakdown.svg",
            "M1 CIFAR-10 host path stage breakdown",
            labels,
            host_stage_series,
            "Seconds",
        )
        write_svg(
            args.figures_dir / "m1_near_storage_stage_metrics.svg",
            "M1 image retrieval near-storage metrics (chunk sums, not wall-clock)",
            labels,
            near_stage_series,
            "Seconds of summed stage work",
        )
        write_svg(
            args.figures_dir / "m1_transfer_volume.svg",
            "M1 image retrieval external transfer volume",
            labels,
            transfer_series,
            "MiB (log scale)",
            log_scale=True,
        )
        (args.figures_dir / "m1_stage_breakdown.svg").unlink(missing_ok=True)


if __name__ == "__main__":
    main()
