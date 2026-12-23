#!/usr/bin/env python3
"""Analyze E12 stability/recovery measurements and generate paper figures."""

import argparse
import csv
import json
import math
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from xml.sax.saxutils import escape

from paper_figure_style import apply_paper_style


FONT = "DejaVu Sans, sans-serif"
MIB = 1024 * 1024
FULL_SIZE = 64 * MIB
CHUNK_COUNT = 8
PHASE_ORDER = (
    "agent_restart",
    "endpoint_interrupt",
    "volume_restart",
    "filer_restart",
    "csd_timeout",
)
PHASE_LABEL = {
    "agent_restart": "Agent restart",
    "endpoint_interrupt": "Endpoint interrupt",
    "volume_restart": "Volume restart",
    "filer_restart": "Filer restart",
    "csd_timeout": "CSD timeout recovery",
}
STATE_ORDER = ("pre", "fault", "first_recovery", "post_recovery")
STATE_LABEL = {
    "baseline": "Healthy baseline",
    "pre": "Pre-fault",
    "fault": "During fault",
    "first_recovery": "First recovery",
    "post_recovery": "Post-recovery",
}
OUTCOME_LABEL = {
    "success_csd": "Native CSD success",
    "fallback_script": "CPU fallback success",
    "explicit_http_failure": "Explicit HTTP failure",
    "explicit_transport_failure": "Explicit transport failure",
}
COLORS = {
    "ink": "#222222",
    "muted": "#555555",
    "grid": "#D8D8D8",
    "csd": "#4477AA",
    "fallback": "#EE7733",
    "explicit": "#AA3377",
    "baseline": "#4477AA",
    "recovery": "#EE7733",
    "post": "#228833",
    "phase": ("#4477AA", "#EE7733", "#228833", "#AA3377", "#888888"),
}

SUMMARY_FIELDS = (
    "phase",
    "state",
    "requests",
    "passes",
    "silent_errors",
    "native_csd_success",
    "cpu_fallback_success",
    "explicit_failure",
    "latency_p50_ms",
    "latency_p95_ms",
    "latency_max_ms",
    "returned_bytes_median",
    "service_recovery_p50_ms",
    "process_ready_p50_ms",
)
RECOVERY_FIELDS = (
    "phase",
    "cycle",
    "process_ready_ms",
    "service_recovery_ms",
    "outage_duration_ms",
    "recovery_attempts",
    "first_recovery_latency_ms",
    "outcome",
    "status",
)
SCENARIO_FIELDS = (
    "phase",
    "cycles",
    "requests",
    "passes",
    "silent_errors",
    "native_csd_success",
    "cpu_fallback_success",
    "explicit_failure",
    "recovery_p50_ms",
    "recovery_min_ms",
    "recovery_max_ms",
    "process_ready_p50_ms",
    "outage_p50_ms",
    "first_recovery_latency_p50_ms",
    "post_latency_p50_ms",
)


def read_csv(path):
    with Path(path).open(newline="", encoding="utf-8") as source:
        return list(csv.DictReader(source))


def write_csv(path, rows, fieldnames):
    path.parent.mkdir(parents=True, exist_ok=True)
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


def markdown_table(headers, rows):
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return "\n".join(lines)


def load_rows(parts_dir):
    rows = []
    for path in sorted(parts_dir.glob("*.csv")):
        rows.extend(read_csv(path))
    rows.sort(
        key=lambda row: (
            0 if row["state"] == "baseline" else 1,
            PHASE_ORDER.index(row["phase"]) if row["phase"] in PHASE_ORDER else 99,
            int(row["cycle"] or 0),
            STATE_ORDER.index(row["state"]) if row["state"] in STATE_ORDER else 0,
            int(row["repetition"] or 0),
        )
    )
    return rows


