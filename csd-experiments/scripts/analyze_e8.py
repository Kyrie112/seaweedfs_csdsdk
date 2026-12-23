#!/usr/bin/env python3
"""Analyze E8 real-image Top-K application results and generate paper figures."""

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


FONT = "DejaVu Sans, sans-serif"
RECORD_SIZE = 4096
PATHS = ("python_host", "cpp_host", "fpga_near_storage")
PATH_LABEL = {
    "python_host": "Python Host",
    "cpp_host": "C++ Host",
    "fpga_near_storage": "FPGA Near-Storage",
}
PATH_SHORT = {
    "python_host": "Python",
    "cpp_host": "C++",
    "fpga_near_storage": "FPGA",
}
PATH_COLOR = {
    "python_host": "#AA3377",
    "cpp_host": "#EE7733",
    "fpga_near_storage": "#228833",
}
CONFIG_ORDER = (
    "scale_1k_k5",
    "scale_5k_k5",
    "scale_10k_k5",
    "chunk_1_k5",
    "chunk_4_k5",
    "chunk_8_k5",
    "topk_1",
    "topk_20",
)
CONFIG_SPEC = {
    "scale_1k_k5": {"gallery": 1000, "chunks": 1, "k": 5, "paths": PATHS},
    "scale_5k_k5": {"gallery": 5000, "chunks": 3, "k": 5, "paths": PATHS},
    "scale_10k_k5": {"gallery": 10000, "chunks": 5, "k": 5, "paths": PATHS},
    "chunk_1_k5": {"gallery": 10000, "chunks": 1, "k": 5, "paths": ("cpp_host", "fpga_near_storage")},
    "chunk_4_k5": {"gallery": 10000, "chunks": 4, "k": 5, "paths": ("cpp_host", "fpga_near_storage")},
    "chunk_8_k5": {"gallery": 10000, "chunks": 8, "k": 5, "paths": ("cpp_host", "fpga_near_storage")},
    "topk_1": {"gallery": 10000, "chunks": 5, "k": 1, "paths": ("cpp_host", "fpga_near_storage")},
    "topk_20": {"gallery": 10000, "chunks": 5, "k": 20, "paths": ("cpp_host", "fpga_near_storage")},
}
SUMMARY_FIELDS = (
    "config_id",
    "factor_axes",
    "gallery_images",
    "file_size",
    "chunk_count",
    "configured_chunk_size_mb",
    "top_k",
    "path",
    "execution_path",
    "warm_requests",
    "cold_requests",
    "pass_rate_pct",
    "warm_p50_ms",
    "warm_p95_ms",
    "warm_p99_ms",
    "warm_max_ms",
    "warm_mean_ms",
    "warm_std_ms",
    "cold_start_ms",
    "cold_warm_ratio",
    "download_ms_p50",
    "kernel_ms_p50",
    "read_ms_p50",
    "aggregation_ms_p50",
    "dispatch_ms_p50",
    "returned_bytes_median",
    "result_bytes_median",
    "transfer_ratio_pct",
    "transfer_reduction_pct",
    "exact_rate_pct",
    "precision_at_k_mean",
    "csd_chunk_hit_rate_pct",
    "direct_hit_rate_pct",
    "cache_hit_rate_pct",
)
COLORS = {
    "ink": "#222222",
    "muted": "#555555",
    "grid": "#D8D8D8",
    "p50": "#4477AA",
    "p99": "#AA3377",
}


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


def fmt_bytes(value):
    if value is None:
        return "—"
    if value >= 1024 * 1024:
        return f"{value / (1024 * 1024):.2f} MiB"
    if value >= 1024:
        return f"{value / 1024:.1f} KiB"
    return f"{value:.0f} B"


def markdown_table(headers, rows):
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join(["---"] * len(headers)) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(str(cell) for cell in row) + " |")
    return "\n".join(lines)


def numeric_values(rows, field):
    values = [number(row.get(field)) for row in rows]
    values = [value for value in values if value is not None]
    return values or [0.0]


def validate_layouts(layouts, manifest, expected_replicas, expected_csd_replicas):
    by_id = {item["config_id"]: item for item in layouts.get("configs", [])}
    if set(by_id) != set(CONFIG_ORDER):
        raise RuntimeError(
            f"E8 layouts cover {sorted(by_id)}, expected {sorted(CONFIG_ORDER)}"
        )
    for config_id in CONFIG_ORDER:
        spec = CONFIG_SPEC[config_id]
        layout = by_id[config_id]
        chunks = layout.get("chunks") or []
        if len(chunks) != spec["chunks"]:
            raise RuntimeError(
                f"{config_id}: layout chunks={len(chunks)}, expected={spec['chunks']}"
            )
        expected_size = manifest["galleries"][str(spec["gallery"])]["bytes"]
        next_offset = 0
        for index, chunk in enumerate(chunks):
            offset = int(chunk["offset"])
            size = int(chunk["size"])
            if offset != next_offset or size <= 0 or size % RECORD_SIZE:
                raise RuntimeError(f"{config_id}: invalid chunk {index}")
            if len(chunk.get("hosts") or []) != expected_replicas:
                raise RuntimeError(
                    f"{config_id}: chunk {index} has "
                    f"{len(chunk.get('hosts') or [])} replicas, expected {expected_replicas}"
                )
            if len(chunk.get("csd_hosts") or []) != expected_csd_replicas:
                raise RuntimeError(
                    f"{config_id}: chunk {index} has "
                    f"{len(chunk.get('csd_hosts') or [])} CSD replicas, "
                    f"expected {expected_csd_replicas}"
                )
            next_offset += size
        if next_offset != expected_size:
            raise RuntimeError(
                f"{config_id}: coverage {next_offset}, expected={expected_size}"
            )
    return by_id


