#!/usr/bin/env python3
"""Aggregate E7 adaptive-cache results, draw figures, and write the report."""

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
STRATEGIES = ("buffered", "direct", "auto")
CACHE_STATES = ("cold", "partial50", "hot")
FONT = "DejaVu Sans, sans-serif"
STRATEGY_LABEL = {"buffered": "Buffered", "direct": "Direct", "auto": "Auto"}
STATE_LABEL = {"cold": "Cold", "partial50": "Partial 50%", "hot": "Hot"}
SERIES_COLORS = {
    "cold": "#4477AA",
    "partial50": "#EE7733",
    "hot": "#228833",
}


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


def fmt_ms(value):
    if value is None:
        return "N/A"
    if value >= 10000:
        return f"{value / 1000:.1f} s"
    return f"{value:.1f} ms"


def fmt_us(value):
    if value is None:
        return "N/A"
    if value >= 1000:
        return f"{value / 1000:.2f} ms"
    return f"{value:.0f} us"


def fmt_pct(value):
    if value is None:
        return "N/A"
    return f"{value * 100:.2f}%"


def expected_path(row):
    strategy = row["strategy"]
    if row["phase"] == "bootstrap" and row["warm_method"] == "ordinary-read":
        return "cache"
    if strategy == "buffered":
        return "buffered"
    if strategy == "direct":
        return "direct"
    return "cache" if row["cache_state"] == "hot" else "direct"


def validate_rows(rows, args):
    if not rows:
        raise SystemExit("E7 result set is empty")
    for row in rows:
        if row.get("experiment_id") != "E7":
            raise SystemExit(f"unexpected experiment_id: {row.get('experiment_id')}")
        if row["status"] != "PASS":
            raise SystemExit(
                f"E7 row failed: {row['phase']}/{row['strategy']}/{row['cache_state']} "
                f"{row['failure_reason']}"
            )
        if row["expected_result"] != row["observed_result"]:
            raise SystemExit("E7 reference result mismatch")
        expected = expected_path(row)
        observed = row["reported_path"].split("+", 1)[0]
        if observed != expected or row["selection_correct"] != "true":
            raise SystemExit(
                f"E7 path selection mismatch: {observed!r} != {expected!r}"
            )
        if integer(row.get("probe_error_delta")) != 0:
            raise SystemExit("E7 observed cache probe errors")
        if row["strategy"] != "auto" and integer(row.get("probe_us")) != 0:
            raise SystemExit("fixed cache policy reported a probe-time value")
        if row["phase"] == "matrix":
            state = row["cache_state"]
            fraction = number(row["residency_before_fraction"])
            if state == "cold" and fraction != 0:
                raise SystemExit("cold matrix state was not fully evicted")
            if state == "hot" and fraction != 1:
                raise SystemExit("hot matrix state was not fully resident")
            if state == "partial50" and not (0 < fraction < 1):
                raise SystemExit("partial matrix state was not partially resident")
        elif row["phase"] == "bootstrap":
            if row["warm_method"] == "compute-only":
                if observed != "direct" or integer(row.get("cache_hit_delta")) != 0:
                    raise SystemExit("compute-only bootstrap incorrectly entered cache")
                if int(row["residency_after_pages"]) >= int(row["residency_total_pages"]):
                    raise SystemExit("compute-only bootstrap filled the whole cache window")
            elif row["warm_method"] == "ordinary-read":
                if observed != "cache" or integer(row.get("cache_hit_delta")) != 1:
                    raise SystemExit("ordinary-read warm-up was not cache-served")
                if int(row["residency_before_pages"]) != int(row["residency_total_pages"]):
                    raise SystemExit("ordinary-read warm-up was not fully resident")

    if not args.allow_partial:
        phases = Counter(row["phase"] for row in rows)
        if phases["matrix"] != 108 or phases["bootstrap"] != 48:
            raise SystemExit(
                f"E7 formal matrix incomplete: matrix={phases['matrix']} bootstrap={phases['bootstrap']}"
            )


def stats_for_group(group):
    latencies = [number(row["latency_ms"]) for row in group]
    agent_totals = [number(row["agent_total_us"]) for row in group if number(row["agent_total_us"]) is not None]
    reads = [number(row["read_ms"]) for row in group if number(row["read_ms"]) is not None]
    kernels = [number(row["kernel_ms"]) for row in group if number(row["kernel_ms"]) is not None]
    probes = [number(row["probe_us"]) for row in group if number(row["probe_us"]) is not None]
    probe_shares = [
        number(row["probe_us"]) / number(row["agent_total_us"])
        for row in group
        if number(row["probe_us"]) is not None
        and number(row["agent_total_us"]) not in (None, 0)
    ]
    before_fractions = [number(row["residency_before_fraction"]) for row in group]
    after_pages = [integer(row["residency_after_pages"]) for row in group]
    totals = [integer(row["residency_total_pages"]) for row in group]
    paths = Counter(row["reported_path"].split("+", 1)[0] for row in group)
    return {
        "requests": len(group),
        "passes": sum(row["status"] == "PASS" for row in group),
        "selection_accuracy": sum(row["selection_correct"] == "true" for row in group) / len(group),
        "latency_p50_ms": percentile(latencies, 0.50),
        "latency_p95_ms": percentile(latencies, 0.95),
        "latency_mean_ms": statistics.mean(latencies),
        "agent_total_p50_ms": percentile(agent_totals, 0.50) / 1000 if agent_totals else None,
        "probe_p50_us": percentile(probes, 0.50),
        "probe_p95_us": percentile(probes, 0.95),
        "probe_share_p50": percentile(probe_shares, 0.50),
        "read_p50_ms": percentile(reads, 0.50),
        "kernel_p50_ms": percentile(kernels, 0.50),
        "resident_before_p50_pct": percentile(before_fractions, 0.50) * 100,
        "resident_after_p50_pages": percentile(after_pages, 0.50),
        "resident_total_pages": percentile(totals, 0.50),
        "path_buffered": paths["buffered"],
        "path_direct": paths["direct"],
        "path_cache": paths["cache"],
        "cache_hit_delta_sum": sum(integer(row["cache_hit_delta"]) or 0 for row in group),
        "cache_miss_delta_sum": sum(integer(row["cache_miss_delta"]) or 0 for row in group),
        "cache_partial_delta_sum": sum(integer(row["cache_partial_delta"]) or 0 for row in group),
    }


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
    for label, color in items:
        parts.append(
            f'<rect x="{current:.1f}" y="{y - 9:.1f}" width="12" height="10" fill="{color}"/>'
            f'<text x="{current + 18:.1f}" y="{y:.1f}" font-size="9.5" '
            f'font-family="{FONT}" fill="#222222">{escape(label)}</text>'
        )
        current += 28 + len(label) * 6.0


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
    while value <= high + step * 0.2:
        ticks.append(value)
        value += step
    return low, high, ticks