def validate(rows, layout, cycles, allow_partial):
    if layout.get("file_size") != FULL_SIZE or layout.get("chunk_count") != CHUNK_COUNT:
        raise RuntimeError("E12 layout file size or chunk count is invalid")
    if layout.get("replica_count") != 2 or layout.get("expected_csd_replicas") != 1:
        raise RuntimeError("E12 layout must contain 2 replicas and 1 CSD replica per chunk")
    if len(layout.get("chunks") or []) != CHUNK_COUNT:
        raise RuntimeError("E12 layout does not contain 8 chunks")
    failures = [row for row in rows if row["status"] != "PASS"]
    if failures:
        sample = "; ".join(
            f"{row['phase']}/c{row['cycle']}/{row['state']}: {row['failure_reason']}"
            for row in failures[:5]
        )
        raise RuntimeError(f"E12 contains {len(failures)} FAIL rows: {sample}")
    for row in rows:
        if row["http_status"] == "200" and row["observed_result"] != row["expected_result"]:
            raise RuntimeError("E12 observed a silent result mismatch")
        if row["state"] in ("baseline", "pre", "first_recovery", "post_recovery"):
            if row["outcome"] != "success_csd":
                raise RuntimeError(
                    f"E12 normal state did not use CSD: {row['phase']}/{row['state']}"
                )
            if int(row["direct_hits"] or 0) != CHUNK_COUNT or int(row["cache_hits"] or 0) != 0:
                raise RuntimeError("E12 normal state did not use direct CSD path for all chunks")
        elif row["outcome"] == "silent_error":
            raise RuntimeError("E12 fault state produced a silent error")
    if allow_partial:
        return
    expected_groups = {}
    expected_groups[("baseline", 0, "baseline")] = 10
    for cycle in range(1, cycles + 1):
        for phase in PHASE_ORDER:
            expected_groups[(phase, cycle, "pre")] = 1
            expected_groups[(phase, cycle, "fault")] = 3
            expected_groups[(phase, cycle, "first_recovery")] = 1
            expected_groups[(phase, cycle, "post_recovery")] = 5
    counts = Counter((row["phase"], int(row["cycle"]), row["state"]) for row in rows)
    if counts != Counter(expected_groups):
        raise RuntimeError(
            f"E12 matrix mismatch: rows={len(rows)}, expected={sum(expected_groups.values())}"
        )


def outcome_group(outcome):
    if outcome == "success_csd":
        return "native"
    if outcome == "fallback_script":
        return "fallback"
    if outcome.startswith("explicit_"):
        return "explicit"
    return "other"


def summarize_groups(rows):
    grouped = defaultdict(list)
    for row in rows:
        grouped[(row["phase"], row["state"])].append(row)
    output = []
    for phase in PHASE_ORDER:
        for state in STATE_ORDER:
            group = grouped[(phase, state)]
            if not group:
                continue
            latencies = [number(row["latency_ms"]) for row in group]
            latencies = [value for value in latencies if value is not None]
            outcomes = Counter(outcome_group(row["outcome"]) for row in group)
            recoveries = [
                number(row["service_recovery_ms"])
                for row in group
                if number(row["service_recovery_ms"]) is not None
            ]
            ready = [
                number(row["process_ready_ms"])
                for row in group
                if number(row["process_ready_ms"]) is not None
            ]
            returned = [number(row["returned_bytes"]) or 0 for row in group]
            output.append(
                {
                    "phase": phase,
                    "state": state,
                    "requests": len(group),
                    "passes": sum(row["status"] == "PASS" for row in group),
                    "silent_errors": sum(row["outcome"] == "silent_error" for row in group),
                    "native_csd_success": outcomes["native"],
                    "cpu_fallback_success": outcomes["fallback"],
                    "explicit_failure": outcomes["explicit"],
                    "latency_p50_ms": f"{percentile(latencies, 0.50):.3f}" if latencies else "",
                    "latency_p95_ms": f"{percentile(latencies, 0.95):.3f}" if latencies else "",
                    "latency_max_ms": f"{max(latencies):.3f}" if latencies else "",
                    "returned_bytes_median": f"{statistics.median(returned):.1f}",
                    "service_recovery_p50_ms": f"{percentile(recoveries, 0.50):.3f}" if recoveries else "",
                    "process_ready_p50_ms": f"{percentile(ready, 0.50):.3f}" if ready else "",
                }
            )
    return output


def recovery_rows(rows):
    output = []
    for row in rows:
        if row["state"] != "first_recovery":
            continue
        output.append(
            {
                "phase": row["phase"],
                "cycle": row["cycle"],
                "process_ready_ms": row["process_ready_ms"],
                "service_recovery_ms": row["service_recovery_ms"],
                "outage_duration_ms": row["outage_duration_ms"],
                "recovery_attempts": row["recovery_attempts"],
                "first_recovery_latency_ms": row["latency_ms"],
                "outcome": row["outcome"],
                "status": row["status"],
            }
        )
    return output