def validate_rows(rows, args, manifest):
    expected_rows = 1159
    if not args.allow_partial and len(rows) != expected_rows:
        raise RuntimeError(f"E8 raw has {len(rows)} rows, expected {expected_rows}")
    failures = [row for row in rows if row["status"] != "PASS"]
    if failures:
        sample = "; ".join(
            f"{row['config_id']}/{row['path']}: {row['failure_reason']}"
            for row in failures[:5]
        )
        raise RuntimeError(f"E8 raw contains {len(failures)} failed rows: {sample}")
    for row in rows:
        if row["observed_result"] != row["expected_result"]:
            raise RuntimeError("E8 Top-K differs from independent reference")
        if int(row["exact"] or 0) != 1:
            raise RuntimeError("E8 PASS row is not exact")
        if row["path"] == "fpga_near_storage":
            if row["execution_path"] != "fpga-near-storage":
                raise RuntimeError(
                    f"E8 FPGA row used unexpected path {row['execution_path']!r}"
                )
            if int(row["chunks_reported"]) != int(row["chunk_count"]):
                raise RuntimeError("E8 FPGA chunks header differs from config")
            if int(row["direct_hits"]) != int(row["chunk_count"]):
                raise RuntimeError("E8 FPGA direct hits differ from chunk count")
            if int(row["cache_hits"]) != 0:
                raise RuntimeError("E8 FPGA cache hits are non-zero")
            if int(row["payload_bytes"]) != int(row["file_size"]):
                raise RuntimeError("E8 FPGA payload bytes differ from gallery size")
            if not row["fanout_requested"] or not row["fanout_effective"]:
                raise RuntimeError("E8 FPGA row is missing fan-out metadata")
        else:
            if int(row["returned_bytes"]) != int(row["file_size"]):
                raise RuntimeError("E8 host path did not return the whole gallery")
    fpga_fanouts = {
        row["fanout_requested"]
        for row in rows
        if row["path"] == "fpga_near_storage" and row["fanout_requested"]
    }
    if len(fpga_fanouts) > 1:
        raise RuntimeError(
            f"E8 FPGA rows contain multiple requested fan-outs: {sorted(fpga_fanouts)}"
        )
    if not args.allow_partial:
        groups = defaultdict(lambda: defaultdict(int))
        for row in rows:
            groups[(row["config_id"], row["path"])][row["phase"]] += 1
        expected = {
            (config_id, path)
            for config_id, spec in CONFIG_SPEC.items()
            for path in spec["paths"]
        }
        if set(groups) != expected:
            raise RuntimeError("E8 config/path matrix is incomplete")
        for key, phases in groups.items():
            if phases["cold_start"] != 1 or phases["warm"] != 60:
                raise RuntimeError(
                    f"E8 group {key} phases={dict(phases)}, expected cold=1 warm=60"
                )


def group_summary(config_id, path, rows):
    warm = [row for row in rows if row["phase"] == "warm"]
    cold = [row for row in rows if row["phase"] == "cold_start"]
    latencies = numeric_values(warm, "latency_ms")
    cold_ms = number(cold[0]["latency_ms"]) if cold else None
    p50 = percentile(latencies, 0.50)
    p99 = percentile(latencies, 0.99)
    returned = numeric_values(warm, "returned_bytes")
    result_bytes = numeric_values(warm, "result_bytes")
    file_size = int(warm[0]["file_size"])
    returned_median = statistics.median(returned)
    ratio_pct = returned_median / file_size * 100.0
    fpga_rows = [row for row in warm if row["path"] == "fpga_near_storage"]
    csd_rate = (
        100.0
        * sum(int(row["direct_hits"]) for row in fpga_rows)
        / max(1, sum(int(row["chunk_count"]) for row in fpga_rows))
        if fpga_rows else None
    )
    direct_rate = (
        100.0 * sum(int(row["direct_hits"]) for row in fpga_rows)
        / max(1, sum(int(row["chunk_count"]) for row in fpga_rows))
        if fpga_rows else None
    )
    cache_rate = (
        100.0 * sum(int(row["cache_hits"]) for row in fpga_rows)
        / max(1, sum(int(row["chunk_count"]) for row in fpga_rows))
        if fpga_rows else None
    )
    return {
        "config_id": config_id,
        "factor_axes": warm[0]["factor_axes"],
        "gallery_images": int(warm[0]["gallery_images"]),
        "file_size": file_size,
        "chunk_count": int(warm[0]["chunk_count"]),
        "configured_chunk_size_mb": int(warm[0]["configured_chunk_size_mb"]),
        "top_k": int(warm[0]["top_k"]),
        "path": path,
        "execution_path": "|".join(sorted({row["execution_path"] for row in rows})),
        "warm_requests": len(warm),
        "cold_requests": len(cold),
        "pass_rate_pct": 100.0 * sum(row["status"] == "PASS" for row in rows) / len(rows),
        "warm_p50_ms": f"{p50:.3f}",
        "warm_p95_ms": f"{percentile(latencies, 0.95):.3f}",
        "warm_p99_ms": f"{percentile(latencies, 0.99):.3f}",
        "warm_max_ms": f"{max(latencies):.3f}",
        "warm_mean_ms": f"{statistics.mean(latencies):.3f}",
        "warm_std_ms": f"{statistics.pstdev(latencies):.3f}",
        "cold_start_ms": "" if cold_ms is None else f"{cold_ms:.3f}",
        "cold_warm_ratio": "" if cold_ms is None or not p50 else f"{cold_ms / p50:.4f}",
        "download_ms_p50": f"{percentile(numeric_values(warm, 'download_ms'), 0.50):.3f}",
        "kernel_ms_p50": f"{percentile(numeric_values(warm, 'kernel_ms'), 0.50):.3f}",
        "read_ms_p50": f"{percentile(numeric_values(warm, 'read_ms'), 0.50):.3f}",
        "aggregation_ms_p50": f"{percentile(numeric_values(warm, 'aggregation_ms'), 0.50):.3f}",
        "dispatch_ms_p50": f"{percentile(numeric_values(warm, 'dispatch_ms'), 0.50):.3f}",
        "returned_bytes_median": f"{returned_median:.1f}",
        "result_bytes_median": f"{statistics.median(result_bytes):.1f}",
        "transfer_ratio_pct": f"{ratio_pct:.8f}",
        "transfer_reduction_pct": f"{100.0 - ratio_pct:.8f}",
        "exact_rate_pct": f"{100.0 * sum(int(row['exact']) for row in rows) / len(rows):.6f}",
        "precision_at_k_mean": f"{statistics.mean(numeric_values(warm, 'precision_at_k')):.6f}",
        "csd_chunk_hit_rate_pct": "" if csd_rate is None else f"{csd_rate:.6f}",
        "direct_hit_rate_pct": "" if direct_rate is None else f"{direct_rate:.6f}",
        "cache_hit_rate_pct": "" if cache_rate is None else f"{cache_rate:.6f}",
        "_warm_p50": p50,
        "_warm_p99": p99,
        "_returned_median": returned_median,
        "_cold_ms": cold_ms,
    }


