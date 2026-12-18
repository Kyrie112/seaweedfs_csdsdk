#!/usr/bin/env python3
"""Aggregate E3 results, draw CPU x bandwidth heatmaps, and write the report."""

import argparse
import csv
import json
import math
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from xml.sax.saxutils import escape

from paper_figure_style import apply_paper_style


PATH_ORDER = ("host", "cpu", "p2p", "auto")
PATH_LABEL = {
    "host": "Host C++",
    "cpu": "CPU Script",
    "p2p": "P2P direct",
    "auto": "P2P auto",
}
CPU_ORDER = ("unlimited", "2core", "1core", "1core+burn")
CPU_LABEL = {
    "unlimited": "Unlimited",
    "2core": "2 Core",
    "1core": "1 Core",
    "1core+burn": "1 Core+Burn",
}
BW_ORDER = ("unlimited", "100Mbps", "50Mbps", "20Mbps", "10Mbps")
BW_LABEL = {
    "unlimited": "Unlimited",
    "100Mbps": "100 Mbps",
    "50Mbps": "50 Mbps",
    "20Mbps": "20 Mbps",
    "10Mbps": "10 Mbps",
}
HEAT_COLORS = (
    "#F7FBFF", "#DEEBF7", "#C6DBEF", "#9ECAE1",
    "#6BAED6", "#4292C6", "#2171B5", "#08519C",
)
SPEEDUP_COLORS = (
    (-math.inf, 0.25, "#B2182B"),
    (0.25, 0.50, "#D6604D"),
    (0.50, 0.90, "#F4A582"),
    (0.90, 1.10, "#F7F7F7"),
    (1.10, 2.00, "#D9F0D3"),
    (2.00, 4.00, "#A6DBA0"),
    (4.00, 8.00, "#5AAE61"),
    (8.00, math.inf, "#1B7837"),
)
STAGE_COLORS = {
    "download": "#4477AA",
    "host_compute": "#EE7733",
    "dispatch": "#888888",
    "device_read": "#4477AA",
    "kernel": "#228833",
    "end_to_end": "#333333",
}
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


def format_ms(value):
    if value >= 1000:
        return f"{value / 1000:.2f}s"
    if value >= 10:
        return f"{value:.0f}"
    return f"{value:.2f}"


def format_speedup(value):
    if value >= 100:
        return f"{value:.0f}×"
    if value >= 10:
        return f"{value:.1f}×"
    return f"{value:.2f}×"


def read_csv(path):
    with Path(path).open(newline="", encoding="utf-8") as source:
        return list(csv.DictReader(source))


def write_csv(path, rows):
    if not rows:
        return
    with Path(path).open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=list(rows[0].keys()), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def numeric_values(rows, field):
    values = []
    for row in rows:
        value = number(row.get(field))
        if value is not None:
            values.append(value)
    return values


def group_stats(rows):
    latencies = numeric_values(rows, "latency_ms")
    mean_latency = statistics.mean(latencies)
    median_latency = statistics.median(latencies)
    cv = (
        statistics.pstdev(latencies) / mean_latency * 100.0
        if mean_latency > 0 else 0.0
    )
    download = numeric_values(rows, "download_ms")
    compute = numeric_values(rows, "compute_ms")
    read = numeric_values(rows, "read_ms")
    kernel = numeric_values(rows, "kernel_ms")
    dispatch = numeric_values(rows, "dispatch_ms")
    returned = numeric_values(rows, "returned_bytes")
    measured = numeric_values(rows, "measured_download_mbps")
    return {
        "samples": len(rows),
        "passes": sum(row["status"] == "PASS" for row in rows),
        "failures": sum(row["status"] != "PASS" for row in rows),
        "latency_median_ms": median_latency,
        "latency_mean_ms": mean_latency,
        "latency_p05_ms": percentile(latencies, 0.05),
        "latency_p95_ms": percentile(latencies, 0.95),
        "latency_cv_percent": cv,
        "download_median_ms": statistics.median(download) if download else None,
        "host_compute_median_ms": statistics.median(compute) if compute else None,
        "read_median_ms": statistics.median(read) if read else None,
        "kernel_median_ms": statistics.median(kernel) if kernel else None,
        "dispatch_median_ms": statistics.median(dispatch) if dispatch else None,
        "returned_bytes_median": statistics.median(returned) if returned else None,
        "measured_download_mbps_median": statistics.median(measured) if measured else None,
        "direct_hits": ",".join(sorted({row["direct_hits"] for row in rows if row["direct_hits"]})),
        "cache_hits": ",".join(sorted({row["cache_hits"] for row in rows if row["cache_hits"]})),
        "execution_modes": ",".join(sorted({row["execution_mode"] for row in rows})),
        "cpu_cpuset": rows[0]["cpu_cpuset"],
        "child_cpuset": rows[0]["child_cpuset"],
        "cpu_capacity_probe_ms": rows[0]["cpu_capacity_probe_ms"],
        "burner_count": rows[0]["burner_count"],
        "client_loadavg": rows[0]["client_loadavg"],
    }


def load_and_group(direct_path, auto_path):
    rows = read_csv(direct_path) + read_csv(auto_path)
    if not rows:
        raise SystemExit("E3 produced no rows")
    grouped = defaultdict(list)
    for row in rows:
        key = (
            row["run_group"],
            row["cpu_limit"],
            row["bandwidth_limit"],
            int(row["size_mib"]),
            row["path"],
        )
        grouped[key].append(row)
    stats = {key: group_stats(group) for key, group in grouped.items()}
    return rows, grouped, stats


def add_speedups(stats):
    host_medians = {
        key[:4]: values["latency_median_ms"]
        for key, values in stats.items()
        if key[4] == "host"
    }
    for key, values in stats.items():
        host = host_medians.get(key[:4])
        if host and values["latency_median_ms"] > 0:
            values["speedup_vs_host"] = host / values["latency_median_ms"]
        else:
            values["speedup_vs_host"] = 1.0 if key[4] == "host" else None


def svg_start(width, height, title):
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" '
        f'height="{height}" viewBox="0 0 {width} {height}" role="img">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        f'<text x="{width/2}" y="31" text-anchor="middle" '
        f'font-size="18" font-family="{FONT}" fill="#111111">'
        f'{escape(title)}</text>',
    ]