def scenario_summary(rows, recovery):
    output = []
    for phase in PHASE_ORDER:
        phase_rows = [row for row in rows if row["phase"] == phase]
        recoveries = [row for row in recovery if row["phase"] == phase]
        rec_ms = [number(row["service_recovery_ms"]) for row in recoveries]
        rec_ms = [value for value in rec_ms if value is not None]
        ready_ms = [number(row["process_ready_ms"]) for row in recoveries]
        ready_ms = [value for value in ready_ms if value is not None]
        outage_ms = [number(row["outage_duration_ms"]) for row in recoveries]
        outage_ms = [value for value in outage_ms if value is not None]
        first_lat = [number(row["first_recovery_latency_ms"]) for row in recoveries]
        first_lat = [value for value in first_lat if value is not None]
        post_lat = [
            number(row["latency_ms"])
            for row in phase_rows
            if row["state"] == "post_recovery" and number(row["latency_ms"]) is not None
        ]
        outcomes = Counter(outcome_group(row["outcome"]) for row in phase_rows)
        output.append(
            {
                "phase": phase,
                "cycles": len({row["cycle"] for row in phase_rows}),
                "requests": len(phase_rows),
                "passes": sum(row["status"] == "PASS" for row in phase_rows),
                "silent_errors": sum(row["outcome"] == "silent_error" for row in phase_rows),
                "native_csd_success": outcomes["native"],
                "cpu_fallback_success": outcomes["fallback"],
                "explicit_failure": outcomes["explicit"],
                "recovery_p50_ms": f"{percentile(rec_ms, 0.50):.3f}" if rec_ms else "",
                "recovery_min_ms": f"{min(rec_ms):.3f}" if rec_ms else "",
                "recovery_max_ms": f"{max(rec_ms):.3f}" if rec_ms else "",
                "process_ready_p50_ms": f"{percentile(ready_ms, 0.50):.3f}" if ready_ms else "",
                "outage_p50_ms": f"{percentile(outage_ms, 0.50):.3f}" if outage_ms else "",
                "first_recovery_latency_p50_ms": f"{percentile(first_lat, 0.50):.3f}" if first_lat else "",
                "post_latency_p50_ms": f"{percentile(post_lat, 0.50):.3f}" if post_lat else "",
            }
        )
    return output


def svg_start(width, height, title, subtitle):
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        f'<text x="{width / 2:.1f}" y="30" text-anchor="middle" font-size="18" font-family="{FONT}" fill="#111111">{escape(title)}</text>',
        f'<text x="{width / 2:.1f}" y="53" text-anchor="middle" font-size="10.5" font-family="{FONT}" fill="{COLORS["muted"]}">{escape(subtitle)}</text>',
    ]


def write_svg(path, parts):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(apply_paper_style("\n".join(parts + ["</svg>"]) + "\n"), encoding="utf-8")