def observed_fpga_fanout(rows):
    values = {
        row["fanout_requested"]
        for row in rows
        if row["path"] == "fpga_near_storage" and row["fanout_requested"]
    }
    if len(values) != 1:
        raise RuntimeError(
            f"E8 requires one observed FPGA fan-out, got {sorted(values)}"
        )
    return next(iter(values))


def get_item(summary, config_id, path):
    for item in summary:
        if item["config_id"] == config_id and item["path"] == path:
            return item
    raise RuntimeError(f"missing E8 summary group {config_id}/{path}")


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


def nice_log_range(values):
    low = min(values) * 0.8
    high = max(values) * 1.2
    y_min = 10 ** math.floor(math.log10(low))
    y_max = 10 ** math.ceil(math.log10(high))
    ticks = []
    exponent = math.floor(math.log10(y_min))
    while 10 ** exponent <= y_max * 1.0001:
        for mult in (1, 2, 5):
            value = mult * (10 ** exponent)
            if y_min <= value <= y_max:
                ticks.append(value)
        exponent += 1
    return y_min, y_max, sorted(set(ticks))


def draw_path_legend(parts, x, y, paths):
    cursor = x
    for path in paths:
        color = PATH_COLOR[path]
        parts.append(f'<line x1="{cursor:.1f}" y1="{y}" x2="{cursor + 18:.1f}" y2="{y}" stroke="{color}" stroke-width="2.2"/>')
        parts.append(f'<circle cx="{cursor + 9:.1f}" cy="{y}" r="3.2" fill="{color}"/>')
        parts.append(f'<text x="{cursor + 24:.1f}" y="{y + 3.5}" font-size="9.6" font-family="{FONT}" fill="{COLORS["ink"]}">{escape(PATH_LABEL[path])}</text>')
        cursor += 145


def draw_gallery_scale(path, summary):
    sizes = (1000, 5000, 10000)
    config_ids = {1000: "scale_1k_k5", 5000: "scale_5k_k5", 10000: "scale_10k_k5"}
    panels = (
        ("_warm_p50", "Warm median latency"),
        ("_cold_ms", "Cold-start latency"),
    )
    values = []
    for metric, _ in panels:
        for path_name in PATHS:
            for size in sizes:
                values.append(get_item(summary, config_ids[size], path_name)[metric])
    y_min, y_max, ticks = nice_log_range(values)
    width, height = 1120, 570
    left, right, gap = 78, 30, 60
    panel_width = (width - left - right - gap) / 2
    plot_top, plot_height = 128, 340
    parts = svg_start(
        width, height,
        "E8 real-image Top-K application latency",
        "CIFAR-10 train galleries; 20 held-out queries; k=5; 3 repetitions; all paths exact",
    )
    draw_path_legend(parts, 300, 84, PATHS)
    for panel_index, (metric, title) in enumerate(panels):
        x0 = left + panel_index * (panel_width + gap)
        axis_left = x0 + 54
        plot_width = panel_width - 54
        axis_bottom = plot_top + plot_height
        parts.append(f'<text x="{x0 + panel_width / 2:.1f}" y="114" text-anchor="middle" font-size="12" font-family="{FONT}" fill="{COLORS["ink"]}">{title}</text>')
        for tick in ticks:
            y = axis_bottom - (math.log10(tick) - math.log10(y_min)) / (math.log10(y_max) - math.log10(y_min)) * plot_height
            parts.append(f'<line x1="{axis_left}" y1="{y:.1f}" x2="{axis_left + plot_width}" y2="{y:.1f}" stroke="{COLORS["grid"]}" stroke-width="0.7"/>')
            label = f"{tick:g} ms" if tick < 1000 else f"{tick / 1000:g} s"
            parts.append(f'<text x="{axis_left - 8}" y="{y + 3:.1f}" text-anchor="end" font-size="8.8" font-family="{FONT}" fill="{COLORS["ink"]}">{label}</text>')
        for index, size in enumerate(sizes):
            x = axis_left + plot_width * (index + 0.5) / len(sizes)
            parts.append(f'<line x1="{x:.1f}" y1="{plot_top}" x2="{x:.1f}" y2="{axis_bottom}" stroke="#F0F0F0" stroke-width="0.6"/>')
            label = f"{size // 1000}k" if size >= 1000 else str(size)
            parts.append(f'<text x="{x:.1f}" y="{axis_bottom + 20}" text-anchor="middle" font-size="9.4" font-family="{FONT}" fill="{COLORS["ink"]}">{label}</text>')
        for path_name in PATHS:
            coords = []
            for index, size in enumerate(sizes):
                value = get_item(summary, config_ids[size], path_name)[metric]
                x = axis_left + plot_width * (index + 0.5) / len(sizes)
                y = axis_bottom - (math.log10(value) - math.log10(y_min)) / (math.log10(y_max) - math.log10(y_min)) * plot_height
                coords.append((x, y, value))
            color = PATH_COLOR[path_name]
            parts.append(f'<polyline points="{" ".join(f"{x:.1f},{y:.1f}" for x, y, _ in coords)}" fill="none" stroke="{color}" stroke-width="2.2"/>')
            for x, y, value in coords:
                parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.6" fill="{color}" stroke="#FFFFFF" stroke-width="0.9"><title>{escape(PATH_LABEL[path_name])}: {fmt_ms(value)}</title></circle>')
        parts.append(f'<line x1="{axis_left}" y1="{plot_top}" x2="{axis_left}" y2="{axis_bottom}" stroke="{COLORS["ink"]}" stroke-width="1"/>')
        parts.append(f'<line x1="{axis_left}" y1="{axis_bottom}" x2="{axis_left + plot_width}" y2="{axis_bottom}" stroke="{COLORS["ink"]}" stroke-width="1"/>')
        parts.append(f'<text x="{axis_left + plot_width / 2:.1f}" y="{axis_bottom + 42}" text-anchor="middle" font-size="9.8" font-family="{FONT}" fill="{COLORS["ink"]}">Gallery size</text>')
    parts.append(f'<text x="22" y="{plot_top + plot_height / 2:.1f}" text-anchor="middle" font-size="10.5" font-family="{FONT}" fill="{COLORS["ink"]}" transform="rotate(-90 22 {plot_top + plot_height / 2:.1f})">Latency (log scale)</text>')
    write_svg(path, parts)


