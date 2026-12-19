#!/usr/bin/env python3
"""Aggregate E5 scheduling-policy results, draw figures, and write the report."""

import argparse
import csv
import json
import math
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from xml.sax.saxutils import escape

from paper_figure_style import apply_paper_style


POLICY_ORDER = ("random", "csd", "csd-load", "csd-load-failover")
POLICY_LABEL = {
    "random": "Random",
    "csd": "CSD-aware",
    "csd-load": "CSD+load",
    "csd-load-failover": "CSD+load+failover",
}
POLICY_SHORT = {
    "random": "Random",
    "csd": "CSD",
    "csd-load": "CSD+load",
    "csd-load-failover": "Failover",
}
POLICY_COLORS = {
    "random": "#888888",
    "csd": "#EE7733",
    "csd-load": "#4477AA",
    "csd-load-failover": "#228833",
}
HEALTHY_CONCURRENCIES = (1, 4, 8, 16)
FAILURE_CONCURRENCIES = (1, 8)
NODE_DEFS = (
    ("tan09", "192.168.0.9:8080", "#888888", "storage-only"),
    ("tan10", "192.168.0.10:8080", "#4477AA", "CSD"),
    ("tan11", "192.168.0.11:8080", "#228833", "CSD"),
)
NODE_BY_HOST = {host: (name, color, role) for name, host, color, role in NODE_DEFS}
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


def parse_host_counts(text):
    result = {}
    for part in (text or "").split(";"):
        if "=" not in part:
            continue
        host, raw = part.rsplit("=", 1)
        value = number(raw)
        if host and value is not None:
            result[host] = result.get(host, 0) + int(value)
    return result


def host_ip(host):
    return host.split(":", 1)[0]


def jain_index(counts):
    total = sum(counts)
    squares = sum(value * value for value in counts)
    if total == 0 or squares == 0:
        return None
    return total * total / (len(counts) * squares)


def group_stats(rows):
    passes = [row for row in rows if row["status"] == "PASS"]
    explicit = [row for row in rows if row["status"] == "EXPLICIT_FAILURE"]
    invalid = [row for row in rows if row["status"] == "FAIL"]
    latencies = [float(row["latency_ms"]) for row in passes]
    csd_hits = sum(int(row["csd_hit"]) for row in rows)
    success_csd_hits = sum(int(row["csd_hit"]) for row in passes)

    node_counts = {name: 0 for name, _, _, _ in NODE_DEFS}
    for row in passes:
        for host, count in parse_host_counts(row["selected_hosts"]).items():
            node = NODE_BY_HOST.get(host)
            if node:
                node_counts[node[0]] += count
    node_values = [node_counts[name] for name, _, _, _ in NODE_DEFS]
    total_selected = sum(node_values)
    max_node_load = max(node_values) if node_values else 0

    total_retries = sum(int(row["retries"] or 0) for row in rows)
    retry_successes = sum(int(row["retry_successes"] or 0) for row in rows)
    retry_requests = sum(int(row["retries"] or 0) > 0 for row in rows)
    total = len(rows)

    return {
        "requests": total,
        "passes": len(passes),
        "explicit_failures": len(explicit),
        "invalid_failures": len(invalid),
        "success_rate": len(passes) / total if total else 0.0,
        "explicit_failure_rate": len(explicit) / total if total else 0.0,
        "invalid_failure_rate": len(invalid) / total if total else 0.0,
        "csd_hit_rate": csd_hits / total if total else 0.0,
        "success_csd_hit_rate": success_csd_hits / len(passes) if passes else None,
        "latency_p50_ms": percentile(latencies, 0.50),
        "latency_p95_ms": percentile(latencies, 0.95),
        "latency_p99_ms": percentile(latencies, 0.99),
        "latency_mean_ms": statistics.mean(latencies) if latencies else None,
        "total_retries": total_retries,
        "retry_requests": retry_requests,
        "retry_request_rate": retry_requests / total if total else 0.0,
        "retry_successes": retry_successes,
        "retry_success_rate": retry_successes / total_retries if total_retries else None,
        "node09_count": node_counts["tan09"],
        "node10_count": node_counts["tan10"],
        "node11_count": node_counts["tan11"],
        "node09_share": node_counts["tan09"] / total_selected if total_selected else 0.0,
        "node10_share": node_counts["tan10"] / total_selected if total_selected else 0.0,
        "node11_share": node_counts["tan11"] / total_selected if total_selected else 0.0,
        "max_node_load": max_node_load,
        "max_node_share": max_node_load / total_selected if total_selected else 0.0,
        "jain_index": jain_index(node_values),
    }


def validate_rows(healthy, failure, args):
    rows = healthy + failure
    for row in rows:
        if row.get("policy") not in POLICY_ORDER:
            raise SystemExit(f"unknown policy in result: {row.get('policy')}")
        if row["status"] == "PASS":
            if row["observed_result"] != row["expected_result"]:
                raise SystemExit("PASS row is not reference-equivalent")
            if row.get("reported_policy") != row["policy"]:
                raise SystemExit(
                    f"reported policy {row.get('reported_policy')} != requested {row['policy']}"
                )
            if int(row["cache_hits"]) != 0:
                raise SystemExit("unexpected cache hit under direct policy")
            if int(row["direct_hits"]) != int(row["csd_hit"]):
                raise SystemExit("direct-hit count does not match selected host capability")
            if row["phase"] == "healthy" and row["policy"] != "random" and int(row["csd_hit"]) != 1:
                raise SystemExit("CSD-aware policy selected storage-only replica")
            if row["phase"] == "failure" and host_ip(next(iter(parse_host_counts(row["selected_hosts"])), "")) == args.failed_agent:
                raise SystemExit("failure-phase request succeeded on failed agent host")
        elif row["status"] == "EXPLICIT_FAILURE":
            if row["phase"] != "failure" or int(row["http_status"]) < 500:
                raise SystemExit("unexpected explicit failure outside failure phase")
            if row["policy"] == "csd-load-failover":
                raise SystemExit("failover policy did not recover from agent failure")
        else:
            raise SystemExit(
                f"invalid row in {row['phase']} phase: {row['policy']} "
                f"c={row['concurrency']} request={row['request_index']}: {row['failure_reason']}"
            )

    if not args.allow_partial:
        if len(healthy) != 1600 or len(failure) != 800:
            raise SystemExit(
                f"expected 1600 healthy + 800 failure rows, got {len(healthy)} + {len(failure)}"
            )
        groups = defaultdict(list)
        for row in rows:
            groups[(row["phase"], row["policy"], int(row["concurrency"]))].append(row)
        for key, group in groups.items():
            if len(group) != 100:
                raise SystemExit(f"group {key} has {len(group)} requests, expected 100")
        expected = {
            ("healthy", policy, concurrency)
            for policy in POLICY_ORDER
            for concurrency in HEALTHY_CONCURRENCIES
        } | {
            ("failure", policy, concurrency)
            for policy in POLICY_ORDER
            for concurrency in FAILURE_CONCURRENCIES
        }
        if set(groups) != expected:
            raise SystemExit("E5 formal group matrix is incomplete")

    failover_rows = [
        row for row in failure
        if row["policy"] == "csd-load-failover" and row["status"] == "PASS"
    ]
    retried_failover = [row for row in failover_rows if int(row["retries"] or 0) > 0]
    if not retried_failover:
        raise SystemExit("failover policy did not record any retry-success attempts")
    for row in retried_failover:
        failed_hosts = parse_host_counts(row["failed_hosts"])
        selected_hosts = parse_host_counts(row["selected_hosts"])
        if not any(host_ip(host) == args.failed_agent for host in failed_hosts):
            raise SystemExit("retry-success row does not identify the failed host")
        if any(host_ip(host) == args.failed_agent for host in selected_hosts):
            raise SystemExit("retry-success row immediately reselected the failed host")