def draw_recovery_time(path, scenarios):
    width, height = 960, 500
    left, right, top, bottom = 190, 110, 90, 80
    plot_w = width - left - right
    values = [number(row["recovery_p50_ms"]) for row in scenarios]
    values = [value for value in values if value is not None]
    max_value = max(values) if values else 1.0
    x_max = max(1000.0, math.ceil(max_value * 1.25 / 500.0) * 500.0)
    parts = svg_start(
        width,
        height,
        "Component recovery time",
        "Repair action to first exact CSD result; bars are medians and whiskers are min-max over 3 cycles",
    )
    for tick in range(6):
        value = x_max * tick / 5
        x = left + plot_w * tick / 5
        parts.append(
            f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{height - bottom}" stroke="{COLORS["grid"]}" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{x:.1f}" y="{height - bottom + 20}" text-anchor="middle" font-size="10" font-family="{FONT}" fill="{COLORS["muted"]}">{value / 1000:.1f}</text>'
        )
    parts.append(
        f'<text x="{left + plot_w / 2:.1f}" y="{height - 20}" text-anchor="middle" font-size="12" font-family="{FONT}" fill="{COLORS["ink"]}">Service recovery time (s)</text>'
    )
    row_h = (height - top - bottom) / max(1, len(scenarios))
    for index, row in enumerate(scenarios):
        y = top + row_h * index + row_h / 2
        median = number(row["recovery_p50_ms"]) or 0
        low = number(row["recovery_min_ms"]) or median
        high = number(row["recovery_max_ms"]) or median
        bar_w = plot_w * median / x_max
        color = COLORS["phase"][index % len(COLORS["phase"])]
        parts.append(
            f'<text x="{left - 14}" y="{y + 4:.1f}" text-anchor="end" font-size="11" font-family="{FONT}" fill="{COLORS["ink"]}">{escape(PHASE_LABEL[row["phase"]])}</text>'
        )
        parts.append(
            f'<rect x="{left}" y="{y - 12:.1f}" width="{bar_w:.1f}" height="24" fill="{color}"/>'
        )
        low_x = left + plot_w * low / x_max
        high_x = left + plot_w * high / x_max
        parts.append(
            f'<line x1="{low_x:.1f}" y1="{y:.1f}" x2="{high_x:.1f}" y2="{y:.1f}" stroke="#555555" stroke-width="1.3"/>'
        )
        for cap in (low_x, high_x):
            parts.append(
                f'<line x1="{cap:.1f}" y1="{y - 5:.1f}" x2="{cap:.1f}" y2="{y + 5:.1f}" stroke="#555555" stroke-width="1.3"/>'
            )
        parts.append(
            f'<text x="{min(left + bar_w + 8, width - right + 55):.1f}" y="{y + 4:.1f}" font-size="10.5" font-family="{FONT}" fill="{COLORS["ink"]}">{median / 1000:.2f} s</text>'
        )
    write_svg(path, parts)


def draw_fault_outcomes(path, rows):
    width, height = 960, 500
    left, right, top, bottom = 190, 80, 100, 80
    plot_w = width - left - right
    counts = {}
    for phase in PHASE_ORDER:
        phase_rows = [row for row in rows if row["phase"] == phase and row["state"] == "fault"]
        counts[phase] = Counter(outcome_group(row["outcome"]) for row in phase_rows)
    parts = svg_start(
        width,
        height,
        "Fault-state request outcomes",
        "Every fault request is classified as native CSD success, explicit failure, or safe CPU fallback",
    )
    legend = (
        ("native", "Native CSD", COLORS["csd"]),
        ("fallback", "Safe CPU fallback", COLORS["fallback"]),
        ("explicit", "Explicit failure", COLORS["explicit"]),
    )
    cursor = left
    for key, label, color in legend:
        parts.append(
            f'<rect x="{cursor}" y="70" width="16" height="10" fill="{color}"/>'
        )
        parts.append(
            f'<text x="{cursor + 21}" y="79" font-size="10.5" font-family="{FONT}" fill="{COLORS["ink"]}">{escape(label)}</text>'
        )
        cursor += 180
    for tick in range(6):
        value = tick * 20
        x = left + plot_w * tick / 5
        parts.append(
            f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{height - bottom}" stroke="{COLORS["grid"]}" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{x:.1f}" y="{height - bottom + 20}" text-anchor="middle" font-size="10" font-family="{FONT}" fill="{COLORS["muted"]}">{value}</text>'
        )
    parts.append(
        f'<text x="{left + plot_w / 2:.1f}" y="{height - 20}" text-anchor="middle" font-size="12" font-family="{FONT}" fill="{COLORS["ink"]}">Fault requests (%)</text>'
    )
    row_h = (height - top - bottom) / len(PHASE_ORDER)
    for index, phase in enumerate(PHASE_ORDER):
        y = top + row_h * index + row_h / 2
        total = max(1, sum(counts[phase].values()))
        parts.append(
            f'<text x="{left - 14}" y="{y + 4:.1f}" text-anchor="end" font-size="11" font-family="{FONT}" fill="{COLORS["ink"]}">{escape(PHASE_LABEL[phase])}</text>'
        )
        cursor_x = left
        for key, label, color in legend:
            value = counts[phase][key]
            if not value:
                continue
            segment = plot_w * value / total
            parts.append(
                f'<rect x="{cursor_x:.1f}" y="{y - 12:.1f}" width="{segment:.1f}" height="24" fill="{color}"/>'
            )
            if segment >= 52:
                parts.append(
                    f'<text x="{cursor_x + segment / 2:.1f}" y="{y + 4:.1f}" text-anchor="middle" font-size="10" font-family="{FONT}" fill="#FFFFFF">{value}/{total}</text>'
                )
            cursor_x += segment
    write_svg(path, parts)


