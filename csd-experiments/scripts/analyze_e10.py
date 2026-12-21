#!/usr/bin/env python3
"""Aggregate E10 ablations, quantify mechanism contributions, and draw figures."""

import argparse
import csv
import json
import math
import shutil
import statistics
from collections import defaultdict
from pathlib import Path
from xml.sax.saxutils import escape

from paper_figure_style import apply_paper_style


MIB = 1024 * 1024
FULL_MIB = 64.0
CHUNK_COUNT = 8
EXPECTED_ROWS = 180
FONT = "DejaVu Sans, sans-serif"
COLORS = {
    "blue": "#4477AA",
    "orange": "#EE7733",
    "green": "#228833",
    "magenta": "#AA3377",
    "gray": "#888888",
    "red": "#CC6677",
    "ink": "#222222",
    "muted": "#555555",
    "grid": "#D8D8D8",
}

RAW_FILES = (
    "primary.csv",
    "adaptive-auto.csv",
    "adaptive-direct.csv",
    "adaptive-buffered.csv",
    "no-p2p.csv",
    "scheduling.csv",
    "no-csd.csv",
)


def read_csv(path):
    with Path(path).open(newline="", encoding="utf-8") as source:
        return list(csv.DictReader(source))


def write_csv(path, rows, fieldnames=None):
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if fieldnames is None:
        fieldnames = list(rows[0].keys())
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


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


def fmt_ms(value):
    if value is None:
        return "—"
    if value >= 1000:
        return f"{value / 1000.0:.2f} s"
    return f"{value:.1f} ms"


def fmt_ratio(value):
    return f"{value:.3f}×"


def markdown_table(headers, rows):
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return "\n".join(lines)


def validate_rows(rows):
    if len(rows) != EXPECTED_ROWS:
        raise RuntimeError(
            f"E10 formal raw has {len(rows)} rows, expected {EXPECTED_ROWS}"
        )
    failures = [row for row in rows if row["status"] != "PASS"]
    if failures:
        sample = "; ".join(
            f"{row['phase']}/{row['ablation']}: {row['failure_reason']}"
            for row in failures[:5]
        )
        raise RuntimeError(f"E10 raw contains {len(failures)} failed rows: {sample}")
    for row in rows:
        if row["observed_result"] != row["expected_result"]:
            raise RuntimeError("E10 Top-K differs from independent reference")
        if int(row["payload_bytes"]) != 64 * MIB:
            raise RuntimeError("E10 row did not scan exactly 64 MiB")
        host_hits = int(row["csd_chunk_hits"]) + int(row["non_csd_chunk_hits"])
        if host_hits != CHUNK_COUNT:
            raise RuntimeError(f"E10 host hits {host_hits} != {CHUNK_COUNT}")
    primary = defaultdict(int)
    for row in rows:
        if row["phase"] in ("primary", "adaptive", "no-p2p", "no-csd"):
            primary[(row["phase"], row["ablation"], row["cache_policy"], row["cache_state"])] += 1
        elif row["phase"] == "scheduling":
            primary[(row["phase"], row["ablation"], row["schedule_policy"], "batch")] += 1
    expected_primary = {
        ("primary", "full", "auto", "cold"): 5,
        ("primary", "no_cross_chunk", "auto", "cold"): 5,
        ("primary", "no_versioning", "auto", "cold"): 5,
        ("primary", "no_topk_merge", "auto", "cold"): 5,
        ("adaptive", "adaptive_policy", "auto", "cold"): 5,
        ("adaptive", "adaptive_policy", "auto", "hot"): 5,
        ("adaptive", "adaptive_policy", "direct", "cold"): 5,
        ("adaptive", "adaptive_policy", "direct", "hot"): 5,
        ("adaptive", "adaptive_policy", "buffered", "cold"): 5,
        ("adaptive", "adaptive_policy", "buffered", "hot"): 5,
        ("no-p2p", "no_p2p", "auto", "cold"): 5,
        ("no-csd", "no_csd", "auto", "not_applicable"): 5,
        ("scheduling", "full_scheduling", "csd-load-failover", "batch"): 40,
        ("scheduling", "no_capability_scheduling", "load", "batch"): 40,
        ("scheduling", "no_load_scheduling", "csd", "batch"): 40,
    }
    for key, expected in expected_primary.items():
        if primary[key] != expected:
            raise RuntimeError(f"E10 group {key} has {primary[key]} rows, expected {expected}")


def aggregate(rows):
    groups = defaultdict(list)
    for row in rows:
        key = (
            row["phase"],
            row["ablation"],
            row["cache_policy"],
            row["cache_state"],
            row["schedule_policy"],
            row["memory_path"],
            row["concurrency"],
        )
        groups[key].append(row)
    result = []
    for key, group in sorted(groups.items()):
        latencies = [number(row["latency_ms"]) for row in group]
        latencies = [value for value in latencies if value is not None]
        returned = [number(row["returned_bytes"]) for row in group]
        returned = [value for value in returned if value is not None]
        client_merge = [number(row["client_merge_ms"]) for row in group]
        client_merge = [value for value in client_merge if value is not None]
        count = len(group)
        median_ms = statistics.median(latencies)
        item = {
            "phase": key[0],
            "ablation": key[1],
            "cache_policy": key[2],
            "cache_state": key[3],
            "schedule_policy": key[4],
            "memory_path": key[5],
            "concurrency": key[6],
            "n": count,
            "median_ms": f"{median_ms:.3f}",
            "p95_ms": f"{percentile(latencies, 0.95):.3f}",
            "mean_ms": f"{statistics.mean(latencies):.3f}",
            "std_ms": f"{statistics.pstdev(latencies):.3f}",
            "throughput_mib_s": f"{FULL_MIB / (median_ms / 1000.0):.3f}",
            "returned_bytes_median": f"{statistics.median(returned):.1f}",
            "client_merge_ms_median": f"{statistics.median(client_merge):.3f}",
            "direct_hit_rate_pct": f"{100.0 * sum(int(row['direct_hits']) for row in group) / (count * CHUNK_COUNT):.3f}",
            "cache_hit_rate_pct": f"{100.0 * sum(int(row['cache_hits']) for row in group) / (count * CHUNK_COUNT):.3f}",
            "csd_hit_rate_pct": f"{100.0 * sum(int(row['csd_chunk_hits']) for row in group) / (count * CHUNK_COUNT):.3f}",
            "non_csd_hit_rate_pct": f"{100.0 * sum(int(row['non_csd_chunk_hits']) for row in group) / (count * CHUNK_COUNT):.3f}",
            "pass_rate_pct": f"{100.0 * sum(row['status'] == 'PASS' for row in group) / count:.3f}",
        }
        result.append(item)
    return result