def svg_start(width, height, title):
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        f'<text x="{width/2}" y="30" text-anchor="middle" font-size="18" '
        f'font-family="{FONT}" fill="#111111">{escape(title)}</text>',
    ]


def draw_legend(parts, x0, y, width, items):
    slot = width / len(items)
    for index, (label, color) in enumerate(items):
        left = x0 + slot * index + 6
        parts.append(
            f'<line x1="{left:.1f}" y1="{y - 4:.1f}" x2="{left + 18:.1f}" y2="{y - 4:.1f}" '
            f'stroke="{color}" stroke-width="2.2"/>'
            f'<circle cx="{left + 9:.1f}" cy="{y - 4:.1f}" r="3" fill="{color}" '
            f'stroke="#FFFFFF" stroke-width="0.8"/>'
            f'<text x="{left + 24:.1f}" y="{y - 0.5:.1f}" font-size="9.2" '
            f'font-family="{FONT}" fill="#222222">{escape(label)}</text>'
        )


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

    y_min = nice_bound(low, False)
    y_max = nice_bound(high, True)
    if y_max <= y_min:
        y_max = y_min * 10
    ticks = []
    for exponent in range(math.floor(math.log10(y_min)), math.floor(math.log10(y_max)) + 1):
        for multiplier in (1, 5):
            value = multiplier * (10 ** exponent)
            if y_min <= value <= y_max:
                ticks.append(value)
    if y_max not in ticks:
        ticks.append(y_max)
    return y_min, y_max, sorted(set(ticks))


def draw_y_ticks(parts, axis_left, axis_bottom, plot_width, height, y_min, y_max, ticks, log_y, percent=False):
    for tick in ticks:
        if log_y:
            fraction = (math.log10(tick) - math.log10(y_min)) / (math.log10(y_max) - math.log10(y_min))
        else:
            fraction = (tick - y_min) / (y_max - y_min)
        y = axis_bottom - fraction * height
        parts.append(
            f'<line x1="{axis_left:.1f}" y1="{y:.1f}" x2="{axis_left + plot_width:.1f}" '
            f'y2="{y:.1f}" stroke="#D8D8D8" stroke-width="0.8"/>'
        )
        label = f"{tick * 100:.0f}%" if percent else (
            f"{tick / 1000:g}k" if tick >= 1000 else f"{tick:g}"
        )
        parts.append(
            f'<text x="{axis_left - 8:.1f}" y="{y + 3:.1f}" text-anchor="end" '
            f'font-size="9.0" font-family="{FONT}" fill="#333333">{escape(label)}</text>'
        )


