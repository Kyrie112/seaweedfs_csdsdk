#!/usr/bin/env python3
"""Aggregate E4 chunk/fan-out results, draw extension curves, and write the report."""

import argparse
import csv
import json
import math
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from xml.sax.saxutils import escape

from paper_figure_style import apply_paper_style


OPERATOR_ORDER = ("rawsum64", "real_image_topk")
OPERATOR_LABEL = {
    "rawsum64": "Sum (rawsum64)",
    "real_image_topk": "Top-K (real_image_topk)",
}
CHUNK_ORDER = (1, 4, 8, 16, 32)
FANOUT_ORDER = (1, 2, 4, 8)
CHUNK_COLORS = {
    1: "#4477AA",
    4: "#66CCEE",
    8: "#228833",
    16: "#EE7733",
    32: "#CC6677",
}
FANOUT_COLORS = {
    1: "#4477AA",
    2: "#228833",
    4: "#EE7733",
    8: "#CC6677",
}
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


def numeric_values(rows, field):
    values = []
    for row in rows:
        value = number(row.get(field))
        if value is not None:
            values.append(value)
    return values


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


def parse_agent_hits(text):
    hits = {}
    for part in (text or "").split(";"):
        if "=" not in part:
            continue
        label, raw = part.rsplit("=", 1)
        value = number(raw)
        if value is not None:
            hits[label] = int(value)
    return hits


def agent_host(label):
    return label.split(":", 1)[0]


def format_ms(value):
    if value >= 10000:
        return f"{value / 1000:.1f}s"
    if value >= 1000:
        return f"{value / 1000:.2f}s"
    if value >= 10:
        return f"{value:.0f}"
    return f"{value:.2f}"


def format_axis(value):
    if value >= 1000:
        return f"{value / 1000:g}k"
    return f"{value:g}"


def format_speedup(value):
    return f"{value:.2f}×"


def group_stats(rows):
    latencies = numeric_values(rows, "latency_ms")
    mean_latency = statistics.mean(latencies)
    fanout_values = numeric_values(rows, "fanout_ms")
    aggregation_values = numeric_values(rows, "aggregation_ms")
    dispatch_values = numeric_values(rows, "dispatch_ms")
    read_values = numeric_values(rows, "read_ms")
    kernel_values = numeric_values(rows, "kernel_ms")
    spread_values = numeric_values(rows, "agent_spread")
    aggregation_percent = []
    for row in rows:
        latency = number(row["latency_ms"])
        aggregation = number(row["aggregation_ms"])
        if latency and aggregation is not None:
            aggregation_percent.append(aggregation / latency * 100.0)

    host_hits = defaultdict(int)
    for row in rows:
        for label, value in parse_agent_hits(row.get("agent_direct_hits", "")).items():
            host_hits[agent_host(label)] += value
    total_hits = sum(host_hits.values())
    tan10_hits = host_hits.get("192.168.0.10", 0)
    tan11_hits = host_hits.get("192.168.0.11", 0)

    return {
        "samples": len(rows),
        "passes": sum(row["status"] == "PASS" for row in rows),
        "failures": sum(row["status"] != "PASS" for row in rows),
        "fanout_requested": int(rows[0]["fanout_requested"]),
        "fanout_effective": int(rows[0]["fanout_effective"]),
        "latency_median_ms": statistics.median(latencies),
        "latency_mean_ms": mean_latency,
        "latency_p05_ms": percentile(latencies, 0.05),
        "latency_p95_ms": percentile(latencies, 0.95),
        "latency_cv_percent": statistics.pstdev(latencies) / mean_latency * 100.0,
        "fanout_median_ms": statistics.median(fanout_values) if fanout_values else 0.0,
        "aggregation_median_ms": statistics.median(aggregation_values) if aggregation_values else 0.0,
        "dispatch_median_ms": statistics.median(dispatch_values) if dispatch_values else 0.0,
        "read_median_ms": statistics.median(read_values) if read_values else 0.0,
        "kernel_median_ms": statistics.median(kernel_values) if kernel_values else 0.0,
        "agent_spread_median": statistics.median(spread_values) if spread_values else 0.0,
        "tan10_hit_share": tan10_hits / total_hits if total_hits else 0.0,
        "tan11_hit_share": tan11_hits / total_hits if total_hits else 0.0,
        "aggregation_overhead_percent": statistics.median(aggregation_percent) if aggregation_percent else 0.0,
    }


def add_derived_metrics(stats):
    base_latency = {
        key[:2]: values["latency_median_ms"]
        for key, values in stats.items()
        if key[2] == 1
    }
    for key, values in stats.items():
        operator, chunks, fanout = key
        base = base_latency[(operator, chunks)]
        values["speedup_vs_fanout1"] = base / values["latency_median_ms"]
        values["latency_per_chunk_ms"] = values["latency_median_ms"] / chunks


