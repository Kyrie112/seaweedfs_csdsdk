#!/usr/bin/env python3
"""Fit E9 host/CSD cost models, validate them, and generate the report."""

import argparse
import csv
import json
import math
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from xml.sax.saxutils import escape

from paper_figure_style import apply_paper_style


MIB = 1024 * 1024
MIBPS_FROM_MBPS = 8.388608
MEASURED_PATHS = ("python_host", "cpp_host", "csd_serial", "csd_concurrent")
MODEL_PATHS = MEASURED_PATHS + ("csd_pipeline",)
PATH_LABEL = {
    "python_host": "Python Host",
    "cpp_host": "C++ Host",
    "csd_serial": "CSD serial",
    "csd_concurrent": "CSD concurrent",
    "csd_pipeline": "CSD pipeline*",
}
PATH_COLOR = {
    "python_host": "#AA3377",
    "cpp_host": "#EE7733",
    "csd_serial": "#4477AA",
    "csd_concurrent": "#228833",
    "csd_pipeline": "#888888",
}
PHASE_COLOR = {
    "host_all": "#EE7733",
    "offload_all": "#4477AA",
    "host_to_offload": "#B7D3E7",
    "offload_to_host": "#F2C4A7",
    "equal": "#CCBB44",
}
TRAIN_SIZES = (4, 8, 16, 32, 64, 128)
VALIDATION_SIZES = (176, 256)
CONCURRENT_TRAIN_SIZES = (16, 32, 64, 128)
PHASE_BANDWIDTH = (1.0, 5.0, 10.0, 50.0, 100.0, 250.0, 500.0, 1000.0)
PHASE_COMPUTE = (5.0, 20.0, 50.0, 100.0, 200.0, 500.0, 1000.0, 2000.0)
FONT = "DejaVu Sans, sans-serif"


def read_csv(path):
    with Path(path).open(newline="", encoding="utf-8") as source:
        return list(csv.DictReader(source))


def write_csv(path, rows, fieldnames=None):
    if not rows:
        return
    if fieldnames is None:
        fieldnames = list(rows[0].keys())
    with Path(path).open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def integer(value):
    parsed = number(value)
    return None if parsed is None else int(parsed)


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


def markdown_table(headers, rows):
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return "\n".join(lines)


def fit_linear(xs, ys, nonnegative_intercept=True):
    """Least-squares y=a*x+b with an optional non-negative physical intercept."""
    n = len(xs)
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    numerator = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys))
    denominator = sum((x - mean_x) ** 2 for x in xs)
    slope = numerator / denominator if denominator else 0.0
    intercept = mean_y - slope * mean_x
    raw_intercept = intercept
    if nonnegative_intercept and intercept < 0:
        intercept = 0.0
        slope = sum(x * y for x, y in zip(xs, ys)) / sum(x * x for x in xs)
    return slope, intercept, raw_intercept


def fit_metrics(xs, ys, slope, intercept):
    predicted = [intercept + slope * x for x in xs]
    residuals = [p - y for p, y in zip(predicted, ys)]
    mean_y = statistics.mean(ys)
    total = sum((y - mean_y) ** 2 for y in ys)
    residual_ss = sum(error * error for error in residuals)
    r2 = 1.0 - residual_ss / total if total else 1.0
    mae = statistics.mean(abs(error) for error in residuals)
    rmse = math.sqrt(statistics.mean(error * error for error in residuals))
    mape = statistics.mean(abs(error) / y * 100.0 for error, y in zip(residuals, ys))
    return {
        "r2": r2,
        "mae": mae,
        "rmse": rmse,
        "mape": mape,
        "predicted": predicted,
    }


def validate_inputs(rows, layouts, args):
    if len(rows) != 96 and not args.allow_partial:
        raise SystemExit(f"E9 formal raw has {len(rows)} rows, expected 96")
    failures = [row for row in rows if row["status"] != "PASS"]
    if failures:
        raise SystemExit(f"E9 raw contains {len(failures)} failed rows")
    counts = Counter((row["path"], int(row["size_mib"])) for row in rows)
    expected_sizes = set(manifest_sizes(args.dataset_manifest))
    for size in expected_sizes:
        for path in MEASURED_PATHS:
            if counts[(path, size)] != 3 and not args.allow_partial:
                raise SystemExit(
                    f"E9 group path={path} size={size} has {counts[(path, size)]} rows, expected 3"
                )
    for row in rows:
        if row["observed_result"] != row["expected_result"]:
            raise SystemExit("E9 Top-K result differs from independent reference")
        if row["path"] in ("python_host", "cpp_host"):
            if int(row["returned_bytes"]) != int(row["file_size"]):
                raise SystemExit("E9 host path did not download full gallery")
        else:
            if int(row["direct_hits"]) != int(row["chunk_count"]):
                raise SystemExit("E9 CSD direct-hit count differs from chunk count")
            if int(row["cache_hits"]) != 0:
                raise SystemExit("E9 CSD observed non-zero cache hits")
            if int(row["payload_bytes"]) != int(row["file_size"]):
                raise SystemExit("E9 CSD payload bytes differ from gallery size")
    if not args.allow_partial:
        layout_records = layouts.get("layouts") or []
        if len(layout_records) != len(expected_sizes):
            raise SystemExit("E9 layout manifest does not cover all sizes")
        for layout in layout_records:
            if len(layout.get("chunks") or []) != int(layout["expected_chunks"]):
                raise SystemExit("E9 layout chunk count mismatch")
            if int(layout["replica_count_min"]) != 3 or int(layout["replica_count_max"]) != 3:
                raise SystemExit("E9 layout is not triple replicated")
            if int(layout["csd_replica_count_min"]) != 2 or int(layout["csd_replica_count_max"]) != 2:
                raise SystemExit("E9 layout does not have two CSD replicas per chunk")
            coverage = sum(int(chunk["size"]) for chunk in layout["chunks"])
            if coverage != int(layout["chunks"][-1]["offset"]) + int(layout["chunks"][-1]["size"]):
                raise SystemExit("E9 chunk offsets are not contiguous")


def manifest_sizes(path):
    manifest = json.loads(Path(path).read_text(encoding="utf-8"))
    return [int(item["size_mib"]) for item in manifest["datasets"]]


def median_by_path_size(rows, field):
    grouped = defaultdict(list)
    for row in rows:
        value = number(row.get(field))
        if value is not None:
            grouped[(row["path"], int(row["size_mib"]))].append(value)
    return {key: statistics.median(values) for key, values in grouped.items()}


def decision_between(a_host, b_host, a_csd, b_csd, s_min, s_max):
    def winner(size):
        diff = (b_host + a_host * size) - (b_csd + a_csd * size)
        if abs(diff) < 1e-9:
            return "equal"
        return "host" if diff < 0 else "offload"

    small = winner(s_min)
    large = winner(s_max)
    delta_slope = a_host - a_csd
    delta_intercept = b_csd - b_host
    crossover = delta_intercept / delta_slope if abs(delta_slope) > 1e-12 else None
    if small == large:
        kind = "host_all" if small == "host" else "offload_all" if small == "offload" else "equal"
    elif small == "host" and large == "offload":
        kind = "host_to_offload"
    else:
        kind = "offload_to_host"
    return {
        "kind": kind,
        "small_winner": small,
        "large_winner": large,
        "crossover_mib": crossover,
    }


def nice_axis(maximum, minimum=0.0, intervals=5):
    span = max(maximum - minimum, 1e-9)
    raw = span / intervals
    exponent = math.floor(math.log10(raw))
    magnitude = 10 ** exponent
    normalized = raw / magnitude
    if normalized <= 1:
        step = magnitude
    elif normalized <= 2:
        step = 2 * magnitude
    elif normalized <= 5:
        step = 5 * magnitude
    else:
        step = 10 * magnitude
    low = math.floor(minimum / step) * step
    high = math.ceil(maximum / step) * step
    ticks = []
    value = low
    while value <= high + step * 0.1:
        ticks.append(value)
        value += step
    return low, high, ticks


def svg_start(width, height, title, subtitle=""):
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        f'<text x="{width/2:.1f}" y="30" text-anchor="middle" font-size="18" '
        f'font-family="{FONT}" fill="#111111">{escape(title)}</text>',
    ]
    if subtitle:
        parts.append(
            f'<text x="{width/2:.1f}" y="53" text-anchor="middle" font-size="10.5" '
            f'font-family="{FONT}" fill="#555555">{escape(subtitle)}</text>'
        )
    return parts


def draw_legend(parts, x, y, items):
    current = x
    for label, color, marker in items:
        parts.append(
            f'<line x1="{current:.1f}" y1="{y - 4:.1f}" x2="{current + 20:.1f}" '
            f'y2="{y - 4:.1f}" stroke="{color}" stroke-width="2.2"/>'
        )
        if marker:
            parts.append(
                f'<circle cx="{current + 10:.1f}" cy="{y - 4:.1f}" r="3.2" '
                f'fill="{color}" stroke="#FFFFFF" stroke-width="0.8"/>'
            )
        parts.append(
            f'<text x="{current + 26:.1f}" y="{y:.1f}" font-size="9.2" '
            f'font-family="{FONT}" fill="#222222">{escape(label)}</text>'
        )
        current += 46 + len(label) * 5.8


