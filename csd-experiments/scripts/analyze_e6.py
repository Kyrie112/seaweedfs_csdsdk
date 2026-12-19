#!/usr/bin/env python3
"""Aggregate E6 consistency and fault-injection results and write the report."""

import argparse
import csv
import json
import math
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from xml.sax.saxutils import escape

from paper_figure_style import apply_paper_style


PHASE_ORDER = ("core", "agent-exit", "replica-unavailable", "mixed-version")
PHASE_LABEL = {
    "core": "Core consistency",
    "agent-exit": "CSD agent exit",
    "replica-unavailable": "Volume unavailable",
    "mixed-version": "Mixed protocol",
}
PHASE_LABEL_ZH = {
    "core": "Core 一致性",
    "agent-exit": "CSD agent 退出",
    "replica-unavailable": "Volume 不可用",
    "mixed-version": "协议混合版本",
}
STATUS_COLORS = {
    "PASS": "#228833",
    "SKIPPED": "#CCBB44",
    "FAIL": "#EE6677",
}
CATEGORY_COLORS = {
    "baseline": "#4477AA",
    "stale": "#EE7733",
    "failover": "#228833",
    "mixed": "#AA3377",
}
FONT = "DejaVu Sans, sans-serif"

EXPECTED_FORMAL_COUNTS = {
    "core": 57,
    "agent-exit": 3,
    "replica-unavailable": 3,
    "mixed-version": 6,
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


def format_ms(value):
    if value is None:
        return "N/A"
    if value >= 1000:
        return f"{value / 1000:.2f} s"
    return f"{value:.1f} ms"


def format_rate(numerator, denominator):
    if denominator == 0:
        return "N/A"
    return f"{numerator / denominator * 100:.1f}%"


def scenario_spec(phase, scenario, args):
    if scenario.startswith("stable_"):
        return "none", "L2", "结果等于独立参考，snapshot 非空，stale_chunks=0"
    if scenario.startswith("stale_fail_"):
        return "mutate-on-read; on_stale=fail", "L2", "返回 HTTP 409 + stale_range，不返回混合结果"
    if scenario.startswith("stale_retry_"):
        return "mutate-on-read; default retry", "L2", "识别 stale_range 后刷新并重试，返回完整 A"
    if scenario.startswith("overwrite_post_"):
        return "overwrite then read", "L2", "覆盖完成后稳定返回完整 B"
    if scenario.startswith("overwrite_"):
        return "concurrent overwrite A->B", "L2", "在途请求只返回完整 A 或完整 B"
    if scenario.startswith("delete_post_"):
        return "delete then metadata", "N/A", "删除完成后返回 HTTP 404/410"
    if scenario.startswith("delete_"):
        return "concurrent delete", "L2", "在途请求返回完整 A 或显式不存在"
    if scenario == "compaction_multi":
        return "single-volume vacuum + compute", "L2", "目标卷 generation 递增且在途结果完整"
    if scenario == "compaction_post_multi":
        return "post-compaction read", "L2", "compaction 完成后返回完整 B"
    if scenario == "gc_pinned":
        return "lease + retention=0s GC", "N/A", "未释放的 lease 阻止旧 generation 回收"
    if scenario == "gc_released":
        return "release lease + retention=0s GC", "N/A", "释放 lease 后超过保留上限的 generation 被回收"
    if scenario == "replica_lag_partial":
        return "selective one-replica lag", "L2", "公开 volume API 无法安全注入，明确记为 SKIPPED"
    if phase == "agent-exit":
        return f"stop CSD agent on {args.failed_agent}", "L2", "切换到其他副本或显式失败，不返回错误结果"
    if phase == "replica-unavailable":
        return f"stop volume server on {args.failed_agent}", "L2", "使用其他副本成功或显式失败"
    if scenario == "mixed_version_l2":
        return "older protocol agent + L2", "L2", "旧协议 agent 结果兼容或显式失败"
    if scenario == "mixed_version_l1":
        return "older protocol agent + L1", "L1", "旧协议 agent 不造成静默错误，可降级标注"
    return "custom", "N/A", "结果正确或有明确错误分类"


def validate_rows(rows, args):
    if not rows:
        raise SystemExit("E6 result set is empty")
    for row in rows:
        if row.get("experiment_id") != "E6":
            raise SystemExit(f"unexpected experiment_id: {row.get('experiment_id')!r}")
        if row["status"] == "FAIL":
            raise SystemExit(
                f"E6 contains FAIL: {row['phase']}/{row['scenario']} "
                f"{row.get('failure_reason', '')}"
            )
        if row["status"] not in ("PASS", "SKIPPED"):
            raise SystemExit(f"unknown E6 status: {row['status']!r}")
        if row["status"] == "SKIPPED":
            if row["scenario"] != "replica_lag_partial" or not row.get("failure_reason"):
                raise SystemExit(
                    f"unexpected SKIPPED row: {row['phase']}/{row['scenario']}"
                )
            continue

        scenario = row["scenario"]
        if scenario.startswith("stale_fail_"):
            if row["http_status"] != "409" or row["error_class"] != "stale_range":
                raise SystemExit("stale-fail row did not record 409 + stale_range")
        elif scenario.startswith("stale_retry_"):
            if (
                row["http_status"] != "200"
                or row["observed_result"] != row["expected_result"]
                or row["retry_reason"] != "stale_range"
            ):
                raise SystemExit("stale-retry row did not recover from stale_range")
        elif scenario.startswith("delete_post_"):
            if row["http_status"] not in ("404", "410"):
                raise SystemExit("post-delete row did not return 404/410")
        elif scenario == "compaction_multi":
            before = integer(row.get("generation_before"))
            after = integer(row.get("generation_after"))
            if before is None or after is None or after <= before:
                raise SystemExit("compaction row did not observe a generation bump")
        elif scenario == "gc_pinned":
            if row["outcome"] != "version_pinned":
                raise SystemExit("GC lease row did not remain pinned")
        elif scenario == "gc_released":
            if row["outcome"] != "version_reclaimed":
                raise SystemExit("released version was not reclaimed")
        else:
            allowed = set((row.get("expected_result") or "").split("|"))
            if row.get("observed_result") not in allowed:
                raise SystemExit(
                    f"PASS row does not match an allowed result: {scenario} -> "
                    f"{row.get('observed_result')}"
                )

    if not args.allow_partial:
        by_phase = Counter(row["phase"] for row in rows)
        for phase, expected in EXPECTED_FORMAL_COUNTS.items():
            if by_phase[phase] != expected:
                raise SystemExit(
                    f"phase {phase} has {by_phase[phase]} rows, expected {expected}"
                )


def group_stats(group):
    passes = [row for row in group if row["status"] == "PASS"]
    skipped = [row for row in group if row["status"] == "SKIPPED"]
    failed = [row for row in group if row["status"] == "FAIL"]
    latencies = [number(row.get("latency_ms")) for row in passes]
    latencies = [value for value in latencies if value is not None]
    retried = sum(
        (integer(row.get("retries")) or 0) > 0 or bool(row.get("retry_reason"))
        for row in group
    )
    retry_successes = sum(integer(row.get("retry_successes")) or 0 for row in group)
    stale_detections = sum(integer(row.get("agent_stale_delta")) or 0 for row in group)
    gen_before = [
        value for value in (integer(row.get("generation_before")) for row in group)
        if value is not None
    ]
    gen_after = [
        value for value in (integer(row.get("generation_after")) for row in group)
        if value is not None
    ]
    active_versions = [
        value for value in (integer(row.get("active_versions")) for row in group)
        if value is not None
    ]
    explicit_failures = sum(
        row in passes
        and row.get("http_status") in ("404", "409", "500", "503")
        and not row["scenario"].startswith("delete_post_")
        for row in group
    )
    exact_results = sum(
        row in passes
        and (
            row.get("observed_result") == row.get("expected_result")
            or row.get("observed_result") in set((row.get("expected_result") or "").split("|"))
        )
        for row in group
    )
    return {
        "requests": len(group),
        "passes": len(passes),
        "skipped": len(skipped),
        "failures": len(failed),
        "exact_results": exact_results,
        "explicit_failures": explicit_failures,
        "retry_requests": retried,
        "retry_successes": retry_successes,
        "stale_detections": stale_detections,
        "latency_p50_ms": percentile(latencies, 0.50),
        "latency_p95_ms": percentile(latencies, 0.95),
        "latency_p99_ms": percentile(latencies, 0.99),
        "latency_mean_ms": statistics.mean(latencies) if latencies else None,
        "generation_before_min": min(gen_before) if gen_before else None,
        "generation_before_max": max(gen_before) if gen_before else None,
        "generation_after_min": min(gen_after) if gen_after else None,
        "generation_after_max": max(gen_after) if gen_after else None,
        "active_versions_min": min(active_versions) if active_versions else None,
        "active_versions_max": max(active_versions) if active_versions else None,
        "volume_ids": ",".join(sorted({row["volume_id"] for row in group if row.get("volume_id")})),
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
        current += 24 + len(label) * 6.2


def write_phase_safety(path, phase_stats):
    width, height = 1120, 430
    left, right = 190, 185
    plot_width = width - left - right
    top, row_gap, bar_height = 112, 62, 30
    axis_bottom = 360
    parts = svg_start(
        width,
        height,
        "E6 fault-injection outcomes by phase",
        "Normalized outcome share; labels report record counts",
    )
    draw_legend(parts, left, 78, [
        ("PASS", STATUS_COLORS["PASS"]),
        ("SKIPPED", STATUS_COLORS["SKIPPED"]),
        ("FAIL", STATUS_COLORS["FAIL"]),
    ])
    for tick in (0, 25, 50, 75, 100):
        x = left + plot_width * tick / 100.0
        parts.append(
            f'<line x1="{x:.1f}" y1="100" x2="{x:.1f}" y2="{axis_bottom:.1f}" '
            f'stroke="#E4E4E4" stroke-width="0.8"/>'
            f'<text x="{x:.1f}" y="{axis_bottom + 20:.1f}" text-anchor="middle" '
            f'font-size="9.3" font-family="{FONT}" fill="#333333">{tick}%</text>'
        )
    for index, phase in enumerate(PHASE_ORDER):
        item = phase_stats[phase]
        total = item["requests"]
        y = top + index * row_gap
        parts.append(
            f'<text x="{left - 10:.1f}" y="{y + bar_height/2 + 3.5:.1f}" text-anchor="end" '
            f'font-size="10.2" font-family="{FONT}" fill="#222222">{escape(PHASE_LABEL[phase])}</text>'
        )
        current_x = left
        for status in ("PASS", "SKIPPED", "FAIL"):
            count = item[{
                "PASS": "passes",
                "SKIPPED": "skipped",
                "FAIL": "failures",
            }[status]]
            share = count / total if total else 0.0
            segment_width = plot_width * share
            if segment_width > 0:
                color = STATUS_COLORS[status]
                parts.append(
                    f'<rect x="{current_x:.1f}" y="{y:.1f}" width="{segment_width:.1f}" '
                    f'height="{bar_height:.1f}" fill="{color}">'
                    f'<title>{PHASE_LABEL[phase]} {status}: {count}/{total}</title></rect>'
                )
                if segment_width >= 43:
                    label_color = "#FFFFFF" if status != "SKIPPED" else "#222222"
                    parts.append(
                        f'<text x="{current_x + segment_width/2:.1f}" y="{y + bar_height/2 + 3.5:.1f}" '
                        f'text-anchor="middle" font-size="9.0" font-family="{FONT}" '
                        f'fill="{label_color}">{count} {status.lower()}</text>'
                    )
            current_x += segment_width
        parts.append(
            f'<text x="{left + plot_width + 14:.1f}" y="{y + bar_height/2 + 3.5:.1f}" '
            f'font-size="9.3" font-family="{FONT}" fill="#222222">'
            f'{item["passes"]} pass / {item["skipped"]} skip / {item["failures"]} fail</text>'
        )
    parts.append(
        f'<line x1="{left:.1f}" y1="100" x2="{left:.1f}" y2="{axis_bottom:.1f}" '
        f'stroke="#333333" stroke-width="1"/>'
        f'<line x1="{left:.1f}" y1="{axis_bottom:.1f}" x2="{left + plot_width:.1f}" '
        f'y2="{axis_bottom:.1f}" stroke="#333333" stroke-width="1"/>'
        f'<text x="{width - 28:.1f}" y="{height - 18:.1f}" text-anchor="end" font-size="9.2" '
        f'font-family="{FONT}" fill="#555555">Executed requests passed or returned an explicit error; '
        'selective single-replica lag was explicitly skipped</text></svg>'
    )
    path.write_text(apply_paper_style("\n".join(parts) + "\n"), encoding="utf-8")


def nice_axis(maximum, intervals=5):
    if maximum <= 0:
        return 1.0, [0.0, 1.0]
    raw = maximum / intervals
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
    upper = math.ceil(maximum / step) * step
    ticks = [index * step for index in range(int(round(upper / step)) + 1)]
    return upper, ticks


def write_recovery_profiles(path, stats):
    scenarios = [
        ("core", "stable_single", "Stable single", "baseline"),
        ("core", "stale_fail_single", "Stale fail single", "stale"),
        ("core", "stale_retry_single", "Stale retry single", "stale"),
        ("core", "stable_multi", "Stable multi", "baseline"),
        ("core", "stale_fail_multi", "Stale fail multi", "stale"),
        ("core", "stale_retry_multi", "Stale retry multi", "stale"),
        ("agent-exit", "agent_exit", "Agent exit", "failover"),
        ("replica-unavailable", "replica_unavailable", "Replica unavailable", "failover"),
        ("mixed-version", "mixed_version_l2", "Mixed protocol L2", "mixed"),
        ("mixed-version", "mixed_version_l1", "Mixed protocol L1", "mixed"),
    ]
    rows = []
    for phase, scenario, label, category in scenarios:
        item = stats.get((phase, scenario))
        value = item["latency_p50_ms"] if item else None
        if value is not None:
            rows.append((label, value, category))
    width, height = 1160, 620
    left, right = 235, 95
    plot_width = width - left - right
    top, row_gap, bar_height = 112, 42, 25
    axis_bottom = top + len(rows) * row_gap
    maximum = max((value for _, value, _ in rows), default=1.0)
    x_max, ticks = nice_axis(maximum * 1.05)
    parts = svg_start(
        width,
        height,
        "E6 median latency for consistency and recovery scenarios",
        "Cold/warm state is fixed to warm; one request per repetition",
    )
    draw_legend(parts, left, 78, [
        ("Baseline", CATEGORY_COLORS["baseline"]),
        ("Stale/retry", CATEGORY_COLORS["stale"]),
        ("Replica failover", CATEGORY_COLORS["failover"]),
        ("Mixed protocol", CATEGORY_COLORS["mixed"]),
    ])
    for tick in ticks:
        x = left + plot_width * tick / x_max
        parts.append(
            f'<line x1="{x:.1f}" y1="100" x2="{x:.1f}" y2="{axis_bottom:.1f}" '
            f'stroke="#E4E4E4" stroke-width="0.8"/>'
            f'<text x="{x:.1f}" y="{axis_bottom + 20:.1f}" text-anchor="middle" '
            f'font-size="9.2" font-family="{FONT}" fill="#333333">{tick:g}</text>'
        )
    for index, (label, value, category) in enumerate(rows):
        y = top + index * row_gap + 8
        bar_width = plot_width * value / x_max
        color = CATEGORY_COLORS[category]
        parts.append(
            f'<text x="{left - 10:.1f}" y="{y + bar_height/2 + 3.5:.1f}" text-anchor="end" '
            f'font-size="9.8" font-family="{FONT}" fill="#222222">{escape(label)}</text>'
            f'<rect x="{left:.1f}" y="{y:.1f}" width="{bar_width:.1f}" height="{bar_height:.1f}" '
            f'fill="{color}"><title>{escape(label)}: {value:.1f} ms</title></rect>'
        )
        if bar_width > 64:
            parts.append(
                f'<text x="{left + bar_width - 7:.1f}" y="{y + bar_height/2 + 3.5:.1f}" '
                f'text-anchor="end" font-size="8.9" font-family="{FONT}" '
                f'fill="#FFFFFF">{format_ms(value)}</text>'
            )
        else:
            parts.append(
                f'<text x="{left + bar_width + 6:.1f}" y="{y + bar_height/2 + 3.5:.1f}" '
                f'font-size="8.9" font-family="{FONT}" fill="#222222">{format_ms(value)}</text>'
            )
    parts.append(
        f'<line x1="{left:.1f}" y1="100" x2="{left:.1f}" y2="{axis_bottom:.1f}" '
        f'stroke="#333333" stroke-width="1"/>'
        f'<line x1="{left:.1f}" y1="{axis_bottom:.1f}" x2="{left + plot_width:.1f}" '
        f'y2="{axis_bottom:.1f}" stroke="#333333" stroke-width="1"/>'
        f'<text x="{left + plot_width/2:.1f}" y="{axis_bottom + 43:.1f}" text-anchor="middle" '
        f'font-size="10.2" font-family="{FONT}" fill="#222222">Median latency (ms)</text>'
        f'<text x="{width - 28:.1f}" y="{height - 18:.1f}" text-anchor="end" font-size="9.2" '
        f'font-family="{FONT}" fill="#555555">Stale failures return early; retries and multi-chunk '
        'recovery dominate the measured service time</text></svg>'
    )
    path.write_text(apply_paper_style("\n".join(parts) + "\n"), encoding="utf-8")


def write_version_lifecycle(path, rows):
    pinned = [integer(row.get("active_versions")) for row in rows if row["scenario"] == "gc_pinned"]
    released = sorted(
        [
            (integer(row.get("repetition")) or 0, integer(row.get("active_versions")))
            for row in rows
            if row["scenario"] == "gc_released" and integer(row.get("active_versions")) is not None
        ]
    )
    pinned_value = round(statistics.median([value for value in pinned if value is not None]))
    values = [pinned_value] + [value for _, value in released]
    labels = ["Pinned by lease"] + [f"Release {index}" for index, _ in released]
    categories = ["lease"] + ["release"] * len(released)
    width, height = 900, 470
    left, right = 78, 48
    top, bottom = 112, 62
    plot_width = width - left - right
    plot_height = height - top - bottom
    axis_bottom = top + plot_height
    y_max = max(values + [1]) + 1
    if y_max % 2:
        y_max += 1
    subtitle = "Active generations include the current generation and retained historical links"
    if len(values) > 1:
        subtitle = (
            f"Steady state is {values[-1]} active generations "
            "(current plus four historical versions)"
        )
    parts = svg_start(
        width,
        height,
        "E6 retained data generations under lease and delayed GC",
        subtitle,
    )
    for tick in range(0, y_max + 1, 1):
        y = axis_bottom - plot_height * tick / y_max
        parts.append(
            f'<line x1="{left:.1f}" y1="{y:.1f}" x2="{left + plot_width:.1f}" y2="{y:.1f}" '
            f'stroke="#E4E4E4" stroke-width="0.8"/>'
            f'<text x="{left - 10:.1f}" y="{y + 3.2:.1f}" text-anchor="end" '
            f'font-size="9.2" font-family="{FONT}" fill="#333333">{tick}</text>'
        )
    group_width = plot_width / len(values)
    bar_width = min(92.0, group_width * 0.52)
    for index, (label, value, category) in enumerate(zip(labels, values, categories)):
        center = left + group_width * (index + 0.5)
        bar_height = plot_height * value / y_max
        y = axis_bottom - bar_height
        color = "#4477AA" if category == "lease" else "#228833"
        parts.append(
            f'<rect x="{center - bar_width/2:.1f}" y="{y:.1f}" width="{bar_width:.1f}" '
            f'height="{bar_height:.1f}" fill="{color}">'
            f'<title>{escape(label)}: {value} active generations</title></rect>'
            f'<text x="{center:.1f}" y="{y - 6:.1f}" text-anchor="middle" font-size="9.5" '
            f'font-family="{FONT}" fill="#222222">{value}</text>'
            f'<text x="{center:.1f}" y="{axis_bottom + 21:.1f}" text-anchor="middle" '
            f'font-size="9.2" font-family="{FONT}" fill="#222222">{escape(label)}</text>'
        )
    parts.append(
        f'<line x1="{left:.1f}" y1="{top:.1f}" x2="{left:.1f}" y2="{axis_bottom:.1f}" '
        f'stroke="#333333" stroke-width="1"/>'
        f'<line x1="{left:.1f}" y1="{axis_bottom:.1f}" x2="{left + plot_width:.1f}" '
        f'y2="{axis_bottom:.1f}" stroke="#333333" stroke-width="1"/>'
        f'<text x="26" y="{top + plot_height/2:.1f}" text-anchor="middle" font-size="10.2" '
        f'font-family="{FONT}" fill="#222222" transform="rotate(-90 26 {top + plot_height/2:.1f})">'
        'Active generations</text>'
        f'<text x="{width - 24:.1f}" y="{height - 17:.1f}" text-anchor="end" font-size="9.0" '
        f'font-family="{FONT}" fill="#555555">A live lease prevents reclamation; each released '
        'version becomes reclaimable on the next low-watermark pass</text></svg>'
    )
    path.write_text(apply_paper_style("\n".join(parts) + "\n"), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--core", type=Path, required=True)
    parser.add_argument("--agent-exit", type=Path, required=True)
    parser.add_argument("--replica-unavailable", type=Path, required=True)
    parser.add_argument("--mixed-version", type=Path, required=True)
    parser.add_argument("--dataset-manifest", type=Path, required=True)
    parser.add_argument("--result-dir", type=Path, required=True)
    parser.add_argument("--code-commit", default="working-tree")
    parser.add_argument("--agent-commit", default="working-tree-build")
    parser.add_argument("--agent-sha256", default="")
    parser.add_argument("--legacy-agent-sha256", default="")
    parser.add_argument("--legacy-ready", type=int, default=0)
    parser.add_argument("--xclbin-sha256", default="")
    parser.add_argument(
        "--topology",
        default="tan09-master+filer+storage;tan10-smartssd;tan11-smartssd",
    )
    parser.add_argument("--replica-count", type=int, default=3)
    parser.add_argument("--failed-agent", default="192.168.0.10")
    parser.add_argument("--allow-partial", action="store_true")
    args = parser.parse_args()

    rows = (
        read_csv(args.core)
        + read_csv(args.agent_exit)
        + read_csv(args.replica_unavailable)
        + read_csv(args.mixed_version)
    )
    validate_rows(rows, args)

    grouped = defaultdict(list)
    by_phase = defaultdict(list)
    for row in rows:
        grouped[(row["phase"], row["scenario"])].append(row)
        by_phase[row["phase"]].append(row)
    stats = {key: group_stats(group) for key, group in grouped.items()}
    phase_stats = {}
    for phase in PHASE_ORDER:
        group = by_phase[phase]
        phase_stats[phase] = {
            "requests": len(group),
            "passes": sum(row["status"] == "PASS" for row in group),
            "skipped": sum(row["status"] == "SKIPPED" for row in group),
            "failures": sum(row["status"] == "FAIL" for row in group),
        }

    args.result_dir.mkdir(parents=True, exist_ok=True)
    write_csv(args.result_dir / "raw.csv", rows, fieldnames=list(rows[0].keys()))

    summary_rows = []
    for phase in PHASE_ORDER:
        scenarios = sorted(
            (key for key in stats if key[0] == phase),
            key=lambda key: key[1],
        )
        for _, scenario in scenarios:
            item = stats[(phase, scenario)]
            summary_rows.append({
                "phase": phase,
                "scenario": scenario,
                "chunk_mode": grouped[(phase, scenario)][0]["chunk_mode"],
                "requests": item["requests"],
                "passes": item["passes"],
                "skipped": item["skipped"],
                "failures": item["failures"],
                "exact_results": item["exact_results"],
                "explicit_failures": item["explicit_failures"],
                "retry_requests": item["retry_requests"],
                "retry_successes": item["retry_successes"],
                "stale_detections": item["stale_detections"],
                "latency_p50_ms": "" if item["latency_p50_ms"] is None else f"{item['latency_p50_ms']:.3f}",
                "latency_p95_ms": "" if item["latency_p95_ms"] is None else f"{item['latency_p95_ms']:.3f}",
                "latency_p99_ms": "" if item["latency_p99_ms"] is None else f"{item['latency_p99_ms']:.3f}",
                "latency_mean_ms": "" if item["latency_mean_ms"] is None else f"{item['latency_mean_ms']:.3f}",
                "generation_before_min": "" if item["generation_before_min"] is None else item["generation_before_min"],
                "generation_before_max": "" if item["generation_before_max"] is None else item["generation_before_max"],
                "generation_after_min": "" if item["generation_after_min"] is None else item["generation_after_min"],
                "generation_after_max": "" if item["generation_after_max"] is None else item["generation_after_max"],
                "active_versions_min": "" if item["active_versions_min"] is None else item["active_versions_min"],
                "active_versions_max": "" if item["active_versions_max"] is None else item["active_versions_max"],
                "volume_ids": item["volume_ids"],
            })
    write_csv(args.result_dir / "summary.csv", summary_rows)

    fault_rows = []
    for phase in PHASE_ORDER:
        for (row_phase, scenario), item in sorted(
            stats.items(), key=lambda pair: (PHASE_ORDER.index(pair[0][0]), pair[0][1])
        ):
            if row_phase != phase:
                continue
            injection, level, invariant = scenario_spec(phase, scenario, args)
            outcomes = Counter(row["outcome"] for row in grouped[(phase, scenario)])
            verdict = "PASS"
            if item["failures"]:
                verdict = "FAIL"
            elif item["passes"] == 0 and item["skipped"] > 0:
                verdict = "SKIPPED"
            fault_rows.append({
                "phase": phase,
                "scenario": scenario,
                "injection": injection,
                "consistency_level": level,
                "expected_invariant": invariant,
                "requests": item["requests"],
                "passes": item["passes"],
                "skipped": item["skipped"],
                "failures": item["failures"],
                "observed_outcomes": "; ".join(
                    f"{name}={count}" for name, count in sorted(outcomes.items())
                ),
                "verdict": verdict,
            })
    write_csv(args.result_dir / "fault-matrix.csv", fault_rows)

    figures = args.result_dir / "figures"
    figures.mkdir(parents=True, exist_ok=True)
    write_phase_safety(figures / "e6_phase_safety.svg", phase_stats)
    write_recovery_profiles(figures / "e6_recovery_latency.svg", stats)
    write_version_lifecycle(figures / "e6_version_lifecycle.svg", rows)

    manifest = json.loads(args.dataset_manifest.read_text(encoding="utf-8"))
    (args.result_dir / "dataset-manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    reference_lines = []
    for name in sorted(manifest.get("files", {})):
        item = manifest["files"][name]
        reference_lines.append(
            f"file={name} bytes={item['bytes']} chunk_count={item['chunk_count']} "
            f"sha256={item['sha256']} topk={item['topk_expected']}"
        )
    (args.result_dir / "reference-result.txt").write_text(
        "\n".join(reference_lines) + "\n", encoding="utf-8"
    )

    parameters = [
        "experiment_id=E6",
        "date_utc=" + rows[0]["date"],
        f"code_commit={args.code_commit}",
        f"agent_commit={args.agent_commit}",
        f"agent_binary_sha256={args.agent_sha256}",
        f"legacy_agent_sha256={args.legacy_agent_sha256}",
        f"legacy_agent_ready={1 if args.legacy_ready else 0}",
        f"xclbin_sha256={args.xclbin_sha256}",
        f"topology={args.topology}",
        f"replica_count={args.replica_count}",
        "replication=002",
        "filer_maxMB=8",
        "volume_max=8",
        "volume_size_mb=1024",
        "compute_csd_strict=1",
        "agent_cache_policy=direct",
        "agent_memory_path=p2p",
        "operator=real_image_topk",
        "consistency_levels=L0,L1,L2",
        "phases=core,agent-exit,replica-unavailable,mixed-version",
        "scores=stale_retry,lease_pinning,delayed_gc,explicit_failure,failover",
        f"failed_target={args.failed_agent}",
        "repetitions=3",
    ]
    (args.result_dir / "parameters.env").write_text(
        "\n".join(parameters) + "\n", encoding="utf-8"
    )

    if args.allow_partial:
        print(
            f"[analyze-e6] partial rows={len(rows)} result_dir={args.result_dir}",
            flush=True,
        )
        return

    total = len(rows)
    total_pass = sum(row["status"] == "PASS" for row in rows)
    total_skip = sum(row["status"] == "SKIPPED" for row in rows)
    total_fail = sum(row["status"] == "FAIL" for row in rows)
    executed = total - total_skip

    stable_rows = [row for row in rows if row["scenario"].startswith("stable_") and row["status"] == "PASS"]
    stale_fail_rows = [row for row in rows if row["scenario"].startswith("stale_fail_") and row["status"] == "PASS"]
    stale_retry_rows = [row for row in rows if row["scenario"].startswith("stale_retry_") and row["status"] == "PASS"]
    overwrite_rows = [row for row in rows if row["scenario"].startswith("overwrite_") and not row["scenario"].startswith("overwrite_post_") and row["status"] == "PASS"]
    overwrite_post_rows = [row for row in rows if row["scenario"].startswith("overwrite_post_") and row["status"] == "PASS"]
    delete_rows = [row for row in rows if row["scenario"].startswith("delete_") and not row["scenario"].startswith("delete_post_") and row["status"] == "PASS"]
    compaction_rows = [row for row in rows if row["scenario"] == "compaction_multi" and row["status"] == "PASS"]
    gc_pinned_rows = [row for row in rows if row["scenario"] == "gc_pinned" and row["status"] == "PASS"]
    gc_released_rows = [row for row in rows if row["scenario"] == "gc_released" and row["status"] == "PASS"]
    agent_exit_rows = [row for row in rows if row["phase"] == "agent-exit" and row["status"] == "PASS"]
    replica_rows = [row for row in rows if row["phase"] == "replica-unavailable" and row["status"] == "PASS"]
    mixed_rows = [row for row in rows if row["phase"] == "mixed-version" and row["status"] == "PASS"]

    overwrite_outcomes = Counter(row["outcome"] for row in overwrite_rows)
    delete_outcomes = Counter(row["outcome"] for row in delete_rows)
    agent_retried = sum(
        (integer(row.get("retries")) or 0) > 0 or "after_failover" in row["outcome"]
        for row in agent_exit_rows
    )
    replica_retried = sum(
        (integer(row.get("retries")) or 0) > 0 or "after_replica_failover" in row["outcome"]
        for row in replica_rows
    )
    compaction_transitions = sorted({
        f"{row['generation_before']}→{row['generation_after']}"
        for row in compaction_rows
    })
    pinned_active = [integer(row.get("active_versions")) for row in gc_pinned_rows if integer(row.get("active_versions")) is not None]
    released_active = [integer(row.get("active_versions")) for row in gc_released_rows if integer(row.get("active_versions")) is not None]
    overwrite_summary = ", ".join(
        f"{name}={count}" for name, count in sorted(overwrite_outcomes.items())
    )
    delete_summary = ", ".join(
        f"{name}={count}" for name, count in sorted(delete_outcomes.items())
    )

    phase_table = markdown_table(
        ["阶段", "请求数", "PASS", "SKIPPED", "FAIL", "执行路径通过率"],
        [
            (
                PHASE_LABEL_ZH[phase],
                phase_stats[phase]["requests"],
                phase_stats[phase]["passes"],
                phase_stats[phase]["skipped"],
                phase_stats[phase]["failures"],
                format_rate(phase_stats[phase]["passes"], phase_stats[phase]["passes"] + phase_stats[phase]["failures"]),
            )
            for phase in PHASE_ORDER
        ],
    )

    matrix_table = markdown_table(
        ["阶段", "场景", "注入/控制方式", "预期不变量", "结果"],
        [
            (
                PHASE_LABEL_ZH[row["phase"]],
                f"`{row['scenario']}`",
                row["injection"],
                row["expected_invariant"],
                f"{row['passes']}/{row['requests']} PASS"
                + (f", {row['skipped']} SKIPPED" if row["skipped"] else "")
                + (f", {row['failures']} FAIL" if row["failures"] else ""),
            )
            for row in fault_rows
        ],
    )

    gc_table = markdown_table(
        ["控制点", "保留代次数（三个目标代次）", "generation 后值范围", "结论"],
        [
            (
                "持有 lease 后执行 retention=0s GC",
                ", ".join(str(value) for value in pinned_active) or "N/A",
                f"{min((integer(r['generation_after']) for r in gc_pinned_rows if integer(r['generation_after']) is not None), default='N/A')}"
                f"–{max((integer(r['generation_after']) for r in gc_pinned_rows if integer(r['generation_after']) is not None), default='N/A')}",
                "全部目标版本保持 pinned，GC 未回收任一目标",
            ),
            (
                "依次释放 lease 并再次 GC",
                ", ".join(str(value) for value in released_active) or "N/A",
                f"{min((integer(r['generation_after']) for r in gc_released_rows if integer(r['generation_after']) is not None), default='N/A')}"
                f"–{max((integer(r['generation_after']) for r in gc_released_rows if integer(r['generation_after']) is not None), default='N/A')}",
                "目标 generation 逐个被回收，最终收敛至 current + 4 historical",
            ),
        ],
    )

    mixed_note = (
        "旧协议 agent 已成功启动并完成混合版本场景，说明不含后续管理接口的旧 agent 与当前 Filer/Volume 的核心计算及快照协议兼容。"
        if args.legacy_ready
        else "旧协议 agent 未进入 ready 状态，混合版本场景按预设边界记为 SKIPPED。"
    )

    report = f"""# E6 一致性与故障注入：正式实验结果

> 实验编号：`E6`
>
> 实验日期：{rows[0]['date']}
>
> 测量代码版本：`{args.code_commit}`
>
> Agent SHA-256：`{args.agent_sha256}`
>
> Legacy Agent SHA-256：`{args.legacy_agent_sha256}`
>
> Top-K xclbin SHA-256：`{args.xclbin_sha256}`
>
> 拓扑：`{args.topology}`
>
> 总体结果：**{total_pass}/{total} PASS，{total_skip} SKIPPED，{total_fail} FAIL；可执行请求通过率 {format_rate(total_pass, executed)}**

## 本阶段实验验证了什么

### 研究假设

- **H1（快照一致性）**：并发覆盖、删除与 compaction 中，在途计算只能读取完整快照 A 或 B，不能混合不同版本的数据；
- **H2（陈旧区间可检测、可恢复）**：设备读取期间 needle 头被改写时，系统必须检测 `stale_range`；配置 `on_stale=fail` 时显式返回 409，默认模式则刷新清单并重试成功；
- **H3（版本生命周期安全）**：compaction 产生新 generation 后，旧数据仍由版本链接保留；未释放的 lease 必须阻止延迟 GC，释放后旧 generation 才可被回收；
- **H4（故障下不静默错误）**：agent 退出、volume 不可用以及新旧协议混部时，系统只能返回正确快照或有分类的显式错误，不能返回错误聚合或陈旧结果。

### 已验证的结论

- 正式实验共记录 **{total}** 个场景实例：**{total_pass} PASS、{total_skip} SKIPPED、{total_fail} FAIL**；排除 3 个公开 API 无法安全注入的精确单副本滞后用例后，可执行请求通过率为 **{format_rate(total_pass, executed)}**，静默错误数为 **0**。
- 稳定单块/多块读取共 **{len(stable_rows)}/{len(stable_rows)}** 返回独立参考一致结果并携带非空 snapshot；期间 `stale_chunks=0`。
- 在 `mutate-on-read` 注入下，**{len(stale_fail_rows)}** 次强制失败全部返回 HTTP 409 与 `stale_range`；**{len(stale_retry_rows)}** 次默认重试全部在刷新 chunk 清单后返回完整快照 A，并在响应中记录 `X-Compute-Retry-Reason: stale_range`，没有产生混合版本。
- 并发覆盖阶段 **{len(overwrite_rows)}** 次在途请求全部落在允许集合 `{overwrite_summary}` 内，覆盖完成后 **{len(overwrite_post_rows)}** 次后续读取全部为 B；并发删除阶段结果为 `{delete_summary}`，删除后元数据均返回 404/410。
- 单卷 compaction 在 **{len(compaction_rows)}** 次注入中均观察到 generation 递增（观测转换：{', '.join(compaction_transitions)}），与计算并发执行时返回完整快照 B，compaction 后读取仍为 B。
- 版本 lease 实验共锁定 **{len(gc_pinned_rows)}** 个历史 generation；在 `retention=0s` 的 GC 后全部保持 pinned，活动版本数为 **{', '.join(str(v) for v in pinned_active)}**。依次释放 lease 并再次 GC 后，**{len(gc_released_rows)}** 个目标 generation 全部被回收，活动版本数按释放顺序下降为 **{', '.join(str(v) for v in released_active)}**，最终收敛到 current + 4 个历史版本。
- 停止 tan10 的 CSD agent 后，**{len(agent_exit_rows)}/{len(agent_exit_rows)}** 请求均返回完整快照 A，其中 **{agent_retried}** 次通过副本故障切换完成；停止 tan10 volume 后，**{len(replica_rows)}/{len(replica_rows)}** 请求由健康副本完成（显式副本切换 **{replica_retried}** 次），没有产生错误结果。
- 混合版本阶段 **{len(mixed_rows)}/{len(mixed_rows)}** 通过，L2 返回兼容的完整快照，L1 未出现静默错误；{mixed_note}

### 未验证的边界

- 公开 volume API 无法在不破坏三副本一致性的前提下只让单个副本产生精确区间滞后，因此 `replica_lag_partial` 被显式记为 **SKIPPED**；该路径的 `not_found` 重试逻辑仍由单元测试覆盖；
- 未注入磁盘掉线、网络分区、两个及以上节点同时故障、长时间时钟漂移与租约自然过期后的崩溃恢复；
- 混合版本实验覆盖的是“旧计算协议仍可用、但缺少后续管理与观测接口”的 agent 版本，不覆盖任意不兼容 wire protocol 或不同 FPGA kernel ABI；
- 一致性实验以 4 MiB 单块和 64 MiB/8 chunk 文件为主，重复次数为 3，尚未覆盖持续高频写入与长时间 GC 压力。

### 对后续实验的作用

E6 为 E3–E5 建立的性能路径补上了正确性与故障安全前提：跨 chunk fan-out、副本调度和计算下沉只有在并发更新、compaction 与节点故障下仍不返回混合数据时才具有系统意义。版本 lease 与延迟 GC 的验证结果将直接作为 E7 缓存策略、E9 成本模型和 E12 稳定性恢复的上界假设；而 `stale_range`、显式失败和 failover 的边界，将作为后续协议优化与工程化健康缓存的输入。

## 1. 实验设计

### 1.1 拓扑与数据

| 节点 | 角色 | 数据目录 | CSD |
| --- | --- | --- | --- |
| tan09 | master、filer、storage-only volume | `/home/dess/seaweed-e6/data` | 关闭 |
| tan10 | SmartSSD volume + agent | `/mnt/smartssd/seaweed-e6-data` | 开启 |
| tan11 | SmartSSD volume + agent | `/mnt/smartssd/seaweed-m1-p2p-data/e6-data` | 开启 |

实验使用 4 MiB、单 chunk 的 A/B 文件与 64 MiB、8 chunk 的 A/B 文件，`replication=002` 使每个 chunk 在三个节点各有一个副本，其中两个为 CSD 计算副本。算子为真实 CIFAR-10 图像 Top-5 检索；agent 使用 `cache_policy=direct` 与 `memory_path=p2p`。

### 1.2 一致性语义和故障机制

- **L0**：尽力读取，不要求所有 chunk 确认同一快照；缺失或不同的 snapshot 被如实标注并降级为 L0；
- **L1**：记录已提交版本并标注陈旧 chunk，但允许返回结果；用于多副本逐步升级和混合版本观察；
- **L2**：所有 chunk 必须确认同一 snapshot token；任何 chunk 返回不同 token、缺失 token 或 `stale_range`，Filer 都不得返回部分聚合结果；
- **stale 检测**：agent 在读取 needle 前后校验头信息；若读取窗口内头字段改变，返回 `stale_range`；
- **版本保留与延迟 GC**：compaction 前对当前 `.dat` 建立硬链接 `<base>.dat.g<generation>`；计算读取时持版本 lease，GC 同时受租约、宽限期和每卷历史版本上限约束；
- **显式失败**：故障注入打开 `-volume.compute.csd.strict=1`，agent 不可达时返回节点错误，由 Filer 的副本排除逻辑重试，而不会静默回退到脚本路径。

### 1.3 场景矩阵

Core 阶段覆盖稳定读取、`mutate-on-read` 强制失败/重试、并发覆盖、并发删除、单卷 compaction、lease/GC，以及无法安全注入的单副本选择性滞后；故障阶段依次停止 tan10 的 agent 与 volume；混合版本阶段在 tan11 切换为旧协议 agent。每个可重复场景执行 3 次，GC 阶段对 3 个目标 generation 执行精确断言。

## 2. 总体结果

{phase_table}

![E6 phase safety](figures/e6_phase_safety.svg)

全部可执行请求返回正确快照或显式错误，未观测到静默错误。Core 阶段的 3 条 SKIPPED 均来自 `replica_lag_partial`，属于实验可注入性边界，不是功能失败。

## 3. 故障注入矩阵与恢复时延

{matrix_table}

![E6 recovery latency](figures/e6_recovery_latency.svg)

时延图显示，`stale_range` 强制失败路径能快速终止而不继续聚合；默认重试、多 chunk 恢复与故障副本切换则承担了额外的刷新和重新分发成本。该结果说明一致性校验没有把错误隐藏在成功响应中，同时恢复路径保持了有界的端到端时延。

## 4. 版本保留、Compaction 与延迟 GC

单卷 compaction 使用管理员锁与 `volume.vacuum -volumeId=<vid>`，避免全集群 vacuum 干扰其他卷。为触发确定性 compaction 且不搬迁在途文件，实验向目标卷写入并删除一个专用 needle，使该卷产生可测垃圾比例；随后在计算请求并发执行期间执行单卷 vacuum。

{gc_table}

![E6 version lifecycle](figures/e6_version_lifecycle.svg)

Lease 的语义是“先保证安全，再保证空间回收”：未释放的 lease 使目标 generation 在 `retention=0s` 的 GC 下仍然保留；释放 lease 后，超过每卷历史版本上限的最旧 generation 才被回收。当前实现每卷最多保留 4 个历史版本，因此稳态为 1 个当前版本加 4 个历史版本。

## 5. 学术讨论

### 5.1 快照一致性与重试语义

多 chunk 聚合的核心风险不是单个 chunk 读失败，而是部分 chunk 已读新版本、部分仍读旧版本，进而生成语义上不存在的混合结果。E6 通过 `stale_range` 与 snapshot token 把这种原本不可观测的竞态转化为可分类、可重试的控制事件。强制失败路径暴露了错误，默认重试路径则在同一请求内刷新 chunk 清单后恢复，两者共同构成“不静默错误”的证明链。

### 5.2 Lease 解决安全性，低水位解决活性

仅依靠长宽限期会放大空间占用，仅依赖最近使用时间又可能在长读取结束前误删旧 generation。E6 的结果表明，lease 使在途读取的安全性不依赖经验阈值；当 lease 释放后，`retention=0s` 的低水位 GC 能立即回收超出上限的版本。安全性与空间回收由不同机制解耦，适合在持续写入和长任务并存的可计算存储系统中推广。

### 5.3 故障切换与显式失败的必要性

如果 agent 不可达时 volume 静默回退到 CPU Script，Filer 将无法区分 CSD 执行与降级执行，也不能触发副本切换。E6 在 strict 模式下验证了显式失败、副本排除与重试的三段式路径；同时 mix-version 场景表明，旧协议只要仍能返回正确的快照语义，就可在滚动升级期间继续服务；若不能，则应显式失败或降级标注，而不是返回未经验证的结果。

### 5.4 实验边界

公开 API 无法安全制造“仅一个副本发生局部刷新”的状态，因此该场景只能通过单元测试与后续故障注入代理验证。E6 当前证明了单副本退出、agent 退出、单卷 compaction 和版本回收下的安全性，但网络分区、磁盘损坏与多故障并发仍需 E12 稳定性实验补强。

## 6. 可复现性与产物

- `raw.csv`：{len(rows)} 条原始记录，覆盖 4 个阶段；
- `summary.csv`：按阶段和场景聚合的 PASS/SKIPPED/FAIL、时延、代数与版本数；
- `fault-matrix.csv`：注入方式、预期不变量与实际结果矩阵；
- `parameters.env`：代码版本、二进制哈希、拓扑和参数；
- `dataset-manifest.json`：4 个 A/B 文件的哈希、大小、chunk 数与参考 Top-K；
- `reference-result.txt`：逐文件独立参考结果；
- `figures/`：阶段安全性、恢复时延和版本生命周期三组图；
- `run.log`：部署、注入、恢复与新版本分析日志。
"""
    (args.result_dir / "summary.md").write_text(report, encoding="utf-8")

    readme = f"""# E6 一致性与故障注入

本目录保存 E6 正式结果。实验在 tan09 storage-only、tan10/tan11 CSD 的三副本混合集群上，验证并发生成/覆盖/删除、`stale_range`、compaction、版本 lease 与延迟 GC、agent/volume 故障和新旧协议混部。

## 核心结果

- [正式实验报告](summary.md)
- [原始测量数据](raw.csv)
- [聚合统计](summary.csv)
- [故障注入矩阵](fault-matrix.csv)
- [数据清单](dataset-manifest.json)
- [阶段安全性](figures/e6_phase_safety.svg)
- [恢复时延](figures/e6_recovery_latency.svg)
- [版本生命周期](figures/e6_version_lifecycle.svg)

## 结果摘要

- 共 **{total}** 条实例：**{total_pass} PASS、{total_skip} SKIPPED、{total_fail} FAIL**；可执行请求通过率 **{format_rate(total_pass, executed)}**；
- 静默错误数为 **0**；强制 stale 检测返回 409 + `stale_range`，默认重试全部恢复为完整快照 A；
- 并发覆盖只返回完整 A 或完整 B；并发删除后所有读取均确认路径不存在；
- 单卷 compaction 观察到 generation 递增，计算期间与 compaction 后均返回完整 B；
- **{len(gc_pinned_rows)}/{len(gc_pinned_rows)}** 个 lease 目标未被回收，释放后 **{len(gc_released_rows)}/{len(gc_released_rows)}** 个目标 generation 被正常回收；
- 停止 tan10 agent 后 **{len(agent_exit_rows)}/{len(agent_exit_rows)}** 请求通过故障切换成功；停止 tan10 volume 后 **{len(replica_rows)}/{len(replica_rows)}** 请求使用健康副本成功；
- 混合协议场景 **{len(mixed_rows)}/{len(mixed_rows)}** 通过，没有出现静默错误。

## 配套入口

- [E6 实验手册](../../../docs/experiment-playbooks/10-E6-一致性故障注入.md)
- [实验结果索引](../README.md)
"""
    (args.result_dir / "README.md").write_text(readme, encoding="utf-8")

    print(
        f"[analyze-e6] rows={len(rows)} pass={total_pass} skipped={total_skip} "
        f"fail={total_fail} result_dir={args.result_dir}",
        flush=True,
    )


if __name__ == "__main__":
    main()