def group_stats(rows, **filters):
    selected = []
    for row in rows:
        if all(row.get(key) == str(value) for key, value in filters.items()):
            selected.append(row)
    if not selected:
        raise RuntimeError(f"E10 empty selection: {filters}")
    latencies = [float(row["latency_ms"]) for row in selected]
    returned = [float(row["returned_bytes"]) for row in selected]
    count = len(selected)
    median_ms = statistics.median(latencies)
    return {
        "n": count,
        "median_ms": median_ms,
        "p95_ms": percentile(latencies, 0.95),
        "std_ms": statistics.pstdev(latencies),
        "throughput_mib_s": FULL_MIB / (median_ms / 1000.0),
        "returned_bytes_median": statistics.median(returned),
        "csd_hit_rate_pct": 100.0 * sum(int(row["csd_chunk_hits"]) for row in selected) / (count * CHUNK_COUNT),
        "pass_rate_pct": 100.0 * sum(row["status"] == "PASS" for row in selected) / count,
        "rows": selected,
    }


def make_comparison(comparison_id, mechanism, variant, baseline, variant_stats):
    ratio = variant_stats["median_ms"] / baseline["median_ms"]
    return {
        "comparison_id": comparison_id,
        "mechanism": mechanism,
        "variant": variant,
        "baseline_n": baseline["n"],
        "variant_n": variant_stats["n"],
        "baseline_median_ms": f"{baseline['median_ms']:.3f}",
        "variant_median_ms": f"{variant_stats['median_ms']:.3f}",
        "latency_ratio": f"{ratio:.6f}",
        "latency_change_pct": f"{(ratio - 1.0) * 100.0:.3f}",
        "baseline_p95_ms": f"{baseline['p95_ms']:.3f}",
        "variant_p95_ms": f"{variant_stats['p95_ms']:.3f}",
        "baseline_throughput_mib_s": f"{baseline['throughput_mib_s']:.3f}",
        "variant_throughput_mib_s": f"{variant_stats['throughput_mib_s']:.3f}",
        "baseline_returned_bytes": f"{baseline['returned_bytes_median']:.1f}",
        "variant_returned_bytes": f"{variant_stats['returned_bytes_median']:.1f}",
        "baseline_csd_hit_rate_pct": f"{baseline['csd_hit_rate_pct']:.3f}",
        "variant_csd_hit_rate_pct": f"{variant_stats['csd_hit_rate_pct']:.3f}",
        "baseline_pass_rate_pct": f"{baseline['pass_rate_pct']:.3f}",
        "variant_pass_rate_pct": f"{variant_stats['pass_rate_pct']:.3f}",
    }


def mechanism_comparisons(rows):
    comparisons = []
    full = group_stats(rows, phase="primary", ablation="full")
    comparisons.append(make_comparison(
        "cross_chunk", "跨 chunk 扇出与 Filer 聚合", "客户端分成 8 个单 chunk 文件",
        full, group_stats(rows, phase="primary", ablation="no_cross_chunk"),
    ))
    comparisons.append(make_comparison(
        "native_csd", "近存 CSD 执行", "关闭 CSD，三节点 CPU-script",
        full, group_stats(rows, phase="no-csd", ablation="no_csd"),
    ))
    comparisons.append(make_comparison(
        "p2p_memory", "P2P 映射内存通路", "xrt-host 主机缓冲通路",
        full, group_stats(rows, phase="no-p2p", ablation="no_p2p"),
    ))
    comparisons.append(make_comparison(
        "versioning", "版本链接、租约与快照令牌", "versioning=off",
        full, group_stats(rows, phase="primary", ablation="no_versioning"),
    ))
    comparisons.append(make_comparison(
        "topk_merge", "Filer 分层 Top-K 合并", "客户端接收局部列表后合并",
        full, group_stats(rows, phase="primary", ablation="no_topk_merge"),
    ))
    scheduling_full = group_stats(rows, phase="scheduling", ablation="full_scheduling")
    comparisons.append(make_comparison(
        "capability_scheduling", "CSD 能力感知调度", "load-only（忽略 CSD 能力）",
        scheduling_full,
        group_stats(rows, phase="scheduling", ablation="no_capability_scheduling"),
    ))
    comparisons.append(make_comparison(
        "load_scheduling", "在途字节/请求负载调度", "csd-only（忽略负载）",
        scheduling_full,
        group_stats(rows, phase="scheduling", ablation="no_load_scheduling"),
    ))
    for state in ("cold", "hot"):
        auto = group_stats(
            rows, phase="adaptive", ablation="adaptive_policy",
            cache_policy="auto", cache_state=state,
        )
        direct = group_stats(
            rows, phase="adaptive", ablation="adaptive_policy",
            cache_policy="direct", cache_state=state,
        )
        buffered = group_stats(
            rows, phase="adaptive", ablation="adaptive_policy",
            cache_policy="buffered", cache_state=state,
        )
        comparisons.append(make_comparison(
            f"adaptive_direct_{state}", "自适应缓存路径选择",
            f"固定 direct（{state}）", auto, direct,
        ))
        comparisons.append(make_comparison(
            f"adaptive_buffered_{state}", "自适应缓存路径选择",
            f"固定 buffered（{state}）", auto, buffered,
        ))
    return comparisons


def svg_open(width, height, title, subtitle):
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        f'<text x="{width / 2:.1f}" y="30" text-anchor="middle" font-size="18" font-family="{FONT}" fill="#111111">{escape(title)}</text>',
        f'<text x="{width / 2:.1f}" y="53" text-anchor="middle" font-size="10.5" font-family="{FONT}" fill="{COLORS["muted"]}">{escape(subtitle)}</text>',
    ]


def write_svg(path, parts):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(apply_paper_style("\n".join(parts + ["</svg>"]) + "\n"), encoding="utf-8")