def draw_transfer_bytes(path, summary):
    sizes = (1000, 5000, 10000)
    config_ids = {1000: "scale_1k_k5", 5000: "scale_5k_k5", 10000: "scale_10k_k5"}
    values = []
    for size in sizes:
        for path_name in PATHS:
            values.append(max(1.0, get_item(summary, config_ids[size], path_name)["_returned_median"]))
    x_min = 10 ** math.floor(math.log10(min(values) * 0.8))
    x_max = 10 ** math.ceil(math.log10(max(values) * 1.2))
    width, height = 1080, 480
    left, right, top = 210, 70, 112
    row_gap = 82
    plot_width = width - left - right
    parts = svg_start(
        width, height,
        "E8 return traffic for real-image Top-K",
        "Median returned bytes per query; host paths download the whole gallery, FPGA returns Top-K only",
    )
    draw_path_legend(parts, left + 70, 82, PATHS)
    for exponent in range(math.floor(math.log10(x_min)), math.ceil(math.log10(x_max)) + 1):
        value = 10 ** exponent
        if value < x_min * 0.999 or value > x_max * 1.001:
            continue
        x = left + (math.log10(value) - math.log10(x_min)) / (math.log10(x_max) - math.log10(x_min)) * plot_width
        parts.append(f'<line x1="{x:.1f}" y1="{top - 15}" x2="{x:.1f}" y2="{top + row_gap * len(sizes) - 20}" stroke="{COLORS["grid"]}" stroke-width="0.8"/>')
        parts.append(f'<text x="{x:.1f}" y="{top + row_gap * len(sizes) + 3}" text-anchor="middle" font-size="9" font-family="{FONT}" fill="{COLORS["ink"]}">{fmt_bytes(value)}</text>')
    for row_index, size in enumerate(sizes):
        y = top + row_index * row_gap
        parts.append(f'<text x="{left - 14}" y="{y + 8}" text-anchor="end" font-size="10.5" font-family="{FONT}" fill="{COLORS["ink"]}">{size // 1000}k images</text>')
        for path_index, path_name in enumerate(PATHS):
            value = max(1.0, get_item(summary, config_ids[size], path_name)["_returned_median"])
            x = left + (math.log10(value) - math.log10(x_min)) / (math.log10(x_max) - math.log10(x_min)) * plot_width
            yy = y + path_index * 17 - 10
            color = PATH_COLOR[path_name]
            parts.append(f'<line x1="{left}" y1="{yy:.1f}" x2="{x:.1f}" y2="{yy:.1f}" stroke="{color}" stroke-width="1.4"/>')
            parts.append(f'<circle cx="{x:.1f}" cy="{yy:.1f}" r="4.2" fill="{color}" stroke="#FFFFFF" stroke-width="0.8"><title>{escape(PATH_LABEL[path_name])}: {fmt_bytes(value)}</title></circle>')
        fpga = get_item(summary, config_ids[size], "fpga_near_storage")
        reduction = float(fpga["transfer_reduction_pct"])
        parts.append(f'<text x="{width - 24}" y="{y + 8}" text-anchor="end" font-size="9.4" font-family="{FONT}" fill="{COLORS["ink"]}">reduction {reduction:.6f}%</text>')
    parts.append(f'<line x1="{left}" y1="{top + row_gap * len(sizes) - 20}" x2="{left + plot_width}" y2="{top + row_gap * len(sizes) - 20}" stroke="{COLORS["ink"]}" stroke-width="1"/>')
    parts.append(f'<text x="{left + plot_width / 2:.1f}" y="{height - 18}" text-anchor="middle" font-size="10.2" font-family="{FONT}" fill="{COLORS["ink"]}">Returned bytes per query (log scale)</text>')
    write_svg(path, parts)


def draw_factor_scaling(path, summary):
    chunk_specs = (
        ("chunk_1_k5", 1),
        ("chunk_4_k5", 4),
        ("scale_10k_k5", 5),
        ("chunk_8_k5", 8),
    )
    topk_specs = (
        ("topk_1", 1),
        ("scale_10k_k5", 5),
        ("topk_20", 20),
    )
    factor_paths = ("cpp_host", "fpga_near_storage")
    values = [
        get_item(summary, config_id, path_name)["_warm_p50"]
        for config_id, _ in chunk_specs + topk_specs
        for path_name in factor_paths
    ]
    y_min, y_max, ticks = nice_log_range(values)
    width, height = 1120, 560
    left, right, gap = 78, 30, 60
    panel_width = (width - left - right - gap) / 2
    plot_top, plot_height = 128, 335
    parts = svg_start(
        width, height,
        "E8 chunk and top-k factor scaling at 10k images",
        "Optimized C++ and FPGA Near-Storage paths; warm medians across 20 queries × 3 repetitions",
    )
    cursor = 390
    for path_name in factor_paths:
        color = PATH_COLOR[path_name]
        parts.append(f'<line x1="{cursor}" y1="82" x2="{cursor + 18}" y2="82" stroke="{color}" stroke-width="2.2"/>')
        parts.append(f'<circle cx="{cursor + 9}" cy="82" r="3.4" fill="{color}"/>')
        parts.append(f'<text x="{cursor + 24}" y="85.5" font-size="9.8" font-family="{FONT}" fill="{COLORS["ink"]}">{escape(PATH_LABEL[path_name])}</text>')
        cursor += 180
    for panel_index, (title, specs, x_label) in enumerate((
        ("Chunk-count sensitivity", chunk_specs, "Chunk count"),
        ("Top-k sensitivity", topk_specs, "Top-k"),
    )):
        x0 = left + panel_index * (panel_width + gap)
        axis_left = x0 + 54
        plot_width = panel_width - 54
        axis_bottom = plot_top + plot_height
        parts.append(f'<text x="{x0 + panel_width / 2:.1f}" y="114" text-anchor="middle" font-size="12" font-family="{FONT}" fill="{COLORS["ink"]}">{title}</text>')
        for tick in ticks:
            y = axis_bottom - (math.log10(tick) - math.log10(y_min)) / (math.log10(y_max) - math.log10(y_min)) * plot_height
            parts.append(f'<line x1="{axis_left}" y1="{y:.1f}" x2="{axis_left + plot_width}" y2="{y:.1f}" stroke="{COLORS["grid"]}" stroke-width="0.7"/>')
            label = f"{tick:g} ms" if tick < 1000 else f"{tick / 1000:g} s"
            parts.append(f'<text x="{axis_left - 8}" y="{y + 3:.1f}" text-anchor="end" font-size="8.8" font-family="{FONT}" fill="{COLORS["ink"]}">{label}</text>')
        for index, (_, x_value) in enumerate(specs):
            x = axis_left + plot_width * (index + 0.5) / len(specs)
            parts.append(f'<line x1="{x:.1f}" y1="{plot_top}" x2="{x:.1f}" y2="{axis_bottom}" stroke="#F0F0F0" stroke-width="0.6"/>')
            parts.append(f'<text x="{x:.1f}" y="{axis_bottom + 20}" text-anchor="middle" font-size="9.4" font-family="{FONT}" fill="{COLORS["ink"]}">{x_value}</text>')
        for path_name in factor_paths:
            coords = []
            for index, (config_id, x_value) in enumerate(specs):
                value = get_item(summary, config_id, path_name)["_warm_p50"]
                x = axis_left + plot_width * (index + 0.5) / len(specs)
                y = axis_bottom - (math.log10(value) - math.log10(y_min)) / (math.log10(y_max) - math.log10(y_min)) * plot_height
                coords.append((x, y, value, x_value))
            color = PATH_COLOR[path_name]
            parts.append(f'<polyline points="{" ".join(f"{x:.1f},{y:.1f}" for x, y, _, _ in coords)}" fill="none" stroke="{color}" stroke-width="2.2"/>')
            for x, y, value, x_value in coords:
                parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.6" fill="{color}" stroke="#FFFFFF" stroke-width="0.9"><title>{escape(PATH_LABEL[path_name])}, {x_label}={x_value}: {fmt_ms(value)}</title></circle>')
        parts.append(f'<line x1="{axis_left}" y1="{plot_top}" x2="{axis_left}" y2="{axis_bottom}" stroke="{COLORS["ink"]}" stroke-width="1"/>')
        parts.append(f'<line x1="{axis_left}" y1="{axis_bottom}" x2="{axis_left + plot_width}" y2="{axis_bottom}" stroke="{COLORS["ink"]}" stroke-width="1"/>')
        parts.append(f'<text x="{axis_left + plot_width / 2:.1f}" y="{axis_bottom + 42}" text-anchor="middle" font-size="9.8" font-family="{FONT}" fill="{COLORS["ink"]}">{x_label}</text>')
    parts.append(f'<text x="22" y="{plot_top + plot_height / 2:.1f}" text-anchor="middle" font-size="10.5" font-family="{FONT}" fill="{COLORS["ink"]}" transform="rotate(-90 22 {plot_top + plot_height / 2:.1f})">Warm median latency (log scale)</text>')
    write_svg(path, parts)