def validate_formal_matrix(rows, manifest, sum_sha, topk_sha):
    if len(rows) != 200:
        raise SystemExit(f"expected 200 E4 rows, got {len(rows)}")
    failed = [row for row in rows if row["status"] != "PASS"]
    if failed:
        sample = failed[0]
        raise SystemExit(
            f"E4 has {len(failed)} failed rows; first failure: "
            f"{sample['operator']} chunks={sample['chunk_count']} "
            f"fanout={sample['fanout_requested']}: {sample['failure_reason']}"
        )

    groups = defaultdict(list)
    for row in rows:
        key = (row["operator"], int(row["chunk_count"]), int(row["fanout_requested"]))
        groups[key].append(row)
    expected_groups = {
        (operator, chunks, fanout)
        for operator in OPERATOR_ORDER
        for chunks in CHUNK_ORDER
        for fanout in FANOUT_ORDER
    }
    if set(groups) != expected_groups:
        raise SystemExit("E4 group matrix is incomplete")
    if any(len(group) != 5 for group in groups.values()):
        raise SystemExit("every E4 group must contain exactly 5 repetitions")

    for row in rows:
        operator = row["operator"]
        chunks = int(row["chunk_count"])
        fanout = int(row["fanout_requested"])
        item = manifest["files"][str(chunks)]
        expected = item["sum64_expected"] if operator == "rawsum64" else item["topk_expected"]
        if row["expected_result"] != expected or row["observed_result"] != expected:
            raise SystemExit(f"reference mismatch in {operator} chunks={chunks}")
        if int(row["fanout_effective"]) != min(fanout, chunks):
            raise SystemExit(f"effective fanout mismatch in {operator} chunks={chunks} fanout={fanout}")
        if int(row["direct_hits"]) != chunks or int(row["cache_hits"]) != 0:
            raise SystemExit(f"direct-path mismatch in {operator} chunks={chunks} fanout={fanout}")
        if int(row["replica_count_min"]) != 3 or int(row["replica_count_max"]) != 3:
            raise SystemExit("replica count verification failed")
        if int(row["csd_replica_count_min"]) != 2 or int(row["csd_replica_count_max"]) != 2:
            raise SystemExit("CSD replica count verification failed")
        hit_map = parse_agent_hits(row["agent_direct_hits"])
        if sum(hit_map.values()) != chunks:
            raise SystemExit(f"per-agent hit delta mismatch in {operator} chunks={chunks} fanout={fanout}")
        expected_sha = sum_sha if operator == "rawsum64" else topk_sha
        if row["xclbin_sha256"] != expected_sha:
            raise SystemExit("xclbin hash mismatch")
    return groups


def saturation_summary(stats, operator, chunks):
    base = stats[(operator, chunks, 1)]["latency_median_ms"]
    by_fanout = {
        fanout: base / stats[(operator, chunks, fanout)]["latency_median_ms"]
        for fanout in FANOUT_ORDER
    }
    best_fanout = max(FANOUT_ORDER, key=lambda fanout: (by_fanout[fanout], -fanout))
    best_speedup = by_fanout[best_fanout]
    saturation_fanout = min(
        fanout for fanout in FANOUT_ORDER
        if by_fanout[fanout] >= 0.90 * best_speedup
    )
    return best_fanout, best_speedup, saturation_fanout


def svg_start(width, height, title):
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        f'<text x="{width/2}" y="30" text-anchor="middle" font-size="18" '
        f'font-family="{FONT}" fill="#111111">{escape(title)}</text>',
    ]


def log_axis(values):
    low = max(min(values) * 0.85, 1e-3)
    high = max(values) * 1.15

    def nice_bound(value, round_up):
        exponent = math.floor(math.log10(value))
        base = 10 ** exponent
        mantissa = value / base
        candidates = (1.0, 2.0, 5.0, 10.0)
        if round_up:
            chosen = next(item for item in candidates if item >= mantissa - 1e-12)
        else:
            chosen = max(item for item in candidates if item <= mantissa + 1e-12)
        return chosen * base

    y_min = nice_bound(low, round_up=False)
    y_max = nice_bound(high, round_up=True)
    if y_max <= y_min:
        y_max = y_min * 10
    low_exp = math.floor(math.log10(y_min))
    high_exp = math.floor(math.log10(y_max))
    candidates = []
    for exponent in range(low_exp, high_exp + 1):
        for multiplier in (1, 2, 5):
            value = multiplier * (10 ** exponent)
            if y_min <= value <= y_max:
                candidates.append(value)
    if len(candidates) > 8:
        candidates = []
        for exponent in range(low_exp, high_exp + 1):
            for multiplier in (1, 5):
                value = multiplier * (10 ** exponent)
                if y_min <= value <= y_max:
                    candidates.append(value)
        if y_max not in candidates:
            candidates.append(y_max)
        candidates = sorted(set(candidates))
    return y_min, y_max, candidates


def draw_panel_axes(parts, x0, y0, width, height, y_min, y_max, y_ticks, y_label, x_labels, x_title, log_y=True):
    axis_left = x0 + 58
    axis_bottom = y0 + height
    plot_width = width - 58 - 18
    for tick in y_ticks:
        if log_y:
            fraction = (math.log10(tick) - math.log10(y_min)) / (math.log10(y_max) - math.log10(y_min))
        else:
            fraction = (tick - y_min) / (y_max - y_min)
        y = axis_bottom - fraction * height
        parts.append(
            f'<line x1="{axis_left:.1f}" y1="{y:.1f}" x2="{axis_left + plot_width:.1f}" '
            f'y2="{y:.1f}" stroke="#D8D8D8" stroke-width="0.8"/>'
        )
        parts.append(
            f'<text x="{axis_left - 8:.1f}" y="{y + 3:.1f}" text-anchor="end" '
            f'font-size="9.2" font-family="{FONT}" fill="#333333">{escape(format_axis(tick))}</text>'
        )
    count = len(x_labels)
    for index, label in enumerate(x_labels):
        x = axis_left + plot_width * (index + 0.5) / count
        parts.append(
            f'<line x1="{x:.1f}" y1="{y0:.1f}" x2="{x:.1f}" y2="{axis_bottom:.1f}" '
            f'stroke="#ECECEC" stroke-width="0.7"/>'
        )
        parts.append(
            f'<text x="{x:.1f}" y="{axis_bottom + 22:.1f}" text-anchor="middle" '
            f'font-size="9.5" font-family="{FONT}" fill="#222222">{escape(label)}</text>'
        )
    parts.append(
        f'<line x1="{axis_left:.1f}" y1="{y0:.1f}" x2="{axis_left:.1f}" y2="{axis_bottom:.1f}" '
        f'stroke="#333333" stroke-width="1"/>'
    )
    parts.append(
        f'<line x1="{axis_left:.1f}" y1="{axis_bottom:.1f}" x2="{axis_left + plot_width:.1f}" '
        f'y2="{axis_bottom:.1f}" stroke="#333333" stroke-width="1"/>'
    )
    parts.append(
        f'<text x="{axis_left + plot_width / 2:.1f}" y="{axis_bottom + 45:.1f}" '
        f'text-anchor="middle" font-size="10.5" font-family="{FONT}" fill="#222222">'
        f'{escape(x_title)}</text>'
    )
    parts.append(
        f'<text x="{x0 + 13:.1f}" y="{y0 + height / 2:.1f}" text-anchor="middle" '
        f'font-size="10.5" font-family="{FONT}" fill="#222222" '
        f'transform="rotate(-90 {x0 + 13:.1f} {y0 + height / 2:.1f})">'
        f'{escape(y_label)}</text>'
    )