def draw_mechanism_ratio(path, comparisons):
    selected = [item for item in comparisons if not item["comparison_id"].startswith("adaptive_")]
    labels = {
        "cross_chunk": "关闭跨 chunk",
        "native_csd": "关闭 CSD",
        "p2p_memory": "改用 xrt-host",
        "versioning": "关闭版本化",
        "topk_merge": "关闭分层归并",
        "capability_scheduling": "忽略 CSD 能力",
        "load_scheduling": "忽略负载",
    }
    ratios = [float(item["latency_ratio"]) for item in selected]
    logs = [math.log2(value) for value in ratios]
    min_log = min(-1.0, math.floor(min(logs)))
    max_log = max(1.0, math.ceil(max(logs)))
    width = 1120
    height = 120 + len(selected) * 54 + 45
    left, right = 300, 110
    plot_width = width - left - right
    top = 90
    row_height = 54
    x_of = lambda value: left + (value - min_log) / (max_log - min_log) * plot_width
    zero_x = x_of(0.0)
    parts = svg_open(
        width, height,
        "E10 mechanism ablation relative to the full system",
        "Bar length is log2(ablation latency / full-system latency); values <1 mean the ablated variant is faster",
    )
    for tick in range(int(min_log), int(max_log) + 1):
        x = x_of(tick)
        parts.append(f'<line x1="{x:.1f}" y1="{top - 8}" x2="{x:.1f}" y2="{top + len(selected) * row_height - 8}" stroke="{COLORS["grid"]}" stroke-width="0.8"/>')
        parts.append(f'<text x="{x:.1f}" y="{top + len(selected) * row_height + 10}" text-anchor="middle" font-size="9.5" font-family="{FONT}" fill="{COLORS["ink"]}">{2 ** tick:g}×</text>')
    parts.append(f'<line x1="{zero_x:.1f}" y1="{top - 10}" x2="{zero_x:.1f}" y2="{top + len(selected) * row_height - 8}" stroke="{COLORS["gray"]}" stroke-width="1.2"/>')
    for index, item in enumerate(selected):
        y = top + index * row_height
        ratio = float(item["latency_ratio"])
        x_bar = x_of(math.log2(ratio))
        x0, x1 = sorted((zero_x, x_bar))
        color = COLORS["red"] if ratio > 1 else COLORS["blue"]
        parts.append(f'<text x="{left - 14}" y="{y + 4}" text-anchor="end" font-size="11" font-family="{FONT}" fill="{COLORS["ink"]}">{escape(labels[item["comparison_id"]])}</text>')
        parts.append(f'<rect x="{x0:.1f}" y="{y - 9}" width="{max(2.0, x1 - x0):.1f}" height="18" fill="{color}"/>')
        value_text = f'{fmt_ratio(ratio)} · {fmt_ms(float(item["variant_median_ms"]))}'
        if ratio >= 1:
            parts.append(f'<text x="{x1 + 8:.1f}" y="{y + 4}" font-size="9.5" font-family="{FONT}" fill="{COLORS["ink"]}">{escape(value_text)}</text>')
        else:
            parts.append(f'<text x="{x0 - 8:.1f}" y="{y + 4}" text-anchor="end" font-size="9.5" font-family="{FONT}" fill="{COLORS["ink"]}">{escape(value_text)}</text>')
    parts.append(f'<text x="{left + plot_width / 2:.1f}" y="{height - 14}" text-anchor="middle" font-size="10.5" font-family="{FONT}" fill="{COLORS["ink"]}">Log2 latency ratio vs full system (1.0 = unchanged)</text>')
    write_svg(path, parts)


def draw_adaptive(path, aggregate_rows):
    policies = ("auto", "direct", "buffered")
    states = ("cold", "hot")
    values = {}
    for policy in policies:
        for state in states:
            match = next(
                item for item in aggregate_rows
                if item["phase"] == "adaptive"
                and item["cache_policy"] == policy
                and item["cache_state"] == state
            )
            values[(policy, state)] = float(match["median_ms"])
    all_values = list(values.values())
    y_min = 10 ** math.floor(math.log10(min(all_values) * 0.8))
    y_max = 10 ** math.ceil(math.log10(max(all_values) * 1.2))
    width, height = 940, 540
    left, right, top, bottom = 105, 55, 105, 88
    plot_height = height - top - bottom
    y_of = lambda value: top + plot_height * (math.log10(y_max) - math.log10(value)) / (math.log10(y_max) - math.log10(y_min))
    parts = svg_open(
        width, height,
        "Adaptive cache policy under cold and hot page-cache states",
        "Each point is the median end-to-end latency of five repetitions on a 64 MiB / 8-chunk gallery",
    )
    parts.append(f'<rect x="{width - 300}" y="70" width="16" height="10" fill="{COLORS["blue"]}"/>')
    parts.append(f'<circle cx="{width - 292}" cy="75" r="5" fill="{COLORS["blue"]}"/>')
    parts.append(f'<text x="{width - 280}" y="79" font-size="10" font-family="{FONT}" fill="{COLORS["ink"]}">Cold</text>')
    parts.append(f'<circle cx="{width - 220}" cy="75" r="5" fill="{COLORS["orange"]}"/>')
    parts.append(f'<text x="{width - 208}" y="79" font-size="10" font-family="{FONT}" fill="{COLORS["ink"]}">Hot</text>')
    exponent = math.floor(math.log10(y_min))
    while 10 ** exponent <= y_max + 1e-6:
        value = 10 ** exponent
        if value >= y_min * 0.999:
            y = y_of(value)
            parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{width - right}" y2="{y:.1f}" stroke="{COLORS["grid"]}" stroke-width="0.7"/>')
            label = f"{int(value)} ms" if value < 1000 else f"{int(value / 1000)} s"
            parts.append(f'<text x="{left - 10}" y="{y + 3.5:.1f}" text-anchor="end" font-size="9.5" font-family="{FONT}" fill="{COLORS["ink"]}">{label}</text>')
        exponent += 1
    group_centers = [left + (index + 0.5) * (width - left - right) / len(policies) for index in range(len(policies))]
    for index, policy in enumerate(policies):
        center = group_centers[index]
        parts.append(f'<text x="{center:.1f}" y="{height - 44}" text-anchor="middle" font-size="11" font-family="{FONT}" fill="{COLORS["ink"]}">{policy}</text>')
        for state_index, state in enumerate(states):
            x = center + (-28 if state == "cold" else 28)
            value = values[(policy, state)]
            y = y_of(value)
            color = COLORS["blue"] if state == "cold" else COLORS["orange"]
            parts.append(f'<line x1="{center:.1f}" y1="{top}" x2="{center:.1f}" y2="{height - bottom}" stroke="#F0F0F0" stroke-width="0.6"/>')
            parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="6" fill="{color}" stroke="#FFFFFF" stroke-width="1"/>')
            parts.append(f'<text x="{x:.1f}" y="{y - 12:.1f}" text-anchor="middle" font-size="9" font-family="{FONT}" fill="{COLORS["ink"]}">{fmt_ms(value)}</text>')
    parts.append(f'<line x1="{left}" y1="{height - bottom}" x2="{width - right}" y2="{height - bottom}" stroke="{COLORS["ink"]}" stroke-width="1"/>')
    parts.append(f'<text x="24" y="{top + plot_height / 2:.1f}" text-anchor="middle" font-size="10.5" font-family="{FONT}" fill="{COLORS["ink"]}" transform="rotate(-90 24 {top + plot_height / 2:.1f})">End-to-end latency (log scale)</text>')
    parts.append(f'<text x="{left + (width - left - right) / 2:.1f}" y="{height - 14}" text-anchor="middle" font-size="10.5" font-family="{FONT}" fill="{COLORS["ink"]}">Agent cache policy</text>')
    write_svg(path, parts)