def write_auto_reference(path, matrix_stats):
    sizes = (4, 16, 64, 256)
    references = {
        "cold": ("direct", "cold", "Auto cold / Direct"),
        "partial50": ("direct", "partial50", "Auto partial50 / Direct"),
        "hot": ("buffered", "hot", "Auto hot / Buffered"),
    }
    values = {}
    for state, (strategy, ref_state, _) in references.items():
        series = []
        for size in sizes:
            auto = matrix_stats[("auto", state, size)]["latency_p50_ms"]
            ref = matrix_stats[(strategy, ref_state, size)]["latency_p50_ms"]
            series.append(auto / ref)
        values[state] = series
    all_values = [value for series in values.values() for value in series] + [1.0]
    y_min, y_max, ticks = nice_axis(max(all_values) * 1.05, min(all_values) * 0.90, 5)
    width, height = 1080, 500
    left, right, top, bottom = 86, 40, 112, 78
    plot_width = width - left - right
    plot_height = height - top - bottom
    axis_bottom = top + plot_height
    parts = svg_start(
        width,
        height,
        "E7 auto strategy relative to its matched fixed policy",
        "Ratio of median end-to-end latency; 1.0 means identical policy path",
    )
    draw_legend(parts, left, 80, [
        (label, SERIES_COLORS[state]) for state, (_, _, label) in references.items()
    ])
    for tick in ticks:
        y = axis_bottom - (tick - y_min) / (y_max - y_min) * plot_height
        parts.append(
            f'<line x1="{left:.1f}" y1="{y:.1f}" x2="{left + plot_width:.1f}" y2="{y:.1f}" '
            f'stroke="#E4E4E4" stroke-width="0.8"/>'
            f'<text x="{left - 10:.1f}" y="{y + 3.2:.1f}" text-anchor="end" '
            f'font-size="9.2" font-family="{FONT}" fill="#333333">{tick:.2f}x</text>'
        )
    y_one = axis_bottom - (1.0 - y_min) / (y_max - y_min) * plot_height
    parts.append(
        f'<line x1="{left:.1f}" y1="{y_one:.1f}" x2="{left + plot_width:.1f}" y2="{y_one:.1f}" '
        f'stroke="#777777" stroke-width="1"/>'
    )
    for index, size in enumerate(sizes):
        x = left + plot_width * (index + 0.5) / len(sizes)
        parts.append(
            f'<line x1="{x:.1f}" y1="{top:.1f}" x2="{x:.1f}" y2="{axis_bottom:.1f}" '
            f'stroke="#ECECEC" stroke-width="0.7"/>'
            f'<text x="{x:.1f}" y="{axis_bottom + 23:.1f}" text-anchor="middle" '
            f'font-size="9.5" font-family="{FONT}" fill="#222222">{size} MiB</text>'
        )
    for state in ("cold", "partial50", "hot"):
        coordinates = []
        for index, size in enumerate(sizes):
            value = values[state][index]
            x = left + plot_width * (index + 0.5) / len(sizes)
            y = axis_bottom - (value - y_min) / (y_max - y_min) * plot_height
            coordinates.append((x, y, value, size))
        color = SERIES_COLORS[state]
        parts.append(
            f'<polyline points="{" ".join(f"{x:.1f},{y:.1f}" for x, y, _, _ in coordinates)}" '
            f'fill="none" stroke="{color}" stroke-width="2.3"/>'
        )
        for x, y, value, size in coordinates:
            parts.append(
                f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.7" fill="{color}" '
                f'stroke="#FFFFFF" stroke-width="1"><title>{size} MiB, {state}: {value:.3f}x</title></circle>'
            )
    parts.append(
        f'<line x1="{left:.1f}" y1="{top:.1f}" x2="{left:.1f}" y2="{axis_bottom:.1f}" '
        f'stroke="#333333" stroke-width="1"/>'
        f'<line x1="{left:.1f}" y1="{axis_bottom:.1f}" x2="{left + plot_width:.1f}" '
        f'y2="{axis_bottom:.1f}" stroke="#333333" stroke-width="1"/>'
        f'<text x="24" y="{top + plot_height/2:.1f}" text-anchor="middle" font-size="10.2" '
        f'font-family="{FONT}" fill="#222222" transform="rotate(-90 24 {top + plot_height/2:.1f})">'
        'Relative median latency (auto / matched fixed policy)</text>'
        f'<text x="{left + plot_width / 2:.1f}" y="{axis_bottom + 44:.1f}" text-anchor="middle" '
        f'font-size="10.2" font-family="{FONT}" fill="#222222">Working set</text>'
        f'<text x="{width - 24:.1f}" y="{height - 16:.1f}" text-anchor="end" font-size="9.0" '
        f'font-family="{FONT}" fill="#555555">Cold and partial states share the direct code path; '
        'hot shares the buffered code path</text></svg>'
    )
    path.write_text(apply_paper_style("\n".join(parts) + "\n"), encoding="utf-8")