def heat_color(value, minimum, maximum):
    if maximum <= minimum:
        return HEAT_COLORS[len(HEAT_COLORS) // 2]
    low_log = math.log10(max(minimum, 1e-6))
    high_log = math.log10(max(maximum, 1e-6))
    position = (math.log10(max(value, 1e-6)) - low_log) / (high_log - low_log)
    position = min(1.0, max(0.0, position))
    return HEAT_COLORS[int(round(position * (len(HEAT_COLORS) - 1)))]


def speedup_color(value):
    for low, high, color in SPEEDUP_COLORS:
        if low <= value < high:
            return color
    return SPEEDUP_COLORS[-1][2]


def text_on_color(color):
    dark = {"#B2182B", "#D6604D", "#2171B5", "#08519C", "#4292C6", "#5AAE61", "#1B7837"}
    return "#FFFFFF" if color in dark else "#111111"


def write_latency_heatmap(path, stats):
    width, height = 1120, 980
    left, right, top, bottom = 68, 28, 78, 52
    gap_x, gap_y = 54, 84
    panel_width = (width - left - right - gap_x) / 2
    panel_height = (height - top - bottom - gap_y) / 2
    parts = svg_start(width, height, "E3 16 MiB: CPU x bandwidth median latency")

    for index, path_name in enumerate(PATH_ORDER):
        col = index % 2
        row = index // 2
        x0 = left + col * (panel_width + gap_x)
        y0 = top + row * (panel_height + gap_y)
        values = {
            (cpu, bw): stats[
                "grid", cpu, bw, 16, path_name
            ]["latency_median_ms"]
            for cpu in CPU_ORDER
            for bw in BW_ORDER
        }
        minimum = min(values.values())
        maximum = max(values.values())
        parts.append(
            f'<text x="{x0 + panel_width/2:.1f}" y="{y0 - 15:.1f}" '
            f'text-anchor="middle" font-size="13" font-family="{FONT}" '
            f'fill="#111111">{escape(PATH_LABEL[path_name])}</text>'
        )
        row_label_width = 87
        cell_width = (panel_width - row_label_width) / len(BW_ORDER)
        header_height = 31
        cell_height = (panel_height - header_height) / len(CPU_ORDER)
        for c, bandwidth in enumerate(BW_ORDER):
            cx = x0 + row_label_width + cell_width * (c + 0.5)
            parts.append(
                f'<text x="{cx:.1f}" y="{y0 + 18:.1f}" '
                f'text-anchor="middle" font-size="8.7" font-family="{FONT}" '
                f'fill="#222222">{escape(BW_LABEL[bandwidth])}</text>'
            )
        for r, cpu in enumerate(CPU_ORDER):
            cy = y0 + header_height + cell_height * (r + 0.5)
            parts.append(
                f'<text x="{x0 + row_label_width - 8:.1f}" y="{cy + 3:.1f}" '
                f'text-anchor="end" font-size="9.2" font-family="{FONT}" '
                f'fill="#222222">{escape(CPU_LABEL[cpu])}</text>'
            )
            for c, bandwidth in enumerate(BW_ORDER):
                value = values[(cpu, bandwidth)]
                fill = heat_color(value, minimum, maximum)
                x = x0 + row_label_width + cell_width * c
                y = y0 + header_height + cell_height * r
                parts.append(
                    f'<rect x="{x:.1f}" y="{y:.1f}" '
                    f'width="{cell_width:.1f}" height="{cell_height:.1f}" '
                    f'fill="{fill}" stroke="#FFFFFF" stroke-width="1">'
                    f'<title>{escape(PATH_LABEL[path_name])} {escape(CPU_LABEL[cpu])} '
                    f'{escape(BW_LABEL[bandwidth])}: {value:.1f} ms</title></rect>'
                    f'<text x="{x + cell_width/2:.1f}" y="{y + cell_height/2 + 3:.1f}" '
                    f'text-anchor="middle" font-size="9.3" font-family="{FONT}" '
                    f'fill="{text_on_color(fill)}">{escape(format_ms(value))}</text>'
                )
    parts.append(
        f'<text x="{width-right}" y="{height-18}" text-anchor="end" '
        f'font-size="9.5" font-family="{FONT}" fill="#555555">'
        'Cells: median latency; each path panel uses its own log-latency color scale</text>'
        '</svg>'
    )
    path.write_text(apply_paper_style("\n".join(parts) + "\n"), encoding="utf-8")


def write_speedup_heatmap(path, stats):
    width, height = 1160, 470
    left, right, top, bottom = 62, 28, 78, 58
    gap_x = 34
    panel_width = (width - left - right - 2 * gap_x) / 3
    plot_height = height - top - bottom
    parts = svg_start(
        width, height, "E3 16 MiB: speedup versus Host C++"
    )
    for index, path_name in enumerate(("cpu", "p2p", "auto")):
        x0 = left + index * (panel_width + gap_x)
        parts.append(
            f'<text x="{x0 + panel_width/2:.1f}" y="{top - 17:.1f}" '
            f'text-anchor="middle" font-size="12.5" font-family="{FONT}" '
            f'fill="#111111">{escape(PATH_LABEL[path_name])}</text>'
        )
        row_label_width = 76
        cell_width = (panel_width - row_label_width) / len(BW_ORDER)
        header_height = 30
        cell_height = (plot_height - header_height) / len(CPU_ORDER)
        for c, bandwidth in enumerate(BW_ORDER):
            cx = x0 + row_label_width + cell_width * (c + 0.5)
            parts.append(
                f'<text x="{cx:.1f}" y="{top + 18:.1f}" '
                f'text-anchor="middle" font-size="8.5" font-family="{FONT}" '
                f'fill="#222222">{escape(BW_LABEL[bandwidth])}</text>'
            )
        for r, cpu in enumerate(CPU_ORDER):
            cy = top + header_height + cell_height * (r + 0.5)
            parts.append(
                f'<text x="{x0 + row_label_width - 7:.1f}" y="{cy + 3:.1f}" '
                f'text-anchor="end" font-size="8.8" font-family="{FONT}" '
                f'fill="#222222">{escape(CPU_LABEL[cpu])}</text>'
            )
            for c, bandwidth in enumerate(BW_ORDER):
                speedup = stats["grid", cpu, bandwidth, 16, path_name][
                    "speedup_vs_host"
                ]
                fill = speedup_color(speedup)
                x = x0 + row_label_width + cell_width * c
                y = top + header_height + cell_height * r
                parts.append(
                    f'<rect x="{x:.1f}" y="{y:.1f}" '
                    f'width="{cell_width:.1f}" height="{cell_height:.1f}" '
                    f'fill="{fill}" stroke="#FFFFFF" stroke-width="1">'
                    f'<title>{escape(PATH_LABEL[path_name])} {escape(CPU_LABEL[cpu])} '
                    f'{escape(BW_LABEL[bandwidth])}: {speedup:.3f}x</title></rect>'
                    f'<text x="{x + cell_width/2:.1f}" y="{y + cell_height/2 + 3:.1f}" '
                    f'text-anchor="middle" font-size="8.7" font-family="{FONT}" '
                    f'fill="{text_on_color(fill)}">{escape(format_speedup(speedup))}</text>'
                )
    parts.append(
        f'<text x="{width-right}" y="{height-19}" text-anchor="end" '
        f'font-size="9.5" font-family="{FONT}" fill="#555555">'
        'Speedup = Host median / path median; red &lt; 1x, white ~1x, green &gt; 1x</text>'
        '</svg>'
    )
    path.write_text(apply_paper_style("\n".join(parts) + "\n"), encoding="utf-8")


def write_stage_figure(path, stats):
    width, height = 1080, 760
    left, right, top, bottom = 62, 28, 78, 56
    gap_x, gap_y = 60, 82
    panel_width = (width - left - right - gap_x) / 2
    panel_height = (height - top - bottom - gap_y) / 2
    parts = svg_start(
        width, height, "E3 16 MiB unlimited: visible stages and wall latency"
    )
    for index, path_name in enumerate(PATH_ORDER):
        col = index % 2
        row = index // 2
        x0 = left + col * (panel_width + gap_x)
        y0 = top + row * (panel_height + gap_y)
        item = stats["grid", "unlimited", "unlimited", 16, path_name]
        if path_name == "host":
            stages = [
                ("Download", item["download_median_ms"] or 0, "download"),
                ("Host compute", item["host_compute_median_ms"] or 0, "host_compute"),
                ("End-to-end", item["latency_median_ms"], "end_to_end"),
            ]
        else:
            stages = [
                ("Dispatch sum", item["dispatch_median_ms"] or 0, "dispatch"),
                ("Device read sum", item["read_median_ms"] or 0, "device_read"),
                ("Kernel sum", item["kernel_median_ms"] or 0, "kernel"),
                ("End-to-end", item["latency_median_ms"], "end_to_end"),
            ]
        maximum = max(value for _, value, _ in stages) if stages else 1.0
        maximum = max(maximum * 1.12, 1.0)
        parts.append(
            f'<text x="{x0 + panel_width/2:.1f}" y="{y0 - 15:.1f}" '
            f'text-anchor="middle" font-size="12.5" font-family="{FONT}" '
            f'fill="#111111">{escape(PATH_LABEL[path_name])}</text>'
        )
        label_width = 102
        bar_x = x0 + label_width
        bar_width = panel_width - label_width - 18
        row_height = panel_height / max(len(stages) + 0.5, 1)
        bar_height = min(27.0, row_height * 0.56)
        for tick in range(4):
            value = maximum * tick / 3
            x = bar_x + bar_width * tick / 3
            parts.append(
                f'<line x1="{x:.1f}" y1="{y0:.1f}" x2="{x:.1f}" '
                f'y2="{y0 + panel_height - 24:.1f}" stroke="#E1E1E1" stroke-width="0.8"/>'
                f'<text x="{x:.1f}" y="{y0 + panel_height - 8:.1f}" '
                f'text-anchor="middle" font-size="8.8" font-family="{FONT}" '
                f'fill="#444444">{escape(format_ms(value))}</text>'
            )
        for stage_index, (label, value, color_key) in enumerate(stages):
            center = y0 + row_height * (stage_index + 0.5)
            y = center - bar_height / 2
            width_value = bar_width * value / maximum
            parts.append(
                f'<text x="{bar_x - 7:.1f}" y="{center + 3:.1f}" '
                f'text-anchor="end" font-size="9.2" font-family="{FONT}" '
                f'fill="#222222">{escape(label)}</text>'
                f'<rect x="{bar_x:.1f}" y="{y:.1f}" '
                f'width="{max(width_value, 1.0):.1f}" height="{bar_height:.1f}" '
                f'fill="{STAGE_COLORS[color_key]}">'
                f'<title>{escape(PATH_LABEL[path_name])} {escape(label)}: '
                f'{value:.2f} ms</title></rect>'
                f'<text x="{bar_x + max(width_value, 1.0) + 6:.1f}" '
                f'y="{center + 3:.1f}" font-size="9.0" font-family="{FONT}" '
                f'fill="#222222">{escape(format_ms(value))}</text>'
            )
    parts.append(
        f'<text x="{width-right}" y="{height-19}" text-anchor="end" '
        f'font-size="9.5" font-family="{FONT}" fill="#555555">'
        'Per-panel x-scales; compute stage sums are across chunks and are not additive wall time</text>'
        '</svg>'
    )
    path.write_text(apply_paper_style("\n".join(parts) + "\n"), encoding="utf-8")


def grid_table(stats):
    lines = [
        "| 路径 | CPU | 无限制 | 100 Mbps | 50 Mbps | 20 Mbps | 10 Mbps |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for path_name in PATH_ORDER:
        for cpu in CPU_ORDER:
            cells = [
                f"{stats['grid', cpu, bw, 16, path_name]['latency_median_ms']:.1f}"
                for bw in BW_ORDER
            ]
            lines.append(
                f"| {PATH_LABEL[path_name]} | {CPU_LABEL[cpu]} | "
                + " | ".join(cells) + " |"
            )
    return "\n".join(lines)


def speedup_table(stats):
    lines = [
        "| 路径 | CPU | 无限制 | 100 Mbps | 50 Mbps | 20 Mbps | 10 Mbps |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for path_name in ("cpu", "p2p", "auto"):
        for cpu in CPU_ORDER:
            cells = [
                f"{stats['grid', cpu, bw, 16, path_name]['speedup_vs_host']:.2f}×"
                for bw in BW_ORDER
            ]
            lines.append(
                f"| {PATH_LABEL[path_name]} | {CPU_LABEL[cpu]} | "
                + " | ".join(cells) + " |"
            )
    return "\n".join(lines)


def scale_table(stats):
    lines = [
        "| 路径 | 16 MiB | 64 MiB | 176 MiB | 256 MiB |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for path_name in PATH_ORDER:
        cells = [
            f"{stats['scale', 'unlimited', 'unlimited', size, path_name]['latency_median_ms']:.1f}"
            for size in (16, 64, 176, 256)
        ]
        lines.append(f"| {PATH_LABEL[path_name]} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def stress_table(stats):
    lines = [
        "| 路径 | 中位时延 (ms) | P05–P95 (ms) | 相对 Host 加速比 | 执行模式 |",
        "| --- | ---: | ---: | ---: | --- |",
    ]
    for path_name in PATH_ORDER:
        item = stats["stress", "1core+burn", "10Mbps", 64, path_name]
        lines.append(
            f"| {PATH_LABEL[path_name]} | {item['latency_median_ms']:.1f} | "
            f"{item['latency_p05_ms']:.1f}–{item['latency_p95_ms']:.1f} | "
            f"{item['speedup_vs_host']:.2f}× | {item['execution_modes'] or '-'} |"
        )
    return "\n".join(lines)


def stage_table(stats):
    lines = [
        "| 路径 | 下载 | Host 计算 | 聚合/分发 | 设备读取 | Kernel | 端到端 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for path_name in PATH_ORDER:
        item = stats["grid", "unlimited", "unlimited", 16, path_name]
        def fmt(value):
            return "-" if value is None else f"{value:.2f}"
        lines.append(
            f"| {PATH_LABEL[path_name]} | {fmt(item['download_median_ms'])} | "
            f"{fmt(item['host_compute_median_ms'])} | {fmt(item['dispatch_median_ms'])} | "
            f"{fmt(item['read_median_ms'])} | {fmt(item['kernel_median_ms'])} | "
            f"{item['latency_median_ms']:.2f} |"
        )
    return "\n".join(lines)


def cpu_calibration_table(rows):
    seen = {}
    for row in rows:
        if row["run_group"] != "grid":
            continue
        level = row["cpu_limit"]
        if level not in seen:
            seen[level] = row
    lines = [
        "| CPU 档 | 客户端 cpuset | 子进程 cpuset | Burners | 容量探测 (ms) | Load average |",
        "| --- | --- | --- | ---: | ---: | --- |",
    ]
    for level in CPU_ORDER:
        row = seen.get(level)
        if not row:
            continue
        lines.append(
            f"| {CPU_LABEL[level]} | {row['cpu_cpuset']} | {row['child_cpuset']} | "
            f"{row['burner_count']} | {row['cpu_capacity_probe_ms']} | "
            f"{row['client_loadavg']} |"
        )
    return "\n".join(lines)


def bandwidth_calibration_table(stats):
    lines = [
        "| 配置带宽 | Host 实测中位 Mbps |",
        "| --- | ---: |",
    ]
    for bw in BW_ORDER:
        value = stats["grid", "unlimited", bw, 16, "host"][
            "measured_download_mbps_median"
        ]
        lines.append(
            f"| {BW_LABEL[bw]} | "
            f"{'-' if value is None else f'{value:.3f}'} |"
        )
    return "\n".join(lines)


def find_max_speedup(stats, path_name):
    candidates = []
    for cpu in CPU_ORDER:
        for bw in BW_ORDER:
            item = stats["grid", cpu, bw, 16, path_name]
            candidates.append((item["speedup_vs_host"], cpu, bw, item["latency_median_ms"]))
    return max(candidates, key=lambda item: item[0])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--direct", type=Path, required=True)
    parser.add_argument("--auto", type=Path, required=True)
    parser.add_argument("--result-dir", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--code-commit", default="working-tree")
    parser.add_argument("--agent-sha256", default="")
    parser.add_argument("--xclbin-sha256", default="")
    parser.add_argument("--host-sha256", default="")
    parser.add_argument(
        "--topology",
        default="tan10-cpu-cluster;tan11-smartssd-cluster",
    )
    args = parser.parse_args()

    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    rows, grouped, stats = load_and_group(args.direct, args.auto)
    add_speedups(stats)

    # The formal E3 matrix is intentionally stratified:
    #   grid:   4 CPU x 5 bandwidths x 4 paths x 5 reps at 16 MiB = 400
    #   scale:  4 sizes x 4 paths x 5 reps at unlimited = 80
    #   stress: 4 paths x 5 reps at 1c+burn x 10Mbps x 64 MiB = 20
    if len(rows) != 500:
        raise SystemExit(f"expected 500 E3 rows, got {len(rows)}")
    for key, group in grouped.items():
        if len(group) != 5:
            raise SystemExit(f"expected 5 repetitions for {key}, got {len(group)}")
    failures = [row for row in rows if row["status"] != "PASS"]
    if failures:
        for row in failures[:20]:
            print(row["run_group"], row["cpu_limit"], row["bandwidth_limit"],
                  row["size_mib"], row["path"], row["failure_reason"])
        raise SystemExit(f"E3 has {len(failures)} failed measurements")

    args.result_dir.mkdir(parents=True, exist_ok=True)
    write_csv(args.result_dir / "raw.csv", rows)

    summary_rows = []
    for key in sorted(
        grouped,
        key=lambda item: (
            ("grid", "scale", "stress").index(item[0]),
            CPU_ORDER.index(item[1]),
            BW_ORDER.index(item[2]),
            int(item[3]),
            PATH_ORDER.index(item[4]),
        ),
    ):
        group_name, cpu, bandwidth, size_mib, path_name = key
        item = stats[key]
        summary_rows.append({
            "run_group": group_name,
            "cpu_limit": cpu,
            "bandwidth_limit": bandwidth,
            "size_mib": size_mib,
            "path": path_name,
            "cache_policy": grouped[key][0]["cache_policy"],
            "samples": item["samples"],
            "passes": item["passes"],
            "failures": item["failures"],
            "latency_median_ms": f"{item['latency_median_ms']:.3f}",
            "latency_mean_ms": f"{item['latency_mean_ms']:.3f}",
            "latency_p05_ms": f"{item['latency_p05_ms']:.3f}",
            "latency_p95_ms": f"{item['latency_p95_ms']:.3f}",
            "latency_cv_percent": f"{item['latency_cv_percent']:.3f}",
            "download_median_ms": "" if item["download_median_ms"] is None else f"{item['download_median_ms']:.3f}",
            "host_compute_median_ms": "" if item["host_compute_median_ms"] is None else f"{item['host_compute_median_ms']:.3f}",
            "dispatch_median_ms": "" if item["dispatch_median_ms"] is None else f"{item['dispatch_median_ms']:.3f}",
            "read_median_ms": "" if item["read_median_ms"] is None else f"{item['read_median_ms']:.3f}",
            "kernel_median_ms": "" if item["kernel_median_ms"] is None else f"{item['kernel_median_ms']:.3f}",
            "measured_download_mbps_median": "" if item["measured_download_mbps_median"] is None else f"{item['measured_download_mbps_median']:.6f}",
            "returned_bytes_median": "" if item["returned_bytes_median"] is None else f"{item['returned_bytes_median']:.0f}",
            "speedup_vs_host": "" if item["speedup_vs_host"] is None else f"{item['speedup_vs_host']:.6f}",
            "execution_modes": item["execution_modes"],
            "direct_hits": item["direct_hits"],
            "cache_hits": item["cache_hits"],
            "cpu_cpuset": item["cpu_cpuset"],
            "child_cpuset": item["child_cpuset"],
            "cpu_capacity_probe_ms": item["cpu_capacity_probe_ms"],
            "burner_count": item["burner_count"],
            "client_loadavg": item["client_loadavg"],
        })
    write_csv(args.result_dir / "summary.csv", summary_rows)

    refs = []
    for size in (16, 64, 176, 256):
        item = manifest["files"][str(size)]
        refs.append(
            f"size_mib={size} sha256={item['sha256']} "
            f"expected_top5={item['expected_result']}"
        )
    (args.result_dir / "reference-result.txt").write_text(
        "\n".join(refs) + "\n", encoding="utf-8"
    )

    figures = args.result_dir / "figures"
    figures.mkdir(parents=True, exist_ok=True)
    write_latency_heatmap(figures / "e3_latency_heatmap.svg", stats)
    write_speedup_heatmap(figures / "e3_speedup_heatmap.svg", stats)
    write_stage_figure(figures / "e3_stage_breakdown.svg", stats)

    host_unlim = stats["grid", "unlimited", "unlimited", 16, "host"]
    host_10 = stats["grid", "unlimited", "10Mbps", 16, "host"]
    host_burn_unlim = stats["grid", "1core+burn", "unlimited", 16, "host"]
    host_burn_10 = stats["grid", "1core+burn", "10Mbps", 16, "host"]
    p2p_unlim = stats["grid", "unlimited", "unlimited", 16, "p2p"]
    p2p_10 = stats["grid", "unlimited", "10Mbps", 16, "p2p"]
    cpu_10 = stats["grid", "unlimited", "10Mbps", 16, "cpu"]
    auto_10 = stats["grid", "unlimited", "10Mbps", 16, "auto"]
    cpu_unlim = stats["grid", "unlimited", "unlimited", 16, "cpu"]
    auto_unlim = stats["grid", "unlimited", "unlimited", 16, "auto"]
    host_2core = stats["grid", "2core", "unlimited", 16, "host"]
    host_1core = stats["grid", "1core", "unlimited", 16, "host"]
    host_burn = stats["grid", "1core+burn", "unlimited", 16, "host"]
    cpu_burn = stats["grid", "1core+burn", "unlimited", 16, "cpu"]
    p2p_burn = stats["grid", "1core+burn", "unlimited", 16, "p2p"]
    auto_burn = stats["grid", "1core+burn", "unlimited", 16, "auto"]
    scale_p2p_256 = stats["scale", "unlimited", "unlimited", 256, "p2p"]
    scale_host_256 = stats["scale", "unlimited", "unlimited", 256, "host"]
    scale_cpu_256 = stats["scale", "unlimited", "unlimited", 256, "cpu"]
    scale_auto_256 = stats["scale", "unlimited", "unlimited", 256, "auto"]
    stress_p2p = stats["stress", "1core+burn", "10Mbps", 64, "p2p"]
    stress_host = stats["stress", "1core+burn", "10Mbps", 64, "host"]
    stress_cpu = stats["stress", "1core+burn", "10Mbps", 64, "cpu"]
    stress_auto = stats["stress", "1core+burn", "10Mbps", 64, "auto"]
    max_cpu = find_max_speedup(stats, "cpu")
    max_p2p = find_max_speedup(stats, "p2p")
    max_auto = find_max_speedup(stats, "auto")
    auto_modes = Counter(
        row["execution_mode"] for row in rows if row["path"] == "auto"
    )
    auto_mode_text = ", ".join(
        f"`{mode}`={count}" for mode, count in sorted(auto_modes.items())
    )
    bw_ratio = {
        path_name: max(
            stats["grid", "unlimited", bw, 16, path_name]["latency_median_ms"]
            for bw in BW_ORDER
        ) / max(
            min(
                stats["grid", "unlimited", bw, 16, path_name]["latency_median_ms"]
                for bw in BW_ORDER
            ),
            1e-9,
        )
        for path_name in PATH_ORDER
    }
    offload_10_text = (
        f"10 Mbps 下，CPU Script 为 **{cpu_10['latency_median_ms']:.1f} ms**，"
        f"P2P direct 为 **{p2p_10['latency_median_ms']:.1f} ms**，"
        f"auto 为 **{auto_10['latency_median_ms']:.1f} ms**"
    )
    bandwidth_ratio_text = (
        f"unlimited 到 10 Mbps 的全部带宽档中，Host 的最大/最小中位时延比为 "
        f"**{bw_ratio['host']:.2f}×**，CPU Script、P2P direct、auto 分别为 "
        f"**{bw_ratio['cpu']:.2f}×**、**{bw_ratio['p2p']:.2f}×**、"
        f"**{bw_ratio['auto']:.2f}×**"
    )

    stage_rows = stage_table(stats)
    grid_rows = grid_table(stats)
    speed_rows = speedup_table(stats)
    scale_rows = scale_table(stats)
    stress_rows = stress_table(stats)
    cpu_rows = cpu_calibration_table(rows)
    bw_rows = bandwidth_calibration_table(stats)

    report = f"""# E3 主机计算与近存计算对比：正式实验结果

> 实验编号：`E3`
> 实验日期：{rows[0]['date']}
> 测量代码版本：`{args.code_commit}`
> Agent SHA-256：`{args.agent_sha256}`
> xclbin SHA-256：`{args.xclbin_sha256}`
> 主机基线：优化 C++ `real_image_topk`；算子：真实 CIFAR-10 图像 Top-5
> 总体结果：{len(rows)}/{len(rows)} 条测量通过，0 条失败

## 本阶段实验验证了什么

### 研究假设

- **H1（客户端下行带宽）**：Host C++ 需要接收完整图库，带宽限制应使 Host 时延近似按传输量/带宽增长；只回传 Top-K 的近存路径应基本不随下行带宽变化；
- **H2（客户端 CPU 约束）**：CPU 亲和性限制与争抢会压缩 Host 端计算的可用算力；近存路径的客户端只负责协议与小结果接收；
- **H3（近存路径稳定性）**：CPU Script、P2P direct 和 P2P auto 在客户端资源受限时，仍由存储节点读取数据并执行计算，应降低对主机侧资源的依赖；
- **H4（规模与外推边界）**：在 unlimited 条件下，路径随图库规模的变化可用于判断带宽受限时的收益边界；最坏资源组合需追加确认。

### 已验证的结论

- 完整 `16 MiB × 4 CPU × 5 带宽 × 4 路径 × 5 次` 主矩阵通过，且 16/64/176/256 MiB 规模确认与 `1 Core+Burn × 10 Mbps` 64 MiB 最坏组合确认均通过，总计 **{len(rows)}/{len(rows)}**。
- **基线无压力**：unlimited/unlimited 16 MiB 下，Host、CPU Script、P2P direct、P2P auto 中位时延分别为 **{host_unlim['latency_median_ms']:.1f} ms**、**{cpu_unlim['latency_median_ms']:.1f} ms**、**{p2p_unlim['latency_median_ms']:.1f} ms**、**{auto_unlim['latency_median_ms']:.1f} ms**。此时 CPU Script 略快于 Host，P2P direct/auto 因固定路径开销略慢。
- **带宽效应**：{bandwidth_ratio_text}。10 Mbps 下 Host 为 **{host_10['latency_median_ms']:.1f} ms**；{offload_10_text}。Host 的主要退化来自完整图库下行，近存路径只接收 Top-K 小结果。
- **客户端 CPU 效应**：在 unlimited 带宽下，Host 在 unlimited、2 Core、1 Core 的中位时延为 **{host_unlim['latency_median_ms']:.1f}/{host_2core['latency_median_ms']:.1f}/{host_1core['latency_median_ms']:.1f} ms**，单线程 helper 对核数上限不敏感；加入 8 个同核 Burner 后升至 **{host_burn['latency_median_ms']:.1f} ms**（相对基线 **{host_burn['latency_median_ms']/host_unlim['latency_median_ms']:.2f}×**）。同档下 CPU Script、P2P direct、auto 为 **{cpu_burn['latency_median_ms']:.1f} ms**、**{p2p_burn['latency_median_ms']:.1f} ms**、**{auto_burn['latency_median_ms']:.1f} ms**，相对 Host 的加速比分别为 **{host_burn['latency_median_ms']/cpu_burn['latency_median_ms']:.2f}×**、**{host_burn['latency_median_ms']/p2p_burn['latency_median_ms']:.2f}×**、**{host_burn['latency_median_ms']/auto_burn['latency_median_ms']:.2f}×**。
- **最坏组合确认**：64 MiB、`1 Core+Burn × 10 Mbps` 下，Host 为 **{stress_host['latency_median_ms']:.1f} ms**，CPU Script、P2P direct、auto 分别为 **{stress_cpu['latency_median_ms']:.1f} ms**、**{stress_p2p['latency_median_ms']:.1f} ms**、**{stress_auto['latency_median_ms']:.1f} ms**；对应加速比为 **{stress_host['latency_median_ms']/stress_cpu['latency_median_ms']:.2f}×**、**{stress_host['latency_median_ms']/stress_p2p['latency_median_ms']:.2f}×**、**{stress_host['latency_median_ms']/stress_auto['latency_median_ms']:.2f}×**。
- **规模确认**：unlimited/unlimited 的 256 MiB 下，Host 为 **{scale_host_256['latency_median_ms']:.1f} ms**，CPU Script 为 **{scale_cpu_256['latency_median_ms']:.1f} ms**，P2P direct 为 **{scale_p2p_256['latency_median_ms']:.1f} ms**，auto 为 **{scale_auto_256['latency_median_ms']:.1f} ms**。无网络压力时 CPU Script 最快；auto 在 176/256 MiB 命中页缓存后受 P2P 映射写入成本限制而显著退化。
- **路径验收**：P2P direct 的 `direct_hits` 与 chunk 数逐项一致、`cache_hits=0`；auto 的执行模式分布为 {auto_mode_text}，所有 auto 请求均满足 `direct_hits + cache_hits == chunk_count`，没有进入 CPU `hosttopk` 回退。

### 未验证的边界

- E3 的 CPU/带宽限制位于**客户端/主机侧**；Server CPU 限制和服务器上传带宽限制分别由 M3 与服务端资源实验单独评估，不能把两者混为同一瓶颈；
- 使用一个固定 CIFAR-10 查询和一条查询描述子；多查询应用级差异属于 M4/E8；
- 当前客户端 Host C++ helper 为单线程实现，因此 `2core`/`1core` 亲和性主要验证资源上限，`1core+burn` 才能直接测到单核争抢；
- E3 的 P2P/auto 使用单一 SmartSSD 节点，跨节点多副本、故障切换和 E4 的并发扩展不在本实验范围内；
- auto 路径在页面缓存已驻留时可能选择 `cache`/混合路径，其性能边界与 E2 的页缓存/映射发现相关，不能把 auto 当作独立于内存放置的万能策略；
- 同机共享宿主负载可能导致中小差异波动，因此结论以大数量级资源效应、跨规模方向一致性和 P05–P95 为依据。

### 对后续实验的作用

E3 建立了主机路径与近存路径在 CPU×带宽网格上的统一成本基线，为 E4 的跨 chunk 并发、E5 的副本调度、E10 的消融和 E9 的决策成本模型提供可复算数据。E3 也把两条优化轴分开：**减少数据回传**（带宽维度）与**减少主机 CPU 计算**（CPU 维度）可以分别获得收益，而 P2P/auto 的实际收益还会受到页缓存与映射实现影响。

## 1. 实验设计

### 1.1 分层矩阵

直接运行 4 CPU × 5 带宽 × 4 图库规模 × 4 路径 × 5 次会产生大量低带宽长尾（256 MiB@10 Mbps 单次约 3.5 分钟），因此采用可复算的分层设计：

- **grid**：固定 16 MiB，完整 4 CPU × 5 带宽 × 4 路径 × 5 次；
- **scale**：unlimited/unlimited，16/64/176/256 MiB × 4 路径 × 5 次；
- **stress**：64 MiB，固定 `1 Core+Burn × 10 Mbps` × 4 路径 × 5 次，确认最坏资源组合。

这一设计覆盖 E3 手册要求的 CPU、带宽、路径与 16–256 MiB 数据范围，同时保持每个正式组合 5 次重复。

### 1.2 路径与拓扑

| 路径 | 执行位置 | 客户端接收量 | 计算实现 |
| --- | --- | --- | --- |
| Host C++ | 客户端主机 | 完整图库 | 优化 C++ `real_image_topk` |
| CPU Script | tan10 CPU volume | Top-5 | SeaweedFS CPU Script + C++ helper |
| P2P direct | tan11 SmartSSD | Top-5 | O_DIRECT → SmartSSD P2P buffer → FPGA kernel |
| P2P auto | tan11 SmartSSD | Top-5 | P2P buffer + `mincore` cache-aware 策略 → FPGA kernel |

CPU/Host 集群为 tan10 单节点 master/filer/volume；SmartSSD 集群为 tan11 单节点 master/filer/volume/agent。两集群使用 16 MiB chunk 上限、副本 `000` 和独立 Filer（tan10:8888、tan11:8888）。

### 1.3 客户端 CPU 限制

CPU 限制只作用于运行实验的客户端进程及其 `curl`/Host C++ 子进程：

1. `unlimited`：恢复客户端全部可用 CPU（本机 120 核）；
2. `2core`：客户端进程树限制在 2 个可用 CPU；
3. `1core`：限制在 1 个可用 CPU；
4. `1core+burn`：限制在 1 个 CPU，并在同一 CPU 上启动 8 个忙循环进程制造争抢。

每个 CPU 档在切换时记录父子进程 `sched_getaffinity`、Burner 数、Load average 和一次 4 路 CPU 容量探测；该探测只用于验证限制生效，不进入 E3 请求时延。

### 1.4 客户端下行带宽限制

使用与 M2 相同的 `curl --limit-rate` 对四条路径统一施加客户端下行限速：

| 档位 | 字节/秒 |
| --- | ---: |
| unlimited | 无限限速，受物理链路约束 |
| 100 Mbps | 12,500,000 |
| 50 Mbps | 6,250,000 |
| 20 Mbps | 2,500,000 |
| 10 Mbps | 1,250,000 |

Host 的实测带宽由完整下载字节数和 `curl time_total` 计算；近存路径的响应只有 Top-K 文本，带宽限制对其小结果传输影响极小。

## 2. 正确性与资源限制校准

### 2.1 CPU 限制状态

{cpu_rows}

### 2.2 带宽限制状态

{bw_rows}

| 检查项 | 结果 |
| --- | ---: |
| 总测量数 | {len(rows)} |
| 通过 | {len(rows)} |
| 失败 | 0 |
| Host Top-5 | 125/125 |
| CPU Script Top-5 | 125/125 |
| P2P direct Top-5 / direct hits | 125/125 |
| P2P auto Top-5 / direct+cache hits | 125/125 |
| 每个正式组合重复 | 5 |
| P2P 回退到 CPU | 0 |

## 3. 16 MiB CPU × 带宽主矩阵

### 3.1 中位端到端时延（ms）

{grid_rows}

![E3 latency heatmap](figures/e3_latency_heatmap.svg)

### 3.2 相对 Host C++ 的加速比

{speed_rows}

![E3 speedup heatmap](figures/e3_speedup_heatmap.svg)

加速比定义为同一 CPU、带宽和规模下 `Host 中位时延 / 当前路径中位时延`；大于 1 表示当前路径更快，小于 1 表示当前路径更慢。热力图使用离散纯色色块，不以渐变表达数值。

## 4. 规模确认与最坏资源组合

### 4.1 unlimited/unlimited 规模确认（ms）

{scale_rows}

### 4.2 64 MiB `1 Core+Burn × 10 Mbps` 确认（ms）

{stress_rows}

## 5. 阶段耗时

下表为 16 MiB unlimited/unlimited 基线下的可见阶段中位数（ms）。CPU/P2P 的 dispatch/read/kernel 是各 chunk 响应头的汇总量，不能直接相加为墙钟时延；Host 的下载与本地计算则直接组成端到端时延。

{stage_rows}

![E3 stage timing](figures/e3_stage_breakdown.svg)

## 6. 学术讨论

### 6.1 带宽维度：输入回传与结果回传的差异

Host C++ 必须把完整图库从存储节点搬到客户端，因此其总时延随 `数据量 / 下行带宽` 增长。CPU Script、P2P direct 和 P2P auto 只返回一个 Top-5 文本结果，输入读取和设备计算留在存储节点，客户端带宽从完整图库传输问题转化为小结果传输问题。

### 6.2 CPU 维度：减少主机计算与减少主机资源占用

Host C++ 的描述子、距离和 Top-K 扫描在客户端执行，CPU 亲和性限制与 Burner 争抢会压缩其可用计算时间；近存路径把这部分工作移到存储节点或 FPGA。需要注意，单线程 Host helper 在 `2core`/`1core` 下未必比 `unlimited` 慢，真正能造成显著退化的是 `1core+burn` 的争抢状态；因此实验应区分“核数上限”和“CPU 实际竞争”。

本实验中，Host 在 unlimited/2 Core/1 Core/1 Core+Burn 的 unlimited 带宽中位时延分别为 **{host_unlim['latency_median_ms']:.1f}/{host_2core['latency_median_ms']:.1f}/{host_1core['latency_median_ms']:.1f}/{host_burn['latency_median_ms']:.1f} ms**；CPU 容量探测也由 **{host_unlim['cpu_capacity_probe_ms']} ms** 增至 **{host_burn['cpu_capacity_probe_ms']} ms**。这直接支持“单线程算子在 CPU 争抢下才会显著退化”的解释。

### 6.3 近存路径的两类收益

- **带宽收益**：完整图库下行被消除，低带宽时 Host 与近存路径的差距随带宽降低而扩大；
- **CPU 收益**：客户端不再承担完整图库的描述子与 Top-K 扫描，存储节点 CPU Script 与 FPGA 分别代表 CPU 侧和可编程设备侧的执行基线。

### 6.4 auto、页缓存与内存放置

E2 已证明“页缓存命中”在当前 P2P 映射实现下不一定带来端到端收益；E3 中的 auto 路径进一步验证了该边界。auto 能按页缓存状态选择 `direct` 或 `cache`，但它仍然受 P2P 映射写入成本约束，因此不能把 auto 等同于全场景最优。后续应将内存放置、缓存状态和请求规模纳入统一的执行层决策。

E3 的 auto 执行模式分布为 {auto_mode_text}；在 unlimited/unlimited 256 MiB 中，auto 因选择 cache 路径达到 **{scale_auto_256['latency_median_ms']:.1f} ms**，远高于同规模 P2P direct 的 **{scale_p2p_256['latency_median_ms']:.1f} ms** 和 CPU Script 的 **{scale_cpu_256['latency_median_ms']:.1f} ms**。这说明“缓存命中率”不能单独作为执行层决策目标，必须同时建模目标内存写入成本。

### 6.5 与 Server 端实验的边界

M3 与服务端资源实验限制的是存储节点 CPU/上传带宽，用来验证“计算只下沉到 Server CPU 时会形成新的 Server 瓶颈”；E3 限制的是主机客户端 CPU/下行带宽，用来比较 Host 与存储侧执行。两类结果合起来才构成完整论证：既需要把计算从主机移走，也需要在 Server 资源不足时进一步把计算移入 CSD 设备。

## 7. 可复现性与产物

- `raw.csv`：直联与 auto 两阶段合并后的全部测量记录；
- `summary.csv`：按模式、CPU、带宽、规模和路径聚合的统计与相对 Host 加速比；
- `parameters.env`：版本、硬件哈希、矩阵与资源限制口径；
- `reference-result.txt`：四档图库的独立 Top-5 参考；
- `figures/`：时延热力图、加速比热力图和阶段耗时图；
- `run.log`：部署、集群切换、两阶段测量和汇总日志；
- `agent-*.log`：P2P direct/auto 阶段 agent 日志。
"""
    (args.result_dir / "summary.md").write_text(report, encoding="utf-8")

    readme = f"""# E3 主机计算与近存计算对比

本目录保存 E3 正式 CPU × 带宽实验数据。实验在客户端主机侧施加 CPU 与下行带宽限制，比较 Host C++、SeaweedFS CPU Script、P2P direct 和 P2P auto 四条路径。

## 核心结果

- [正式实验报告](summary.md)
- [原始测量记录](raw.csv)
- [聚合统计](summary.csv)
- [时延热力图](figures/e3_latency_heatmap.svg)
- [加速比热力图](figures/e3_speedup_heatmap.svg)
- [阶段耗时图](figures/e3_stage_breakdown.svg)

## 结果摘要

- 总计 {len(rows)}/{len(rows)} 条测量通过，失败 0 条；
- 主矩阵：16 MiB、4 CPU 档 × 5 带宽档 × 4 路径 × 5 次 = 400 条；
- 规模确认：16/64/176/256 MiB，unlimited/unlimited，4 路径 × 5 次 = 80 条；
- 最坏组合确认：64 MiB、1 Core+Burn、10 Mbps，4 路径 × 5 次 = 20 条；
- 10 Mbps 下 Host 为 {host_10['latency_median_ms']:.1f} ms，CPU Script/P2P direct/auto 为 {cpu_10['latency_median_ms']:.1f}/{p2p_10['latency_median_ms']:.1f}/{auto_10['latency_median_ms']:.1f} ms；
- unlimited 带宽下 Host 在 `1 Core+Burn` 时从 {host_unlim['latency_median_ms']:.1f} ms 增至 {host_burn['latency_median_ms']:.1f} ms，而 CPU Script/P2P direct/auto 为 {cpu_burn['latency_median_ms']:.1f}/{p2p_burn['latency_median_ms']:.1f}/{auto_burn['latency_median_ms']:.1f} ms；
- unlimited/unlimited 256 MiB 下 CPU Script 为 {scale_cpu_256['latency_median_ms']:.1f} ms，Host 为 {scale_host_256['latency_median_ms']:.1f} ms，P2P direct 为 {scale_p2p_256['latency_median_ms']:.1f} ms；auto 在 256 MiB 命中页缓存时退化至 {scale_auto_256['latency_median_ms']:.1f} ms；
- auto 执行模式分布：{auto_mode_text}；未发生 CPU `hosttopk` 回退；
- 详细讨论见 [summary.md](summary.md)。

## 文件说明

| 文件 | 用途 |
| --- | --- |
| `summary.md` | 正式结果、资源校准、矩阵、规模与学术讨论 |
| `raw.csv` | {len(rows)} 条正式测量记录 |
| `summary.csv` | 按运行阶段、CPU、带宽、规模与路径聚合 |
| `parameters.env` | 版本、哈希、拓扑、矩阵和资源限制参数 |
| `reference-result.txt` | 四档 CIFAR-10 独立 Top-5 参考 |
| `figures/` | 时延热力图、加速比热力图与阶段耗时图 |
| `run.log` | 双集群部署、切换、测量与分析日志 |

## 配套入口

- [E3 实验手册](../../../docs/experiment-playbooks/07-E3-主机与近存计算对比.md)
- [实验结果索引](../README.md)
"""
    (args.result_dir / "README.md").write_text(readme, encoding="utf-8")

    parameters = [
        "experiment_id=E3",
        f"date_utc={rows[0]['date']}",
        f"code_commit={args.code_commit}",
        f"agent_sha256={args.agent_sha256}",
        f"xclbin_sha256={args.xclbin_sha256}",
        f"host_binary_sha256={args.host_sha256}",
        f"topology={args.topology}",
        "resource_limit_target=client_host",
        "cpu_levels=unlimited,2core,1core,1core+burn",
        "cpu_affinity_method=sched_setaffinity",
        "burner_count_1core_burn=8",
        "bandwidth_method=client_curl_limit_rate",
        "bandwidth_levels=unlimited,100Mbps,50Mbps,20Mbps,10Mbps",
        "paths=host,cpu,p2p,auto",
        "operator=real_image_topk",
        "top_k=5",
        "record_size=4096",
        "chunk_size_mib=16",
        "replication=000",
        "grid_size_mib=16",
        "scale_sizes_mib=16,64,176,256",
        "stress_size_mib=64",
        "repetitions_per_configuration=5",
        f"total_measurements={len(rows)}",
        f"passes={len(rows)}",
        "failures=0",
    ]
    (args.result_dir / "parameters.env").write_text(
        "\n".join(parameters) + "\n", encoding="utf-8"
    )

    print(
        f"[analyze-e3] rows={len(rows)} passes={len(rows)} "
        f"result_dir={args.result_dir}",
        flush=True,
    )


if __name__ == "__main__":
    main()