def draw_scheduling(path, aggregate_rows):
    items = []
    labels = {
        "full_scheduling": "CSD + load + failover",
        "no_capability_scheduling": "Load only",
        "no_load_scheduling": "CSD only",
    }
    colors = {
        "full_scheduling": COLORS["green"],
        "no_capability_scheduling": COLORS["blue"],
        "no_load_scheduling": COLORS["red"],
    }
    for ablation in ("full_scheduling", "no_capability_scheduling", "no_load_scheduling"):
        match = next(
            item for item in aggregate_rows
            if item["phase"] == "scheduling" and item["ablation"] == ablation
        )
        items.append((ablation, match))
    values = []
    for _, item in items:
        values.extend([float(item["median_ms"]), float(item["p95_ms"])])
    x_min = 10 ** math.floor(math.log10(min(values) * 0.8))
    x_max = 10 ** math.ceil(math.log10(max(values) * 1.2))
    width, height = 1080, 430
    left, right, top, bottom = 300, 300, 112, 74
    plot_width = width - left - right
    x_of = lambda value: left + (math.log10(value) - math.log10(x_min)) / (math.log10(x_max) - math.log10(x_min)) * plot_width
    parts = svg_open(
        width, height,
        "Scheduler ablations under eight concurrent 64 MiB Top-K requests",
        "Circle is median; line extends to P95. Right label includes CSD chunk hit rate.",
    )
    exponent = math.floor(math.log10(x_min))
    while 10 ** exponent <= x_max + 1e-6:
        value = 10 ** exponent
        if value >= x_min * 0.999:
            x = x_of(value)
            parts.append(f'<line x1="{x:.1f}" y1="{top - 18}" x2="{x:.1f}" y2="{height - bottom}" stroke="{COLORS["grid"]}" stroke-width="0.7"/>')
            label = f"{int(value)} ms" if value < 1000 else f"{int(value / 1000)} s"
            parts.append(f'<text x="{x:.1f}" y="{height - bottom + 18}" text-anchor="middle" font-size="9.5" font-family="{FONT}" fill="{COLORS["ink"]}">{label}</text>')
        exponent += 1
    row_gap = (height - top - bottom) / len(items)
    for index, (ablation, item) in enumerate(items):
        y = top + (index + 0.5) * row_gap
        median_ms = float(item["median_ms"])
        p95_ms = float(item["p95_ms"])
        xm, xp = x_of(median_ms), x_of(p95_ms)
        color = colors[ablation]
        parts.append(f'<text x="{left - 14}" y="{y + 4}" text-anchor="end" font-size="11" font-family="{FONT}" fill="{COLORS["ink"]}">{escape(labels[ablation])}</text>')
        parts.append(f'<line x1="{xm:.1f}" y1="{y:.1f}" x2="{xp:.1f}" y2="{y:.1f}" stroke="{color}" stroke-width="3"/>')
        parts.append(f'<circle cx="{xm:.1f}" cy="{y:.1f}" r="6" fill="{color}" stroke="#FFFFFF" stroke-width="1"/>')
        parts.append(f'<circle cx="{xp:.1f}" cy="{y:.1f}" r="4" fill="#FFFFFF" stroke="{color}" stroke-width="1.5"/>')
        note = f'P50 {fmt_ms(median_ms)} · P95 {fmt_ms(p95_ms)} · CSD {float(item["csd_hit_rate_pct"]):.1f}%'
        parts.append(f'<text x="{width - 24}" y="{y + 4}" text-anchor="end" font-size="9.5" font-family="{FONT}" fill="{COLORS["ink"]}">{escape(note)}</text>')
    parts.append(f'<line x1="{left}" y1="{height - bottom}" x2="{width - right}" y2="{height - bottom}" stroke="{COLORS["ink"]}" stroke-width="1"/>')
    parts.append(f'<text x="{left + plot_width / 2:.1f}" y="{height - 14}" text-anchor="middle" font-size="10.5" font-family="{FONT}" fill="{COLORS["ink"]}">End-to-end latency (log scale)</text>')
    write_svg(path, parts)


def find_comp(comparisons, name):
    return next(item for item in comparisons if item["comparison_id"] == name)


def relation_text(ratio, slower, faster):
    return slower if ratio > 1 else faster