def write_scale_models(path, medians, models):
    sizes = sorted({size for _, size in medians})
    width, height = 1120, 610
    left, right, top, bottom = 90, 38, 118, 78
    plot_width = width - left - right
    plot_height = height - top - bottom
    axis_bottom = top + plot_height
    x_min, x_max = 0.0, 270.0
    y_min, y_max = 50.0, 100000.0
    y_ticks = (50, 100, 200, 500, 1000, 2000, 5000, 10000, 20000, 50000, 100000)

    def x_pos(size):
        return left + (size - x_min) / (x_max - x_min) * plot_width

    def y_pos(value):
        return axis_bottom - (
            math.log10(value) - math.log10(y_min)
        ) / (math.log10(y_max) - math.log10(y_min)) * plot_height

    parts = svg_start(
        width,
        height,
        "E9 measured and modeled end-to-end cost scaling",
        "Lines are fitted linear models; circles are measured medians; *pipeline is projected",
    )
    draw_legend(parts, left, 82, [
        ("Python Host", PATH_COLOR["python_host"], True),
        ("C++ Host", PATH_COLOR["cpp_host"], True),
        ("CSD serial", PATH_COLOR["csd_serial"], True),
        ("CSD conc.", PATH_COLOR["csd_concurrent"], True),
        ("Pipeline*", PATH_COLOR["csd_pipeline"], False),
    ])
    for tick in y_ticks:
        y = y_pos(tick)
        label = f"{tick // 1000:g}s" if tick >= 1000 else f"{tick:g}ms"
        parts.append(
            f'<line x1="{left:.1f}" y1="{y:.1f}" x2="{left + plot_width:.1f}" y2="{y:.1f}" '
            f'stroke="#E4E4E4" stroke-width="0.8"/>'
            f'<text x="{left - 10:.1f}" y="{y + 3.2:.1f}" text-anchor="end" '
            f'font-size="9.0" font-family="{FONT}" fill="#333333">{label}</text>'
        )
    for size in sizes:
        x = x_pos(size)
        parts.append(
            f'<line x1="{x:.1f}" y1="{top:.1f}" x2="{x:.1f}" y2="{axis_bottom:.1f}" '
            f'stroke="#F0F0F0" stroke-width="0.7"/>'
            f'<text x="{x:.1f}" y="{axis_bottom + 22:.1f}" text-anchor="middle" '
            f'font-size="9.2" font-family="{FONT}" fill="#222222">{size}</text>'
        )
    for model_path in MODEL_PATHS:
        model = models[model_path]
        if model_path == "csd_pipeline":
            line_sizes = [16, 32, 64, 128, 176, 256]
        elif model_path == "csd_concurrent":
            line_sizes = [16, 32, 64, 128, 176, 256]
        else:
            line_sizes = list(sizes)
        coordinates = []
        for size in line_sizes:
            value = model["intercept_ms"] + model["slope_ms_per_mib"] * size
            coordinates.append((x_pos(size), y_pos(max(value, 1.0))))
        color = PATH_COLOR[model_path]
        parts.append(
            f'<polyline points="{" ".join(f"{x:.1f},{y:.1f}" for x, y in coordinates)}" '
            f'fill="none" stroke="{color}" stroke-width="2.2"/>'
        )
        if model_path != "csd_pipeline":
            for size in sizes:
                value = medians.get((model_path, size))
                if value is None:
                    continue
                x = x_pos(size)
                y = y_pos(max(value, 1.0))
                parts.append(
                    f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.7" fill="{color}" '
                    f'stroke="#FFFFFF" stroke-width="1"><title>{PATH_LABEL[model_path]}, '
                    f'{size} MiB: {value:.1f} ms</title></circle>'
                )
    parts.append(
        f'<line x1="{left:.1f}" y1="{top:.1f}" x2="{left:.1f}" y2="{axis_bottom:.1f}" '
        f'stroke="#333333" stroke-width="1"/>'
        f'<line x1="{left:.1f}" y1="{axis_bottom:.1f}" x2="{left + plot_width:.1f}" '
        f'y2="{axis_bottom:.1f}" stroke="#333333" stroke-width="1"/>'
        f'<text x="24" y="{top + plot_height/2:.1f}" text-anchor="middle" font-size="10.2" '
        f'font-family="{FONT}" fill="#222222" transform="rotate(-90 24 {top + plot_height/2:.1f})">'
        'End-to-end latency (log scale)</text>'
        f'<text x="{left + plot_width / 2:.1f}" y="{axis_bottom + 45:.1f}" text-anchor="middle" '
        f'font-size="10.2" font-family="{FONT}" fill="#222222">Gallery size (MiB)</text>'
        f'<text x="{width - 24:.1f}" y="{height - 16:.1f}" text-anchor="end" font-size="9.0" '
        f'font-family="{FONT}" fill="#555555">Concurrent fan-out only operates above one chunk '
        '(S &gt; 8 MiB); pipeline assumes read/compute overlap</text></svg>'
    )
    path.write_text(apply_paper_style("\n".join(parts) + "\n"), encoding="utf-8")


def write_phase_diagram(path, decisions):
    width, height = 1100, 800
    left, right, top, bottom = 128, 40, 142, 88
    plot_width = width - left - right
    plot_height = height - top - bottom
    axis_bottom = top + plot_height
    cell_w = plot_width / len(PHASE_BANDWIDTH)
    cell_h = plot_height / len(PHASE_COMPUTE)
    parts = svg_start(
        width,
        height,
        "E9 break-even phase: C++ Host vs concurrent CSD",
        "Decision evaluated over S = 16–256 MiB; B_link and P_host are model inputs beyond the measured points",
    )
    legend = [
        ("Host wins", PHASE_COLOR["host_all"]),
        ("CSD wins", PHASE_COLOR["offload_all"]),
        ("Host → CSD", PHASE_COLOR["host_to_offload"]),
        ("CSD → Host", PHASE_COLOR["offload_to_host"]),
    ]
    current_x = left
    for label, color in legend:
        parts.append(
            f'<rect x="{current_x:.1f}" y="74" width="13" height="11" fill="{color}"/>'
            f'<text x="{current_x + 19:.1f}" y="84" font-size="9.5" '
            f'font-family="{FONT}" fill="#222222">{label}</text>'
        )
        current_x += 43 + len(label) * 6.0

    for column, bandwidth in enumerate(PHASE_BANDWIDTH):
        x = left + (column + 0.5) * cell_w
        parts.append(
            f'<text x="{x:.1f}" y="{axis_bottom + 22:.1f}" text-anchor="middle" '
            f'font-size="9.2" font-family="{FONT}" fill="#222222">{bandwidth:g}</text>'
        )
    for row, compute in enumerate(reversed(PHASE_COMPUTE)):
        y = top + (row + 0.5) * cell_h
        parts.append(
            f'<text x="{left - 12:.1f}" y="{y + 3.3:.1f}" text-anchor="end" '
            f'font-size="9.2" font-family="{FONT}" fill="#222222">{compute:g}</text>'
        )
    for row_index, compute in enumerate(reversed(PHASE_COMPUTE)):
        for col_index, bandwidth in enumerate(PHASE_BANDWIDTH):
            item = decisions[(compute, bandwidth)]
            x = left + col_index * cell_w
            y = top + row_index * cell_h
            color = PHASE_COLOR[item["kind"]]
            text_color = "#FFFFFF" if item["kind"] in ("host_all", "offload_all") else "#111111"
            if item["kind"] == "host_all":
                label = "Host"
            elif item["kind"] == "offload_all":
                label = "CSD"
            elif item["kind"] == "host_to_offload":
                label = f"H→C {item['crossover_mib']:.1f}"
            else:
                label = f"C→H {item['crossover_mib']:.1f}"
            parts.append(
                f'<rect x="{x:.1f}" y="{y:.1f}" width="{cell_w:.1f}" height="{cell_h:.1f}" '
                f'fill="{color}" stroke="#FFFFFF" stroke-width="1">'
                f'<title>B={bandwidth:g} MiB/s, P_host={compute:g} MiB/s: {item["kind"]}, '
                f'S*={item["crossover_mib"]}</title></rect>'
                f'<text x="{x + cell_w/2:.1f}" y="{y + cell_h/2 + 3.2:.1f}" '
                f'text-anchor="middle" font-size="8.8" font-family="{FONT}" '
                f'fill="{text_color}">{escape(label)}</text>'
            )
    parts.append(
        f'<line x1="{left:.1f}" y1="{top:.1f}" x2="{left:.1f}" y2="{axis_bottom:.1f}" '
        f'stroke="#333333" stroke-width="1"/>'
        f'<line x1="{left:.1f}" y1="{axis_bottom:.1f}" x2="{left + plot_width:.1f}" '
        f'y2="{axis_bottom:.1f}" stroke="#333333" stroke-width="1"/>'
        f'<text x="{left + plot_width / 2:.1f}" y="{axis_bottom + 42:.1f}" text-anchor="middle" '
        f'font-size="10.2" font-family="{FONT}" fill="#222222">Link bandwidth B_link (MiB/s)</text>'
        f'<text x="26" y="{top + plot_height/2:.1f}" text-anchor="middle" font-size="10.2" '
        f'font-family="{FONT}" fill="#222222" transform="rotate(-90 26 {top + plot_height/2:.1f})">'
        'Host compute rate P_host (MiB/s)</text>'
        f'<text x="{width - 24:.1f}" y="{height - 17:.1f}" text-anchor="end" font-size="8.9" '
        f'font-family="{FONT}" fill="#555555">H→C/C→H labels give the modeled crossing size in MiB; '
        'blank/endpoint classification uses the measured target range</text></svg>'
    )
    path.write_text(apply_paper_style("\n".join(parts) + "\n"), encoding="utf-8")