def draw_latency_states(path, rows, baseline_rows):
    width, height = 960, 520
    left, right, top, bottom = 90, 55, 105, 90
    plot_w = width - left - right
    plot_h = height - top - bottom
    baseline_values = [
        number(row["latency_ms"])
        for row in baseline_rows
        if number(row["latency_ms"]) is not None
    ]
    baseline_p50 = percentile(baseline_values, 0.50) or 0
    series = {}
    for phase in PHASE_ORDER:
        first = [
            number(row["latency_ms"])
            for row in rows
            if row["phase"] == phase
            and row["state"] == "first_recovery"
            and number(row["latency_ms"]) is not None
        ]
        post = [
            number(row["latency_ms"])
            for row in rows
            if row["phase"] == phase
            and row["state"] == "post_recovery"
            and number(row["latency_ms"]) is not None
        ]
        series[phase] = (
            baseline_p50,
            percentile(first, 0.50) or 0,
            percentile(post, 0.50) or 0,
        )
    all_values = [value for group in series.values() for value in group]
    y_max = max(500.0, math.ceil(max(all_values, default=1.0) * 1.2 / 250.0) * 250.0)
    parts = svg_start(
        width,
        height,
        "Latency before and after recovery",
        "Healthy baseline, first corrected CSD request after repair, and post-recovery median latency",
    )
    legend = (
        ("Baseline", COLORS["baseline"]),
        ("First recovery", COLORS["recovery"]),
        ("Post recovery", COLORS["post"]),
    )
    cursor = left + 80
    for label, color in legend:
        parts.append(
            f'<rect x="{cursor}" y="72" width="16" height="10" fill="{color}"/>'
        )
        parts.append(
            f'<text x="{cursor + 21}" y="81" font-size="10.5" font-family="{FONT}" fill="{COLORS["ink"]}">{label}</text>'
        )
        cursor += 170
    for tick in range(6):
        value = y_max * tick / 5
        y = height - bottom - plot_h * tick / 5
        parts.append(
            f'<line x1="{left}" y1="{y:.1f}" x2="{width - right}" y2="{y:.1f}" stroke="{COLORS["grid"]}" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{left - 12}" y="{y + 4:.1f}" text-anchor="end" font-size="10" font-family="{FONT}" fill="{COLORS["muted"]}">{value:.0f}</text>'
        )
    parts.append(
        f'<text x="24" y="{top + plot_h / 2:.1f}" transform="rotate(-90 24 {top + plot_h / 2:.1f})" text-anchor="middle" font-size="12" font-family="{FONT}" fill="{COLORS["ink"]}">End-to-end latency (ms)</text>'
    )
    group_w = plot_w / len(PHASE_ORDER)
    bar_w = 30
    gap = 7
    for index, phase in enumerate(PHASE_ORDER):
        center = left + group_w * (index + 0.5)
        values = series[phase]
        group_width = bar_w * 3 + gap * 2
        start = center - group_width / 2
        for offset, (value, color) in enumerate(
            zip(
                values,
                (COLORS["baseline"], COLORS["recovery"], COLORS["post"]),
            )
        ):
            x = start + offset * (bar_w + gap)
            h = plot_h * value / y_max
            parts.append(
                f'<rect x="{x:.1f}" y="{height - bottom - h:.1f}" width="{bar_w}" height="{h:.1f}" fill="{color}"/>'
            )
            parts.append(
                f'<text x="{x + bar_w / 2:.1f}" y="{height - bottom - h - 5:.1f}" text-anchor="middle" font-size="8.5" font-family="{FONT}" fill="{COLORS["ink"]}">{value:.0f}</text>'
            )
        parts.append(
            f'<text x="{center:.1f}" y="{height - bottom + 26}" text-anchor="middle" font-size="9.5" font-family="{FONT}" fill="{COLORS["ink"]}">{escape(PHASE_LABEL[phase])}</text>'
        )
    write_svg(path, parts)