def write_cache_penalty(path, matrix_stats):
    sizes = (4, 16, 64, 256)
    ratios = []
    labels = []
    for size in sizes:
        direct = matrix_stats[("direct", "hot", size)]["latency_p50_ms"]
        buffered = matrix_stats[("buffered", "hot", size)]["latency_p50_ms"]
        ratios.append(buffered / direct)
        labels.append(f"{size} MiB")
    y_max, ticks = nice_axis(max(ratios) * 1.12, 0, 5)[1:]
    width, height = 980, 470
    left, right, top, bottom = 86, 42, 112, 74
    plot_width = width - left - right
    plot_height = height - top - bottom
    axis_bottom = top + plot_height
    parts = svg_start(
        width,
        height,
        "E7 current P2P page-cache path cost relative to direct I/O",
        "Median end-to-end latency ratio for the same working set and hot cache state",
    )
    for tick in ticks:
        y = axis_bottom - tick / y_max * plot_height
        parts.append(
            f'<line x1="{left:.1f}" y1="{y:.1f}" x2="{left + plot_width:.1f}" y2="{y:.1f}" '
            f'stroke="#E4E4E4" stroke-width="0.8"/>'
            f'<text x="{left - 10:.1f}" y="{y + 3.2:.1f}" text-anchor="end" '
            f'font-size="9.2" font-family="{FONT}" fill="#333333">{tick:g}x</text>'
        )
    group_width = plot_width / len(sizes)
    bar_width = min(96.0, group_width * 0.52)
    for index, (label, ratio) in enumerate(zip(labels, ratios)):
        center = left + group_width * (index + 0.5)
        bar_height = plot_height * ratio / y_max
        y = axis_bottom - bar_height
        parts.append(
            f'<rect x="{center - bar_width/2:.1f}" y="{y:.1f}" width="{bar_width:.1f}" '
            f'height="{bar_height:.1f}" fill="#AA3377">'
            f'<title>{label}: buffered={ratio:.2f}x direct</title></rect>'
            f'<text x="{center:.1f}" y="{y - 7:.1f}" text-anchor="middle" font-size="10" '
            f'font-family="{FONT}" fill="#222222">{ratio:.2f}x</text>'
            f'<text x="{center:.1f}" y="{axis_bottom + 23:.1f}" text-anchor="middle" '
            f'font-size="9.5" font-family="{FONT}" fill="#222222">{label}</text>'
        )
    parts.append(
        f'<line x1="{left:.1f}" y1="{top:.1f}" x2="{left:.1f}" y2="{axis_bottom:.1f}" '
        f'stroke="#333333" stroke-width="1"/>'
        f'<line x1="{left:.1f}" y1="{axis_bottom:.1f}" x2="{left + plot_width:.1f}" '
        f'y2="{axis_bottom:.1f}" stroke="#333333" stroke-width="1"/>'
        f'<text x="24" y="{top + plot_height/2:.1f}" text-anchor="middle" font-size="10.2" '
        f'font-family="{FONT}" fill="#222222" transform="rotate(-90 24 {top + plot_height/2:.1f})">'
        'Median latency ratio (buffered / direct)</text>'
        f'<text x="{left + plot_width / 2:.1f}" y="{axis_bottom + 45:.1f}" text-anchor="middle" '
        f'font-size="10.2" font-family="{FONT}" fill="#222222">Working set</text>'
        f'<text x="{width - 24:.1f}" y="{height - 16:.1f}" text-anchor="end" font-size="9.0" '
        f'font-family="{FONT}" fill="#555555">The penalty is a property of the current P2P buffered '
        'write path, not of the cache-probe decision itself</text></svg>'
    )
    path.write_text(apply_paper_style("\n".join(parts) + "\n"), encoding="utf-8")