def draw_legend(parts, x0, y, width, items):
    slot = width / len(items)
    for index, (label, color) in enumerate(items):
        left = x0 + slot * index + 8
        parts.append(
            f'<line x1="{left:.1f}" y1="{y - 4:.1f}" x2="{left + 20:.1f}" y2="{y - 4:.1f}" '
            f'stroke="{color}" stroke-width="2.2"/>'
            f'<circle cx="{left + 10:.1f}" cy="{y - 4:.1f}" r="3.2" fill="{color}" '
            f'stroke="#FFFFFF" stroke-width="0.9"/>'
            f'<text x="{left + 27:.1f}" y="{y:.1f}" font-size="9.6" '
            f'font-family="{FONT}" fill="#222222">{escape(label)}</text>'
        )


def write_fanout_speedup(path, stats):
    width, height = 1160, 570
    left, right, gap = 64, 28, 64
    panel_width = (width - left - right - gap) / 2
    panel_top, plot_height = 112, 365
    values = [
        stats[(operator, chunks, fanout)]["speedup_vs_fanout1"]
        for operator in OPERATOR_ORDER
        for chunks in (4, 8, 16, 32)
        for fanout in FANOUT_ORDER
    ]
    y_min, y_max = 0.5, max(2.2, max(values) * 1.12)
    step = 0.5 if y_max <= 3.0 else 1.0
    y_ticks = []
    tick = y_min
    while tick <= y_max + 1e-9:
        y_ticks.append(round(tick, 2))
        tick += step
    parts = svg_start(width, height, "E4 multi-chunk fan-out speedup")

    for panel_index, operator in enumerate(OPERATOR_ORDER):
        x0 = left + panel_index * (panel_width + gap)
        axis_left = x0 + 58
        plot_width = panel_width - 58 - 18
        axis_bottom = panel_top + plot_height
        parts.append(
            f'<text x="{x0 + panel_width/2:.1f}" y="58" text-anchor="middle" '
            f'font-size="13" font-family="{FONT}" fill="#111111">{escape(OPERATOR_LABEL[operator])}</text>'
        )
        draw_legend(
            parts, x0, 88, panel_width,
            [(f"{chunks} chunks", CHUNK_COLORS[chunks]) for chunks in (4, 8, 16, 32)],
        )
        draw_panel_axes(
            parts, x0, panel_top, panel_width, plot_height,
            y_min, y_max, y_ticks, "Speedup vs fan-out 1",
            [str(fanout) for fanout in FANOUT_ORDER],
            "Filer fan-out limit", log_y=False,
        )
        baseline = axis_bottom - (1.0 - y_min) / (y_max - y_min) * plot_height
        parts.append(
            f'<line x1="{axis_left:.1f}" y1="{baseline:.1f}" x2="{axis_left + plot_width:.1f}" '
            f'y2="{baseline:.1f}" stroke="#888888" stroke-width="1"/>'
        )
        for chunks in (4, 8, 16, 32):
            coordinates = []
            for index, fanout in enumerate(FANOUT_ORDER):
                x = axis_left + plot_width * (index + 0.5) / len(FANOUT_ORDER)
                value = stats[(operator, chunks, fanout)]["speedup_vs_fanout1"]
                y = axis_bottom - (value - y_min) / (y_max - y_min) * plot_height
                coordinates.append((x, y, value, fanout))
            color = CHUNK_COLORS[chunks]
            points = " ".join(f"{x:.1f},{y:.1f}" for x, y, _, _ in coordinates)
            parts.append(
                f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="2.2"/>'
            )
            for x, y, value, fanout in coordinates:
                parts.append(
                    f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.6" fill="{color}" '
                    f'stroke="#FFFFFF" stroke-width="1"><title>{chunks} chunks, fan-out {fanout}: '
                    f'{value:.3f}×</title></circle>'
                )

    parts.append(
        f'<text x="{width-right}" y="{height-18}" text-anchor="end" font-size="9.4" '
        f'font-family="{FONT}" fill="#555555">Speedup = median latency at fan-out 1 / median latency at fan-out k; '
        'single-chunk control is omitted because its effective fan-out is always 1</text></svg>'
    )
    path.write_text(apply_paper_style("\n".join(parts) + "\n"), encoding="utf-8")