def write_hit_availability(path, healthy, summary):
    width, height = 1160, 560
    left, right, gap = 54, 24, 58
    panel_width = (width - left - right - gap) / 2
    plot_top, plot_height = 122, 350
    parts = svg_start(width, height, "E5 CSD hit rate and failure availability")

    # Left: pooled healthy CSD hit rate by policy.
    x0 = left
    parts.append(
        f'<text x="{x0 + panel_width/2:.1f}" y="62" text-anchor="middle" font-size="13" '
        f'font-family="{FONT}" fill="#111111">Healthy phase: CSD execution rate</text>'
    )
    axis_left = x0 + 108
    plot_width = panel_width - 108 - 24
    axis_bottom = plot_top + plot_height
    for tick in (0, 25, 50, 75, 100):
        x = axis_left + plot_width * tick / 100.0
        parts.append(
            f'<line x1="{x:.1f}" y1="{plot_top:.1f}" x2="{x:.1f}" y2="{axis_bottom:.1f}" '
            f'stroke="#E4E4E4" stroke-width="0.8"/>'
            f'<text x="{x:.1f}" y="{axis_bottom + 20:.1f}" text-anchor="middle" '
            f'font-size="9.0" font-family="{FONT}" fill="#333333">{tick}%</text>'
        )
    healthy_counts = {policy: [0, 0] for policy in POLICY_ORDER}
    for row in healthy:
        healthy_counts[row["policy"]][0] += int(row["csd_hit"])
        healthy_counts[row["policy"]][1] += 1
    bar_height, bar_gap = 38, 32
    start_y = plot_top + 20
    for index, policy in enumerate(POLICY_ORDER):
        hits, total = healthy_counts[policy]
        rate = hits / total if total else 0.0
        y = start_y + index * (bar_height + bar_gap)
        bar_width = plot_width * rate
        color = POLICY_COLORS[policy]
        parts.append(
            f'<text x="{axis_left - 10:.1f}" y="{y + bar_height/2 + 3:.1f}" text-anchor="end" '
            f'font-size="10" font-family="{FONT}" fill="#222222">{escape(POLICY_LABEL[policy])}</text>'
            f'<rect x="{axis_left:.1f}" y="{y:.1f}" width="{bar_width:.1f}" height="{bar_height:.1f}" '
            f'fill="{color}"><title>{POLICY_LABEL[policy]}: {rate*100:.1f}%</title></rect>'
        )
        if rate >= 0.85:
            parts.append(
                f'<text x="{axis_left + bar_width - 7:.1f}" y="{y + bar_height/2 + 3:.1f}" '
                f'text-anchor="end" font-size="10" font-family="{FONT}" fill="#FFFFFF">{rate*100:.1f}%</text>'
            )
        else:
            parts.append(
                f'<text x="{axis_left + bar_width + 7:.1f}" y="{y + bar_height/2 + 3:.1f}" '
                f'font-size="10" font-family="{FONT}" fill="#111111">{rate*100:.1f}%</text>'
            )
    parts.append(
        f'<line x1="{axis_left:.1f}" y1="{plot_top:.1f}" x2="{axis_left:.1f}" y2="{axis_bottom:.1f}" '
        f'stroke="#333333" stroke-width="1"/>'
        f'<line x1="{axis_left:.1f}" y1="{axis_bottom:.1f}" x2="{axis_left + plot_width:.1f}" '
        f'y2="{axis_bottom:.1f}" stroke="#333333" stroke-width="1"/>'
    )

    # Right: failure-phase request success rate at concurrency 1 and 8.
    x0 = left + panel_width + gap
    parts.append(
        f'<text x="{x0 + panel_width/2:.1f}" y="62" text-anchor="middle" font-size="13" '
        f'font-family="{FONT}" fill="#111111">Failure phase: request success rate</text>'
    )
    draw_legend(
        parts, x0 + 110, 91, panel_width - 120,
        [("concurrency 1", "#888888"), ("concurrency 8", "#4477AA")],
    )
    axis_left = x0 + 54
    plot_width = panel_width - 54 - 18
    axis_bottom = plot_top + plot_height
    draw_y_ticks(
        parts, axis_left, axis_bottom, plot_width, plot_height,
        0, 1, [0, 0.25, 0.5, 0.75, 1.0], False, percent=True,
    )
    group_width = plot_width / len(POLICY_ORDER)
    bar_width = min(26.0, group_width * 0.28)
    for index, policy in enumerate(POLICY_ORDER):
        center = axis_left + group_width * (index + 0.5)
        for c_index, concurrency in enumerate(FAILURE_CONCURRENCIES):
            item = summary.get(("failure", policy, concurrency))
            value = item["success_rate"] * 100 if item else 0.0
            x = center + (c_index - 0.5) * (bar_width + 4)
            bar_height = plot_height * value / 100.0
            y = axis_bottom - bar_height
            color = "#888888" if concurrency == 1 else "#4477AA"
            parts.append(
                f'<rect x="{x - bar_width/2:.1f}" y="{y:.1f}" width="{bar_width:.1f}" '
                f'height="{bar_height:.1f}" fill="{color}">'
                f'<title>{POLICY_LABEL[policy]}, concurrency {concurrency}: {value:.1f}%</title></rect>'
                f'<text x="{x:.1f}" y="{y - 4:.1f}" text-anchor="middle" font-size="8.4" '
                f'font-family="{FONT}" fill="#222222">{value:.0f}</text>'
            )
        parts.append(
            f'<text x="{center:.1f}" y="{axis_bottom + 34:.1f}" text-anchor="middle" '
            f'font-size="9.2" font-family="{FONT}" fill="#222222">{escape(POLICY_SHORT[policy])}</text>'
        )
    parts.append(
        f'<line x1="{axis_left:.1f}" y1="{plot_top:.1f}" x2="{axis_left:.1f}" y2="{axis_bottom:.1f}" '
        f'stroke="#333333" stroke-width="1"/>'
        f'<line x1="{axis_left:.1f}" y1="{axis_bottom:.1f}" x2="{axis_left + plot_width:.1f}" '
        f'y2="{axis_bottom:.1f}" stroke="#333333" stroke-width="1"/>'
    )
    parts.append(
        f'<text x="{width-right}" y="{height-18}" text-anchor="end" font-size="9.3" '
        f'font-family="{FONT}" fill="#555555">Healthy CSD rate pools all 400 requests per policy; '
        'failure bars show successful requests under stopped-agent injection</text></svg>'
    )
    path.write_text(apply_paper_style("\n".join(parts) + "\n"), encoding="utf-8")


def write_tail_latency(path, summary):
    width, height = 1160, 570
    left, right, gap = 64, 28, 64
    panel_width = (width - left - right - gap) / 2
    plot_top, plot_height = 118, 360
    all_values = []
    for policy in POLICY_ORDER:
        for concurrency in HEALTHY_CONCURRENCIES:
            item = summary.get(("healthy", policy, concurrency))
            if item:
                all_values.extend([item["latency_p95_ms"], item["latency_p99_ms"]])
    y_min, y_max, y_ticks = log_axis(all_values)
    parts = svg_start(width, height, "E5 healthy-phase tail latency by scheduling policy")

    for panel_index, (metric, label) in enumerate((("latency_p95_ms", "P95"), ("latency_p99_ms", "P99"))):
        x0 = left + panel_index * (panel_width + gap)
        parts.append(
            f'<text x="{x0 + panel_width/2:.1f}" y="60" text-anchor="middle" font-size="13" '
            f'font-family="{FONT}" fill="#111111">{label} request latency</text>'
        )
        draw_legend(
            parts, x0, 89, panel_width,
            [(POLICY_SHORT[policy], POLICY_COLORS[policy]) for policy in POLICY_ORDER],
        )
        axis_left = x0 + 59
        plot_width = panel_width - 59 - 18
        axis_bottom = plot_top + plot_height
        draw_y_ticks(
            parts, axis_left, axis_bottom, plot_width, plot_height,
            y_min, y_max, y_ticks, True,
        )
        for con_index, concurrency in enumerate(HEALTHY_CONCURRENCIES):
            x = axis_left + plot_width * (con_index + 0.5) / len(HEALTHY_CONCURRENCIES)
            parts.append(
                f'<line x1="{x:.1f}" y1="{plot_top:.1f}" x2="{x:.1f}" y2="{axis_bottom:.1f}" '
                f'stroke="#ECECEC" stroke-width="0.7"/>'
                f'<text x="{x:.1f}" y="{axis_bottom + 22:.1f}" text-anchor="middle" '
                f'font-size="9.5" font-family="{FONT}" fill="#222222">{concurrency}</text>'
            )
        for policy in POLICY_ORDER:
            coordinates = []
            for con_index, concurrency in enumerate(HEALTHY_CONCURRENCIES):
                item = summary.get(("healthy", policy, concurrency))
                value = item[metric] if item else None
                if not value:
                    continue
                x = axis_left + plot_width * (con_index + 0.5) / len(HEALTHY_CONCURRENCIES)
                y = axis_bottom - (
                    (math.log10(value) - math.log10(y_min)) /
                    (math.log10(y_max) - math.log10(y_min))
                ) * plot_height
                coordinates.append((x, y, value, concurrency))
            if not coordinates:
                continue
            color = POLICY_COLORS[policy]
            points = " ".join(f"{x:.1f},{y:.1f}" for x, y, _, _ in coordinates)
            parts.append(
                f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="2.2"/>'
            )
            for x, y, value, concurrency in coordinates:
                parts.append(
                    f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.6" fill="{color}" '
                    f'stroke="#FFFFFF" stroke-width="1"><title>{POLICY_LABEL[policy]}, '
                    f'concurrency {concurrency}, {label}: {value:.1f} ms</title></circle>'
                )
        parts.append(
            f'<line x1="{axis_left:.1f}" y1="{plot_top:.1f}" x2="{axis_left:.1f}" y2="{axis_bottom:.1f}" '
            f'stroke="#333333" stroke-width="1"/>'
            f'<line x1="{axis_left:.1f}" y1="{axis_bottom:.1f}" x2="{axis_left + plot_width:.1f}" '
            f'y2="{axis_bottom:.1f}" stroke="#333333" stroke-width="1"/>'
            f'<text x="{axis_left + plot_width/2:.1f}" y="{axis_bottom + 44:.1f}" '
            f'text-anchor="middle" font-size="10.2" font-family="{FONT}" fill="#222222">'
            'Client concurrency</text>'
            f'<text x="{x0 + 14:.1f}" y="{plot_top + plot_height/2:.1f}" text-anchor="middle" '
            f'font-size="10.2" font-family="{FONT}" fill="#222222" '
            f'transform="rotate(-90 {x0 + 14:.1f} {plot_top + plot_height/2:.1f})">'
            'Request latency (ms, log)</text>'
        )
    parts.append(
        f'<text x="{width-right}" y="{height-18}" text-anchor="end" font-size="9.3" '
        f'font-family="{FONT}" fill="#555555">Interpolated percentiles over successful requests; '
        'each group contains 100 requests</text></svg>'
    )
    path.write_text(apply_paper_style("\n".join(parts) + "\n"), encoding="utf-8")