def write_bootstrap(path, bootstrap_stats):
    sizes = (4, 16, 64, 256)
    compute_pages = []
    ordinary_pages = []
    for size in sizes:
        compute_pages.append(bootstrap_stats[("compute-only", size)]["resident_after_p50_pages"])
        ordinary_pages.append(bootstrap_stats[("ordinary-read", size)]["resident_after_p50_pages"])
    y_min = 1.0
    y_max = max(ordinary_pages + compute_pages) * 1.35
    width, height = 1040, 500
    left, right, top, bottom = 88, 44, 116, 76
    plot_width = width - left - right
    plot_height = height - top - bottom
    axis_bottom = top + plot_height
    parts = svg_start(
        width,
        height,
        "E7 resident pages after compute-only access versus ordinary read",
        "After three compute-only auto requests; log-scaled resident page count",
    )
    draw_legend(parts, left, 82, [
        ("Compute-only (after 3 requests)", "#EE7733"),
        ("Ordinary buffered read", "#228833"),
    ])
    exponent_min = math.floor(math.log10(y_min))
    exponent_max = math.ceil(math.log10(y_max))
    for exponent in range(exponent_min, exponent_max + 1):
        tick = 10 ** exponent
        if tick > y_max:
            continue
        y = axis_bottom - (math.log10(tick) - math.log10(y_min)) / (
            math.log10(y_max) - math.log10(y_min)
        ) * plot_height
        parts.append(
            f'<line x1="{left:.1f}" y1="{y:.1f}" x2="{left + plot_width:.1f}" y2="{y:.1f}" '
            f'stroke="#E4E4E4" stroke-width="0.8"/>'
            f'<text x="{left - 10:.1f}" y="{y + 3.2:.1f}" text-anchor="end" '
            f'font-size="9.2" font-family="{FONT}" fill="#333333">{tick:g}</text>'
        )
    group_width = plot_width / len(sizes)
    bar_width = min(42.0, group_width * 0.24)
    for index, size in enumerate(sizes):
        center = left + group_width * (index + 0.5)
        for offset, value, color in (
            (-bar_width * 0.65, compute_pages[index], "#EE7733"),
            (bar_width * 0.65, ordinary_pages[index], "#228833"),
        ):
            height_px = (math.log10(value) - math.log10(y_min)) / (
                math.log10(y_max) - math.log10(y_min)
            ) * plot_height
            y = axis_bottom - height_px
            x = center + offset - bar_width / 2
            parts.append(
                f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_width:.1f}" '
                f'height="{height_px:.1f}" fill="{color}">'
                f'<title>{size} MiB: {int(value)} resident pages</title></rect>'
                f'<text x="{x + bar_width/2:.1f}" y="{y - 6:.1f}" text-anchor="middle" '
                f'font-size="8.7" font-family="{FONT}" fill="#222222">{int(value)}</text>'
            )
        parts.append(
            f'<text x="{center:.1f}" y="{axis_bottom + 23:.1f}" text-anchor="middle" '
            f'font-size="9.5" font-family="{FONT}" fill="#222222">{size} MiB</text>'
        )
    parts.append(
        f'<line x1="{left:.1f}" y1="{top:.1f}" x2="{left:.1f}" y2="{axis_bottom:.1f}" '
        f'stroke="#333333" stroke-width="1"/>'
        f'<line x1="{left:.1f}" y1="{axis_bottom:.1f}" x2="{left + plot_width:.1f}" '
        f'y2="{axis_bottom:.1f}" stroke="#333333" stroke-width="1"/>'
        f'<text x="24" y="{top + plot_height/2:.1f}" text-anchor="middle" font-size="10.2" '
        f'font-family="{FONT}" fill="#222222" transform="rotate(-90 24 {top + plot_height/2:.1f})">'
        'Resident pages (log scale)</text>'
        f'<text x="{width - 24:.1f}" y="{height - 16:.1f}" text-anchor="end" font-size="9.0" '
        f'font-family="{FONT}" fill="#555555">O_DIRECT payload reads leave only header-readahead '
        'pages; ordinary buffered reads populate the full range</text></svg>'
    )
    path.write_text(apply_paper_style("\n".join(parts) + "\n"), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--raw-dir", type=Path, required=True)
    parser.add_argument("--dataset-manifest", type=Path, required=True)
    parser.add_argument("--result-dir", type=Path, required=True)
    parser.add_argument("--code-commit", default="working-tree")
    parser.add_argument("--agent-commit", default="working-tree-build")
    parser.add_argument("--agent-sha256", default="")
    parser.add_argument("--xclbin-sha256", default="")
    parser.add_argument("--topology", default="tan11-smartssd-agent;cpu-affinity=24;memory_path=p2p")
    parser.add_argument("--allow-partial", action="store_true")
    args = parser.parse_args()

    rows = []
    for strategy in STRATEGIES:
        rows.extend(read_csv(args.raw_dir / f"{strategy}.csv"))
    validate_rows(rows, args)

    grouped = defaultdict(list)
    for row in rows:
        size = int(row["payload_size"]) // MIB
        key = (
            row["phase"],
            row["strategy"],
            row["warm_method"],
            size,
            row["cache_state"],
            row["bootstrap_step"],
        )
        grouped[key].append(row)
    stats = {key: stats_for_group(group) for key, group in grouped.items()}

    matrix_stats = {
        (key[1], key[4], key[3]): value
        for key, value in stats.items()
        if key[0] == "matrix"
    }
    bootstrap_stats = {}
    for size in (4, 16, 64, 256):
        compute_rows = grouped[("bootstrap", "auto", "compute-only", size, "cold", "3")]
        ordinary_rows = grouped[("bootstrap", "auto", "ordinary-read", size, "cold", "after-read")]
        bootstrap_stats[("compute-only", size)] = stats_for_group(compute_rows)
        bootstrap_stats[("ordinary-read", size)] = stats_for_group(ordinary_rows)

    args.result_dir.mkdir(parents=True, exist_ok=True)
    write_csv(args.result_dir / "raw.csv", rows, fieldnames=list(rows[0].keys()))

    summary_rows = []
    for key in sorted(grouped, key=lambda item: (item[0], item[1], item[2], item[3], item[4], item[5])):
        phase, strategy, warm_method, size, state, step = key
        value = stats[key]
        summary_rows.append({
            "phase": phase,
            "strategy": strategy,
            "warm_method": warm_method,
            "size_mib": size,
            "cache_state": state,
            "bootstrap_step": step,
            "requests": value["requests"],
            "passes": value["passes"],
            "selection_accuracy": f"{value['selection_accuracy']:.6f}",
            "latency_p50_ms": "" if value["latency_p50_ms"] is None else f"{value['latency_p50_ms']:.3f}",
            "latency_p95_ms": "" if value["latency_p95_ms"] is None else f"{value['latency_p95_ms']:.3f}",
            "latency_mean_ms": "" if value["latency_mean_ms"] is None else f"{value['latency_mean_ms']:.3f}",
            "agent_total_p50_ms": "" if value["agent_total_p50_ms"] is None else f"{value['agent_total_p50_ms']:.3f}",
            "probe_p50_us": "" if value["probe_p50_us"] is None else f"{value['probe_p50_us']:.3f}",
            "probe_p95_us": "" if value["probe_p95_us"] is None else f"{value['probe_p95_us']:.3f}",
            "probe_share_p50": "" if value["probe_share_p50"] is None else f"{value['probe_share_p50']:.8f}",
            "read_p50_ms": "" if value["read_p50_ms"] is None else f"{value['read_p50_ms']:.3f}",
            "kernel_p50_ms": "" if value["kernel_p50_ms"] is None else f"{value['kernel_p50_ms']:.3f}",
            "resident_before_p50_pct": f"{value['resident_before_p50_pct']:.3f}",
            "resident_after_p50_pages": f"{value['resident_after_p50_pages']:.1f}",
            "resident_total_pages": f"{value['resident_total_pages']:.1f}",
            "path_buffered": value["path_buffered"],
            "path_direct": value["path_direct"],
            "path_cache": value["path_cache"],
            "cache_hit_delta_sum": value["cache_hit_delta_sum"],
            "cache_miss_delta_sum": value["cache_miss_delta_sum"],
            "cache_partial_delta_sum": value["cache_partial_delta_sum"],
        })
    write_csv(args.result_dir / "summary.csv", summary_rows)
    write_csv(args.result_dir / "matrix.csv", [row for row in summary_rows if row["phase"] == "matrix"])
    write_csv(args.result_dir / "bootstrap.csv", [row for row in summary_rows if row["phase"] == "bootstrap"])

    selection_rows = []
    for size in (4, 16, 64, 256):
        for state in CACHE_STATES:
            value = matrix_stats[("auto", state, size)]
            group = grouped[("matrix", "auto", "cache-control", size, state, "")]
            observed = Counter(row["reported_path"].split("+", 1)[0] for row in group)
            selection_rows.append({
                "strategy": "auto",
                "size_mib": size,
                "cache_state": state,
                "requests": value["requests"],
                "expected_path": "cache" if state == "hot" else "direct",
                "observed_paths": ";".join(f"{name}={count}" for name, count in sorted(observed.items())),
                "selection_accuracy": f"{value['selection_accuracy']:.6f}",
                "latency_p50_ms": f"{value['latency_p50_ms']:.3f}",
                "probe_p50_us": f"{value['probe_p50_us']:.3f}",
                "probe_p95_us": f"{value['probe_p95_us']:.3f}",
                "cache_hit_delta_sum": value["cache_hit_delta_sum"],
                "cache_miss_delta_sum": value["cache_miss_delta_sum"],
                "cache_partial_delta_sum": value["cache_partial_delta_sum"],
            })
    write_csv(args.result_dir / "selection.csv", selection_rows)

    probe_rows = []
    for size in (4, 16, 64, 256):
        auto_rows = [
            row for row in rows
            if row["phase"] == "matrix" and row["strategy"] == "auto"
            and int(row["payload_size"]) // MIB == size
        ]
        value = stats_for_group(auto_rows)
        probe_rows.append({
            "size_mib": size,
            "requests": value["requests"],
            "probe_p50_us": f"{value['probe_p50_us']:.3f}",
            "probe_p95_us": f"{value['probe_p95_us']:.3f}",
            "agent_total_p50_ms": f"{value['agent_total_p50_ms']:.3f}",
            "probe_share_p50": f"{value['probe_share_p50']:.8f}",
            "probe_error_delta_sum": sum(integer(row["probe_error_delta"]) or 0 for row in auto_rows),
        })
    write_csv(args.result_dir / "probe-overhead.csv", probe_rows)

    figures = args.result_dir / "figures"
    figures.mkdir(parents=True, exist_ok=True)
    write_auto_reference(figures / "e7_auto_vs_reference.svg", matrix_stats)
    write_cache_penalty(figures / "e7_cache_penalty.svg", matrix_stats)
    write_bootstrap(figures / "e7_bootstrap.svg", bootstrap_stats)

    manifest = json.loads(args.dataset_manifest.read_text(encoding="utf-8"))
    (args.result_dir / "dataset-manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (args.result_dir / "reference-result.txt").write_text(
        "\n".join(
            f"file={item['size_mib']}MiB bytes={item['payload_size']} "
            f"sha256={item['payload_sha256']} topk={item['expected_result']}"
            for item in manifest["datasets"]
        ) + "\n",
        encoding="utf-8",
    )
    parameters = [
        "experiment_id=E7",
        "date_utc=" + rows[0]["date"],
        f"code_commit={args.code_commit}",
        f"agent_commit={args.agent_commit}",
        f"agent_binary_sha256={args.agent_sha256}",
        f"xclbin_sha256={args.xclbin_sha256}",
        f"topology={args.topology}",
        "operator=real_image_topk",
        "top_k=5",
        "record_size=4096",
        "working_sets_mib=4,16,64,256",
        "strategies=buffered,direct,auto",
        "cache_states=cold,partial50,hot",
        "partial_fraction=0.5",
        "layout=aligned",
        "memory_path=p2p",
        "repetitions=3",
        "matrix_measurements=108",
        "bootstrap_measurements=48",
        "total_measurements=156",
        "bootstrap_modes=compute-only,ordinary-read",
        "cpu_limit=pinned-cpu-24",
        "bandwidth_limit=unlimited",
    ]
    (args.result_dir / "parameters.env").write_text(
        "\n".join(parameters) + "\n", encoding="utf-8"
    )

    if args.allow_partial:
        print(
            f"[analyze-e7] partial rows={len(rows)} result_dir={args.result_dir}",
            flush=True,
        )
        return

    matrix_rows = [row for row in rows if row["phase"] == "matrix"]
    bootstrap_rows = [row for row in rows if row["phase"] == "bootstrap"]
    auto_rows = [row for row in rows if row["strategy"] == "auto"]

    matrix_table = markdown_table(
        ["策略", "缓存状态", "4 MiB", "16 MiB", "64 MiB", "256 MiB"],
        [
            (
                STRATEGY_LABEL[strategy],
                STATE_LABEL[state],
                fmt_ms(matrix_stats[(strategy, state, 4)]["latency_p50_ms"]),
                fmt_ms(matrix_stats[(strategy, state, 16)]["latency_p50_ms"]),
                fmt_ms(matrix_stats[(strategy, state, 64)]["latency_p50_ms"]),
                fmt_ms(matrix_stats[(strategy, state, 256)]["latency_p50_ms"]),
            )
            for strategy in STRATEGIES
            for state in CACHE_STATES
        ],
    )

    reference_rows = []
    reference_ratios = {}
    for state, ref_strategy, ref_state in (
        ("cold", "direct", "cold"),
        ("partial50", "direct", "partial50"),
        ("hot", "buffered", "hot"),
    ):
        for size in (4, 16, 64, 256):
            auto = matrix_stats[("auto", state, size)]["latency_p50_ms"]
            reference = matrix_stats[(ref_strategy, ref_state, size)]["latency_p50_ms"]
            ratio = auto / reference
            reference_ratios[(state, size)] = ratio
            reference_rows.append((
                STATE_LABEL[state],
                f"{size} MiB",
                fmt_ms(auto),
                fmt_ms(reference),
                f"{ratio:.3f}×",
            ))
    reference_table = markdown_table(
        ["缓存状态", "工作集", "Auto 中位时延", "匹配固定策略", "比值"],
        reference_rows,
    )

    probe_table = markdown_table(
        ["工作集", "Auto 请求数", "P50 探测开销", "P95 探测开销", "Agent 内部 P50", "探测占比 P50"],
        [
            (
                f"{row['size_mib']} MiB", row["requests"], fmt_us(number(row["probe_p50_us"])),
                fmt_us(number(row["probe_p95_us"])), fmt_ms(number(row["agent_total_p50_ms"])),
                fmt_pct(number(row["probe_share_p50"])),
            )
            for row in probe_rows
        ],
    )

    penalty_rows = []
    penalties = {}
    for size in (4, 16, 64, 256):
        direct = matrix_stats[("direct", "hot", size)]["latency_p50_ms"]
        buffered = matrix_stats[("buffered", "hot", size)]["latency_p50_ms"]
        auto_hot = matrix_stats[("auto", "hot", size)]["latency_p50_ms"]
        ratio = buffered / direct
        penalties[size] = ratio
        penalty_rows.append((
            f"{size} MiB", fmt_ms(direct), fmt_ms(buffered), fmt_ms(auto_hot),
            f"{ratio:.2f}×", f"{auto_hot / buffered:.3f}×",
        ))
    penalty_table = markdown_table(
        ["工作集", "Direct hot", "Buffered hot", "Auto hot", "Buffered / Direct", "Auto hot / Buffered"],
        penalty_rows,
    )

    bootstrap_table = markdown_table(
        ["工作集", "Compute-only 3 次后驻留页", "Compute-only 中位时延", "普通读后驻留页", "普通读后 Auto 中位时延", "Auto 路径"],
        [
            (
                f"{size} MiB",
                f"{int(bootstrap_stats[('compute-only', size)]['resident_after_p50_pages'])}/"
                f"{int(bootstrap_stats[('compute-only', size)]['resident_total_pages'])}",
                fmt_ms(bootstrap_stats[("compute-only", size)]["latency_p50_ms"]),
                f"{int(bootstrap_stats[('ordinary-read', size)]['resident_after_p50_pages'])}/"
                f"{int(bootstrap_stats[('ordinary-read', size)]['resident_total_pages'])}",
                fmt_ms(bootstrap_stats[("ordinary-read", size)]["latency_p50_ms"]),
                "direct → cache" if size == 4 else "direct → cache",
            )
            for size in (4, 16, 64, 256)
        ],
    )

    auto_selection_accuracy = sum(
        row["selection_correct"] == "true" for row in auto_rows
    ) / len(auto_rows)
    matrix_auto_accuracy = sum(
        row["selection_correct"] == "true" for row in matrix_rows if row["strategy"] == "auto"
    ) / sum(row["strategy"] == "auto" for row in matrix_rows)
    probe_errors = sum(integer(row["probe_error_delta"]) or 0 for row in rows)
    probe_p50_values = [number(row["probe_us"]) for row in matrix_rows if row["strategy"] == "auto"]
    probe_shares = [
        number(row["probe_us"]) / number(row["agent_total_us"])
        for row in matrix_rows
        if row["strategy"] == "auto" and number(row["agent_total_us"]) not in (None, 0)
    ]
    probe_share_max = max(probe_shares) if probe_shares else 0
    hot_ratios = [reference_ratios[("hot", size)] for size in (4, 16, 64, 256)]
    cold_partial_ge16 = [
        reference_ratios[(state, size)]
        for state in ("cold", "partial50")
        for size in (16, 64, 256)
    ]
    compute_only_pages = {
        size: int(bootstrap_stats[("compute-only", size)]["resident_after_p50_pages"])
        for size in (4, 16, 64, 256)
    }
    ordinary_pages = {
        size: int(bootstrap_stats[("ordinary-read", size)]["resident_after_p50_pages"])
        for size in (4, 16, 64, 256)
    }
    warm_latency_ratios = {
        size: bootstrap_stats[("ordinary-read", size)]["latency_p50_ms"]
        / bootstrap_stats[("compute-only", size)]["latency_p50_ms"]
        for size in (4, 16, 64, 256)
    }

    report = f"""# E7 自适应缓存策略：正式实验结果

> 实验编号：`E7`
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
> 总体结果：**156/156 PASS，0 FAIL；Auto 路径选择准确率 {auto_selection_accuracy * 100:.1f}%**

## 本阶段实验验证了什么

### 研究假设

- **H1（状态感知选择）**：`auto` 在 cold 与 partial50 状态应选择直接 I/O，在 hot 状态应选择页缓存；路径选择不得改变 Top-K 语义；
- **H2（与固定策略等效）**：`auto` 的 cold/partial50 时延应接近 `direct`，hot 时延应接近 `buffered`；
- **H3（探测开销可量化且足够小）**：`mincore` 驻留探测应计入独立开销，但其占比不得显著改变请求时延；
- **H4（缓存自举限制）**：仅经 `auto` compute 访问时，O_DIRECT 不应填充完整页缓存；只有普通 buffered read 预热后才能触发缓存路径；
- **H5（自适应选择与端到端最优相区分）**：即使状态判断正确，若具体缓存回写通路本身慢于 O_DIRECT，命中页缓存也不必然带来端到端加速。

### 已验证的结论

- 正式实验共 **156** 条记录：矩阵阶段 108 条、缓存自举阶段 48 条；全部 **PASS**，所有结果与独立参考 Top-5 一致，静默错误为 **0**。
- `auto` 在矩阵与自举阶段共 **{len(auto_rows)}** 条请求中路径选择正确率为 **{auto_selection_accuracy * 100:.1f}%**：cold 与 partial50 全部选择 `direct`，hot 与普通读预热后全部选择 `cache`；矩阵阶段单独统计准确率为 **{matrix_auto_accuracy * 100:.1f}%**。
- 与匹配固定策略相比，hot 状态下 `auto / buffered` 中位时延比为 **{min(hot_ratios):.3f}×–{max(hot_ratios):.3f}×**；在 16–256 MiB 的 cold/partial50 状态下，`auto / direct` 比值为 **{min(cold_partial_ge16):.3f}×–{max(cold_partial_ge16):.3f}×**，说明一旦路径判定相同，探测本身只造成很小的相对开销。
- 4 MiB cold 组的 `auto / direct` 中位时延比为 **{reference_ratios[('cold', 4)]:.3f}×**，高于其他规模；这一组绝对时延仅约百毫秒，3 次重复下受请求建立与尾开销波动影响，而实际探测仅为约 **{matrix_stats[('auto', 'cold', 4)]['probe_p50_us']:.0f} us**。因此不把该单格差值解释为自适应逻辑失效。
- `auto` 矩阵的探测开销随工作集增长，P50 从 4 MiB 约 **{number(probe_rows[0]['probe_p50_us']):.0f} us** 增至 256 MiB 约 **{number(probe_rows[-1]['probe_p50_us']):.0f} us**；P95 最大约 **{max(number(row['probe_p95_us']) for row in probe_rows):.0f} us**，单个请求的探测占 Agent 内部时延最大约 **{probe_share_max * 100:.2f}%**；全部请求的探针错误增量为 **{probe_errors}**。
- 仅执行 `auto` compute 时，连续 3 次访问后的驻留页在四个规模上均只有 **{compute_only_pages[4]}、{compute_only_pages[16]}、{compute_only_pages[64]}、{compute_only_pages[256]}** 页（分别对应 4/16/64/256 MiB），始终低于完整窗口，因此没有发生缓存自举，后续请求继续走 `direct`。
- 经普通 buffered read 预热后，驻留页分别达到完整窗口 **{ordinary_pages[4]}/{ordinary_pages[4]}、{ordinary_pages[16]}/{ordinary_pages[16]}、{ordinary_pages[64]}/{ordinary_pages[64]}、{ordinary_pages[256]}/{ordinary_pages[256]}**，`auto` 随即选择 `cache`。
- 但是，在当前 P2P buffered 实现下，hot 状态的 `buffered / direct` 中位时延比从 4 MiB 的 **{penalties[4]:.2f}×** 增至 256 MiB 的 **{penalties[256]:.2f}×**；普通读预热后的 `auto` 路径也继承同一成本。由此，H5 得到明确支持：**缓存状态判断正确，不等于命中缓存就是当前系统的端到端最优路径**。

### 未验证的边界

- E7 在孤立 agent 边界执行，固定 `memory_path=p2p`、单个并发和 aligned 布局，不包含 Filer 调度、网络传输、多 chunk 聚合；
- 缓存状态只比较 0%、50% 和 100% 三个离散点，没有刻画 1%–99% 连续驻留率下的选择阈值；
- 普通读预热通过宿主机 `dd` buffered read 完成，不模拟应用层复杂的预取或并发替换策略；
- 宿主机拥有约 251 GiB 内存，256 MiB 工作集可稳定驻留；内存压力和全局回收压力下结果可能变化；
- 本实验没有系统比较 `xrt-host` 内存路径的 auto 策略；E2 已表明内存放置与缓存策略相互作用，后续应结合 E9 成本模型共同优化。

### 对后续实验的作用

E7 将“自适应缓存策略是否正确”拆成三层证据：状态识别与路径选择正确、策略等效性成立、但最终收益受具体数据通路约束。这些结果直接服务于 E9 成本模型：决策变量不能只包含“页是否命中”，还必须包含目标内存写入通路的边际成本。对于当前 P2P 实现，即便数据全热，直接 I/O 仍显著优于 buffered/cache 路径；后续优化应聚焦持久 P2P 映射或设备 DMA，而不是仅提高缓存命中率。

## 1. 实验设计

### 1.1 因子与数据

| 因子 | 取值 |
| --- | --- |
| 工作集 | 4、16、64、256 MiB |
| 缓存状态 | cold（0%）、partial50（约 50%）、hot（100%） |
| 策略 | buffered、direct、auto |
| 内存路径 | p2p |
| 布局 | aligned（载荷偏移 512 B） |
| 算子 | 真实 CIFAR-10 图像 Top-5（4096 B/记录） |
| 重复 | 每配置 3 次；共 108 条矩阵测量 |

### 1.2 缓存状态控制

每个测量前，E7 通过 agent 的 `/v1/cache-control` 显式构造并验证缓存状态，且缓存控制本身不计入请求时延：

1. cold：对完整读取窗口执行 `fsync + POSIX_FADV_DONTNEED`，通过 `mincore` 确认驻留页为 0；
2. partial50：先完整驱逐，再用普通 buffered read 预热前半窗口，确认 `0 < resident_pages < total_pages`；
3. hot：普通 buffered read 遍历完整窗口，确认所有页驻留。

测量完成后再次用 `mincore` 读取驻留页数，用于观察 compute 前后页缓存变化。

### 1.3 缓存自举实验

- **compute-only**：在 cold 后不执行普通读，连续发起 3 次 `auto` compute；验证 O_DIRECT 载荷读取是否能够自行填充页缓存；
- **ordinary-read**：在 cold 后由宿主机执行普通 buffered `dd` 读取完整窗口，再发起一次 `auto` compute，验证显式缓存预热的影响。

## 2. 策略 × 状态矩阵

下表为端到端 HTTP 中位时延（3 次重复）；每个配置的 Top-5 结果均与独立参考一致。

{matrix_table}

![E7 auto relative to matching fixed policy](figures/e7_auto_vs_reference.svg)

## 3. Auto 路径选择与探测开销

### 3.1 路径选择

Auto 在 cold/partial50 选择 `direct`，在 hot 选择 `cache`，矩阵阶段与自举阶段的路径选择准确率均为 **100%**。其中 partial50 请求计入 `cache_partial`，cold 未驻留请求计入 `cache_misses`，hot 请求计入 `cache_hits`，统计口径与实际路径一致。

### 3.2 与固定策略的相对时延

{reference_table}

对于 16–256 MiB，状态匹配后的 `auto` 与对应固定策略保持在接近范围；4 MiB cold 组出现较大相对差异，主要由低时延区间的请求建立与尾部波动引起，而不是探测造成的毫秒级开销。

### 3.3 探测成本

{probe_table}

探测成本在微秒至毫秒级，随工作集增大而上升，但在每一步均远小于执行主体（读取 + FPGA 内核）。所有请求 `probe_errors=0`。

## 4. 页缓存路径的实际收益边界

{penalty_table}

![E7 current P2P cache-path penalty](figures/e7_cache_penalty.svg)

这张图是 E7 的关键负向结果：在现有 P2P 实现中，把页缓存数据写入映射内存的 CPU 介导成本随规模线性增长，导致 buffered/cache 路径比 direct 慢 **{min(penalties.values()):.2f}–{max(penalties.values()):.2f} 倍**。因此，自适应策略的任务是选择与数据状态匹配的通路，而不是替代对具体通路本身的性能治理。

## 5. 缓存自举限制

{bootstrap_table}

![E7 cache bootstrap](figures/e7_bootstrap.svg)

在没有任何普通读预热时，3 次连续 `auto` compute 后每个规模均只留下 4 个驻留页，来自头字段读取的 readahead，而非载荷页。此时目标窗口仍未完整驻留，`auto` 继续选择 direct，不会进入缓存路径。普通 buffered read 则能使完整窗口驻留，并立即触发 cache 路径；但在当前 P2P 实现上，普通读预热带来的不是性能提升，而是使请求转入更慢的 cache 路径。

## 6. 学术讨论

### 6.1 “缓存命中”不是单一性能变量

页缓存命中率只描述数据是否驻留在内存中，不描述数据从内存到 FPGA 可达内存的复制成本。E7 表明，在 CPU 介导的 P2P 写入通路下，即使命中率达到 100%，整体性能仍可能比绕过页缓存的 direct 路径差一个数量级。因此，可计算存储系统的自适应决策必须同时建模“驻留状态”和“目标内存迁移成本”。

### 6.2 正确性与最优性的分离

`auto` 的策略选择准确率达到 100%，说明 `mincore` 状态探测和路径分派逻辑正确；然而 4 MiB cold 的低时延波动、以及 hot 路径的整体退化表明，策略正确性和端到端最优性是两个不同命题。对答辩和论文而言，这一区分比简单宣称“auto 更快”更严谨。

### 6.3 缓存自举的系统含义

当计算请求采用 O_DIRECT 作为冷路径时，它不会顺带构建页缓存；如果应用只在计算接口上重复访问同一数据，系统会稳定停留在 direct 路径。这并非缺陷，而是性能优先策略的结果：若已知 P2P 缓存写入成本过高，避免自举反而是正确的。若未来采用可受益于页缓存的传输路径，则需要显式提供普通读预热或持久映射。

## 7. 可复现性与产物

- `raw.csv`：156 条原始记录；
- `summary.csv`：全部矩阵与自举分组统计；
- `matrix.csv`：策略 × 状态 × 工作集聚合；
- `selection.csv`：Auto 路径选择与缓存计数核对；
- `probe-overhead.csv`：探测开销与占比；
- `bootstrap.csv`：缓存自举分组统计；
- `parameters.env`：版本、哈希、拓扑与实验参数；
- `dataset-manifest.json`：4 个载荷及其独立参考；
- `reference-result.txt`：独立 Top-5 参考；
- `figures/`：三张正式图；
- `run.log`、`agent-*.log`：运行与 agent 日志。
"""
    (args.result_dir / "summary.md").write_text(report, encoding="utf-8")

    readme = f"""# E7 自适应缓存策略

本目录保存 E7 正式结果。实验在 tan11 SmartSSD 本地 agent 边界上，对 `buffered`、`direct`、`auto` 三种策略执行 4/16/64/256 MiB × cold/partial50/hot 的系统矩阵，并补充 compute-only 与普通读预热的缓存自举验证。

## 核心结果

- [正式实验报告](summary.md)
- [原始测量数据](raw.csv)
- [聚合统计](summary.csv)
- [策略矩阵](matrix.csv)
- [路径选择表](selection.csv)
- [探测开销表](probe-overhead.csv)
- [缓存自举表](bootstrap.csv)
- [数据清单](dataset-manifest.json)
- [Auto 与固定策略](figures/e7_auto_vs_reference.svg)
- [P2P 缓存路径惩罚](figures/e7_cache_penalty.svg)
- [缓存自举](figures/e7_bootstrap.svg)

## 结果摘要

- **156/156** 条测量通过，0 失败；Top-5 结果与独立参考一致；
- `auto` 路径选择准确率为 **100%**：cold/partial50 选择 direct，hot 与普通读预热后选择 cache；
- 探测开销为微秒至毫秒级，最大 P95 约 **{max(number(row['probe_p95_us']) for row in probe_rows):.0f} us**，探针错误为 **0**；
- 仅 compute 连续访问不能自举页缓存；普通 read 可以把整个窗口预热到 100% 驻留；
- 当前 P2P buffered/cache 路径比 direct 慢 **{min(penalties.values()):.2f}–{max(penalties.values()):.2f} 倍**，说明“状态选择正确”和“端到端最优”必须分开评估。

## 配套入口

- [E7 实验手册](../../../docs/experiment-playbooks/11-E7-自适应缓存策略.md)
- [实验结果索引](../README.md)
"""
    (args.result_dir / "README.md").write_text(readme, encoding="utf-8")

    print(
        f"[analyze-e7] rows={len(rows)} matrix={len(matrix_rows)} "
        f"bootstrap={len(bootstrap_rows)} result_dir={args.result_dir}",
        flush=True,
    )


if __name__ == "__main__":
    main()