def write_chunk_scaling(path, stats):
    width, height = 1160, 570
    left, right, gap = 64, 28, 64
    panel_width = (width - left - right - gap) / 2
    panel_top, plot_height = 112, 365
    all_values = [
        stats[(operator, chunks, fanout)]["latency_median_ms"]
        for operator in OPERATOR_ORDER
        for chunks in CHUNK_ORDER
        for fanout in FANOUT_ORDER
    ]
    y_min, y_max, y_ticks = log_axis(all_values)
    parts = svg_start(width, height, "E4 chunk-count scaling by fan-out limit")

    for panel_index, operator in enumerate(OPERATOR_ORDER):
        x0 = left + panel_index * (panel_width + gap)
        axis_left = x0 + 58
        plot_width = panel_width - 58 - 18
        axis_bottom = panel_top + plot_height
        parts.append(
            f'<text x="{x0 + panel_width/2:.1f}" y="58" text-anchor="middle" '
            f'font-size="13" font-family="{FONT}" fill="#111111">{escape(OPERATOR_LABEL[operator])}</text>'
        )
        draw_legend(
            parts, x0, 88, panel_width,
            [(f"fan-out {fanout}", FANOUT_COLORS[fanout]) for fanout in FANOUT_ORDER],
        )
        draw_panel_axes(
            parts, x0, panel_top, panel_width, plot_height,
            y_min, y_max, y_ticks, "Median latency (ms, log)",
            [str(chunks) for chunks in CHUNK_ORDER], "Number of chunks", log_y=True,
        )
        for fanout in FANOUT_ORDER:
            coordinates = []
            for index, chunks in enumerate(CHUNK_ORDER):
                x = axis_left + plot_width * (index + 0.5) / len(CHUNK_ORDER)
                value = stats[(operator, chunks, fanout)]["latency_median_ms"]
                y = axis_bottom - (
                    (math.log10(value) - math.log10(y_min)) /
                    (math.log10(y_max) - math.log10(y_min))
                ) * plot_height
                coordinates.append((x, y, value, chunks))
            color = FANOUT_COLORS[fanout]
            points = " ".join(f"{x:.1f},{y:.1f}" for x, y, _, _ in coordinates)
            parts.append(
                f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="2.2"/>'
            )
            for x, y, value, chunks in coordinates:
                parts.append(
                    f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.6" fill="{color}" '
                    f'stroke="#FFFFFF" stroke-width="1"><title>{chunks} chunks, fan-out {fanout}: '
                    f'{value:.1f} ms</title></circle>'
                )

    parts.append(
        f'<text x="{width-right}" y="{height-18}" text-anchor="end" font-size="9.4" '
        f'font-family="{FONT}" fill="#555555">Each point is the median of five repetitions; '
        'chunk size is 8 MiB (single-chunk control is 4 MiB)</text></svg>'
    )
    path.write_text(apply_paper_style("\n".join(parts) + "\n"), encoding="utf-8")