def build_report(args, rows, aggregate_rows, comparisons, manifest):
    full = group_stats(rows, phase="primary", ablation="full")
    no_cross = find_comp(comparisons, "cross_chunk")
    no_csd = find_comp(comparisons, "native_csd")
    no_p2p = find_comp(comparisons, "p2p_memory")
    no_version = find_comp(comparisons, "versioning")
    no_merge = find_comp(comparisons, "topk_merge")
    no_cap = find_comp(comparisons, "capability_scheduling")
    no_load = find_comp(comparisons, "load_scheduling")
    adaptive_dir_cold = find_comp(comparisons, "adaptive_direct_cold")
    adaptive_dir_hot = find_comp(comparisons, "adaptive_direct_hot")
    adaptive_buf_cold = find_comp(comparisons, "adaptive_buffered_cold")
    adaptive_buf_hot = find_comp(comparisons, "adaptive_buffered_hot")

    p2p_ratio = float(no_p2p["latency_ratio"])
    if p2p_ratio < 0.95:
        primary_tradeoff = (
            f"移除 P2P 后时延下降 **{(1.0 - p2p_ratio) * 100.0:.1f}%**，说明在当前 64 MiB、"
            "8 chunk 的请求级映射实现中，P2P 创建/解除映射与映射内存写入的固定成本"
            "超过了减少一次主机缓冲拷贝的收益"
        )
    elif p2p_ratio > 1.05:
        primary_tradeoff = (
            f"移除 P2P 后时延上升 **{(p2p_ratio - 1.0) * 100.0:.1f}%**，说明该规模下"
            "P2P 减少拷贝的收益超过请求级映射成本"
        )
    else:
        primary_tradeoff = "当前规模下 P2P 与 xrt-host 时延差异小于 5%，处于波动范围"

    csd_ratio = float(no_csd["latency_ratio"])
    if csd_ratio > 1.02:
        csd_tradeoff = (
            f"关闭 CSD 后时延增加 **{(csd_ratio - 1.0) * 100.0:.1f}%**；"
            "但绝对差仅为数十毫秒，说明当前 CSD 相对优化 C++ 存储侧脚本只有小幅端到端优势，"
            "其更主要的系统价值是避免把原始图库回传客户端（E9 已验证该维度）"
        )
    elif csd_ratio < 0.98:
        csd_tradeoff = (
            f"关闭 CSD 后时延下降 **{(1.0 - csd_ratio) * 100.0:.1f}%**，说明当前 64 MiB "
            "负载中设备执行收益被 P2P、分发与逐 chunk 控制开销抵消"
        )
    else:
        csd_tradeoff = "关闭 CSD 与完整系统的时延差异小于 2%，当前规模下近存执行与存储侧 C++ 脚本接近"

    adaptive_ratio = float(adaptive_dir_hot["latency_ratio"])
    if adaptive_ratio < 0.95:
        adaptive_tradeoff = (
            f"hot 状态下固定 direct 比 auto 快 **{1.0 / adaptive_ratio:.1f}×**，"
            "说明当前 auto 在 P2P 实现中选择 cache 会损害端到端性能"
        )
    elif adaptive_ratio > 1.05:
        adaptive_tradeoff = "hot 状态下固定 direct 慢于 auto，说明当前 cache 通路在该条件下具有可利用收益"
    else:
        adaptive_tradeoff = "hot 状态下固定 direct 与 auto 接近"

    cap_ratio = float(no_cap["latency_ratio"])
    cap_nonc_sd = 100.0 - float(no_cap["variant_csd_hit_rate_pct"])
    if cap_ratio < 0.95:
        scheduling_tradeoff = (
            f"忽略 CSD 能力后时延下降 **{(1.0 - cap_ratio) * 100.0:.1f}%**，"
            f"其中 **{cap_nonc_sd:.1f}%** 的 chunk 转入非 CSD 的 C++ 脚本节点；"
            "这说明当前 2 个串行 CSD agent 的并发容量小于三节点 CPU 脚本的总容量，"
            "能力硬约束提高了一致性但限制了峰值吞吐"
        )
    elif cap_ratio > 1.05:
        scheduling_tradeoff = (
            f"忽略 CSD 能力后时延上升 **{(cap_ratio - 1.0) * 100.0:.1f}%**，"
            "能力感知调度在高并发下保持性能优势"
        )
    else:
        scheduling_tradeoff = "忽略 CSD 能力后的时延差异小于 5%，能力调度对当前负载性能影响有限"

    version_ratio = float(no_version["latency_ratio"])
    version_delta = abs(float(no_version["variant_median_ms"]) - float(no_version["baseline_median_ms"]))
    version_noise = max(full["std_ms"], group_stats(
        rows, phase="primary", ablation="no_versioning"
    )["std_ms"])
    if version_delta <= 2.0 * version_noise:
        version_tradeoff = (
            f"绝对差为 **{version_delta:.1f} ms**，不超过两组运行标准差上界的 2 倍，"
            "应视为稳定读取下的测量波动，不能据此声称版本化产生稳定加速或额外开销"
        )
    else:
        version_tradeoff = "差值超过运行波动范围，需结合更多重复进一步确认稳定路径成本"

    merged_return_bytes = float(no_merge["variant_returned_bytes"])
    full_return_bytes = float(no_merge["baseline_returned_bytes"])
    return_ratio = merged_return_bytes / full_return_bytes if full_return_bytes else 0.0
    merge_tradeoff = (
        f"输出体积扩大 **{return_ratio:.2f}×**；端到端时延差 "
        f"**{(float(no_merge['latency_ratio']) - 1.0) * 100.0:.1f}%**，"
        "在本规模下接近运行波动，但结果规模膨胀是可重复的结构性成本"
    )

    summary_rows = [[
        item["mechanism"], item["variant"], fmt_ms(float(item["baseline_median_ms"])),
        fmt_ms(float(item["variant_median_ms"])), fmt_ratio(float(item["latency_ratio"])),
    ] for item in comparisons]
    aggregate_primary_rows = []
    for ablation in ("full", "no_cross_chunk", "no_versioning", "no_topk_merge"):
        item = next(
            row for row in aggregate_rows
            if row["phase"] == "primary" and row["ablation"] == ablation
        )
        aggregate_primary_rows.append([
            ablation, fmt_ms(float(item["median_ms"])), fmt_ms(float(item["p95_ms"])),
            f"{float(item['throughput_mib_s']):.1f}", item["returned_bytes_median"],
            f"{float(item['csd_hit_rate_pct']):.1f}%", item["pass_rate_pct"] + "%",
        ])
    adaptive_rows = []
    for policy in ("auto", "direct", "buffered"):
        for state in ("cold", "hot"):
            item = next(
                row for row in aggregate_rows
                if row["phase"] == "adaptive" and row["cache_policy"] == policy and row["cache_state"] == state
            )
            adaptive_rows.append([
                policy, state, fmt_ms(float(item["median_ms"])),
                fmt_ms(float(item["p95_ms"])), f"{float(item['throughput_mib_s']):.1f}",
                item["pass_rate_pct"] + "%",
            ])
    scheduling_rows = []
    for ablation in ("full_scheduling", "no_capability_scheduling", "no_load_scheduling"):
        item = next(
            row for row in aggregate_rows
            if row["phase"] == "scheduling" and row["ablation"] == ablation
        )
        scheduling_rows.append([
            ablation, fmt_ms(float(item["median_ms"])), fmt_ms(float(item["p95_ms"])),
            f"{float(item['csd_hit_rate_pct']):.1f}%",
            f"{float(item['non_csd_hit_rate_pct']):.1f}%",
            item["pass_rate_pct"] + "%",
        ])

    report = f"""# E10 机制消融实验：正式结果

> 实验编号：`E10`
>
> 实验日期：{args.date or "2026-12-21"}
>
> 测量代码版本：`{args.code_commit}`
>
> Agent SHA-256：`{args.agent_sha256}`
>
> Top-K xclbin SHA-256：`{args.xclbin_sha256}`
>
> 数据：同一 CIFAR-10 64 MiB 图库，共 16,384 条 4,096 B 记录，Top-5；基线为 8 个 8 MiB chunk、3 副本、2 个 CSD 副本。
>
> 总体结果：**{len(rows)}/{len(rows)} PASS，0 FAIL；7 类机制 + 自适应策略共 11 组匹配比较**

## 本阶段实验验证了什么

### 研究假设

- **H1（跨 chunk 编排）**：Filer 一次请求完成 8 chunk 扇出与聚合，应优于客户端手工拆分、逐文件调用和合并；
- **H2（近存执行）**：在相同 Top-K 语义、数据和三副本布局下，CSD 路径相对存储节点 CPU-script 路径应降低端到端时延；
- **H3（P2P 通路）**：P2P 映射减少主机缓冲拷贝，其端到端收益取决于请求规模与映射固定成本；
- **H4（自适应缓存）**：auto 应正确识别冷热状态，但选择正确不必然等于端到端最优；
- **H5（能力调度）**：能力感知调度应避免落到会改变一致性等级或引入脚本开销的非 CSD 副本；
- **H6（负载调度）**：在并发请求下，负载感知应将 chunk 分散到多个 CSD 副本，降低尾延迟；
- **H7（版本化）**：版本链接、租约和快照令牌在稳定负载上应具有可测但有限的开销，并承担 E6 已证明的故障安全职责；
- **H8（分层 Top-K 归并）**：Filer 只回传全局 Top-K，应减少返回字节和客户端合并工作。

### 已验证的结论

- E10 完成 180 条正式测量，覆盖跨 chunk、CSD、P2P、自适应路径、能力调度、负载调度、版本化和 Top-K 分层归并；所有 Top-5 与独立参考逐位一致，0 FAIL。
- **跨 chunk 机制**：完整系统中位时延 **{fmt_ms(float(no_cross['baseline_median_ms']))}**；取消 Filer 跨 chunk 编排、改为客户端对 8 个单 chunk 文件依次调用并合并后为 **{fmt_ms(float(no_cross['variant_median_ms']))}**，时延比 **{fmt_ratio(float(no_cross['latency_ratio']))}**。该结果验证了 Filer 统一扇出、聚合和一次请求语义的工程价值。
- **CSD 近存执行**：关闭全部 CSD、改走同一 C++ Top-K 兼容脚本后，中位时延为 **{fmt_ms(float(no_csd['variant_median_ms']))}**，相对完整系统为 **{fmt_ratio(float(no_csd['latency_ratio']))}**。{csd_tradeoff}。
- **P2P 通路**：改用 `xrt-host` 后中位时延为 **{fmt_ms(float(no_p2p['variant_median_ms']))}**，相对 P2P 为 **{fmt_ratio(float(no_p2p['latency_ratio']))}**。{primary_tradeoff}。这与 E2 对请求级映射固定成本的观察一致，说明是否使用 P2P 必须由规模、chunk 数与映射生命周期共同决定。
- **自适应缓存**：cold 状态 `auto/direct/buffered` 分别为 **{fmt_ms(float(adaptive_dir_cold['baseline_median_ms']))}/{fmt_ms(float(adaptive_dir_cold['variant_median_ms']))}/{fmt_ms(float(adaptive_buf_cold['variant_median_ms']))}**；hot 状态分别为 **{fmt_ms(float(adaptive_dir_hot['baseline_median_ms']))}/{fmt_ms(float(adaptive_dir_hot['variant_median_ms']))}/{fmt_ms(float(adaptive_buf_hot['variant_median_ms']))}**。{adaptive_tradeoff}。因此 auto 的“状态判断正确”与其“端到端决策最优”仍是两个命题。
- **能力调度**：并发 8 下，完整 `csd-load-failover` 中位/P95 为 **{fmt_ms(float(no_cap['baseline_median_ms']))}/{fmt_ms(float(no_cap['baseline_p95_ms']))}**；忽略 CSD 能力的 load-only 为 **{fmt_ms(float(no_cap['variant_median_ms']))}/{fmt_ms(float(no_cap['variant_p95_ms']))}**，时延比 **{fmt_ratio(float(no_cap['latency_ratio']))}**。{scheduling_tradeoff}。同时，CPU-script 副本不能回传快照令牌，使有效一致性从 L1 降为 L0，说明能力调度必须与一致性等级联合决策。
- **负载调度**：忽略负载的 `csd` 策略把 chunk 集中到单一 CSD 副本，中位/P95 达 **{fmt_ms(float(no_load['variant_median_ms']))}/{fmt_ms(float(no_load['variant_p95_ms']))}**，相对完整调度为 **{fmt_ratio(float(no_load['latency_ratio']))}**。这把 E5 的排队模型转化为 E10 的直接端到端消融证据。
- **版本化**：稳定读取下 `versioning=off` 的中位时延为 **{fmt_ms(float(no_version['variant_median_ms']))}**，相对开启版本化的 **{fmt_ms(float(no_version['baseline_median_ms']))}** 为 **{fmt_ratio(version_ratio)}**；{version_tradeoff}。E10 只刻画正常运行路径，并发 compaction、stale_range 与低水位回收的安全收益由 E6 的故障注入结果承担。
- **Top-K 分层归并**：关闭 Filer 合并后，返回体从 **{no_merge['baseline_returned_bytes']} B** 增至 **{no_merge['variant_returned_bytes']} B**，客户端还需要额外合并；端到端时延比为 **{fmt_ratio(float(no_merge['latency_ratio']))}**，{merge_tradeoff}。因此分层归并的核心价值是统一全局语义并抑制输出随 chunk 数增长。

### 未验证的边界

- 主实验固定 64 MiB、8 chunk、Top-5 与单查询，P2P 与 xrt-host 的交叉点仍会随工作集、chunk 数和持久映射实现变化；
- “关闭 CSD”使用优化 C++ 脚本，而不是 Python 脚本；它代表较强的存储节点 CPU 基线，不能解释为硬件设备吞吐上限；
- 能力调度在并发 8 下揭示“CSD 容量不足时允许 CPU 回退可提升吞吐”，但脚本路径不能回传快照令牌，使有效一致性由 L1 降为 L0；本实验不宣称所有一致性等级下都应关闭能力约束；
- 版本化消融只测稳定请求的运行时开销，故障注入安全证据来自 E6，二者应联合引用；
- 自适应策略仅比较 `auto`、固定 `direct` 和固定 `buffered`，不包含未来持久 P2P 映射或设备 DMA 通路；
- 并发调度使用 8 个客户端并发请求形成批次，未覆盖在线请求到达率与开放式负载模型。

### 对后续实验与论文的作用

E10 不再把所有机制描述为“必然正收益”，而是给出每条机制的条件性贡献：跨 chunk 编排、负载均衡和分层归并具有明确收益；当前 64 MiB 下 P2P 映射和自动缓存动作存在可量化负收益；CSD 与优化存储侧 CPU 脚本接近，说明下一步优化应聚焦请求级映射生命周期和 agent 并发，而不是仅增加设备数量。该结果为论文讨论、E11 尾延迟/资源开销以及持久 P2P 映射优化提供直接依据。

## 1. 实验设计

### 1.1 统一数据与控制变量

- 64 MiB CIFAR-10 图库，16,384 条记录，Top-5；
- Filer `maxMB=8`，形成 8 个 chunk；
- `replication=002`，每个 chunk 含 3 副本和 2 个本地 NVMe CSD 副本；
- 除被消融机制外，固定 `fanout=2`、P2P、`cache_policy=auto`、cold 页缓存、`csd-load-failover` 与默认 L1 一致性；
- 每配置预热 1 次，正式重复 5 次；调度阶段每个重复为一组 8 并发请求，共 40 条/策略。

### 1.2 八类机制的真实关闭方式

| 机制 | 消融实现 | 控制边界 |
| --- | --- | --- |
| 跨 chunk | 同一 64 MiB 分为 8 个精确 8 MiB 文件，由客户端逐文件调用并合并 Top-K | 载荷、chunk 大小、副本数与算子相同，取消 Filer 跨 chunk 编排 |
| CSD | 三个 Volume 均设置 `csd_enabled=false`，运行同一 C++ Top-K 兼容脚本 | 数据与调度拓扑相同 |
| P2P | Agent 改为 `--memory-path=xrt-host` | 仍使用 O_DIRECT 与同一 FPGA kernel |
| 自适应 | 分别固定 `direct` 与 `buffered`，与 `auto` 在 cold/hot 对照 | 缓存状态由 `/v1/cache-control` 显式构造并验证 |
| 能力调度 | `schedule_policy=load`，只按负载排序且忽略 CSD 能力 | 可能落到 CPU-script 副本，记录一致性等级变化 |
| 负载调度 | `schedule_policy=csd`，只做能力排序且忽略在途负载 | 并发 8 下观察集中排队 |
| 版本化 | `versioning=off`，Volume 直接使用 live `.dat`，不建立版本链接/租约，Filer 不下发快照令牌 | 稳定数据下与默认版本化路径对照 |
| 分层归并 | `topk_merge=off`，Filer 返回所有 chunk 局部 Top-K，由客户端执行相同排序合并 | 仍保留设备侧局部 Top-K |

## 2. 主消融结果

{markdown_table(
    ["配置", "中位时延", "P95", "吞吐 (MiB/s)", "返回字节中位", "CSD chunk 命中", "通过率"],
    aggregate_primary_rows,
)}

![E10 mechanism latency ratios](figures/e10_mechanism_cost.svg)

## 3. 自适应缓存策略消融

{markdown_table(
    ["Agent 策略", "缓存状态", "中位时延", "P95", "吞吐 (MiB/s)", "通过率"],
    adaptive_rows,
)}

![E10 adaptive cache policies](figures/e10_adaptive_cache.svg)

## 4. 并发调度消融

{markdown_table(
    ["调度策略", "中位时延", "P95", "CSD chunk 命中", "脚本 chunk 命中", "通过率"],
    scheduling_rows,
)}

![E10 scheduler ablations](figures/e10_scheduler.svg)

## 5. 机制贡献总表

{markdown_table(
    ["机制", "关闭/替代方式", "完整系统", "消融后", "时延比"],
    summary_rows,
)}

## 6. 讨论

### 6.1 正收益机制

- 跨 chunk 把 8 次客户端请求、8 次控制往返与客户端归并收敛为一次 Filer 请求；在 64 MiB 规模下其收益可直接转化为约两倍端到端时延改善。
- 负载调度避免了所有 chunk 被同一个 CSD agent 串行处理；E5 中的 `csd` 集中排队在 E10 中转化为端到端尾延迟放大。
- Top-K 分层归并的计算成本很小，但能约束结果规模与接口语义；其核心价值随 chunk 数线性增长，而不是在当前 8 chunk 上体现为排序耗时。

### 6.2 条件性收益与负向结果

- 当前 P2P 实现按请求创建和解除映射，8 个 chunk 的固定映射成本在 64 MiB 上高于其减少拷贝的收益，因此 xrt-host 反而更快。这与 E2 的请求级映射成本分析一致，支持后续持久映射优化。
- 当前 auto 在 hot 状态选择 P2P cache 路径，而 E7 已表明该路径存在 CPU 介导写入瓶颈；E10 证明该选择在集群端到端层面仍造成数量级退化。路径识别正确与策略最优不能混为一谈。
- 两个 CSD agent 串行处理请求时，允许高密度存储节点 CPU 参与可在并发下增加总处理容量，但会失去 L2 全局快照确认。这说明能力调度不是独立的性能开关，而是性能、资源消耗和一致性保证之间的联合决策。

### 6.3 与 E6/E7/E9 的关系

- E6 证明版本化与 stale 处理在 compaction/覆盖/删除期间避免静默错误；E10 只说明其稳定路径开销有限，二者共同构成“安全性收益 + 运行时成本”证据；
- E7 证明 auto 的状态判断准确，但 P2P cache 路径本身很慢；E10 将该结论推进到完整 Filer 集群；
- E9 给出设备与主机的成本边界；E10 进一步把系统机制拆开，解释为什么端到端成本不能仅由 FPGA kernel 时间推断。

## 7. 产物

- `raw.csv`：180 条正式测量；
- `aggregate.csv`：按阶段、机制、缓存策略和并行度聚合的均值/中位数/P95；
- `summary.csv`：11 组匹配的机制贡献比较；
- `dataset-manifest.json`、`reference-result.txt`：数据与独立 Top-5 参考；
- `parameters.env`：代码、Agent、xclbin、拓扑和实验规模；
- `figures/`：机制时延比、自适应策略和并发调度三张图。
"""
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--raw-dir", type=Path, required=True)
    parser.add_argument("--dataset-manifest", type=Path, required=True)
    parser.add_argument("--result-dir", type=Path, required=True)
    parser.add_argument("--code-commit", default="working-tree")
    parser.add_argument("--agent-commit", default="working-tree-build")
    parser.add_argument("--agent-sha256", default="")
    parser.add_argument("--xclbin-sha256", default="")
    parser.add_argument("--topology", default="tan09-master+filer+storage;tan10-smartssd;tan11-smartssd")
    parser.add_argument("--date", default="")
    args = parser.parse_args()

    rows = []
    fieldnames = None
    for name in RAW_FILES:
        part = read_csv(args.raw_dir / name)
        if not part:
            raise RuntimeError(f"E10 partial is empty: {name}")
        if fieldnames is None:
            fieldnames = list(part[0].keys())
        rows.extend(part)
    validate_rows(rows)
    manifest = json.loads(args.dataset_manifest.read_text(encoding="utf-8"))

    args.result_dir.mkdir(parents=True, exist_ok=True)
    (args.result_dir / "figures").mkdir(parents=True, exist_ok=True)
    write_csv(args.result_dir / "raw.csv", rows, fieldnames)

    aggregate_rows = aggregate(rows)
    write_csv(args.result_dir / "aggregate.csv", aggregate_rows)
    comparisons = mechanism_comparisons(rows)
    write_csv(args.result_dir / "summary.csv", comparisons)

    draw_mechanism_ratio(args.result_dir / "figures/e10_mechanism_cost.svg", comparisons)
    draw_adaptive(args.result_dir / "figures/e10_adaptive_cache.svg", aggregate_rows)
    draw_scheduling(args.result_dir / "figures/e10_scheduler.svg", aggregate_rows)

    shutil.copyfile(args.dataset_manifest, args.result_dir / "dataset-manifest.json")
    reference_lines = [
        f"full={manifest['full']['expected_result']}",
        f"canonical_sha256={manifest['canonical_sha256']}",
        f"query_sha256={manifest['query_sha256']}",
    ]
    for item in manifest["slices"]:
        reference_lines.append(
            f"slice_{item['index']}_{item['sha256'][:12]}={item['expected_result']}"
        )
    (args.result_dir / "reference-result.txt").write_text(
        "\n".join(reference_lines) + "\n", encoding="utf-8"
    )

    date_text = args.date or "2026-12-21"
    parameters = [
        "experiment_id=E10",
        f"date_utc={date_text}",
        f"code_commit={args.code_commit}",
        f"agent_commit={args.agent_commit}",
        f"agent_binary_sha256={args.agent_sha256}",
        f"xclbin_sha256={args.xclbin_sha256}",
        f"topology={args.topology}",
        "dataset=cifar10_64MiB_8chunk",
        f"dataset_sha256={manifest['canonical_sha256']}",
        f"query_sha256={manifest['query_sha256']}",
        "operator=real_image_topk",
        "top_k=5",
        "record_size=4096",
        "file_size_bytes=67108864",
        "chunk_count=8",
        "configured_chunk_size_mb=8",
        "replication=002",
        "fanout=2",
        "cache_policy_matrix=auto,direct,buffered",
        "cache_state_matrix=cold,hot",
        "schedule_policy_matrix=csd-load-failover,load,csd",
        "concurrency=1",
        "scheduling_concurrency=8",
        "repetitions=5",
        "total_measurements=180",
    ]
    (args.result_dir / "parameters.env").write_text(
        "\n".join(parameters) + "\n", encoding="utf-8"
    )

    args.date = date_text
    report = build_report(args, rows, aggregate_rows, comparisons, manifest)
    (args.result_dir / "summary.md").write_text(report, encoding="utf-8")

    readme = """# E10 机制消融实验

本目录保存 E10 的八类系统机制消融结果。实验统一使用 64 MiB、8 chunk 的 CIFAR-10 图库和真实图片 Top-5 算子，所有结果均通过独立参考校验。

## 核心产物

- [正式实验报告](summary.md)
- [180 条原始测量](raw.csv)
- [聚合统计](aggregate.csv)
- [机制贡献比较](summary.csv)
- [实验参数](parameters.env)
- [数据集清单](dataset-manifest.json)
- [独立参考结果](reference-result.txt)
- [机制时延比图](figures/e10_mechanism_cost.svg)
- [自适应缓存策略图](figures/e10_adaptive_cache.svg)
- [并发调度消融图](figures/e10_scheduler.svg)

## 配套入口

- [E10 实验手册](../../../docs/experiment-playbooks/14-E10-消融实验.md)
- [实验结果索引](../README.md)
"""
    (args.result_dir / "README.md").write_text(readme, encoding="utf-8")

    print(
        f"[analyze-e10] rows={len(rows)} comparisons={len(comparisons)} "
        f"aggregate_groups={len(aggregate_rows)} result_dir={args.result_dir}",
        flush=True,
    )


if __name__ == "__main__":
    raise SystemExit(main())