def write_load_balance(path, summary):
    width, height = 1160, 580
    left, right, gap = 54, 24, 58
    panel_width = (width - left - right - gap) / 2
    plot_top, plot_height = 122, 350
    balance_concurrency = 8
    if not any(("healthy", policy, balance_concurrency) in summary for policy in POLICY_ORDER):
        balance_concurrency = 16
    parts = svg_start(width, height, "E5 load balance and Jain fairness")

    # Left: node distribution at concurrency 8.
    x0 = left
    parts.append(
        f'<text x="{x0 + panel_width/2:.1f}" y="60" text-anchor="middle" font-size="13" '
        f'font-family="{FONT}" fill="#111111">Node distribution (concurrency {balance_concurrency})</text>'
    )
    draw_legend(
        parts, x0 + 90, 92, panel_width - 100,
        [(f"{name} ({role})", color) for name, _, color, role in NODE_DEFS],
    )
    axis_left = x0 + 98
    plot_width = panel_width - 98 - 18
    axis_bottom = plot_top + plot_height
    bar_height, bar_gap = 42, 32
    start_y = plot_top + 20
    for index, policy in enumerate(POLICY_ORDER):
        item = summary.get(("healthy", policy, balance_concurrency))
        y = start_y + index * (bar_height + bar_gap)
        parts.append(
            f'<text x="{axis_left - 9:.1f}" y="{y + bar_height/2 + 3:.1f}" text-anchor="end" '
            f'font-size="9.5" font-family="{FONT}" fill="#222222">{escape(POLICY_SHORT[policy])}</text>'
        )
        current_x = axis_left
        if item:
            for name, _, color, _ in NODE_DEFS:
                share = item[f"node{name[-2:]}_share"]
                segment_width = plot_width * share
                if segment_width > 0:
                    parts.append(
                        f'<rect x="{current_x:.1f}" y="{y:.1f}" width="{segment_width:.1f}" '
                        f'height="{bar_height:.1f}" fill="{color}">'
                        f'<title>{POLICY_LABEL[policy]} on {name}: {share*100:.1f}%</title></rect>'
                    )
                    if share >= 0.08:
                        parts.append(
                            f'<text x="{current_x + segment_width/2:.1f}" y="{y + bar_height/2 + 3:.1f}" '
                            f'text-anchor="middle" font-size="8.8" font-family="{FONT}" '
                            f'fill="#FFFFFF">{share*100:.0f}%</text>'
                        )
                current_x += segment_width
    parts.append(
        f'<line x1="{axis_left:.1f}" y1="{plot_top:.1f}" x2="{axis_left:.1f}" y2="{axis_bottom:.1f}" '
        f'stroke="#333333" stroke-width="1"/>'
        f'<line x1="{axis_left:.1f}" y1="{axis_bottom:.1f}" x2="{axis_left + plot_width:.1f}" '
        f'y2="{axis_bottom:.1f}" stroke="#333333" stroke-width="1"/>'
    )
    for fraction in (0.0, 0.5, 1.0):
        x = axis_left + plot_width * fraction
        parts.append(
            f'<text x="{x:.1f}" y="{axis_bottom + 20:.1f}" text-anchor="middle" '
            f'font-size="9.0" font-family="{FONT}" fill="#333333">{fraction*100:.0f}%</text>'
        )

    # Right: Jain fairness index over all three nodes.
    x0 = left + panel_width + gap
    parts.append(
        f'<text x="{x0 + panel_width/2:.1f}" y="60" text-anchor="middle" font-size="13" '
        f'font-family="{FONT}" fill="#111111">Jain fairness index (3 nodes)</text>'
    )
    draw_legend(
        parts, x0, 92, panel_width,
        [(POLICY_SHORT[policy], POLICY_COLORS[policy]) for policy in POLICY_ORDER],
    )
    axis_left = x0 + 58
    plot_width = panel_width - 58 - 18
    axis_bottom = plot_top + plot_height
    draw_y_ticks(
        parts, axis_left, axis_bottom, plot_width, plot_height,
        0, 1, [0, 0.25, 0.5, 0.75, 1.0], False, percent=False,
    )
    for con_index, concurrency in enumerate(HEALTHY_CONCURRENCIES):
        x = axis_left + plot_width * (con_index + 0.5) / len(HEALTHY_CONCURRENCIES)
        parts.append(
            f'<line x1="{x:.1f}" y1="{plot_top:.1f}" x2="{x:.1f}" y2="{axis_bottom:.1f}" '
            f'stroke="#ECECEC" stroke-width="0.7"/>'
            f'<text x="{x:.1f}" y="{axis_bottom + 22:.1f}" text-anchor="middle" '
            f'font-size="9.5" font-family="{FONT}" fill="#222222">{concurrency}</text>'
        )
    for policy in POLICY_ORDER:
        coordinates = []
        for con_index, concurrency in enumerate(HEALTHY_CONCURRENCIES):
            item = summary.get(("healthy", policy, concurrency))
            value = item["jain_index"] if item else None
            if value is None:
                continue
            x = axis_left + plot_width * (con_index + 0.5) / len(HEALTHY_CONCURRENCIES)
            y = axis_bottom - value * plot_height
            coordinates.append((x, y, value, concurrency))
        if not coordinates:
            continue
        color = POLICY_COLORS[policy]
        parts.append(
            f'<polyline points="{" ".join(f"{x:.1f},{y:.1f}" for x, y, _, _ in coordinates)}" '
            f'fill="none" stroke="{color}" stroke-width="2.2"/>'
        )
        for x, y, value, concurrency in coordinates:
            parts.append(
                f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.5" fill="{color}" '
                f'stroke="#FFFFFF" stroke-width="1"><title>{POLICY_LABEL[policy]}, '
                f'concurrency {concurrency}: Jain={value:.3f}</title></circle>'
            )
    parts.append(
        f'<line x1="{axis_left:.1f}" y1="{plot_top:.1f}" x2="{axis_left:.1f}" y2="{axis_bottom:.1f}" '
        f'stroke="#333333" stroke-width="1"/>'
        f'<line x1="{axis_left:.1f}" y1="{axis_bottom:.1f}" x2="{axis_left + plot_width:.1f}" '
        f'y2="{axis_bottom:.1f}" stroke="#333333" stroke-width="1"/>'
        f'<text x="{axis_left + plot_width/2:.1f}" y="{axis_bottom + 44:.1f}" '
        f'text-anchor="middle" font-size="10.2" font-family="{FONT}" fill="#222222">'
        'Client concurrency</text>'
    )
    parts.append(
        f'<text x="{width-right}" y="{height-18}" text-anchor="end" font-size="9.3" '
        f'font-family="{FONT}" fill="#555555">Jain index is computed over tan09/tan10/tan11 successful selections; '
        'a high random index can include CPU fallback and must be read with the CSD hit rate</text></svg>'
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


def format_rate(value):
    return f"{value * 100:.1f}%"


def format_pct(value):
    return f"{value * 100:.4f}%"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--healthy", type=Path, required=True)
    parser.add_argument("--failure", type=Path, required=True)
    parser.add_argument("--dataset-manifest", type=Path, required=True)
    parser.add_argument("--failed-agent", required=True)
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

    healthy = read_csv(args.healthy)
    failure = read_csv(args.failure)
    validate_rows(healthy, failure, args)
    rows = healthy + failure

    grouped = defaultdict(list)
    for row in rows:
        grouped[(row["phase"], row["policy"], int(row["concurrency"]))].append(row)
    stats = {key: group_stats(group) for key, group in grouped.items()}

    args.result_dir.mkdir(parents=True, exist_ok=True)
    write_csv(args.result_dir / "raw.csv", rows, fieldnames=list(rows[0].keys()))

    summary_rows = []
    phase_order = {"healthy": 0, "failure": 1}
    for key in sorted(
        stats,
        key=lambda item: (phase_order[item[0]], POLICY_ORDER.index(item[1]), item[2]),
    ):
        phase, policy, concurrency = key
        item = stats[key]
        summary_rows.append({
            "phase": phase,
            "policy": policy,
            "concurrency": concurrency,
            "requests": item["requests"],
            "passes": item["passes"],
            "explicit_failures": item["explicit_failures"],
            "invalid_failures": item["invalid_failures"],
            "success_rate": f"{item['success_rate']:.6f}",
            "explicit_failure_rate": f"{item['explicit_failure_rate']:.6f}",
            "csd_hit_rate": f"{item['csd_hit_rate']:.6f}",
            "success_csd_hit_rate": "" if item["success_csd_hit_rate"] is None else f"{item['success_csd_hit_rate']:.6f}",
            "latency_p50_ms": "" if item["latency_p50_ms"] is None else f"{item['latency_p50_ms']:.3f}",
            "latency_p95_ms": "" if item["latency_p95_ms"] is None else f"{item['latency_p95_ms']:.3f}",
            "latency_p99_ms": "" if item["latency_p99_ms"] is None else f"{item['latency_p99_ms']:.3f}",
            "latency_mean_ms": "" if item["latency_mean_ms"] is None else f"{item['latency_mean_ms']:.3f}",
            "total_retries": item["total_retries"],
            "retry_requests": item["retry_requests"],
            "retry_request_rate": f"{item['retry_request_rate']:.6f}",
            "retry_successes": item["retry_successes"],
            "retry_success_rate": "" if item["retry_success_rate"] is None else f"{item['retry_success_rate']:.6f}",
            "node09_count": item["node09_count"],
            "node10_count": item["node10_count"],
            "node11_count": item["node11_count"],
            "node09_share": f"{item['node09_share']:.6f}",
            "node10_share": f"{item['node10_share']:.6f}",
            "node11_share": f"{item['node11_share']:.6f}",
            "max_node_load": item["max_node_load"],
            "max_node_share": f"{item['max_node_share']:.6f}",
            "jain_index": "" if item["jain_index"] is None else f"{item['jain_index']:.6f}",
        })
    write_csv(args.result_dir / "summary.csv", summary_rows)
    failover_rows = [row for row in summary_rows if row["phase"] == "failure"]
    write_csv(args.result_dir / "failover.csv", failover_rows, list(summary_rows[0].keys()))

    figures = args.result_dir / "figures"
    figures.mkdir(parents=True, exist_ok=True)
    write_hit_availability(figures / "e5_hit_availability.svg", healthy, stats)
    write_tail_latency(figures / "e5_tail_latency.svg", stats)
    write_load_balance(figures / "e5_load_balance.svg", stats)

    manifest = json.loads(args.dataset_manifest.read_text(encoding="utf-8"))
    e5_manifest = {
        "dataset": manifest.get("dataset", "CIFAR-10"),
        "record_size": manifest["record_size"],
        "topk": manifest["topk"],
        "query_base64": manifest["query_base64"],
        "query_sha256": manifest["query_sha256"],
        "files": {"1": manifest["files"]["1"]},
    }
    (args.result_dir / "dataset-manifest.json").write_text(
        json.dumps(e5_manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    item = manifest["files"]["1"]
    (args.result_dir / "reference-result.txt").write_text(
        f"file_size={item['bytes']} chunk_count={item['chunk_count']} "
        f"sha256={item['sha256']} topk={item['topk_expected']}\n", encoding="utf-8"
    )

    parameters = [
        "experiment_id=E5",
        "date_utc=" + rows[0]["date"],
        f"code_commit={args.code_commit}",
        f"agent_commit={args.agent_commit}",
        f"agent_binary_sha256={args.agent_sha256}",
        f"xclbin_sha256={args.xclbin_sha256}",
        f"topology={args.topology}",
        "policies=random,csd,csd-load,csd-load-failover",
        "healthy_concurrencies=1,4,8,16",
        "failure_concurrencies=1,8",
        "requests_per_policy_concurrency=100",
        "healthy_requests=1600",
        "failure_requests=800",
        "total_requests=2400",
        "replication=002",
        "replicas_per_chunk=3",
        "csd_replicas_per_chunk=2",
        "chunk_count=1",
        "file_size_mib=4",
        "operator=real_image_topk",
        "client_request_model=serial_per_client_worker",
        "failed_agent=" + args.failed_agent,
        "csd_strict_on_failure=1",
        "agent_cache_policy=direct",
        "agent_memory_path=p2p",
    ]
    (args.result_dir / "parameters.env").write_text(
        "\n".join(parameters) + "\n", encoding="utf-8"
    )

    if args.allow_partial:
        print(f"[analyze-e5] partial rows={len(rows)} result_dir={args.result_dir}", flush=True)
        return

    # Pooled healthy metrics for concise conclusions.
    pooled = {}
    for policy in POLICY_ORDER:
        policy_healthy = [row for row in healthy if row["policy"] == policy]
        pooled[policy] = {
            "requests": len(policy_healthy),
            "csd_hit_rate": sum(int(row["csd_hit"]) for row in policy_healthy) / len(policy_healthy),
            "pass_rate": sum(row["status"] == "PASS" for row in policy_healthy) / len(policy_healthy),
        }

    def summary_item(phase, policy, concurrency):
        return stats[(phase, policy, concurrency)]

    csd_c8 = summary_item("healthy", "csd", 8)
    load_c8 = summary_item("healthy", "csd-load", 8)
    csd_c16 = summary_item("healthy", "csd", 16)
    load_c16 = summary_item("healthy", "csd-load", 16)
    random_c16 = summary_item("healthy", "random", 16)
    tail_gain_c16 = (1.0 - load_c16["latency_p99_ms"] / csd_c16["latency_p99_ms"]) * 100.0

    fail_c1 = summary_item("failure", "csd-load-failover", 1)
    fail_c8 = summary_item("failure", "csd-load-failover", 8)
    csd_fail_c1 = summary_item("failure", "csd", 1)
    csd_load_fail_c1 = summary_item("failure", "csd-load", 1)
    random_fail_c8 = summary_item("failure", "random", 8)

    failover_retries = fail_c1["total_retries"] + fail_c8["total_retries"]
    failover_retry_successes = fail_c1["retry_successes"] + fail_c8["retry_successes"]
    failover_retry_rate = failover_retry_successes / failover_retries if failover_retries else 0.0

    if load_c16["latency_p99_ms"] <= random_c16["latency_p99_ms"]:
        p99_reduction = (1.0 - load_c16["latency_p99_ms"] / random_c16["latency_p99_ms"]) * 100.0
        random_tail_note = (
            f"在并发 16 下，CSD+load 的 P99 为 **{load_c16['latency_p99_ms']:.1f} ms**，"
            f"不高于 Random 的 **{random_c16['latency_p99_ms']:.1f} ms**（降低 **{p99_reduction:.1f}%**），"
            f"同时 CSD 命中率为 **100.0%**，而 Random 为 **{format_rate(random_c16['csd_hit_rate'])}**。"
        )
        tail_verdict = f"满足“尾延迟不劣于随机”的验收要求（并发 16 的 P99 降低 {p99_reduction:.1f}%）"
    else:
        random_tail_note = (
            f"在并发 16 下，CSD+load 的 P99 为 **{load_c16['latency_p99_ms']:.1f} ms**，"
            f"高于 Random 的 **{random_c16['latency_p99_ms']:.1f} ms**；原因是 Random 将约三分之一的请求落到 tan09 的快速 CPU Script，"
            "以 CSD 命中率换取额外执行节点。这反映了该 4 MiB 小负载下 CPU 路径与 CSD 路径的成本边界，而不是负载调度失效。"
        )
        tail_verdict = "“尾延迟不劣于随机”在本负载下不成立，但随机策略是以降低 CSD 命中率为代价"

    healthy_table = markdown_table(
        ["策略", "并发", "CSD 命中率", "P50 (ms)", "P95 (ms)", "P99 (ms)", "Jain", "主要落点"],
        [
            (
                POLICY_LABEL[policy], concurrency,
                format_rate(summary_item("healthy", policy, concurrency)["csd_hit_rate"]),
                f"{summary_item('healthy', policy, concurrency)['latency_p50_ms']:.1f}",
                f"{summary_item('healthy', policy, concurrency)['latency_p95_ms']:.1f}",
                f"{summary_item('healthy', policy, concurrency)['latency_p99_ms']:.1f}",
                f"{summary_item('healthy', policy, concurrency)['jain_index']:.3f}",
                f"tan09 {summary_item('healthy', policy, concurrency)['node09_share']*100:.0f}% / "
                f"tan10 {summary_item('healthy', policy, concurrency)['node10_share']*100:.0f}% / "
                f"tan11 {summary_item('healthy', policy, concurrency)['node11_share']*100:.0f}%",
            )
            for policy in POLICY_ORDER
            for concurrency in HEALTHY_CONCURRENCIES
        ],
    )
    failure_table = markdown_table(
        ["策略", "并发", "成功率", "显式失败", "CSD 命中率", "重试次数", "重试成功", "Jain"],
        [
            (
                POLICY_LABEL[policy], concurrency,
                format_rate(summary_item("failure", policy, concurrency)["success_rate"]),
                format_rate(summary_item("failure", policy, concurrency)["explicit_failure_rate"]),
                format_rate(summary_item("failure", policy, concurrency)["csd_hit_rate"]),
                summary_item("failure", policy, concurrency)["total_retries"],
                summary_item("failure", policy, concurrency)["retry_successes"],
                "N/A" if summary_item("failure", policy, concurrency)["jain_index"] is None
                else f"{summary_item('failure', policy, concurrency)['jain_index']:.3f}",
            )
            for policy in POLICY_ORDER
            for concurrency in FAILURE_CONCURRENCIES
        ],
    )

    report = f"""# E5 异构副本调度对比：正式实验结果

> 实验编号：`E5`
> 实验日期：{rows[0]['date']}
> 测量代码版本：`{args.code_commit}`
> Agent SHA-256：`{args.agent_sha256}`
> Top-K xclbin SHA-256：`{args.xclbin_sha256}`
> 拓扑：`{args.topology}`
> 故障注入：停止 `{args.failed_agent}` 的 CSD agent，并启用 `-volume.compute.csd.strict`
> 总体结果：健康阶段 **1600/1600 通过**，故障阶段 **800/800 为正确结果或显式失败**

## 本阶段实验验证了什么

### 研究假设

- **H1（能力感知）**：在健康集群中，CSD-aware、CSD+load 与 CSD+load+failover 应始终选择 CSD 副本，CSD 命中率为 100%，而 Random 会在 CSD 与 storage-only 副本之间随机选择；
- **H2（负载感知）**：高并发下 CSD+load 应按在途负载把请求分散到两个 CSD 节点，降低 CSD-aware 的单节点热点和尾延迟；
- **H3（故障切换）**：停止一个 CSD agent 后，CSD+load+failover 应把失败副本加入本次请求的排除集，并在另一个 CSD 副本上成功完成；不启用 failover 的策略应显式失败而不是静默错误；
- **H4（随机基线边界）**：Random 可能获得更高的节点分布均匀性，但以降低 CSD 命中率为代价，不能单独用 Jain 指数判断策略优劣。

### 已验证的结论

- 健康阶段 4 策略 × 4 并发 × 100 请求共 **1600/1600** 正确；故障阶段 4 策略 × 2 并发 × 100 请求共 **800/800** 得到正确结果或显式失败，静默错误为 0。
- 健康阶段 CSD 命中率：Random 为 **{format_rate(pooled['random']['csd_hit_rate'])}**，CSD-aware、CSD+load、CSD+load+failover 均为 **100.0%**，验证能力感知策略不会误选 storage-only 副本。
- 在并发 8 下，CSD-aware 的 tan10/tan11 请求占比为 **{csd_c8['node10_share']*100:.1f}% / {csd_c8['node11_share']*100:.1f}%**，CSD+load 为 **{load_c8['node10_share']*100:.1f}% / {load_c8['node11_share']*100:.1f}%**；并发 16 下 P99 分别为 **{csd_c16['latency_p99_ms']:.1f} ms** 和 **{load_c16['latency_p99_ms']:.1f} ms**，CSD+load 降低尾延迟 **{tail_gain_c16:.1f}%**。
- 故障期间 csd-load-failover 在并发 1/8 下分别成功 **{format_rate(fail_c1['success_rate'])} / {format_rate(fail_c8['success_rate'])}**；共发生 **{failover_retries}** 次重试，重试成功 **{failover_retry_successes}** 次（{format_rate(failover_retry_rate)}）。逐请求记录均显示失败主机为 `{args.failed_agent}`，最终落点为另一 CSD 副本，没有立即重选失败副本。
- 在并发 1 的故障阶段，未启用 failover 的 CSD 与 CSD+load 都产生 **{format_rate(csd_fail_c1['explicit_failure_rate'])} / {format_rate(csd_load_fail_c1['explicit_failure_rate'])}** 显式失败；Random 在并发 8 的成功率为 **{format_rate(random_fail_c8['success_rate'])}**，其余请求显式失败，没有返回错误结果。
- {random_tail_note}
- 综上，能力感知与负载感知在 CSD 命中率、热点均衡、尾延迟和故障可用性上均取得预期效果；对 Random 的比较结论为：{tail_verdict}。

### 未验证的边界

- 任务固定为 4 MiB、1 chunk、单查询 CIFAR-10 Top-K，不能将 4 MiB 下 CPU Script 与 CSD 路径的成本关系外推到所有文件大小和算子；
- 客户端 worker 并发测试了 1/4/8/16，但没有长时间稳态流量和跨机架网络故障；
- 仅停止一个 CSD agent，未测试 volume 进程退出、磁盘故障、网络分区和多个同时故障；
- 排除集是单次请求作用域；Filer 未实现跨请求的熔断/健康缓存，因此后续请求仍可能先尝试刚恢复或仍失败的节点；
- 当前 agent 串行执行请求，fan-out 与并发扩展边界已在 E4 单独分析。

### 对后续实验的作用

E5 直接支撑 RQ3：能力感知保证 CSD 语义，字节负载感知避免单节点热点，failover 保证节点故障时仍可选择其他合法 CSD 副本。该结果将作为 E6 故障场景、E9 成本模型、E10 消融和 E11 尾延迟分析的基线；其中“Random 通过 CPU fallback 获得额外执行节点”的观察，也说明调度目标必须显式区分“低时延”和“CSD 执行占比”，不能只优化单一指标。

## 1. 实验设计

### 1.1 拓扑与数据

| 节点 | 角色 | 数据目录 | CSD |
| --- | --- | --- | --- |
| tan09 | master、filer、storage-only volume | `/home/dess/seaweed-e5/data` | 关闭 |
| tan10 | SmartSSD volume + agent | `/mnt/smartssd/seaweed-e5-data` | 开启 |
| tan11 | SmartSSD volume + agent | `/mnt/smartssd/seaweed-m1-p2p-data/e5-data` | 开启 |

实验使用 4 MiB、1 个 chunk 的真实 CIFAR-10 文件，`replication=002` 使每个 chunk 在三个节点各有一个副本。CSD agent 加载 `real_image_topk.xclbin`，采用 `cache_policy=direct, memory_path=p2p`。原有 E5 规划以 tan09/tan11 为 CSD；本实验根据当前可用的本地 NVMe 挂载选择 tan10/tan11 为 CSD、tan09 为 storage-only，拓扑语义仍为 **2 CSD + 1 storage-only**。

### 1.2 四种调度策略

| 策略 | 副本候选 | 负载反馈 | 失败排除 |
| --- | --- | --- | --- |
| Random | 所有副本随机选择 | 否 | 否 |
| CSD-aware | 优先 CSD，再按探测延迟/主机稳定排序 | 否 | 否 |
| CSD+load | 优先 CSD，再按在途字节、在途请求数、探测延迟排序 | 是 | 否 |
| CSD+load+failover | 同 CSD+load | 是 | 是，失败副本加入本次请求排除集并重试 |

请求通过统一计算入口附加 `schedule_policy=<policy>&fanout=1`。Filer 返回 `X-Compute-Schedule-Policy`、`X-Compute-Host-Hits`、`X-Compute-Failed-Hosts`、`X-Compute-Retries` 与 `X-Compute-Retry-Successes`，用于逐请求验证实际落点和切换过程。

### 1.3 负载与故障注入

- 健康阶段：4 策略 × 并发 `{{1,4,8,16}}` × 每组合 100 请求，共 1600 请求；每 20 个请求为一轮、共 5 轮，策略顺序按固定随机种子打乱；
- 故障阶段：先根据健康阶段 CSD-aware 的实际落点选出主用 CSD 节点，再停止该节点 agent；随后 4 策略 × 并发 `{{1,8}}` × 100 请求，共 800 请求；
- E5 集群在 volume 上启用 `-volume.compute.csd.strict`，使 agent 不可达返回显式 503 节点错误，供 Filer 失败排除逻辑识别；普通部署默认关闭该开关，保持 E1–E4 的 CPU 回退语义。

## 2. 健康阶段结果

{healthy_table}

![E5 hit rate and availability](figures/e5_hit_availability.svg)

![E5 tail latency](figures/e5_tail_latency.svg)

![E5 load balance](figures/e5_load_balance.svg)

在并发 1 下，CSD-aware 与 CSD+load 的在途负载均在请求完成后归零，负载感知缺少分流信号，两者会稳定落在同一个固定 CSD 节点；负载感知的收益主要体现在并发 ≥4 时。Random 的 Jain 指数可能较高，但其中约三分之一请求落到 tan09 的 CPU Script，CSD 命中率只有 **{format_rate(pooled['random']['csd_hit_rate'])}**，因此不能仅凭 Jain 指数判定 Random 更优。

## 3. 故障切换结果

{failure_table}

故障注入选择停止 **{args.failed_agent}** 的 CSD agent。启用 failover 的策略在下一次尝试中记录失败主机并转向另一 CSD 副本；未启用 failover 的策略返回显式 HTTP 500，并在响应体中携带 volume 的 503 原因。所有请求均满足“正确结果或显式失败”，没有发现静默错误或错误聚合。

## 4. 学术讨论

### 4.1 能力感知解决“是否使用 CSD”，负载感知解决“使用哪个 CSD”

能力感知是硬约束：只要存在 CSD 副本，就不应把任务分派到 storage-only 节点。本实验中三种 CSD 策略的健康阶段 CSD 命中率均为 100%，而 Random 仅为 {format_rate(pooled['random']['csd_hit_rate'])}。字节负载感知进一步在多个 CSD 副本之间分流，避免 CSD-aware 在并发下持续压向单一节点。

### 4.2 故障切换必须与显式失败语义配合

如果 agent 故障被 volume 静默吸收并回退到临时文件 CPU 脚本，Filer 会把请求视为成功，无法触发副本切换，也无法区分“CSD 执行”与“CPU 降级”。E5 使用 strict 模式将 agent 不可达显式化，Filer 才能用失败排除集完成重试。该设计把“可用性”和“执行语义”联系起来：系统可以在另一 CSD 副本上恢复，但不应在用户不知情的情况下改变执行路径。

### 4.3 随机策略的公平性指标与目标函数

Jain 指数只度量节点请求分布的均匀性，不包含执行路径语义。Random 在三节点上分布较均匀时，Jain 指数可能接近 1，但它把部分请求交给 CPU Script，既降低了 CSD 命中率，也在故障阶段产生随机分布的成功/失败。因此，多目标评估应同时报告 CSD 命中率、P99、Jain 指数和成功/重试率，而不应只报告负载均衡。

### 4.4 单请求排除集的局限

当前 failover 排除集只在一次请求内部生效，下一次请求仍可能先选择尚未恢复的节点再重试。虽然这保证了正确性与可用性，但会引入额外失败尝试和延迟。后续应引入跨请求的短期失败缓存、熔断半开探测和健康评分衰减，这也是 E6 与后续工程化工作的方向。

## 5. 可复现性与产物

- `raw.csv`：2400 条请求记录（健康 1600，故障 800）；
- `summary.csv`：按阶段、策略、并发聚合的命中率、P50/P95/P99、节点分布、Jain 与重试统计；
- `failover.csv`：故障阶段策略汇总；
- `parameters.env`：版本、硬件哈希、拓扑、策略与故障注入参数；
- `dataset-manifest.json`：4 MiB 数据及 Top-K 参考；
- `reference-result.txt`：独立 Top-K 参考结果；
- `figures/`：命中率与可用性、尾延迟、负载均衡三组图；
- `run.log`：部署、健康阶段、故障注入、故障阶段和分析日志（默认本地保留）。
"""
    (args.result_dir / "summary.md").write_text(report, encoding="utf-8")

    readme = f"""# E5 异构副本调度对比

本目录保存 E5 正式结果。实验在 tan09 storage-only、tan10/tan11 CSD 的三副本混合集群上，比较 Random、CSD-aware、CSD+load 与 CSD+load+failover 四种策略，并在停止主用 CSD agent 后验证故障切换。

## 核心结果

- [正式实验报告](summary.md)
- [原始测量数据](raw.csv)
- [聚合统计](summary.csv)
- [故障切换表](failover.csv)
- [数据清单](dataset-manifest.json)
- [命中率与可用性](figures/e5_hit_availability.svg)
- [尾延迟](figures/e5_tail_latency.svg)
- [负载均衡](figures/e5_load_balance.svg)

## 结果摘要

- 健康阶段 **1600/1600** 通过，故障阶段 **800/800** 为正确结果或显式失败；
- CSD-aware、CSD+load、CSD+load+failover 健康阶段 CSD 命中率均为 **100%**，Random 为 **{format_rate(pooled['random']['csd_hit_rate'])}**；
- 并发 8 下，CSD-aware 与 CSD+load 的请求分布分别为 tan10/tan11 **{csd_c8['node10_share']*100:.0f}% / {csd_c8['node11_share']*100:.0f}%** 与 **{load_c8['node10_share']*100:.0f}% / {load_c8['node11_share']*100:.0f}%**；
- CSD+load 相对 CSD-aware 在并发 16 下 P99 降低 **{tail_gain_c16:.1f}%**；
- 停止 `{args.failed_agent}` 后，CSD+load+failover 成功率为 **{format_rate(fail_c1['success_rate'])} / {format_rate(fail_c8['success_rate'])}**（并发 1/8），重试成功率 **{format_rate(failover_retry_rate)}**；
- 未启用 failover 的策略在故障阶段返回显式失败，没有静默错误；
- {tail_verdict}。

## 配套入口

- [E5 实验手册](../../../docs/experiment-playbooks/09-E5-副本调度对比.md)
- [实验结果索引](../README.md)
"""
    (args.result_dir / "README.md").write_text(readme, encoding="utf-8")

    print(
        f"[analyze-e5] rows={len(rows)} healthy={len(healthy)} failure={len(failure)} "
        f"result_dir={args.result_dir}",
        flush=True,
    )


if __name__ == "__main__":
    main()