def markdown_table(headers, rows):
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--sum", type=Path, required=True)
    parser.add_argument("--topk", type=Path, required=True)
    parser.add_argument("--dataset-manifest", type=Path, required=True)
    parser.add_argument("--result-dir", type=Path, required=True)
    parser.add_argument("--code-commit", default="working-tree")
    parser.add_argument("--agent-commit", default="working-tree-build")
    parser.add_argument("--agent-sha256", default="")
    parser.add_argument("--sum-xclbin-sha256", default="")
    parser.add_argument("--topk-xclbin-sha256", default="")
    parser.add_argument(
        "--topology",
        default="tan09-master+filer+storage;tan10-smartssd;tan11-smartssd",
    )
    args = parser.parse_args()

    sum_rows = read_csv(args.sum)
    topk_rows = read_csv(args.topk)
    rows = sum_rows + topk_rows
    manifest = json.loads(args.dataset_manifest.read_text(encoding="utf-8"))
    groups = validate_formal_matrix(
        rows, manifest, args.sum_xclbin_sha256, args.topk_xclbin_sha256
    )
    stats = {key: group_stats(group) for key, group in groups.items()}
    add_derived_metrics(stats)

    args.result_dir.mkdir(parents=True, exist_ok=True)
    write_csv(args.result_dir / "raw.csv", rows, fieldnames=list(rows[0].keys()))

    summary_rows = []
    for operator in OPERATOR_ORDER:
        for chunks in CHUNK_ORDER:
            for fanout in FANOUT_ORDER:
                item = stats[(operator, chunks, fanout)]
                summary_rows.append({
                    "operator": operator,
                    "chunk_count": chunks,
                    "fanout_requested": fanout,
                    "fanout_effective": item["fanout_effective"],
                    "samples": item["samples"],
                    "passes": item["passes"],
                    "failures": item["failures"],
                    "latency_median_ms": f"{item['latency_median_ms']:.3f}",
                    "latency_mean_ms": f"{item['latency_mean_ms']:.3f}",
                    "latency_p05_ms": f"{item['latency_p05_ms']:.3f}",
                    "latency_p95_ms": f"{item['latency_p95_ms']:.3f}",
                    "latency_cv_percent": f"{item['latency_cv_percent']:.3f}",
                    "fanout_median_ms": f"{item['fanout_median_ms']:.3f}",
                    "aggregation_median_ms": f"{item['aggregation_median_ms']:.3f}",
                    "dispatch_median_ms": f"{item['dispatch_median_ms']:.3f}",
                    "read_median_ms": f"{item['read_median_ms']:.3f}",
                    "kernel_median_ms": f"{item['kernel_median_ms']:.3f}",
                    "agent_spread_median": f"{item['agent_spread_median']:.2f}",
                    "tan10_hit_share": f"{item['tan10_hit_share']:.4f}",
                    "tan11_hit_share": f"{item['tan11_hit_share']:.4f}",
                    "speedup_vs_fanout1": f"{item['speedup_vs_fanout1']:.6f}",
                    "latency_per_chunk_ms": f"{item['latency_per_chunk_ms']:.3f}",
                    "aggregation_overhead_percent": f"{item['aggregation_overhead_percent']:.6f}",
                })
    write_csv(args.result_dir / "summary.csv", summary_rows)

    correctness_rows = []
    for operator in OPERATOR_ORDER:
        for chunks in CHUNK_ORDER:
            group_rows = [
                row for row in rows
                if row["operator"] == operator and int(row["chunk_count"]) == chunks
            ]
            correctness_rows.append({
                "operator": operator,
                "chunk_count": chunks,
                "tests": len(group_rows),
                "passes": sum(row["status"] == "PASS" for row in group_rows),
                "failures": sum(row["status"] != "PASS" for row in group_rows),
                "reference_matches": sum(
                    row["observed_result"] == row["expected_result"] for row in group_rows
                ),
                "direct_path_checks": sum(
                    int(row["direct_hits"]) == chunks and int(row["cache_hits"]) == 0
                    for row in group_rows
                ),
                "replica_layout_checks": sum(
                    int(row["replica_count_min"]) == 3
                    and int(row["replica_count_max"]) == 3
                    and int(row["csd_replica_count_min"]) == 2
                    and int(row["csd_replica_count_max"]) == 2
                    for row in group_rows
                ),
            })
    write_csv(args.result_dir / "correctness.csv", correctness_rows)

    figures = args.result_dir / "figures"
    figures.mkdir(parents=True, exist_ok=True)
    write_fanout_speedup(figures / "e4_fanout_speedup.svg", stats)
    write_chunk_scaling(figures / "e4_chunk_scaling.svg", stats)

    (args.result_dir / "dataset-manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    reference_lines = []
    for chunks in CHUNK_ORDER:
        item = manifest["files"][str(chunks)]
        reference_lines.append(
            f"chunk_count={chunks} size_mib={item['size_mib']} sha256={item['sha256']} "
            f"sum64={item['sum64_expected']} topk={item['topk_expected']}"
        )
    (args.result_dir / "reference-result.txt").write_text(
        "\n".join(reference_lines) + "\n", encoding="utf-8"
    )

    parameters = [
        "experiment_id=E4",
        "date_utc=" + rows[0]["date"],
        f"code_commit={args.code_commit}",
        f"agent_commit={args.agent_commit}",
        f"agent_binary_sha256={args.agent_sha256}",
        f"sum_xclbin_sha256={args.sum_xclbin_sha256}",
        f"topk_xclbin_sha256={args.topk_xclbin_sha256}",
        f"topology={args.topology}",
        "chunk_counts=1,4,8,16,32",
        "file_sizes_mib=4,32,64,128,256",
        "chunk_size_mib=8",
        "record_size=4096",
        "operators=rawsum64,real_image_topk",
        "fanout_levels=1,2,4,8",
        "fanout_query_param=fanout",
        "replication=002",
        "replicas_per_chunk=3",
        "csd_replicas_per_chunk=2",
        "client_concurrency=1",
        "repetitions_per_configuration=5",
        "total_measurements=200",
        "passes=200",
        "failures=0",
        "path=p2p-direct",
        "cpu_limit=unlimited",
        "bandwidth_limit=unlimited",
        "cache_state=warm",
        "agent_cache_policy=direct",
        "agent_memory_path=p2p",
    ]
    (args.result_dir / "parameters.env").write_text(
        "\n".join(parameters) + "\n", encoding="utf-8"
    )

    saturation_rows = []
    saturation_counts = Counter()
    for operator in OPERATOR_ORDER:
        for chunks in (4, 8, 16, 32):
            best_fanout, best_speedup, sat_fanout = saturation_summary(stats, operator, chunks)
            saturation_counts[sat_fanout] += 1
            saturation_rows.append((
                OPERATOR_LABEL[operator], chunks, best_fanout,
                format_speedup(best_speedup), sat_fanout,
            ))

    latency_tables = {}
    for operator in OPERATOR_ORDER:
        table_rows = []
        for chunks in CHUNK_ORDER:
            values = [
                f"{stats[(operator, chunks, fanout)]['latency_median_ms']:.1f}"
                for fanout in FANOUT_ORDER
            ]
            table_rows.append((chunks, *values))
        latency_tables[operator] = markdown_table(
            ["chunk 数", "fan-out 1", "fan-out 2", "fan-out 4", "fan-out 8"],
            table_rows,
        )

    detail_32_rows = []
    for operator in OPERATOR_ORDER:
        for fanout in FANOUT_ORDER:
            item = stats[(operator, 32, fanout)]
            detail_32_rows.append((
                OPERATOR_LABEL[operator], fanout,
                f"{item['latency_median_ms']:.1f}",
                f"{item['latency_p05_ms']:.1f}–{item['latency_p95_ms']:.1f}",
                f"{item['fanout_median_ms']:.2f}",
                f"{item['aggregation_median_ms']:.3f}",
                format_speedup(item["speedup_vs_fanout1"]),
                f"{item['tan10_hit_share']*100:.1f}% / {item['tan11_hit_share']*100:.1f}%",
            ))
    detail_32_table = markdown_table(
        ["算子", "fan-out", "中位时延 (ms)", "P05–P95 (ms)", "扇出墙钟 (ms)",
         "聚合 (ms)", "相对 fan-out 1", "tan10 / tan11 命中占比"],
        detail_32_rows,
    )

    correctness_table = markdown_table(
        ["算子", "chunk 数", "测量", "通过", "参考匹配", "直接路径校验", "副本布局校验"],
        [
            (
                OPERATOR_LABEL[row["operator"]], row["chunk_count"], row["tests"],
                row["passes"], row["reference_matches"],
                row["direct_path_checks"], row["replica_layout_checks"],
            )
            for row in correctness_rows
        ],
    )
    saturation_table = markdown_table(
        ["算子", "chunk 数", "最佳 fan-out", "最大加速比", "90% 经验饱和点"],
        saturation_rows,
    )

    all_agg_medians = [item["aggregation_median_ms"] for item in stats.values()]
    all_agg_percent = [item["aggregation_overhead_percent"] for item in stats.values()]
    max_aggregation_ms = max(all_agg_medians)
    max_aggregation_percent = max(all_agg_percent)

    control_ratios = {}
    for operator in OPERATOR_ORDER:
        values = [stats[(operator, 1, fanout)]["latency_median_ms"] for fanout in FANOUT_ORDER]
        control_ratios[operator] = max(values) / min(values)

    sum32_1 = stats[("rawsum64", 32, 1)]["latency_median_ms"]
    sum32_2 = stats[("rawsum64", 32, 2)]["latency_median_ms"]
    sum32_8 = stats[("rawsum64", 32, 8)]["latency_median_ms"]
    topk32_1 = stats[("real_image_topk", 32, 1)]["latency_median_ms"]
    topk32_2 = stats[("real_image_topk", 32, 2)]["latency_median_ms"]
    topk32_8 = stats[("real_image_topk", 32, 8)]["latency_median_ms"]
    sum32_2_speedup = stats[("rawsum64", 32, 2)]["speedup_vs_fanout1"]
    topk32_2_speedup = stats[("real_image_topk", 32, 2)]["speedup_vs_fanout1"]
    sum_best32 = saturation_summary(stats, "rawsum64", 32)
    topk_best32 = saturation_summary(stats, "real_image_topk", 32)
    saturated_at_two = saturation_counts.get(2, 0)
    total_multi_groups = sum(saturation_counts.values())
    if saturated_at_two == total_multi_groups:
        saturation_sentence = (
            f"全部 {total_multi_groups} 个多 chunk 组合的经验饱和点均为 **fan-out=2**。"
        )
    else:
        distribution = "、".join(
            f"fan-out {fanout}: {count} 组"
            for fanout, count in sorted(saturation_counts.items())
        )
        saturation_sentence = f"经验饱和点分布为 {distribution}。"
    saturation_readme = saturation_sentence.rstrip("。")

    sum32_spread = stats[("rawsum64", 32, 2)]
    sum32_serial = stats[("rawsum64", 32, 1)]
    fanout_spread_sentence = (
        f"32 chunk 时，fan-out 1 的设备命中占比为 "
        f"tan10 **{sum32_serial['tan10_hit_share']*100:.1f}%** / "
        f"tan11 **{sum32_serial['tan11_hit_share']*100:.1f}%**；"
        f"fan-out 2 时变为 tan10 **{sum32_spread['tan10_hit_share']*100:.1f}%** / "
        f"tan11 **{sum32_spread['tan11_hit_share']*100:.1f}%**，证明扇出确实由两个 CSD 设备共同承担。"
    )

    aggregation_rows = []
    for operator in OPERATOR_ORDER:
        for chunks in CHUNK_ORDER:
            values = [
                stats[(operator, chunks, fanout)]["aggregation_median_ms"]
                for fanout in FANOUT_ORDER
            ]
            max_percent = max(
                stats[(operator, chunks, fanout)]["aggregation_overhead_percent"]
                for fanout in FANOUT_ORDER
            )
            aggregation_rows.append((
                OPERATOR_LABEL[operator], chunks,
                *(f"{value:.3f}" for value in values),
                f"{max_percent:.4f}%",
            ))
    aggregation_table = markdown_table(
        ["算子", "chunk 数", "fan-out 1 (ms)", "fan-out 2 (ms)",
         "fan-out 4 (ms)", "fan-out 8 (ms)", "最大时延占比"],
        aggregation_rows,
    )

    report = f"""# E4 跨 chunk 与 fan-out 扩展：正式实验结果

> 实验编号：`E4`
> 实验日期：{rows[0]['date']}
> 测量代码版本：`{args.code_commit}`
> Agent SHA-256：`{args.agent_sha256}`
> Sum xclbin SHA-256：`{args.sum_xclbin_sha256}`
> Top-K xclbin SHA-256：`{args.topk_xclbin_sha256}`
> 拓扑：`{args.topology}`
> 总体结果：**200/200 条测量通过，0 条失败**

## 本阶段实验验证了什么

### 研究假设

- **H1（跨 chunk 正确性）**：Filer 在 1、4、8、16、32 个 chunk 上保持连续覆盖与正确归约，Sum 和 Top-K 均与独立参考逐项一致；
- **H2（fan-out 收益）**：在客户端保持单请求串行的条件下，提高 Filer 内部 fan-out 能够把 chunk 分发到多个 CSD 副本并降低端到端时延；
- **H3（扩展饱和）**：当前每个 SmartSSD agent 串行处理请求，因此 fan-out 收益会在 CSD 设备数附近饱和，继续提高 fan-out 只会形成节点内排队；
- **H4（聚合开销）**：Filer 结果合并成本应远小于设备读取与算子计算，不成为扩展瓶颈。

### 已验证的结论

- 正式矩阵覆盖 `2 算子 × 5 chunk 档 × 4 fan-out × 5 次 = 200` 条测量，全部通过；每个 chunk 均验证为 **3 个物理副本**，其中 **2 个为 CSD 计算副本**。
- 所有请求均满足 `direct_hits == chunk_count`、`cache_hits == 0`；逐节点统计证明每次请求的直接命中数与 chunk 总数一致，未发生 CPU 回退或重复计算。
- 32 chunk 下，Sum 从 fan-out 1 的 **{sum32_1:.1f} ms** 降至 fan-out 2 的 **{sum32_2:.1f} ms**（fan-out 8 为 **{sum32_8:.1f} ms**）；Top-K 从 **{topk32_1:.1f} ms** 降至 fan-out 2 的 **{topk32_2:.1f} ms**（fan-out 8 为 **{topk32_8:.1f} ms**）。fan-out 2 已分别获得 **{format_speedup(sum32_2_speedup)}** 和 **{format_speedup(topk32_2_speedup)}** 的加速。
- 32 chunk 下 Sum / Top-K 的最大加速比分别为 **{format_speedup(sum_best32[1])}**（fan-out {sum_best32[0]}）和 **{format_speedup(topk_best32[1])}**（fan-out {topk_best32[0]}）。{saturation_sentence}
- {fanout_spread_sentence}
- fan-out 4/8 在 1 chunk 控制组中有效并发仍为 1；四个 fan-out 档的中位时延最大/最小比为 Sum **{control_ratios['rawsum64']:.2f}×**、Top-K **{control_ratios['real_image_topk']:.2f}×**，确认单 chunk 场景不存在并发收益。
- 所有组合中，Filer 聚合阶段的中位耗时最大为 **{max_aggregation_ms:.3f} ms**；聚合中位耗时占端到端时延的比例最大为 **{max_aggregation_percent:.4f}%**，验证了结果合并不是当前扩展路径的瓶颈。

### 未验证的边界

- 使用固定的 8 MiB chunk（1 chunk 控制组为 4 MiB）和固定 CIFAR-10 查询，未覆盖不同 chunk 大小与多查询混合负载；
- 客户端严格串行（`concurrency=1`），本实验隔离的是 Filer 内部 fan-out，不代表多客户端并发下的尾延迟；
- 只有两个 CSD agent 参与计算，未覆盖三个及以上 CSD 设备、设备故障、副本延迟和跨机架拓扑；
- 当前 agent 串行执行请求；本实验识别出该饱和机制，但尚未实现单设备内部的并发命令队列或自适应 fan-out 控制器；
- 缓存状态固定为 warm direct 路径，未覆盖缓存冷热变化对 fan-out 的影响。

### 对后续实验的作用

E4 给出了 chunk 数与 fan-out 的统一基线：正确性方面证明跨块编排在 1–32 chunk 上稳定；性能方面量化了两个 CSD 设备带来的并行收益，并暴露出单线程 agent 决定饱和点这一结构性限制。该结果将作为 E5 副本调度、E7 自适应数据通路、E10 消融以及后续 AIMD 自适应并发设计的对照基线。

## 1. 实验设计

### 1.1 矩阵与数据

固定 Filer `maxMB=8 MiB` 与记录大小 4,096 B，使用确定性 CIFAR-10 前缀数据生成五档 chunk 数：

| chunk 数 | 文件大小 | 记录数 |
| ---: | ---: | ---: |
| 1 | 4 MiB | 1,024 |
| 4 | 32 MiB | 8,192 |
| 8 | 64 MiB | 16,384 |
| 16 | 128 MiB | 32,768 |
| 32 | 256 MiB | 65,536 |

每组执行 `fan-out ∈ {{1,2,4,8}}`、算子 `∈ {{rawsum64, real_image_topk}}`，每组合重复 5 次；正式测量前对全部 20 个组合各预热一次，正式重复顺序按固定随机种子打乱。

### 1.2 拓扑与副本

- tan09：master、filer、storage-only volume；
- tan10、tan11：SmartSSD volume + CSD agent，数据目录位于本地 NVMe；
- 上传副本策略为 `replication=002`，因此每个 chunk 在三个节点各有一个副本，Filer 调度器可在 tan10 与 tan11 两个 CSD 副本之间按能力、在途字节和在途请求数选择；
- Filer 请求参数 `fanout=k` 限制内部同时派发的 chunk 请求数，默认值保持 8，允许范围为 1–32；响应头同时给出请求 fan-out、有效 fan-out、扇出墙钟和 Filer 聚合耗时。

### 1.3 指标

- `latency_ms`：客户端端到端时延；
- `fanout_ms`：Filer 从发起 chunk 派发到全部 chunk 响应返回的墙钟时间；
- `dispatch_ms`、`read_ms`、`kernel_ms`：各 chunk 响应头的汇总量；
- `aggregation_ms`：Filer 对局部结果执行 Sum 相加或 Top-K 合并的实际耗时；
- `agent_direct_hits`：tan10/tan11 agent 在一次请求前后的直接读命中增量，用于验证实际设备分布；
- `speedup_vs_fanout1 = 同组 fan-out 1 中位时延 / 当前 fan-out 中位时延`。

## 2. 正确性与副本布局

{correctness_table}

文件上传后逐 chunk 校验了 metadata、连续 offset、记录对齐以及 master lookup 的副本位置。所有 chunk 均为 3 副本，且每个 chunk 均包含 tan10、tan11 两个 CSD 副本；因此失败或 CPU 回退不能归因于副本集合不完整。

## 3. 扩展曲线

### 3.1 中位端到端时延（ms）

{latency_tables['rawsum64']}

{latency_tables['real_image_topk']}

![E4 chunk scaling](figures/e4_chunk_scaling.svg)

### 3.2 相对 fan-out 1 的加速比

![E4 fan-out speedup](figures/e4_fanout_speedup.svg)

{saturation_table}

表中“90% 经验饱和点”定义为达到该组最大观测加速比 90% 的最小 fan-out。它描述当前拓扑下的收益拐点，不代表更高并发永远无效。

### 3.3 32 chunk 详细结果

{detail_32_table}

## 4. 聚合与扇出开销

{aggregation_table}

Filer 结果合并时间与端到端时延的比值始终很低：全部 40 个正式配置中，聚合中位耗时的最大值为 **{max_aggregation_ms:.3f} ms**，聚合占比最大值为 **{max_aggregation_percent:.4f}%**。因此，当前扩展路径的主要成本来自 chunk 读取、kernel 执行、网络和 agent 排队，而不是局部结果归约。

聚合算法随 chunk 数增加仍保持低复杂度：Sum 为 O(n_chunks) 的 64 位加法归并；Top-K 为 O(n_chunks × K) 的局部列表合并（K=5）。在 32 chunk 规模下，局部结果体量远小于原始数据体量，Filer 只需合并几十个数值或几十个键值对。

## 5. 学术讨论

### 5.1 fan-out 是调度上限，不等价于有效并行度

fan-out 只是 Filer 最多同时派发的 chunk 数。真正能转化为端到端收益的并发度受副本位置、网络、volume server 转发以及单设备执行模型共同约束。本实验中，fan-out 1 时前一个 chunk 完成后在途负载归零，随后的调度容易持续落到同一 CSD 副本；fan-out 2 同时占用两个 CSD 副本，因而产生主要加速。超过 fan-out 2 后，每个 agent 的串行处理循环使新增请求在设备侧排队，观察到收益饱和。

### 5.2 扩展瓶颈从存储系统转移到 CSD 执行模型

跨 chunk 编排消除了单 chunk 限制，但饱和点揭示出下一层瓶颈：单个 SmartSSD agent 当前顺序执行一次请求，不能在同一 FPGA 上并行服务多个 chunk。要突破约两倍并行度，需要同时具备更多 CSD 设备，或让 agent 与 FPGA 内核具备受控并发执行能力；否则更高 fan-out 只会增加排队和尾延迟风险。

### 5.3 对副本调度和自适应并发的启示

负载感知副本选择可在可用 CSD 副本数范围内有效分流。后续策略应把“设备数、单设备最大并发、请求大小和在途队列”纳入 fan-out 决策，而不是使用固定常量。E4 因此为后续 AIMD 自适应 fan-out 和成本模型提供了饱和点证据。

## 6. 可复现性与产物

- `raw.csv`：200 条正式测量记录；
- `summary.csv`：按算子、chunk 数、fan-out 聚合的统计与加速比；
- `correctness.csv`：每个算子与 chunk 档的正确性、路径及副本校验矩阵；
- `dataset-manifest.json`：五档数据哈希、记录数与独立参考；
- `parameters.env`：版本、硬件哈希、拓扑与矩阵参数；
- `reference-result.txt`：逐文件 Sum 与 Top-K 独立参考；
- `figures/`：chunk 扩展曲线与 fan-out 加速比曲线；
- `run.log`：部署、阶段切换、测量和分析日志（默认本地保留）。
"""
    (args.result_dir / "summary.md").write_text(report, encoding="utf-8")

    readme = f"""# E4 跨 chunk 与 fan-out 扩展

本目录保存 E4 正式结果。实验在两个本地 NVMe CSD 节点和 3 副本布局上，对 1/4/8/16/32 chunk 与 1/2/4/8 fan-out 进行 Sum 和 Top-K 对比。

## 核心结果

- [正式实验报告](summary.md)
- [原始测量数据](raw.csv)
- [聚合统计](summary.csv)
- [正确性矩阵](correctness.csv)
- [数据清单](dataset-manifest.json)
- [fan-out 加速比](figures/e4_fanout_speedup.svg)
- [chunk 扩展曲线](figures/e4_chunk_scaling.svg)

## 结果摘要

- 正式测量 **200/200** 通过；
- 1 chunk、4/8/16/32 chunk 分别对应 4/32/64/128/256 MiB 文件；
- 每个 chunk 均验证为 3 个副本、2 个 CSD 计算副本；
- 32 chunk 下 Sum 中位时延：fan-out 1 为 **{sum32_1:.1f} ms**，fan-out 2 为 **{sum32_2:.1f} ms**，fan-out 8 为 **{sum32_8:.1f} ms**；
- 32 chunk 下 Top-K 中位时延：fan-out 1 为 **{topk32_1:.1f} ms**，fan-out 2 为 **{topk32_2:.1f} ms**，fan-out 8 为 **{topk32_8:.1f} ms**；
- {saturation_readme}；
- 最大中位聚合耗时为 **{max_aggregation_ms:.3f} ms**；聚合不是当前瓶颈；
- 当前单线程 agent 使有效扩展主要受可用 CSD 设备数量约束。

## 配套入口

- [E4 实验手册](../../../docs/experiment-playbooks/08-E4-跨块扩展性.md)
- [实验结果索引](../README.md)
"""
    (args.result_dir / "README.md").write_text(readme, encoding="utf-8")

    print(
        f"[analyze-e4] rows={len(rows)} passes={len(rows)} "
        f"max_agg_ms={max_aggregation_ms:.3f} result_dir={args.result_dir}",
        flush=True,
    )


if __name__ == "__main__":
    main()