def build_report(args, rows, recovery, summary, scenarios, layout):
    total_rows = len(rows)
    passes = sum(row["status"] == "PASS" for row in rows)
    exact_200 = sum(
        row["http_status"] == "200" and row["exact"] == "1" for row in rows
    )
    silent = sum(row["outcome"] == "silent_error" for row in rows)
    recovery_count = len(recovery)
    recovery_success = sum(row["outcome"] == "success_csd" for row in recovery)
    recovery_values = [number(row["service_recovery_ms"]) for row in recovery]
    recovery_values = [value for value in recovery_values if value is not None]
    min_recovery = min(recovery_values) if recovery_values else 0
    max_recovery = max(recovery_values) if recovery_values else 0
    table_rows = []
    for row in scenarios:
        table_rows.append(
            [
                PHASE_LABEL[row["phase"]],
                row["cycles"],
                f"{row['passes']}/{row['requests']}",
                f"{fmt_ms(number(row['recovery_p50_ms']))} ({fmt_ms(number(row['recovery_min_ms']))}–{fmt_ms(number(row['recovery_max_ms']))})",
                row["cpu_fallback_success"],
                row["explicit_failure"],
                fmt_ms(number(row["post_latency_p50_ms"])),
            ]
        )
    outcome_table = []
    for phase in PHASE_ORDER:
        phase_rows = [row for row in rows if row["phase"] == phase and row["state"] == "fault"]
        counts = Counter(outcome_group(row["outcome"]) for row in phase_rows)
        outcome_table.append(
            [
                PHASE_LABEL[phase],
                len(phase_rows),
                counts["native"],
                counts["fallback"],
                counts["explicit"],
                sum(row["outcome"] == "silent_error" for row in phase_rows),
            ]
        )
    return f"""# E12 稳定性与恢复：正式实验结果

> 实验编号：`E12`
>
> 实验日期：{args.date}
>
> 代码版本：`{args.code_commit}`
>
> Agent SHA-256：`{args.agent_sha256}`
>
> Top-K xclbin SHA-256：`{args.xclbin_sha256}`
>
> 负载：CIFAR-10 64 MiB、8 chunk、真实图片 Top-5；每 chunk 2 副本，其中 1 个 CSD 副本。
>
> 总体结果：**{passes}/{total_rows} PASS，静默数据错误 {silent}，{recovery_success}/{recovery_count} 次重启后恢复原生 CSD**

## 本阶段实验验证了什么

### 研究假设

- **H1（组件重启可恢复）**：CSD Agent、tan11 Volume 和 Filer 重启后，系统能重新进入原生 CSD direct 路径；
- **H2（端点中断可恢复）**：Volume 到 Agent 的连接中断不需要重启 Agent 或 Volume，链路恢复后请求可自动回到 CSD；
- **H3（超时安全）**：强制 CSD 超时必须被转化为可观测失败，不得返回错误 Top-K；配置恢复后应重新使用 CSD；
- **H4（故障期间无静默错误）**：故障期间允许 CPU Script 安全降级或明确错误，但 HTTP 200 的结果必须与独立参考逐项一致；
- **H5（恢复可量化）**：分别记录进程就绪时间、正确配置恢复到首个 CSD 结果的时间，以及从故障开始计数的总中断时间。

### 已验证的结论

- 三轮正式循环覆盖 5 类故障，共 **{total_rows}/{total_rows} PASS、{silent} 个静默错误**；所有 HTTP 200 响应均满足精确匹配（{exact_200} 条）；
- **{recovery_success}/{recovery_count} 次**恢复事件在修复动作后重新命中原生 CSD direct 路径，且 `direct_hits=8`、`cache_hits=0`；
- Agent 停止、CSD 端点中断、tan11 Volume 离线时，Filer/Volume 能返回正确 Top-K 的安全 CPU fallback，而不是错误结果；
- Filer 停止期间请求表现为明确的传输失败，不会返回陈旧或混合数据；Filer 恢复后首个请求即恢复 CSD；
- 强制 `csd.timeout=10ms` 时，响应头记录失败主机 `192.168.0.11:8080=8`，Filer 切换到 tan09 CPU Script 并返回精确 Top-K；恢复 `60s` 超时后重新回到 CSD；
- 修复阶段到首个正确 CSD 结果的中位恢复时间范围为 **{fmt_ms(min_recovery)}–{fmt_ms(max_recovery)}**，具体场景见下表。故障保持时间与修复时间分开统计。

### 未验证的边界

- tan10 的 FPGA 正被其他用户任务占用，本实验使用 tan09 storage-only + tan11 SmartSSD 的单 CSD 拓扑；双 CSD 容量与故障切换仍由 E5/E6 承担；
- “端点中断”通过 tan11 本机 TCP 中继断开 Volume→Agent 连接实现，模拟的是 CSD 服务端点不可达，不是物理网卡断开或跨机网络分区；
- `csd.timeout=10ms` 是人为缩短的超时阈值，用于验证超时处理和恢复，不代表真实应用的默认超时策略；
- Filer 重启验证的是单 Filer 进程恢复；当前原型仍只有一个 Filer，未验证 Filer 高可用和主备切换；
- 每类故障执行 {args.cycles} 个恢复循环，报告范围和中位数；不足以估计极低概率长期故障率，长期 soak 测试仍属于后续工作。

### 对论文的作用

E6 证明了长计算任务在覆盖、删除、compaction、lease/GC 和节点故障下不会产生静默错误；E12 进一步补上“故障后恢复能力”的正向证据。两者结合后，论文可以区分三类语义：**安全降级**（CPU fallback 且结果正确）、**显式失败**（不伪装成功）和**服务恢复**（重新回到原生 CSD）。这比只报告成功率更能说明系统在真实部署中的可用性边界。

## 1. 实验设计

- 拓扑：`{args.topology}`；
- 副本：`replication=001`，每 chunk 2 副本，tan09 与 tan11 各 1 副本；
- CSD 副本：每 chunk 1 个，位于 tan11 本地 NVMe；
- Filer 调度：`schedule_policy=csd-load-failover`，`fanout=1`；
- 内存通路：`cache_policy=direct`、`memory_path=p2p`；
- 循环：每类故障 {args.cycles} 轮；每轮包含故障前、故障中、首次恢复、恢复后四个状态；
- 故障类型：Agent restart、Endpoint interrupt、Volume restart、Filer restart、CSD timeout；
- 总测量：健康基线 10 次 + 5 类故障 × 3 轮 × 10 次 = **160 次请求**。

## 2. 故障中响应分类

{markdown_table(
    ["场景", "请求数", "原生 CSD", "CPU fallback", "显式失败", "静默错误"],
    outcome_table,
)}

该表说明故障期间系统优先保持结果正确；无法由 CSD 执行时，Filer/Volume 通过 CPU fallback 或显式错误保持语义，不把失败伪装成成功。

## 3. 恢复时间

| 场景 | 循环数 | PASS | 服务恢复 P50（范围） | CPU fallback | 显式失败 | 恢复后 P50 |
| --- | ---: | ---: | --- | ---: | ---: | ---: |
{chr(10).join("| " + " | ".join(map(str, row)) + " |" for row in table_rows)}

![E12 component recovery time](figures/e12_recovery_time.svg)

![E12 fault-state outcomes](figures/e12_fault_outcomes.svg)

![E12 latency before and after recovery](figures/e12_latency_recovery.svg)

## 4. 状态与执行路径

- 健康基线、故障前、首次恢复和恢复后状态均要求 `execution=CSD direct`；
- 故障状态允许三类安全结果：原生 CSD、精确 CPU fallback 或显式错误；
- `outcome=fallback_script` 行由 `X-Compute-Direct-Hits=0` 和完整 Top-K 精确匹配共同判定；
- 显式错误行的 `http_status` 为 0 或非 200，且保留传输错误或 HTTP 错误信息；
- 任何 HTTP 200 但 Top-K 与独立参考不一致的行都会使分析器直接拒绝汇总。

## 5. 产物与复现

结果目录：

```text
csd-experiments/results/e12/
├── README.md
├── raw.csv
├── summary.csv
├── recovery.csv
├── scenario_summary.csv
├── parameters.env
├── layouts.json
├── summary.md
└── figures/
    ├── e12_recovery_time.svg
    ├── e12_fault_outcomes.svg
    └── e12_latency_recovery.svg
```

对应脚本：

```text
csd-experiments/deploy/e12-mixed-cluster.nodes
csd-experiments/tools/tcp_relay.py
csd-experiments/scripts/run_e12.py
csd-experiments/scripts/run_e12.sh
csd-experiments/scripts/analyze_e12.py
```
"""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--parts-dir", type=Path, required=True)
    parser.add_argument("--layout", type=Path, required=True)
    parser.add_argument("--result-dir", type=Path, required=True)
    parser.add_argument("--code-commit", default="working-tree")
    parser.add_argument("--agent-commit", default="working-tree-build")
    parser.add_argument("--agent-sha256", default="")
    parser.add_argument("--xclbin-sha256", default="")
    parser.add_argument(
        "--topology",
        default="tan09-master+filer+storage;tan11-smartssd",
    )
    parser.add_argument("--cycles", type=int, default=3)
    parser.add_argument("--date", default="2026-12-23")
    parser.add_argument("--allow-partial", action="store_true")
    args = parser.parse_args()

    layout = json.loads(args.layout.read_text(encoding="utf-8"))
    rows = load_rows(args.parts_dir)
    validate(rows, layout, args.cycles, args.allow_partial)
    summary = summarize_groups(rows)
    recovery = recovery_rows(rows)
    scenarios = scenario_summary(rows, recovery)

    args.result_dir.mkdir(parents=True, exist_ok=True)
    figures = args.result_dir / "figures"
    figures.mkdir(parents=True, exist_ok=True)
    write_csv(args.result_dir / "raw.csv", rows, list(rows[0].keys()))
    write_csv(args.result_dir / "summary.csv", summary, SUMMARY_FIELDS)
    write_csv(args.result_dir / "recovery.csv", recovery, RECOVERY_FIELDS)
    write_csv(args.result_dir / "scenario_summary.csv", scenarios, SCENARIO_FIELDS)
    (args.result_dir / "layouts.json").write_text(
        json.dumps(layout, indent=2) + "\n", encoding="utf-8"
    )

    parameters = [
        "experiment_id=E12",
        f"date_utc={args.date}",
        f"code_commit={args.code_commit}",
        f"agent_commit={args.agent_commit}",
        f"agent_binary_sha256={args.agent_sha256}",
        f"xclbin_sha256={args.xclbin_sha256}",
        f"topology={args.topology}",
        "replication=001",
        "replica_count=2",
        "expected_csd_replicas=1",
        "dataset=cifar10_64MiB_8chunk",
        "operator=real_image_topk",
        "top_k=5",
        "chunk_count=8",
        "cache_policy=direct",
        "memory_path=p2p",
        "schedule_policy=csd-load-failover",
        "fault_phases=agent_restart,endpoint_interrupt,volume_restart,filer_restart,csd_timeout",
        f"cycles={args.cycles}",
        f"total_requests={len(rows)}",
    ]
    (args.result_dir / "parameters.env").write_text(
        "\n".join(parameters) + "\n", encoding="utf-8"
    )
    report = build_report(args, rows, recovery, summary, scenarios, layout)
    (args.result_dir / "summary.md").write_text(report, encoding="utf-8")
    readme = """# E12 稳定性与恢复

本目录保存 E12 在组件重启、CSD 端点中断与强制超时下的恢复实验，验证安全降级、显式失败和重新恢复原生 CSD 行为。

## 核心产物

- [正式实验报告](summary.md)
- [全部原始测量](raw.csv)
- [状态汇总](summary.csv)
- [逐轮恢复时间](recovery.csv)
- [场景汇总](scenario_summary.csv)
- [实验参数](parameters.env)
- [chunk/副本布局](layouts.json)
- [恢复时间图](figures/e12_recovery_time.svg)
- [故障响应分类图](figures/e12_fault_outcomes.svg)
- [恢复前后时延图](figures/e12_latency_recovery.svg)

## 配套入口

- [E12 实验手册](../../../docs/experiment-playbooks/16-E12-稳定性与恢复.md)
- [实验结果索引](../README.md)
"""
    (args.result_dir / "README.md").write_text(readme, encoding="utf-8")

    draw_recovery_time(figures / "e12_recovery_time.svg", scenarios)
    draw_fault_outcomes(figures / "e12_fault_outcomes.svg", rows)
    baseline_rows = [row for row in rows if row["state"] == "baseline"]
    draw_latency_states(
        figures / "e12_latency_recovery.svg", rows, baseline_rows
    )
    print(
        f"[analyze-e12] rows={len(rows)} scenarios={len(scenarios)} "
        f"recoveries={len(recovery)} result_dir={args.result_dir}"
    )


if __name__ == "__main__":
    main()