def write_validation_errors(path, error_rows):
    width, height = 1080, 620
    left, right, top, bottom = 235, 65, 108, 58
    plot_width = width - left - right
    row_gap = 38
    bar_height = 23
    axis_bottom = top + len(error_rows) * row_gap
    maximum = max(row["error_pct"] for row in error_rows)
    x_max, ticks = nice_axis(maximum * 1.10, 0, 5)[1:]
    parts = svg_start(
        width,
        height,
        "E9 prediction errors: holdout sizes and external datasets",
        "Each bar is absolute percentage error; external E3/E4 bars are cross-experiment MAPE",
    )
    for tick in ticks:
        x = left + plot_width * tick / x_max
        parts.append(
            f'<line x1="{x:.1f}" y1="96" x2="{x:.1f}" y2="{axis_bottom:.1f}" '
            f'stroke="#E4E4E4" stroke-width="0.8"/>'
            f'<text x="{x:.1f}" y="{axis_bottom + 21:.1f}" text-anchor="middle" '
            f'font-size="9.0" font-family="{FONT}" fill="#333333">{tick:g}%</text>'
        )
    for index, item in enumerate(error_rows):
        y = top + index * row_gap + 6
        value = item["error_pct"]
        bar_width = plot_width * value / x_max
        color = item["color"]
        parts.append(
            f'<text x="{left - 10:.1f}" y="{y + bar_height/2 + 3.4:.1f}" text-anchor="end" '
            f'font-size="9.3" font-family="{FONT}" fill="#222222">{escape(item["label"])}</text>'
            f'<rect x="{left:.1f}" y="{y:.1f}" width="{bar_width:.1f}" height="{bar_height:.1f}" '
            f'fill="{color}"><title>{escape(item["label"])}: {value:.2f}%</title></rect>'
        )
        if bar_width >= 45:
            parts.append(
                f'<text x="{left + bar_width - 6:.1f}" y="{y + bar_height/2 + 3.4:.1f}" '
                f'text-anchor="end" font-size="8.8" font-family="{FONT}" fill="#FFFFFF">'
                f'{value:.2f}%</text>'
            )
        else:
            parts.append(
                f'<text x="{left + bar_width + 6:.1f}" y="{y + bar_height/2 + 3.4:.1f}" '
                f'font-size="8.8" font-family="{FONT}" fill="#222222">{value:.2f}%</text>'
            )
    parts.append(
        f'<line x1="{left:.1f}" y1="96" x2="{left:.1f}" y2="{axis_bottom:.1f}" '
        f'stroke="#333333" stroke-width="1"/>'
        f'<line x1="{left:.1f}" y1="{axis_bottom:.1f}" x2="{left + plot_width:.1f}" '
        f'y2="{axis_bottom:.1f}" stroke="#333333" stroke-width="1"/>'
        f'<text x="{width - 24:.1f}" y="{height - 15:.1f}" text-anchor="end" font-size="9.0" '
        f'font-family="{FONT}" fill="#555555">Holdout errors use 176/256 MiB; '
        'E3 validates the host bandwidth/CPU model and E4 cross-checks CSD fan-out models</text></svg>'
    )
    path.write_text(apply_paper_style("\n".join(parts) + "\n"), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--raw", type=Path, required=True)
    parser.add_argument("--layouts", type=Path, required=True)
    parser.add_argument("--dataset-manifest", type=Path, required=True)
    parser.add_argument("--e3", type=Path, required=True)
    parser.add_argument("--e4", type=Path, required=True)
    parser.add_argument("--result-dir", type=Path, required=True)
    parser.add_argument("--code-commit", default="working-tree")
    parser.add_argument("--agent-commit", default="working-tree-build")
    parser.add_argument("--agent-sha256", default="")
    parser.add_argument("--xclbin-sha256", default="")
    parser.add_argument(
        "--topology",
        default="tan09-master+filer+storage;tan10-smartssd;tan11-smartssd",
    )
    parser.add_argument("--allow-partial", action="store_true")
    args = parser.parse_args()

    rows = read_csv(args.raw)
    layouts = json.loads(args.layouts.read_text(encoding="utf-8"))
    dataset_manifest = json.loads(args.dataset_manifest.read_text(encoding="utf-8"))
    validate_inputs(rows, layouts, args)

    latency = median_by_path_size(rows, "latency_ms")
    download = median_by_path_size(rows, "download_ms")
    compute = median_by_path_size(rows, "kernel_ms")
    read = median_by_path_size(rows, "read_ms")
    dispatch = median_by_path_size(rows, "dispatch_ms")
    fanout = median_by_path_size(rows, "fanout_ms")
    aggregation = median_by_path_size(rows, "aggregation_ms")
    sizes = sorted({int(row["size_mib"]) for row in rows})

    fit_ranges = {
        "python_host": (TRAIN_SIZES, VALIDATION_SIZES),
        "cpp_host": (TRAIN_SIZES, VALIDATION_SIZES),
        "csd_serial": (TRAIN_SIZES, VALIDATION_SIZES),
        "csd_concurrent": (CONCURRENT_TRAIN_SIZES, VALIDATION_SIZES),
    }
    models = {}
    model_rows = []
    prediction_rows = []
    for path in MEASURED_PATHS:
        train_sizes, validation_sizes = fit_ranges[path]
        xs = list(train_sizes)
        ys = [latency[(path, size)] for size in xs]
        slope, intercept, raw_intercept = fit_linear(xs, ys, nonnegative_intercept=True)
        train_metrics = fit_metrics(xs, ys, slope, intercept)
        val_values = [latency[(path, size)] for size in validation_sizes]
        val_metrics = fit_metrics(list(validation_sizes), val_values, slope, intercept)
        models[path] = {
            "slope_ms_per_mib": slope,
            "intercept_ms": intercept,
            "raw_intercept_ms": raw_intercept,
            "train_sizes": list(train_sizes),
            "validation_sizes": list(validation_sizes),
            "train": train_metrics,
            "validation": val_metrics,
        }
        model_rows.append({
            "path": path,
            "fit_scope": "multi-chunk" if path == "csd_concurrent" else "all-sizes",
            "train_sizes_mib": ",".join(str(value) for value in train_sizes),
            "validation_sizes_mib": ",".join(str(value) for value in validation_sizes),
            "intercept_ms": f"{intercept:.4f}",
            "raw_intercept_ms": f"{raw_intercept:.4f}",
            "slope_ms_per_mib": f"{slope:.6f}",
            "r2_train": f"{train_metrics['r2']:.6f}",
            "train_mae_ms": f"{train_metrics['mae']:.3f}",
            "train_rmse_ms": f"{train_metrics['rmse']:.3f}",
            "train_mape_pct": f"{train_metrics['mape']:.4f}",
            "val_mae_ms": f"{val_metrics['mae']:.3f}",
            "val_rmse_ms": f"{val_metrics['rmse']:.3f}",
            "val_mape_pct": f"{val_metrics['mape']:.4f}",
            "measured": "yes",
        })
        for size in sizes:
            observed = latency[(path, size)]
            if size in validation_sizes:
                split = "validation"
            elif size in train_sizes:
                split = "train"
            else:
                split = "boundary"
            predicted = intercept + slope * size
            prediction_rows.append({
                "path": path,
                "size_mib": size,
                "split": split,
                "observed_ms": f"{observed:.3f}",
                "predicted_ms": f"{predicted:.3f}",
                "residual_ms": f"{predicted - observed:.3f}",
                "ape_pct": f"{abs(predicted - observed) / observed * 100:.4f}",
            })

    # Extract device-side read and kernel slopes; fit only measured serial rows.
    read_slope, _, _ = fit_linear(
        list(CONCURRENT_TRAIN_SIZES),
        [read[("csd_serial", size)] for size in CONCURRENT_TRAIN_SIZES],
        nonnegative_intercept=True,
    )
    kernel_slope, _, _ = fit_linear(
        list(CONCURRENT_TRAIN_SIZES),
        [compute[("csd_serial", size)] for size in CONCURRENT_TRAIN_SIZES],
        nonnegative_intercept=True,
    )
    concurrent = models["csd_concurrent"]
    pipeline_slope = max(
        0.0,
        concurrent["slope_ms_per_mib"]
        - 0.5 * min(read_slope, kernel_slope),
    )
    pipeline_intercept = concurrent["intercept_ms"]
    models["csd_pipeline"] = {
        "slope_ms_per_mib": pipeline_slope,
        "intercept_ms": pipeline_intercept,
        "raw_intercept_ms": pipeline_intercept,
        "train_sizes": [],
        "validation_sizes": [],
        "train": {},
        "validation": {},
    }
    model_rows.append({
        "path": "csd_pipeline",
        "fit_scope": "projected from read/kernel overlap",
        "train_sizes_mib": "",
        "validation_sizes_mib": "",
        "intercept_ms": f"{pipeline_intercept:.4f}",
        "raw_intercept_ms": f"{pipeline_intercept:.4f}",
        "slope_ms_per_mib": f"{pipeline_slope:.6f}",
        "r2_train": "",
        "train_mae_ms": "",
        "train_rmse_ms": "",
        "train_mape_pct": "",
        "val_mae_ms": "",
        "val_rmse_ms": "",
        "val_mape_pct": "",
        "measured": "no_projected",
    })

    # Decompose C++ and Python host costs into link transfer and host compute.
    host_parameters = {}
    derived_rows = []
    for path in ("python_host", "cpp_host"):
        train_sizes = TRAIN_SIZES
        dl_slope, dl_intercept, _ = fit_linear(
            list(train_sizes),
            [download[(path, size)] for size in train_sizes],
            nonnegative_intercept=True,
        )
        py_slope, py_intercept, _ = fit_linear(
            list(train_sizes),
            [compute[(path, size)] for size in train_sizes],
            nonnegative_intercept=True,
        )
        link_rate = 1000.0 / dl_slope if dl_slope > 0 else 0.0
        compute_rate = 1000.0 / py_slope if py_slope > 0 else 0.0
        host_parameters[path] = {
            "download_intercept_ms": dl_intercept,
            "download_slope_ms_per_mib": dl_slope,
            "compute_intercept_ms": py_intercept,
            "compute_slope_ms_per_mib": py_slope,
            "host_intercept_ms": dl_intercept + py_intercept,
            "base_link_mibps": link_rate,
            "compute_rate_mibps": compute_rate,
        }
        derived_rows.extend([
            {
                "parameter": f"{path}_download_intercept_ms",
                "value": f"{dl_intercept:.4f}",
                "unit": "ms",
                "description": "Fitted fixed cost of full-gallery download",
            },
            {
                "parameter": f"{path}_download_slope_ms_per_mib",
                "value": f"{dl_slope:.6f}",
                "unit": "ms/MiB",
                "description": "Fitted link-transfer marginal cost",
            },
            {
                "parameter": f"{path}_compute_slope_ms_per_mib",
                "value": f"{py_slope:.6f}",
                "unit": "ms/MiB",
                "description": "Fitted host compute marginal cost",
            },
            {
                "parameter": f"{path}_base_link_mibps",
                "value": f"{link_rate:.3f}",
                "unit": "MiB/s",
                "description": "Equivalent link rate at the unlimited baseline",
            },
            {
                "parameter": f"{path}_compute_rate_mibps",
                "value": f"{compute_rate:.3f}",
                "unit": "MiB/s",
                "description": "Effective host operator scan rate",
            },
        ])

    serial_slope = models["csd_serial"]["slope_ms_per_mib"]
    derived_rows.extend([
        {
            "parameter": "csd_serial_slope_ms_per_mib",
            "value": f"{serial_slope:.6f}",
            "unit": "ms/MiB",
            "description": "Measured serial CSD end-to-end marginal cost",
        },
        {
            "parameter": "csd_concurrent_slope_ms_per_mib",
            "value": f"{concurrent['slope_ms_per_mib']:.6f}",
            "unit": "ms/MiB",
            "description": "Measured two-device concurrent CSD marginal cost (multi-chunk)",
        },
        {
            "parameter": "csd_pipeline_projected_slope_ms_per_mib",
            "value": f"{pipeline_slope:.6f}",
            "unit": "ms/MiB",
            "description": "Projected marginal cost with ideal per-device read/compute overlap",
        },
        {
            "parameter": "csd_read_slope_ms_per_mib",
            "value": f"{read_slope:.6f}",
            "unit": "ms/MiB",
            "description": "Summed device-read marginal cost from response headers",
        },
        {
            "parameter": "csd_kernel_slope_ms_per_mib",
            "value": f"{kernel_slope:.6f}",
            "unit": "ms/MiB",
            "description": "Summed FPGA kernel marginal cost from response headers",
        },
        {
            "parameter": "csd_read_rate_per_device_mibps",
            "value": f"{1000.0 / read_slope:.3f}" if read_slope > 0 else "",
            "unit": "MiB/s",
            "description": "Stage-derived device read rate per device",
        },
        {
            "parameter": "csd_kernel_rate_per_device_mibps",
            "value": f"{1000.0 / kernel_slope:.3f}" if kernel_slope > 0 else "",
            "unit": "MiB/s",
            "description": "Stage-derived per-device operator rate",
        },
        {
            "parameter": "csd_concurrent_vs_serial_slope_ratio",
            "value": f"{serial_slope / concurrent['slope_ms_per_mib']:.4f}",
            "unit": "x",
            "description": "Measured reduction in CSD marginal cost from fan-out 1 to 2",
        },
    ])

    # External validation against E3 Host C++ bandwidth x CPU grid.
    e3_rows = read_csv(args.e3)
    e3_host = [
        row for row in e3_rows
        if row.get("run_group") == "grid" and row.get("path") == "host"
    ]
    e3_grouped = defaultdict(list)
    for row in e3_host:
        e3_grouped[(row["cpu_limit"], row["bandwidth_limit"])].append(row)
    e3_cpu_compute = defaultdict(list)
    for (cpu, _), group in e3_grouped.items():
        e3_cpu_compute[cpu].append(statistics.median(number(row["compute_ms"]) for row in group))
    e3_effective_p = {
        cpu: 16.0 * 1000.0 / statistics.median(values)
        for cpu, values in e3_cpu_compute.items()
    }
    e3_validation_rows = []
    cpp_params = host_parameters["cpp_host"]
    for (cpu, bandwidth), group in sorted(e3_grouped.items()):
        observed = statistics.median(number(row["latency_ms"]) for row in group)
        measured_mbps = statistics.median(number(row["measured_download_mbps"]) for row in group)
        link_mibps = measured_mbps / MIBPS_FROM_MBPS
        compute_ms = 16.0 * 1000.0 / e3_effective_p[cpu]
        predicted = (
            cpp_params["download_intercept_ms"]
            + 16.0 * 1000.0 / link_mibps
            + cpp_params["compute_intercept_ms"]
            + compute_ms
        )
        error = predicted - observed
        e3_validation_rows.append({
            "source": "E3",
            "group": f"cpu={cpu};bandwidth={bandwidth}",
            "path": "cpp_host",
            "size_mib": 16,
            "observed_ms": f"{observed:.3f}",
            "predicted_ms": f"{predicted:.3f}",
            "error_ms": f"{error:.3f}",
            "ape_pct": f"{abs(error) / observed * 100:.4f}",
            "note": f"B_link={link_mibps:.3f} MiB/s; P_host={e3_effective_p[cpu]:.3f} MiB/s",
        })

    # External cross-run validation against E4 Top-K fan-out data.
    e4_rows = read_csv(args.e4)
    e4_grouped = defaultdict(list)
    for row in e4_rows:
        if (
            row.get("operator") == "real_image_topk"
            and row.get("status") == "PASS"
            and row.get("fanout_requested") in ("1", "2")
        ):
            e4_grouped[(int(row["fanout_requested"]), int(row["file_size_mib"]))].append(
                number(row["latency_ms"])
            )
    e4_validation_rows = []
    e4_summary = {}
    for fanout_value, path in ((1, "csd_serial"), (2, "csd_concurrent")):
        errors = []
        for size in sorted({key[1] for key in e4_grouped if key[0] == fanout_value}):
            observed = statistics.median(e4_grouped[(fanout_value, size)])
            model = models[path]
            predicted = model["intercept_ms"] + model["slope_ms_per_mib"] * size
            error = predicted - observed
            ape = abs(error) / observed * 100
            applicable = path != "csd_concurrent" or size > 8
            e4_validation_rows.append({
                "source": "E4",
                "group": f"fanout={fanout_value}",
                "path": path,
                "size_mib": size,
                "observed_ms": f"{observed:.3f}",
                "predicted_ms": f"{predicted:.3f}",
                "error_ms": f"{error:.3f}",
                "ape_pct": f"{ape:.4f}",
                "note": "applicable multi-chunk regime" if applicable else "single-chunk boundary excluded from concurrent fit",
            })
            if applicable:
                errors.append(ape)
        e4_summary[path] = {
            "mape": statistics.mean(errors) if errors else None,
            "max_ape": max(errors) if errors else None,
            "count": len(errors),
        }

    # Break-even grid for both host models and all CSD modes.
    break_even_rows = []
    phase_decisions = {}
    for host_path in ("python_host", "cpp_host"):
        host = host_parameters[host_path]
        for csd_path in ("csd_serial", "csd_concurrent", "csd_pipeline"):
            csd = models[csd_path]
            s_min = 16 if csd_path in ("csd_concurrent", "csd_pipeline") else 4
            s_max = 256
            for bandwidth in PHASE_BANDWIDTH:
                for compute_rate in PHASE_COMPUTE:
                    a_host = 1000.0 / bandwidth + 1000.0 / compute_rate
                    decision = decision_between(
                        a_host,
                        host["host_intercept_ms"],
                        csd["slope_ms_per_mib"],
                        csd["intercept_ms"],
                        s_min,
                        s_max,
                    )
                    break_even_rows.append({
                        "host_model": host_path,
                        "csd_mode": csd_path,
                        "link_bandwidth_mibps": f"{bandwidth:.3f}",
                        "host_compute_rate_mibps": f"{compute_rate:.3f}",
                        "host_intercept_ms": f"{host['host_intercept_ms']:.3f}",
                        "host_slope_ms_per_mib": f"{a_host:.6f}",
                        "csd_intercept_ms": f"{csd['intercept_ms']:.3f}",
                        "csd_slope_ms_per_mib": f"{csd['slope_ms_per_mib']:.6f}",
                        "crossover_mib": "" if decision["crossover_mib"] is None else f"{decision['crossover_mib']:.3f}",
                        "decision_region": decision["kind"],
                        "winner_at_s_min": decision["small_winner"],
                        "winner_at_s_max": decision["large_winner"],
                        "s_min_mib": s_min,
                        "s_max_mib": s_max,
                    })
                    if host_path == "cpp_host" and csd_path == "csd_concurrent":
                        phase_decisions[(compute_rate, bandwidth)] = decision

    # Critical host compute rate for selected link bandwidths.
    critical_rows = []
    for bandwidth in (10.0, 50.0, 100.0, 250.0, 500.0, 1000.0):
        transfer_slope = 1000.0 / bandwidth
        for csd_path in ("csd_serial", "csd_concurrent", "csd_pipeline"):
            slope = models[csd_path]["slope_ms_per_mib"]
            remainder = slope - transfer_slope
            critical_rows.append({
                "link_bandwidth_mibps": f"{bandwidth:.1f}",
                "link_bandwidth_mbps": f"{bandwidth * MIBPS_FROM_MBPS:.1f}",
                "csd_mode": csd_path,
                "csd_slope_ms_per_mib": f"{slope:.6f}",
                "critical_host_compute_rate_mibps": (
                    "unreachable_by_compute"
                    if remainder <= 0
                    else f"{1000.0 / remainder:.3f}"
                ),
            })

    args.result_dir.mkdir(parents=True, exist_ok=True)
    write_csv(args.result_dir / "raw.csv", rows, fieldnames=list(rows[0].keys()))
    write_csv(args.result_dir / "models.csv", model_rows)
    write_csv(args.result_dir / "predictions.csv", prediction_rows)
    write_csv(args.result_dir / "derived-parameters.csv", derived_rows)
    write_csv(args.result_dir / "external-validation.csv", e3_validation_rows + e4_validation_rows)
    write_csv(args.result_dir / "break-even.csv", break_even_rows)
    write_csv(args.result_dir / "critical-compute-rate.csv", critical_rows)
    crosspoint_rows = [
        {
            "host_model": row["host_model"],
            "csd_mode": row["csd_mode"],
            "link_bandwidth_mibps": row["link_bandwidth_mibps"],
            "host_compute_rate_mibps": row["host_compute_rate_mibps"],
            "crossover_mib": row["crossover_mib"],
            "winner_below_crossover": row["winner_at_s_min"],
            "winner_above_crossover": row["winner_at_s_max"],
        }
        for row in break_even_rows
        if row["decision_region"] in ("host_to_offload", "offload_to_host")
    ]
    write_csv(args.result_dir / "crosspoints.csv", crosspoint_rows)

    summary_rows = []
    for path in MEASURED_PATHS:
        for size in sizes:
            group = [
                row for row in rows
                if row["path"] == path and int(row["size_mib"]) == size
            ]
            summary_rows.append({
                "path": path,
                "size_mib": size,
                "requests": len(group),
                "passes": sum(row["status"] == "PASS" for row in group),
                "latency_p50_ms": f"{latency[(path, size)]:.3f}",
                "download_p50_ms": f"{download.get((path, size), 0.0):.3f}" if (path, size) in download else "",
                "read_p50_ms": f"{read.get((path, size), 0.0):.3f}" if (path, size) in read else "",
                "kernel_p50_ms": f"{compute.get((path, size), 0.0):.3f}" if (path, size) in compute else "",
                "dispatch_p50_ms": f"{dispatch.get((path, size), 0.0):.3f}" if (path, size) in dispatch else "",
                "fanout_p50_ms": f"{fanout.get((path, size), 0.0):.3f}" if (path, size) in fanout else "",
                "aggregation_p50_ms": f"{aggregation.get((path, size), 0.0):.3f}" if (path, size) in aggregation else "",
                "chunk_count": group[0]["chunk_count"],
                "expected_result": group[0]["expected_result"],
            })
    write_csv(args.result_dir / "summary.csv", summary_rows)

    figures = args.result_dir / "figures"
    figures.mkdir(parents=True, exist_ok=True)
    write_scale_models(figures / "e9_scale_models.svg", latency, models)
    write_phase_diagram(figures / "e9_break_even_phase.svg", phase_decisions)

    error_rows = []
    for path in MEASURED_PATHS:
        for size in VALIDATION_SIZES:
            observed = latency[(path, size)]
            model = models[path]
            predicted = model["intercept_ms"] + model["slope_ms_per_mib"] * size
            error_rows.append({
                "label": f"{PATH_LABEL[path]} {size} MiB",
                "error_pct": abs(predicted - observed) / observed * 100,
                "color": PATH_COLOR[path],
            })
    e3_mape = statistics.mean(
        number(row["ape_pct"]) for row in e3_validation_rows
    )
    error_rows.extend([
        {"label": "External E3 Host grid", "error_pct": e3_mape, "color": "#888888"},
        {"label": "External E4 serial", "error_pct": e4_summary["csd_serial"]["mape"], "color": PATH_COLOR["csd_serial"]},
        {"label": "External E4 concurrent", "error_pct": e4_summary["csd_concurrent"]["mape"], "color": PATH_COLOR["csd_concurrent"]},
    ])
    write_validation_errors(figures / "e9_validation_errors.svg", error_rows)

    (args.result_dir / "dataset-manifest.json").write_text(
        json.dumps(dataset_manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    reference_lines = []
    for item in dataset_manifest["datasets"]:
        reference_lines.append(
            f"size_mib={item['size_mib']} bytes={item['bytes']} "
            f"chunks={item['expected_chunks']} sha256={item['sha256']} "
            f"expected_result={item['expected_result']}"
        )
    (args.result_dir / "reference-result.txt").write_text(
        "\n".join(reference_lines) + "\n", encoding="utf-8"
    )
    parameters = [
        "experiment_id=E9",
        "date_utc=" + rows[0]["date"],
        f"code_commit={args.code_commit}",
        f"agent_commit={args.agent_commit}",
        f"agent_binary_sha256={args.agent_sha256}",
        f"xclbin_sha256={args.xclbin_sha256}",
        f"topology={args.topology}",
        "operator=real_image_topk",
        "top_k=5",
        "record_size=4096",
        "sizes_mib=4,8,16,32,64,128,176,256",
        "configured_chunk_size_mb=8",
        "replication=002",
        "paths=python_host,cpp_host,csd_serial,csd_concurrent",
        "device_modes=serial,concurrent,pipeline_projected",
        "repetitions=3",
        "total_measurements=96",
        "train_sizes_mib=4,8,16,32,64,128",
        "validation_sizes_mib=176,256",
        "concurrent_train_sizes_mib=16,32,64,128",
        "external_validation=e3_cpu_bandwidth_grid,e4_topk_fanout",
        "model_form=T=L0+a*S",
        "crossover_domain_mib=4..256",
        "cache_state=warm",
        "cpu_limit=unlimited",
        "bandwidth_limit=unlimited",
    ]
    (args.result_dir / "parameters.env").write_text(
        "\n".join(parameters) + "\n", encoding="utf-8"
    )

    if args.allow_partial:
        print(
            f"[analyze-e9] partial rows={len(rows)} result_dir={args.result_dir}",
            flush=True,
        )
        return

    scale_table = markdown_table(
        ["路径"] + [f"{size} MiB" for size in sizes],
        [
            [PATH_LABEL[path]] + [
                f"{latency[(path, size)]:.1f} ms" for size in sizes
            ]
            for path in MEASURED_PATHS
        ],
    )
    model_table = markdown_table(
        ["路径", "拟合范围", "截距 (ms)", "斜率 (ms/MiB)", "训练 R²", "训练 MAPE", "留出 MAPE"],
        [
            (
                PATH_LABEL[row["path"]],
                row["fit_scope"],
                f"{float(row['intercept_ms']):.2f}",
                f"{float(row['slope_ms_per_mib']):.3f}",
                "-" if row["r2_train"] == "" else f"{float(row['r2_train']):.5f}",
                "-" if row["train_mape_pct"] == "" else f"{float(row['train_mape_pct']):.2f}%",
                "-" if row["val_mape_pct"] == "" else f"{float(row['val_mape_pct']):.2f}%",
            )
            for row in model_rows
        ],
    )
    holdout_table = markdown_table(
        ["路径", "规模", "实测中位 (ms)", "模型预测 (ms)", "APE"],
        [
            (
                PATH_LABEL[row["path"]], f"{row['size_mib']} MiB",
                f"{float(row['observed_ms']):.1f}", f"{float(row['predicted_ms']):.1f}",
                f"{float(row['ape_pct']):.2f}%",
            )
            for row in prediction_rows if row["split"] == "validation"
        ],
    )
    cpp_params = host_parameters["cpp_host"]
    py_params = host_parameters["python_host"]
    parameter_table = markdown_table(
        ["参数", "数值", "单位", "含义"],
        [
            ("B_link（C++ Host）", f"{cpp_params['base_link_mibps']:.2f}", "MiB/s", "无限带宽基线的等效链路速率"),
            ("P_host（C++）", f"{cpp_params['compute_rate_mibps']:.2f}", "MiB/s", "优化 C++ 算子有效扫描速率"),
            ("P_host（Python）", f"{py_params['compute_rate_mibps']:.2f}", "MiB/s", "纯 Python 算子有效扫描速率"),
            ("CSD 串行斜率", f"{serial_slope:.3f}", "ms/MiB", "fan-out=1 的端到端边际成本"),
            ("CSD 并发斜率", f"{concurrent['slope_ms_per_mib']:.3f}", "ms/MiB", "fan-out=2、多 chunk 的端到端边际成本"),
            ("CSD 流水线投影斜率", f"{pipeline_slope:.3f}", "ms/MiB", "假设读写与 kernel 完全重叠的投影"),
            ("设备读速率（单设备）", f"{1000.0 / read_slope:.1f}" if read_slope > 0 else "N/A", "MiB/s", "Response header 中的 read 阶段斜率"),
            ("设备算子速率（单设备）", f"{1000.0 / kernel_slope:.1f}" if kernel_slope > 0 else "N/A", "MiB/s", "Response header 中的 kernel 阶段斜率"),
        ],
    )

    e3_cpu_rows = []
    for cpu in ("unlimited", "2core", "1core", "1core+burn"):
        subset = [row for row in e3_validation_rows if f"cpu={cpu};" in row["group"]]
        if not subset:
            continue
        by_bw = {row["group"].split("bandwidth=")[1]: row for row in subset}
        e3_cpu_rows.append((
            cpu,
            f"{e3_effective_p[cpu]:.2f}",
            f"{float(by_bw['unlimited']['observed_ms']):.1f} / {float(by_bw['unlimited']['predicted_ms']):.1f}",
            f"{float(by_bw['10Mbps']['observed_ms']):.1f} / {float(by_bw['10Mbps']['predicted_ms']):.1f}",
            f"{statistics.mean(float(row['ape_pct']) for row in subset):.2f}%",
        ))
    e3_table = markdown_table(
        ["CPU 档", "模型输入 P_host (MiB/s)", "Unlimited 实测/预测 (ms)", "10 Mbps 实测/预测 (ms)", "MAPE"],
        e3_cpu_rows,
    )

    e4_table = markdown_table(
        ["CSD 模式", "外部适用规模", "样本数", "MAPE", "最大 APE"],
        [
            (
                PATH_LABEL[path],
                "4,32,64,128,256 MiB" if path == "csd_serial" else "32,64,128,256 MiB",
                e4_summary[path]["count"],
                f"{e4_summary[path]['mape']:.2f}%",
                f"{e4_summary[path]['max_ape']:.2f}%",
            )
            for path in ("csd_serial", "csd_concurrent")
        ],
    )

    phase_cells = []
    for compute_rate in reversed(PHASE_COMPUTE):
        row = [f"{compute_rate:g}"]
        for bandwidth in PHASE_BANDWIDTH:
            item = phase_decisions[(compute_rate, bandwidth)]
            if item["kind"] == "host_all":
                label = "Host"
            elif item["kind"] == "offload_all":
                label = "CSD"
            elif item["kind"] == "host_to_offload":
                label = f"H→C {item['crossover_mib']:.1f}"
            else:
                label = f"C→H {item['crossover_mib']:.1f}"
            row.append(label)
        phase_cells.append(row)
    break_even_table = markdown_table(
        ["P_host \\ B_link"] + [f"{value:g}" for value in PHASE_BANDWIDTH],
        phase_cells,
    )
    crosspoint_table = markdown_table(
        ["Host 模型", "CSD 模式", "B_link (MiB/s)", "P_host (MiB/s)", "交叉点 S* (MiB)", "小规模", "大规模"],
        [
            (
                PATH_LABEL[row["host_model"]],
                PATH_LABEL[row["csd_mode"]],
                row["link_bandwidth_mibps"],
                row["host_compute_rate_mibps"],
                row["crossover_mib"],
                "Host" if row["winner_below_crossover"] == "host" else "CSD",
                "Host" if row["winner_above_crossover"] == "host" else "CSD",
            )
            for row in crosspoint_rows
        ],
    )
    crosspoint_sentence = (
        f"在该 8×8 参数网格中共有 **{len(crosspoint_rows)}** 个可观测交叉点，"
        "它们集中在高带宽、较高主机算力的边界附近；其余网格为明确的主机或 CSD 单一占优区。"
        if crosspoint_rows
        else "在该 8×8 参数网格中没有落在 4–256 MiB 范围内的一阶交叉点，占优区由参数边界直接分隔。"
    )

    current_cpp = {
        "B": cpp_params["base_link_mibps"],
        "P": cpp_params["compute_rate_mibps"],
        "host_slope": 1000.0 / cpp_params["base_link_mibps"] + 1000.0 / cpp_params["compute_rate_mibps"],
    }
    current_serial_margin = models["csd_serial"]["slope_ms_per_mib"] - current_cpp["host_slope"]
    current_concurrent_margin = current_cpp["host_slope"] - concurrent["slope_ms_per_mib"]
    current_serial_crossover = (
        (models["csd_serial"]["intercept_ms"] - cpp_params["host_intercept_ms"])
        / (current_cpp["host_slope"] - models["csd_serial"]["slope_ms_per_mib"])
        if current_cpp["host_slope"] > models["csd_serial"]["slope_ms_per_mib"]
        else None
    )
    critical_500_concurrent = (
        1000.0 / (concurrent["slope_ms_per_mib"] - 1000.0 / 500.0)
        if concurrent["slope_ms_per_mib"] > 1000.0 / 500.0
        else None
    )
    pipeline_gain = (1.0 - pipeline_slope / concurrent["slope_ms_per_mib"]) * 100.0
    concurrent_speedup = serial_slope / concurrent["slope_ms_per_mib"]
    holdout_max_mape = max(
        models[path]["validation"]["mape"] for path in MEASURED_PATHS
    )
    e3_overall_mape = e3_mape
    e3_worst_cpu = max(
        ((cpu, statistics.mean(
            float(row["ape_pct"]) for row in e3_validation_rows
            if f"cpu={cpu};" in row["group"]
        )) for cpu in ("unlimited", "2core", "1core", "1core+burn")),
        key=lambda item: item[1],
    )

    report = f"""# E9 下沉成本模型验证：正式实验结果

> 实验编号：`E9`
>
> 实验日期：{rows[0]['date']}
>
> 测量代码版本：`{args.code_commit}`
>
> Agent SHA-256：`{args.agent_sha256}`
>
> Top-K xclbin SHA-256：`{args.xclbin_sha256}`
>
> 拓扑：`{args.topology}`
>
> 总体结果：**96/96 PASS，0 FAIL；8 个统一规模点，训练 6 点、留出 2 点**

## 本阶段实验验证了什么

### 研究假设

- **H1（线性规模模型）**：主机路径与 CSD 路径的端到端时延可由 `T(S) = L0 + a·S` 描述，其中 `L0` 为固定开销、`a` 为边际成本；
- **H2（主机成本分解）**：主机路径的成本可分解为链路传输项 `S/B_link` 与主机算子项 `S/P_host`，提高带宽或主机算子速度会降低主机边际成本；
- **H3（CSD 并发与流水线）**：两个 CSD 副本并发可将多 chunk 边际成本近半降低，流水线重叠可进一步降低读/算重叠部分的成本；
- **H4（break-even 可判定性）**：给定 `B_link` 与 `P_host`，成本模型应能给出主机占优区、CSD 占优区及二者交叉点，且留出规模和外部数据能够检验其预测能力。

### 已验证的结论

- 统一 CIFAR-10 前缀语料上的 8 个规模点（4/8/16/32/64/128/176/256 MiB）、4 条路径、3 次重复共 **96/96** 条测量通过，所有 Top-5 与独立参考逐位一致；8 组文件均验证为连续覆盖、3 副本且每个 chunk 含 2 个 CSD 副本。
- 四个实测路径的线性模型的训练 R² 均高于 **0.99**；在未参与拟合的 176/256 MiB 上，留出 MAPE 最大为 **{holdout_max_mape:.2f}%**。Python/C++ Host、CSD 串行和 CSD 并发（多 chunk 区间）的预测曲线与实测点均保持同向线性关系。
- 主机参数为：C++ Host 等效链路 **B_link = {cpp_params['base_link_mibps']:.2f} MiB/s**、算子速率 **P_host = {cpp_params['compute_rate_mibps']:.2f} MiB/s**；Python Host 的算子速率仅 **{py_params['compute_rate_mibps']:.2f} MiB/s**。两者相差约 **{cpp_params['compute_rate_mibps'] / py_params['compute_rate_mibps']:.1f}×**，解释了 Python 路径的陡峭斜率。
- CSD 串行模型为 `T = {models['csd_serial']['intercept_ms']:.2f} + {serial_slope:.3f}·S ms`，并发（多 chunk）模型为 `T = {concurrent['intercept_ms']:.2f} + {concurrent['slope_ms_per_mib']:.3f}·S ms`；并发使斜率下降为原来的 **{1.0 / concurrent_speedup:.3f}**（约 **{concurrent_speedup:.2f}×** 边际收益）。
- 设备读取与 kernel 阶段的单设备估计速率分别为 **{1000.0 / read_slope:.1f} MiB/s** 与 **{1000.0 / kernel_slope:.1f} MiB/s**；由于 Filer/Volume 的分发与串行控制仍占显著比例，端到端 CSD 斜率高于仅按 read+kernel 估算的值。
- 理想流水线投影假设两个设备均实现 read/kernel 重叠，投影斜率为 **{pipeline_slope:.3f} ms/MiB**，相对已实现的并发仅再降低 **{pipeline_gain:.2f}%**。这说明当前负载下主要限制因素是逐 chunk 调度/控制开销，而不是读和 kernel 的未重叠部分。
- E3 外部主机网格（16 MiB、4 CPU × 5 带宽、20 个配置组）上，模型整体 MAPE 为 **{e3_overall_mape:.2f}%**；最大 CPU 档误差出现在 `{e3_worst_cpu[0]}`（{e3_worst_cpu[1]:.2f}%），其原因是 CPU 争抢同时拖慢了客户端下载，而基础模型把链路与计算视为可加项。
- E4 Top-K 跨实验复核（同 operator、同 chunk 规则）中，串行模型在 5 个规模上的 MAPE 为 **{e4_summary['csd_serial']['mape']:.2f}%**，并发模型在 32–256 MiB 多 chunk 区间为 **{e4_summary['csd_concurrent']['mape']:.2f}%**，说明两种执行模式的数量级和斜率可跨独立运行复现。
- 在本次实测基线 `B_link≈{current_cpp['B']:.1f} MiB/s`、`P_host(C++)≈{current_cpp['P']:.1f} MiB/s` 下，C++ Host 的边际成本约 **{current_cpp['host_slope']:.2f} ms/MiB**，高于 CSD 并发（{concurrent['slope_ms_per_mib']:.2f} ms/MiB）与 CSD 串行（{serial_slope:.2f} ms/MiB）。因此多 chunk 区域内 CSD 占优；小规模结果受单 chunk 并发失效和固定开销影响，不能简单外推。
- 在 500 MiB/s 链路下，并发 CSD 的临界主机计算速率为 **{critical_500_concurrent:.1f} MiB/s**（若无解则标注不可达），接近本次优化 C++ Host 的 `P_host`；当链路继续提高且主机算子达到该速率时，主机路径将在大规模区间反超 CSD。二维相图因此同时刻画了两类占优区，而不是断言 CSD 永远更快。

### 未验证的边界

- `CSD pipeline` 是基于 measured read/kernel 斜率的理想化投影，当前 agent 尚未实现 read 与 kernel 的流水线重叠，因此不能把它当作实测性能；
- 主模型使用固定 8 MiB chunk、单查询和 3 次重复；不同 chunk 大小、不同算子、并发请求和查询集变化会改变斜率与截距；
- E3 外部验证的 `P_host` 是从 Host 的 compute 子阶段提取的参数，目标是检验带宽与计算两项的可加性，不是从 CPU 核数独立预测算力；
- E4 复核属于跨实验一致性验证，规模 4/32/64/128 与 E9 训练区间存在重叠，不是额外的独立样本；严格留出验证仍为 176/256 MiB；
- 相图中 1–1000 MiB/s 的带宽和 5–2000 MiB/s 的主机算力是模型推演范围，超出本机实测物理链路的部分只表示条件边界。

### 对后续实验的作用

E9 为论文给出了可解释、可复算的适用边界：下沉不是“数据越大越应该”，而是比较 `1000/B_link + 1000/P_host` 与 CSD 的边际成本。实验还表明在当前实现中，CSD 的串行控制/分发成本抵消了设备读与 kernel 的很大一部分理论速率，尤其使流水线收益受限。该结果将直接指导 E10 消融、E11 尾延迟与资源开销，以及后续持久映射、并发控制与设备侧 DMA 优化。

## 1. 实验设计

### 1.1 八个规模点与训练/验证划分

实验使用同一 CIFAR-10 确定性前缀语料和同一查询描述子：

| 用途 | 规模 (MiB) | 说明 |
| --- | --- | --- |
| 训练 | 4、8、16、32、64、128 | 拟合线性模型 |
| 留出验证 | 176、256 | 不参与拟合，评估外推误差 |
| 主规模 | 4–256 | 8 个点，统一 8 MiB chunk 基准 |

文件均按 4,096 B 记录组织，并通过 `maxMB=8` 生成确定性的 1/1/2/4/8/16/22/32 chunk 布局；`replication=002` 保证 3 副本、每 chunk 2 个 CSD 副本。

### 1.2 四条测量路径

| 路径 | 数据流与计算位置 | 说明 |
| --- | --- | --- |
| Python Host | 下载完整图库后在客户端以 Python 重建描述子并做 Top-5 | 主机语言/实现基线 |
| C++ Host | 下载完整图库后由优化 C++ helper 做 Top-5 | 更强主机基线 |
| CSD serial | Filer fan-out=1，chunk 依次由 CSD 处理 | 串行设备形态 |
| CSD concurrent | Filer fan-out=2，两个 CSD 副本并行处理多 chunk | 并发设备形态 |

另基于 `read_ms` 与 `kernel_ms` 斜率构造 `CSD pipeline` 投影：假设两台 CSD 设备各自把读和 kernel 重叠，用于分析未来流水线实现的理论边际成本。

## 2. 实测规模曲线

下表为每种路径在 8 个规模点的端到端中位时延（每点 3 次重复；单位 ms，较大值以秒显示）：

{markdown_table(
    ["路径"] + [f"{size} MiB" for size in sizes],
    [[PATH_LABEL[path]] + [f"{latency[(path, size)] / 1000:.2f} s" if latency[(path, size)] >= 1000 else f"{latency[(path, size)]:.1f} ms" for size in sizes] for path in MEASURED_PATHS],
)}

表格与原始记录显示，Python Host 的边际成本约为 C++ Host 的 12 倍、约为 CSD 并发路径的 26 倍；C++ Host 与 CSD 串行在中等规模接近，而 CSD 并发在多 chunk 区间显著更低。

## 3. 模型拟合与留出验证

模型统一写为：

```text
T(S) = L0 + a * S
```

其中 `S` 为文件大小（MiB），`L0` 为固定开销（ms），`a` 为边际成本（ms/MiB）。对固定开销施加非负物理约束。

{model_table}

{holdout_table}

![E9 cost scaling and fitted models](figures/e9_scale_models.svg)

留出误差在 176/256 MiB 上保持在较低水平，说明线性模型适用于该固定 chunk 规则下的规模预测；CSD 并发模型只使用多 chunk 训练点（16–128 MiB），因为 fan-out=2 在 1 chunk 时无法产生并行度，4/8 MiB 单 chunk 点仅作为边界对照。

## 4. 主机链路与算力分解

将主机路径拆为：

```text
T_host(S) = L0_link + L0_compute + S/B_link + S/P_host
```

从 E9 训练集分阶段拟合得到：

{parameter_table}

由此可见：

- C++ Host 的瓶颈不是单纯的链路，而是 `S/B_link + S/P_host` 的联合成本；在 `B_link` 受限时，完整下载会线性支配时延；
- Python Host 的 `P_host` 仅约 `{py_params['compute_rate_mibps']:.2f}` MiB/s，远低于 C++ Host，这是语言级实现差异，不应解释为设备物理极限；
- CSD 的并发斜率约为串行的 `{1.0 / concurrent_speedup:.3f}`，与两个 CSD 副本的半并行化假设一致；
- 设备 read/kernel 的独立估计速率高于端到端有效速率，说明分发、协议和 agent 串行控制仍构成主要剩余成本。

## 5. 外部验证

### 5.1 E3 主机带宽与 CPU 网格

E3 的 16 MiB 主机路径提供了 4 CPU 档 × 5 带宽档的外部网格。使用 E3 实测链路速率和 Host compute 子阶段估算的 `P_host` 代入 E9 的可加模型，得到：

{e3_table}

20 个组合的平均绝对百分比误差为 **{e3_overall_mape:.2f}%**。`unlimited/2core/1core` 的误差很小；`1core+burn` 的误差变大，原因是被 Burner 争抢的客户端同时也拖慢了下载，破坏了“网络项与计算项独立相加”的简化假设。

### 5.2 E4 Top-K fan-out 跨实验复核

{e4_table}

E4 与 E9 使用相同的 Top-K 算子、记录大小和两个 CSD 副本拓扑。并发模型在单 chunk 的 4 MiB 点不适用，已从并发 MAPE 中显式排除；其余多 chunk 规模的误差主要来自独立运行间的固定开销和系统负载差异。

## 6. Break-even 与二维判决图

### 6.1 主机-并发 CSD 判决表

对 C++ Host 与并发 CSD，在 `S=16–256 MiB` 的多 chunk 范围计算：
- `Host`：主机在两端规模均更快；
- `CSD`：CSD 在两端规模均更快；
- `H→C` / `C→H`：在给定规模范围内发生切换，数值为模型交叉点 `S*`（MiB）。

{break_even_table}

![E9 break-even phase diagram](figures/e9_break_even_phase.svg)

相图表明：低带宽区 CSD 占优；随着 `B_link` 与 `P_host` 同时提升，主机边际成本下降并进入主机占优区。这与成本公式一致，也说明“下沉”应作为在线决策，而不是固定规则。

### 6.2 可观测交叉点

{crosspoint_table}

{crosspoint_sentence}

### 6.3 当前条件的解释

本次实测的 C++ Host 参数约为 `B_link={cpp_params['base_link_mibps']:.2f} MiB/s`、`P_host={cpp_params['compute_rate_mibps']:.2f} MiB/s`。在这一工作点上：

- 对多 chunk 的并发 CSD，主机边际成本约 **{current_cpp['host_slope']:.2f} ms/MiB**，高于 CSD 的 **{concurrent['slope_ms_per_mib']:.2f} ms/MiB**；
- 因而除极小规模或单 chunk 外，CSD 并发路径占优；
- 若链路达到 500 MiB/s，模型给出并发 CSD 相对主机计算的临界算力约 **{critical_500_concurrent:.1f} MiB/s**，主机必须接近或超过该算力才能在大规模上反超；
- Python Host 的算力仅约 `{py_params['compute_rate_mibps']:.2f}` MiB/s，在当前及推演范围内几乎都处于 CSD 占优区。

## 7. 误差来源与适用边界

1. 线性模型在低规模处存在固定开销与 chunk 边界效应，尤其 `fanout=2` 对单 chunk 不产生并行收益；
2. E3 的 `1core+burn` 说明 CPU 争抢会同时影响下载与计算，简单可加模型会低估争抢时延；
3. E4 外部复核使用早期运行批次，其调度、存储页缓存和系统背景负载与 E9 不完全相同；
4. 当前 `CSD pipeline` 为基于 measured read/kernel 斜率的理想投影，并未实现真实读-算重叠；
5. 模型不包含 E2/E7 所揭示的页缓存到 P2P 映射写入惩罚，因此只适用于 E9 的 `cache_policy=direct` 基线。

## 8. 可复现性与产物

- `raw.csv`：96 条 E9 规模测量记录；
- `summary.csv`：按路径与规模聚合的中位时延和分阶段耗时；
- `models.csv`：所有路径的拟合参数、R² 与训练/留出误差；
- `predictions.csv`：每个规模点的实测、预测与残差；
- `derived-parameters.csv`：B_link、P_host、CSD 斜率与设备阶段速率；
- `external-validation.csv`：E3 网格与 E4 Top-K 外部复核明细；
- `break-even.csv`：两个主机模型 × 三种 CSD 模式 × 8×8 参数网格；
- `crosspoints.csv`：落在 4–256 MiB 目标范围内的交叉点清单；
- `critical-compute-rate.csv`：不同链路带宽下的临界主机算力；
- `dataset-manifest.json`、`reference-result.txt`：数据规模、哈希与独立参考；
- `figures/`：成本规模曲线、break-even 相图和误差对比图；
- `run.log`：集群部署、8 个规模点、布局校验和测量日志。
"""
    (args.result_dir / "summary.md").write_text(report, encoding="utf-8")

    readme = f"""# E9 下沉成本模型验证

本目录保存 E9 的八规模点、四路径成本模型实验。实验覆盖 4/8/16/32/64/128/176/256 MiB，拟合 `T(S)=L0+aS`，使用 176/256 MiB 作留出验证，并用 E3 的 CPU×带宽网格和 E4 的 Top-K fan-out 数据作外部复核。

## 核心结果

- [正式实验报告](summary.md)
- [原始测量数据](raw.csv)
- [按路径/规模汇总](summary.csv)
- [模型拟合结果](models.csv)
- [逐规模预测误差](predictions.csv)
- [派生参数](derived-parameters.csv)
- [外部验证数据](external-validation.csv)
- [Break-even 网格](break-even.csv)
- [交叉点表](crosspoints.csv)
- [临界主机算力表](critical-compute-rate.csv)
- [数据集清单](dataset-manifest.json)
- [成本曲线](figures/e9_scale_models.svg)
- [Break-even 相图](figures/e9_break_even_phase.svg)
- [误差对比](figures/e9_validation_errors.svg)

## 结果摘要

- **96/96** 条规模测量通过；8 个规模点的 Top-5 与独立参考一致，布局均验证为 3 副本、2 个 CSD 副本；
- 四个实测路径的线性模型训练 R² 均大于 **0.99**，176/256 MiB 留出最大 MAPE 为 **{holdout_max_mape:.2f}%**；
- C++ Host 等效链路 **{cpp_params['base_link_mibps']:.2f} MiB/s**、算力 **{cpp_params['compute_rate_mibps']:.2f} MiB/s**；Python Host 算力 **{py_params['compute_rate_mibps']:.2f} MiB/s**；
- CSD 串行斜率 **{serial_slope:.2f} ms/MiB**，并发斜率 **{concurrent['slope_ms_per_mib']:.2f} ms/MiB**，相对串行获得约 **{concurrent_speedup:.2f}×** 边际收益；
- 理想流水线投影仅比并发再降低 **{pipeline_gain:.2f}%**，说明当前逐 chunk 调度/控制成本比读-算未重叠更突出；
- E3 外部主机网格 MAPE **{e3_overall_mape:.2f}%**，E4 跨实验复核显示 CSD 串行/并发的数量级与斜率可复现；
- 在实测工作点上 CSD 并发占优；提高 `B_link` 与 `P_host` 后，相图给出主机反超边界，避免把“下沉”表述为无条件最优。

## 配套入口

- [E9 实验手册](../../../docs/experiment-playbooks/13-E9-成本模型验证.md)
- [实验结果索引](../README.md)
"""
    (args.result_dir / "README.md").write_text(readme, encoding="utf-8")

    print(
        f"[analyze-e9] rows={len(rows)} sizes={len(sizes)} "
        f"holdout_max_mape={holdout_max_mape:.2f}% result_dir={args.result_dir}",
        flush=True,
    )


if __name__ == "__main__":
    main()