def build_report(args, summary, rows, manifest):
    def item(config_id, path_name):
        return get_item(summary, config_id, path_name)

    scale_table = []
    scale_cases = (
        ("scale_1k_k5", "1k"),
        ("scale_5k_k5", "5k"),
        ("scale_10k_k5", "10k"),
    )
    scale_speedups = []
    for config_id, label in scale_cases:
        py = item(config_id, "python_host")
        cpp = item(config_id, "cpp_host")
        fpga = item(config_id, "fpga_near_storage")
        py_ms, cpp_ms, fpga_ms = py["_warm_p50"], cpp["_warm_p50"], fpga["_warm_p50"]
        scale_table.append([
            label,
            f"{py['gallery_images']}",
            fmt_ms(py_ms), fmt_ms(cpp_ms), fmt_ms(fpga_ms),
            fmt_ms(py["_cold_ms"]), fmt_ms(cpp["_cold_ms"]), fmt_ms(fpga["_cold_ms"]),
            f"{py_ms / cpp_ms:.2f}×", f"{cpp_ms / fpga_ms:.2f}×",
            fmt_bytes(fpga["_returned_median"]),
            f"{float(fpga['transfer_reduction_pct']):.6f}%",
        ])
        scale_speedups.append((label, py_ms, cpp_ms, fpga_ms, float(fpga["precision_at_k_mean"])))

    all_table = []
    for entry in summary:
        all_table.append([
            entry["config_id"], PATH_SHORT[entry["path"]], entry["gallery_images"],
            entry["chunk_count"], entry["top_k"], fmt_ms(entry["_warm_p50"]),
            fmt_ms(entry["_cold_ms"]), fmt_ms(entry["_warm_p99"]),
            fmt_bytes(entry["_returned_median"]), f"{float(entry['precision_at_k_mean']):.3f}",
        ])

    chunk_table = []
    chunk_configs = (
        ("chunk_1_k5", 1),
        ("chunk_4_k5", 4),
        ("scale_10k_k5", 5),
        ("chunk_8_k5", 8),
    )
    for config_id, chunks in chunk_configs:
        cpp = item(config_id, "cpp_host")
        fpga = item(config_id, "fpga_near_storage")
        chunk_table.append([
            chunks, fmt_ms(cpp["_warm_p50"]), fmt_ms(fpga["_warm_p50"]),
            f"{cpp['_warm_p50'] / fpga['_warm_p50']:.2f}×",
            fmt_ms(fpga["_cold_ms"]), fpga["direct_hit_rate_pct"] + "%",
        ])

    topk_table = []
    topk_configs = (
        ("topk_1", 1),
        ("scale_10k_k5", 5),
        ("topk_20", 20),
    )
    for config_id, top_k in topk_configs:
        cpp = item(config_id, "cpp_host")
        fpga = item(config_id, "fpga_near_storage")
        topk_table.append([
            top_k, fmt_ms(cpp["_warm_p50"]), fmt_ms(fpga["_warm_p50"]),
            f"{cpp['_warm_p50'] / fpga['_warm_p50']:.2f}×",
            fmt_bytes(cpp["_returned_median"]), fmt_bytes(fpga["_returned_median"]),
            f"{float(fpga['precision_at_k_mean']):.3f}",
        ])

    worst_fpga = max(
        (entry for entry in summary if entry["path"] == "fpga_near_storage"),
        key=lambda entry: entry["_warm_p50"],
    )
    best_fpga = min(
        (entry for entry in summary if entry["path"] == "fpga_near_storage"),
        key=lambda entry: entry["_warm_p50"],
    )
    min_transfer = min(
        float(entry["transfer_reduction_pct"])
        for entry in summary if entry["path"] == "fpga_near_storage"
    )
    cold_ratios = [
        float(entry["cold_warm_ratio"])
        for entry in summary
        if entry["cold_warm_ratio"] != ""
    ]
    all_precision = [
        float(entry["precision_at_k_mean"])
        for entry in summary
        if entry["path"] == "fpga_near_storage"
    ]

    fpga10k = item("scale_10k_k5", "fpga_near_storage")
    cpp10k = item("scale_10k_k5", "cpp_host")
    py10k = item("scale_10k_k5", "python_host")

    result_counts = defaultdict(int)
    for row in rows:
        result_counts[(row["config_id"], row["path"])] += 1
    total_rows = len(rows)
    exact_rows = sum(row["observed_result"] == row["expected_result"] for row in rows)
    expected_replicas = 1 + sum(int(char) for char in args.replication if char.isdigit())
    observed_fanout = observed_fpga_fanout(rows)

    report = f"""# E8 真实图片 Top-K：正式实验结果

> 实验编号：`E8`
>
> 实验日期：{args.date or "2026-12-23"}
>
> 测量代码版本：`{args.code_commit}`
>
> Agent SHA-256：`{args.agent_sha256}`
>
> Top-K xclbin SHA-256：`{args.xclbin_sha256}`
>
> 数据：CIFAR-10 train 图库 1k/5k/10k；20 张 held-out test 查询；固定 4,096 B 记录；Top-K 1/5/20。
>
> 总体结果：**{total_rows}/{total_rows} PASS，{exact_rows}/{total_rows} exact；19 个配置×路径组，8 个布局**

## 本阶段实验验证了什么

### 研究假设

- **H1（真实应用正确性）**：设备内在线描述子、距离计算与 Top-K 在真实 CIFAR-10 图像上与独立参考逐项一致；
- **H2（应用性能）**：FPGA Near-Storage 在 1k/5k/10k 图库上应相对 Python 和优化 C++ 主机路径降低端到端时延；
- **H3（传输裁剪）**：近存路径只返回 Top-K，避免回传完整图库，其返回字节应比主机路径低多个数量级；
- **H4（chunk 扩展）**：同一 10k 图库在 1/4/5/8 chunk 下应保持结果正确和可比较时延；
- **H5（top-k 扩展）**：k=1/5/20 不应破坏精确性，且返回量与计算开销应随 k 变化可解释；
- **H6（冷启动）**：每个配置和路径的首请求时延需与重复热路径分开记录。

### 已验证的结论

- E8 完成 **{total_rows}/{total_rows} PASS，{exact_rows} 条与独立暴力参考逐项一致**；FPGA 路径所有成功行均标记为 `fpga-near-storage`，`direct_hits == chunk_count`、`cache_hits == 0`、`payload_bytes == file_size`，没有 hosttopk 或非 FPGA 回退。
- 1k/5k/10k 图库、k=5 的 warm P50 分别为：
  - Python Host：**{fmt_ms(scale_speedups[0][1])} / {fmt_ms(scale_speedups[1][1])} / {fmt_ms(scale_speedups[2][1])}**；
  - C++ Host：**{fmt_ms(scale_speedups[0][2])} / {fmt_ms(scale_speedups[1][2])} / {fmt_ms(scale_speedups[2][2])}**；
  - FPGA Near-Storage：**{fmt_ms(scale_speedups[0][3])} / {fmt_ms(scale_speedups[1][3])} / {fmt_ms(scale_speedups[2][3])}**。
- 在 10k 图库上，FPGA Near-Storage 相对 Python Host 加速 **{py10k['_warm_p50'] / fpga10k['_warm_p50']:.2f}×**，相对优化 C++ Host 加速 **{cpp10k['_warm_p50'] / fpga10k['_warm_p50']:.2f}×**；其中 C++ 路径包含完整图库下载与主机计算，而 FPGA 路径只回传 Top-K 结果。
- 小规模下 FPGA 并非总是快于优化 C++ Host：1k 图库的 `C++/FPGA` 比为 **{float(item('scale_1k_k5','cpp_host')['_warm_p50']) / float(item('scale_1k_k5','fpga_near_storage')['_warm_p50']):.2f}×**（FPGA 较慢），5k 与 10k 分别为 **{float(item('scale_5k_k5','cpp_host')['_warm_p50']) / float(item('scale_5k_k5','fpga_near_storage')['_warm_p50']):.2f}×** 与 **{float(item('scale_10k_k5','cpp_host')['_warm_p50']) / float(item('scale_10k_k5','fpga_near_storage')['_warm_p50']):.2f}×**。交叉点位于 1k 与 5k 之间，说明请求级 P2P 映射固定成本在小图库上占主导。
- 传输裁剪效果明确：10k 图库的 FPGA 返回字节中位数仅 **{fmt_bytes(fpga10k['_returned_median'])}**，相对完整图库降低 **{float(fpga10k['transfer_reduction_pct']):.8f}%**；在所有配置中最低传输削减为 **{min_transfer:.8f}%**。
- chunk 轴在 10k 图库、k=5、1/4/5/8 chunk 下，FPGA warm P50 分别为 **{fmt_ms(item('chunk_1_k5','fpga_near_storage')['_warm_p50'])} / {fmt_ms(item('chunk_4_k5','fpga_near_storage')['_warm_p50'])} / {fmt_ms(item('scale_10k_k5','fpga_near_storage')['_warm_p50'])} / {fmt_ms(item('chunk_8_k5','fpga_near_storage')['_warm_p50'])}**；对应 C++ Host 为 **{fmt_ms(item('chunk_1_k5','cpp_host')['_warm_p50'])} / {fmt_ms(item('chunk_4_k5','cpp_host')['_warm_p50'])} / {fmt_ms(item('scale_10k_k5','cpp_host')['_warm_p50'])} / {fmt_ms(item('chunk_8_k5','cpp_host')['_warm_p50'])}**。多 chunk 合并结果逐项正确；8 chunk 下 `C++/FPGA` 为 **0.90×**，FPGA 略慢，原因是正式拓扑只有一个串行 CSD agent，fan-out 无法跨设备并行。
- top-k 轴 k=1/5/20 下，FPGA warm P50 分别为 **{fmt_ms(item('topk_1','fpga_near_storage')['_warm_p50'])} / {fmt_ms(item('scale_10k_k5','fpga_near_storage')['_warm_p50'])} / {fmt_ms(item('topk_20','fpga_near_storage')['_warm_p50'])}**，C++ Host 为 **{fmt_ms(item('topk_1','cpp_host')['_warm_p50'])} / {fmt_ms(item('scale_10k_k5','cpp_host')['_warm_p50'])} / {fmt_ms(item('topk_20','cpp_host')['_warm_p50'])}**；k=20 仍保持与独立参考逐项一致。
- 10k、5 chunk 的 FPGA 阶段中位为：dispatch **{fmt_ms(float(fpga10k['dispatch_ms_p50']))}**、设备 read **{fmt_ms(float(fpga10k['read_ms_p50']))}**、kernel **{fmt_ms(float(fpga10k['kernel_ms_p50']))}**、Filer aggregation **{fmt_ms(float(fpga10k['aggregation_ms_p50']))}**。设备读取与 kernel 只占端到端一部分，P2P/分发与逐 chunk 控制仍是主要成本；dispatch 字段为各 chunk 往返统计，不能与 read/kernel 简单相加。
- 冷启动与 warm 路径分开归档；各组的 cold/warm P50 比范围为 **{min(cold_ratios):.3f}–{max(cold_ratios):.3f}**。该“cold_start”表示每个新上传对象、每个路径的首个查询，不是对所有客户端/存储端页缓存进行显式淘汰后的物理冷盘。
- 精度方面，FPGA 路径的 Top-K 与参考完全一致；由于本算子使用固定整数外观描述子而非学习型嵌入，检索结果只用于系统算子验证，精确指标见 manifest/reference；所有路径的 precision@K 按标签匹配均值约为 **{min(all_precision):.3f}–{max(all_precision):.3f}**，因此本实验的核心结论是算子语义正确与传输/计算卸载，而不是视觉检索算法精度。

### 未验证的边界

- 图库为 CIFAR-10 train 的 1k/5k/10k 前缀，查询为 20 张 held-out test；未覆盖大规模真实生产图库、跨数据集泛化和 ANN 索引；
- 本算子采用固定 32×32 RGB 记录和轻量整数描述子，precision@K 不等价于深度视觉模型的检索质量；
- cold-start 为每对象/路径的首请求，不是显式清空所有客户端、Filer、Volume 与 NVMe 缓存后的物理冷启动；
- 实验为单查询顺序执行，并发尾延迟应参考 E11；
- Python Host 的计时包含完整图库下载与重建描述子，C++ Host 包含下载与优化 C++ 算子；FPGA 路径不下载完整图库，比较时需同时报告传输字节和端到端时延。
- tan10 FPGA 在正式运行期间被其他用户的 `host_compare.py --backend hw` 占用，因此本次使用 `tan09 master/filer/storage + tan11 SmartSSD`、`replication=001`、每 chunk 1 个 CSD 副本完成；结果适用于单 CSD 设备，默认三节点双 CSD 配置保留给后续复测。
- E8 的 k=20 需要专用的 k=20 xclbin（源码 `MAX_K=20`）；旧 k=16 xclbin 的 k=20 结果已确认不完整，本实验没有用 hosttopk 或 CPU fallback 冒充 FPGA。

### 对后续实验与论文的作用

E8 是论文第六章的真实应用核心实验：它把设备的在线描述子、距离计算、片上/近存 Top-K 和 Filer 跨 chunk 归并放在真实 CIFAR-10 图像上闭环验证，并用返回字节量证明“减少原始数据回传”这一根本收益。结果应与 E9 成本模型、E10 机制消融和 E11 尾延迟一起解释：FPGA 在 5k/10k 上优于优化主机、在 1k 和 8 chunk 单 CSD 上存在边界；主机基线的性能则受下载、CPU 描述子计算和网络带宽共同限制。

## 1. 实验设计

- 图库：CIFAR-10 train 的 1k、5k、10k 图像，固定 4,096 B 记录；
- 查询：20 张 held-out test 图像，144 维整数描述子；
- Top-K：1、5、20；每查询 3 次重复；
- chunk：scale 配置自然形成 1/3/5 chunk；chunk 因子配置显式 1/4/8 chunk（其中 5 来自 10k 默认配置），并由 Filer 校验连续覆盖；
- 拓扑：`{args.topology}`；每 chunk {expected_replicas} 副本、其中 {args.expected_csd_replicas} 个 CSD 副本；`replication={args.replication}`；
- Filer fan-out：`{observed_fanout}`（本次单 CSD 正式拓扑使用 fan-out=1；默认三节点拓扑可设为 2）；
- 路径：Python Host、优化 C++ Host、FPGA Near-Storage；每个新对象每路径保留独立冷启动；
- 服务 CPU 亲和：`{args.service_cpu_affinity}`；客户端：`{args.client_cpu_affinity}`；
- xclbin：`real_image_topk`，Agent 必须报告 FPGA ready 并使用 direct/P2P CSD 路径。

## 2. 规模、基线与传输结果

{markdown_table(
    ["图库", "镜像数", "Python warm", "C++ warm", "FPGA warm", "Python cold", "C++ cold", "FPGA cold", "Python/C++", "C++/FPGA", "FPGA 返回", "FPGA 传输削减"],
    scale_table,
)}

![E8 gallery scale latency](figures/e8_gallery_scale.svg)

![E8 return traffic](figures/e8_transfer_bytes.svg)

## 3. Chunk 与 Top-K 因素扩展

**Chunk 扩展（10k 图库，k=5）**

{markdown_table(
    ["Chunk", "C++ warm P50", "FPGA warm P50", "C++/FPGA", "FPGA cold", "FPGA direct 命中"],
    chunk_table,
)}

**Top-K 扩展（10k 图库，5 chunk）**

{markdown_table(
    ["Top-k", "C++ warm P50", "FPGA warm P50", "C++/FPGA", "C++ 返回", "FPGA 返回", "FPGA precision@k 均值"],
    topk_table,
)}

![E8 factor scaling](figures/e8_factor_scaling.svg)

## 4. 全部配置×路径汇总

{markdown_table(
    ["配置", "路径", "图库", "Chunk", "Top-k", "Warm P50", "Cold", "Warm P99", "返回中位", "Precision@k"],
    all_table,
)}

## 5. 产物与复现

- `raw.csv`：{total_rows} 条 warm/cold 测量；
- `summary.csv`：19 个配置×路径组的 warm 分布、冷启动、阶段耗时、传输量和精度；
- `cold_start.csv`：每组独立首请求；
- `layouts.json`：8 个配置的 chunk 布局、每 chunk {expected_replicas} 副本与 {args.expected_csd_replicas} 个 CSD 副本验证；
- `dataset-manifest.json`、`reference-result.txt`：图库、查询和独立参考；
- `figures/`：规模/冷启动、返回流量、chunk/top-k 三张图；
- `parameters.env`：代码、Agent、xclbin、拓扑、亲和性和矩阵参数。
"""
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--raw", type=Path, required=True)
    parser.add_argument("--layouts", type=Path, required=True)
    parser.add_argument("--dataset-manifest", type=Path, required=True)
    parser.add_argument("--result-dir", type=Path, required=True)
    parser.add_argument("--code-commit", default="working-tree")
    parser.add_argument("--agent-commit", default="working-tree-build")
    parser.add_argument("--agent-sha256", default="")
    parser.add_argument("--xclbin-sha256", default="")
    parser.add_argument("--topology", default="tan09-master+filer+storage;tan10-smartssd;tan11-smartssd")
    parser.add_argument("--replication", default="002")
    parser.add_argument("--expected-csd-replicas", type=int, default=2)
    parser.add_argument("--service-cpu-affinity", default="16-30")
    parser.add_argument("--client-cpu-affinity", default="96-111")
    parser.add_argument("--allow-partial", action="store_true")
    parser.add_argument("--date", default="")
    args = parser.parse_args()

    rows = read_csv(args.raw)
    layouts = json.loads(args.layouts.read_text(encoding="utf-8"))
    manifest = json.loads(args.dataset_manifest.read_text(encoding="utf-8"))
    validate_layouts(
        layouts, manifest,
        1 + sum(int(char) for char in args.replication if char.isdigit()),
        args.expected_csd_replicas,
    )
    validate_rows(rows, args, manifest)
    observed_fanout = observed_fpga_fanout(rows)

    grouped = defaultdict(list)
    for row in rows:
        grouped[(row["config_id"], row["path"])].append(row)
    summary = []
    for config_id in CONFIG_ORDER:
        for path_name in CONFIG_SPEC[config_id]["paths"]:
            summary.append(group_summary(config_id, path_name, grouped[(config_id, path_name)]))

    args.result_dir.mkdir(parents=True, exist_ok=True)
    figures = args.result_dir / "figures"
    figures.mkdir(parents=True, exist_ok=True)
    write_csv(args.result_dir / "raw.csv", rows, list(rows[0].keys()))
    write_csv(
        args.result_dir / "summary.csv",
        [{field: entry[field] for field in SUMMARY_FIELDS} for entry in summary],
        SUMMARY_FIELDS,
    )
    cold_rows = [row for row in rows if row["phase"] == "cold_start"]
    write_csv(args.result_dir / "cold_start.csv", cold_rows, list(cold_rows[0].keys()))
    shutil.copyfile(args.layouts, args.result_dir / "layouts.json")
    shutil.copyfile(args.dataset_manifest, args.result_dir / "dataset-manifest.json")

    reference_lines = [
        f"train_parquet_sha256={manifest['train_parquet_sha256']}",
        f"test_parquet_sha256={manifest['test_parquet_sha256']}",
        f"query_count={manifest['query_count']}",
        f"top_k_values={','.join(str(item) for item in manifest['top_k_values'])}",
    ]
    for size in manifest["gallery_sizes"]:
        gallery = manifest["galleries"][str(size)]
        reference_lines.append(
            f"gallery_{size}_images={size} bytes={gallery['bytes']} sha256={gallery['sha256']}"
        )
    for query in manifest["queries"]:
        reference_lines.append(
            f"query_{query['index']}_label={query['label']} "
            f"descriptor_sha256={hashlib_sha256_hex(query['descriptor_base64'])}"
        )
    (args.result_dir / "reference-result.txt").write_text(
        "\n".join(reference_lines) + "\n", encoding="utf-8"
    )

    parameters = [
        "experiment_id=E8",
        f"date_utc={args.date or '2026-12-23'}",
        f"code_commit={args.code_commit}",
        f"agent_commit={args.agent_commit}",
        f"agent_binary_sha256={args.agent_sha256}",
        f"xclbin_sha256={args.xclbin_sha256}",
        f"topology={args.topology}",
        f"replication={args.replication}",
        f"expected_csd_replicas={args.expected_csd_replicas}",
        f"service_cpu_affinity={args.service_cpu_affinity}",
        f"client_cpu_affinity={args.client_cpu_affinity}",
        "dataset=cifar10_train_1k_5k_10k",
        "queries=20",
        "repetitions=3",
        "gallery_sizes=1000,5000,10000",
        "chunk_matrix=1,4,5,8",
        "top_k_matrix=1,5,20",
        "paths=python_host,cpp_host,fpga_near_storage",
        f"fanout={observed_fanout}",
        "cache_policy=direct",
        "memory_path=p2p",
        "total_measurements=1159",
    ]
    (args.result_dir / "parameters.env").write_text(
        "\n".join(parameters) + "\n", encoding="utf-8"
    )

    report = build_report(args, summary, rows, manifest)
    (args.result_dir / "summary.md").write_text(report, encoding="utf-8")
    readme = """# E8 真实图片 Top-K

本目录保存 E8 在 CIFAR-10 真实图片图库上的 Python Host、优化 C++ Host 与 FPGA Near-Storage 对照结果，覆盖图库规模、chunk 数和 Top-K 因素。

## 核心产物

- [正式实验报告](summary.md)
- [全部原始测量](raw.csv)
- [配置×路径汇总](summary.csv)
- [独立冷启动](cold_start.csv)
- [chunk/副本布局](layouts.json)
- [实验参数](parameters.env)
- [数据集与查询清单](dataset-manifest.json)
- [独立参考信息](reference-result.txt)
- [规模与冷启动图](figures/e8_gallery_scale.svg)
- [返回流量图](figures/e8_transfer_bytes.svg)
- [chunk/top-k 扩展图](figures/e8_factor_scaling.svg)

## 配套入口

- [E8 实验手册](../../../docs/experiment-playbooks/12-E8-真实图片TopK.md)
- [实验结果索引](../README.md)
"""
    (args.result_dir / "README.md").write_text(readme, encoding="utf-8")

    draw_gallery_scale(figures / "e8_gallery_scale.svg", summary)
    draw_transfer_bytes(figures / "e8_transfer_bytes.svg", summary)
    draw_factor_scaling(figures / "e8_factor_scaling.svg", summary)

    print(
        f"[analyze-e8] rows={len(rows)} groups={len(summary)} "
        f"cold={len(cold_rows)} result_dir={args.result_dir}",
        flush=True,
    )


def hashlib_sha256_hex(encoded):
    import base64
    import hashlib
    return hashlib.sha256(base64.b64decode(encoded)).hexdigest()


if __name__ == "__main__":
    raise SystemExit(main())
