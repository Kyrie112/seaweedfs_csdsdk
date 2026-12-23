#!/usr/bin/env python3
"""Formalize the exploratory Server CPU/upload-bandwidth data as M5 supplement."""

import csv
import hashlib
import json
import math
import shutil
import statistics
from collections import defaultdict
from pathlib import Path
from xml.sax.saxutils import escape

from paper_figure_style import apply_paper_style


FONT = "DejaVu Sans, sans-serif"
ROOT = Path(__file__).resolve().parents[2]
SOURCE_DIR = ROOT / "csd-experiments" / "results"
RESULT_DIR = SOURCE_DIR / "m5-server-resources"
FIG_DIR = RESULT_DIR / "figures"
COLORS = {
    "ink": "#222222",
    "muted": "#555555",
    "grid": "#D8D8D8",
    "host": "#AA3377",
    "offload": "#228833",
    "ok": "#228833",
    "fail": "#CC6677",
}
BW_ORDER = ("unlim", "6M", "3M", "1M")
BW_LABEL = {"unlim": "Unlimited", "6M": "6 MiB/s", "3M": "3 MiB/s", "1M": "1 MiB/s"}
TABLE_BW_ORDER = ("unlim", "50M", "20M", "10M")
CPU_ORDER = ("none", "2c", "1c")
CPU_LABEL = {"none": "32 cores", "2c": "2 cores", "1c": "1 core"}
QUOTA_ORDER = ("3200", "200", "100")
QUOTA_LABEL = {"3200": "32 cores", "200": "2 cores", "100": "1 core"}
CONCURRENCY_ORDER = ("1", "2", "4")


def read_csv(path):
    with Path(path).open(newline="", encoding="utf-8") as source:
        return list(csv.DictReader(source))


def write_csv(path, rows, fields):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=fields, lineterminator="\n")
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


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def copy_sources():
    mapping = {
        "results_server.csv": "raw-server-grid.csv",
        "confirm_server_host_2c_1M.csv": "raw-confirm-host-2c-1M.csv",
        "confirm_server_offload_2c_1M.csv": "raw-confirm-offload-2c-1M.csv",
        "results_server_cpu_quota.csv": "raw-cpu-quota-concurrency.csv",
        "results_server_table.csv": "raw-cpu-bandwidth-table.csv",
    }
    manifest = []
    for source_name, target_name in mapping.items():
        source = SOURCE_DIR / source_name
        target = RESULT_DIR / target_name
        shutil.copyfile(source, target)
        manifest.append(
            {
                "source": source_name,
                "archived_copy": target_name,
                "rows": len(read_csv(source)),
                "sha256": sha256_file(source),
            }
        )
    return manifest


def summarize_grid(rows):
    grouped = defaultdict(list)
    for row in rows:
        grouped[(row["mode"], row["cpu"], row["bw"])].append(row)
    output = []
    for mode in ("host", "offload"):
        for cpu in CPU_ORDER:
            for bw in BW_ORDER:
                group = grouped[(mode, cpu, bw)]
                values = [
                    number(row["t_total"] if mode == "host" else row["t_off"])
                    for row in group
                ]
                values = [value for value in values if value is not None]
                mean = statistics.mean(values) if values else None
                output.append(
                    {
                        "mode": mode,
                        "cpu": cpu,
                        "bandwidth": bw,
                        "repetitions": len(group),
                        "successes": sum(row["ok"] == "1" for row in group),
                        "median_s": f"{statistics.median(values):.4f}" if values else "",
                        "mean_s": f"{mean:.4f}" if mean is not None else "",
                        "std_s": f"{statistics.pstdev(values):.4f}" if len(values) > 1 else "",
                        "cv_pct": f"{100 * statistics.pstdev(values) / mean:.4f}" if len(values) > 1 and mean else "",
                    }
                )
    return output


def summarize_confirm(grid_rows):
    host = [
        row for row in grid_rows if row["mode"] == "host" and row["cpu"] == "2c" and row["bw"] == "1M"
    ]
    offload = [
        row for row in grid_rows if row["mode"] == "offload" and row["cpu"] == "2c" and row["bw"] == "1M"
    ]
    host += read_csv(SOURCE_DIR / "confirm_server_host_2c_1M.csv")
    offload += read_csv(SOURCE_DIR / "confirm_server_offload_2c_1M.csv")
    host_times = [number(row["t_total"]) for row in host if number(row["t_total"]) is not None]
    off_times = [number(row["t_off"]) for row in offload if number(row["t_off"]) is not None]
    host_median = statistics.median(host_times)
    off_median = statistics.median(off_times)
    return {
        "host_n": len(host_times),
        "host_mean_s": statistics.mean(host_times),
        "host_median_s": host_median,
        "host_std_s": statistics.stdev(host_times),
        "host_cv_pct": 100 * statistics.stdev(host_times) / statistics.mean(host_times),
        "offload_n": len(off_times),
        "offload_mean_s": statistics.mean(off_times),
        "offload_median_s": off_median,
        "offload_std_s": statistics.stdev(off_times),
        "offload_cv_pct": 100 * statistics.stdev(off_times) / statistics.mean(off_times),
        "speedup_median": host_median / off_median,
    }


def summarize_cpu_quota(rows):
    grouped = defaultdict(list)
    for row in rows:
        grouped[(row["pct"], row["N"])].append(row)
    output = []
    for pct in QUOTA_ORDER:
        for concurrency in CONCURRENCY_ORDER:
            group = grouped[(pct, concurrency)]
            requests = sum(int(row["N"]) for row in group)
            successes = sum(int(row["ok_count"]) for row in group)
            walls = [number(row["wall_s"]) for row in group if number(row["wall_s"]) is not None]
            output.append(
                {
                    "cpu_quota_pct": pct,
                    "cpu_label": QUOTA_LABEL[pct],
                    "concurrency": concurrency,
                    "repetitions": len(group),
                    "requests_total": requests,
                    "successes": successes,
                    "success_rate_pct": f"{100.0 * successes / requests:.4f}" if requests else "0.0000",
                    "wall_p50_s": f"{statistics.median(walls):.4f}" if walls else "",
                    "wall_max_s": f"{max(walls):.4f}" if walls else "",
                }
            )
    return output


def summarize_table(rows):
    grouped = defaultdict(list)
    for row in rows:
        grouped[(row["row"], row["col"])].append(row)
    output = []
    row_order = ("unlim", "2c", "1c", "1c_burn")
    row_labels = {"unlim": "32 cores", "2c": "2 cores", "1c": "1 core", "1c_burn": "1 core + 32 burners"}
    for cpu in row_order:
        for bw in TABLE_BW_ORDER:
            group = grouped[(cpu, bw)]
            successes = sum(row["ok"] == "1" for row in group)
            good_times = [number(row["offload_s"]) for row in group if row["ok"] == "1"]
            good_times = [value for value in good_times if value is not None]
            output.append(
                {
                    "cpu_tier": cpu,
                    "cpu_label": row_labels[cpu],
                    "bandwidth": bw,
                    "attempts": len(group),
                    "successes": successes,
                    "failures": len(group) - successes,
                    "median_success_s": f"{statistics.median(good_times):.4f}" if good_times else "",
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


def draw_bandwidth_plot(path, grid_summary):
    width, height = 920, 520
    left, right, top, bottom = 90, 55, 105, 80
    plot_w = width - left - right
    plot_h = height - top - bottom
    values = {}
    for mode in ("host", "offload"):
        rows = [row for row in grid_summary if row["mode"] == mode and row["cpu"] == "2c"]
        values[mode] = [number(row["median_s"]) or 0 for row in rows]
    y_max = 200.0
    parts = svg_start(
        width,
        height,
        "Server upload-bandwidth sensitivity (2 cores)",
        "176 MiB sum workload; points are medians of three repetitions",
    )
    legend = (("host", "Host download + compute", COLORS["host"]), ("offload", "Server CPU offload", COLORS["offload"]))
    cursor = left + 120
    for key, label, color in legend:
        parts.append(f'<line x1="{cursor}" y1="74" x2="{cursor + 28}" y2="74" stroke="{color}" stroke-width="2.5"/>')
        parts.append(f'<circle cx="{cursor + 14}" cy="74" r="4" fill="{color}"/>')
        parts.append(
            f'<text x="{cursor + 35}" y="78" font-size="10.5" font-family="{FONT}" fill="{COLORS["ink"]}">{escape(label)}</text>'
        )
        cursor += 260
    for tick in range(5):
        value = tick * 50
        y = height - bottom - plot_h * value / y_max
        parts.append(f'<line x1="{left}" y1="{y:.1f}" x2="{width - right}" y2="{y:.1f}" stroke="{COLORS["grid"]}" stroke-width="1"/>')
        parts.append(f'<text x="{left - 12}" y="{y + 4:.1f}" text-anchor="end" font-size="10" font-family="{FONT}" fill="{COLORS["muted"]}">{value}</text>')
    parts.append(
        f'<text x="24" y="{top + plot_h / 2:.1f}" transform="rotate(-90 24 {top + plot_h / 2:.1f})" text-anchor="middle" font-size="12" font-family="{FONT}" fill="{COLORS["ink"]}">End-to-end delay (s)</text>'
    )
    x_positions = []
    for index, bw in enumerate(BW_ORDER):
        x = left + plot_w * index / (len(BW_ORDER) - 1)
        x_positions.append(x)
        parts.append(f'<text x="{x:.1f}" y="{height - bottom + 24}" text-anchor="middle" font-size="10.5" font-family="{FONT}" fill="{COLORS["ink"]}">{escape(BW_LABEL[bw])}</text>')
    parts.append(
        f'<text x="{left + plot_w / 2:.1f}" y="{height - 18}" text-anchor="middle" font-size="12" font-family="{FONT}" fill="{COLORS["ink"]}">Filer upload limit</text>'
    )
    for mode, color in (("host", COLORS["host"]), ("offload", COLORS["offload"])):
        points = []
        for x, value in zip(x_positions, values[mode]):
            y = height - bottom - plot_h * value / y_max
            points.append((x, y, value))
        path_data = " ".join(
            f"{'M' if idx == 0 else 'L'} {x:.1f} {y:.1f}"
            for idx, (x, y, _) in enumerate(points)
        )
        parts.append(f'<path d="{path_data}" fill="none" stroke="{color}" stroke-width="2.6"/>')
        for x, y, value in points:
            parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4.2" fill="{color}"/>')
            parts.append(
                f'<text x="{x:.1f}" y="{y - 10:.1f}" text-anchor="middle" font-size="9.5" font-family="{FONT}" fill="{COLORS["ink"]}">{value:.1f}</text>'
            )
    write_svg(path, parts)


def draw_quota_heatmap(path, quota_summary):
    width, height = 920, 510
    left, top = 180, 110
    cell_w, cell_h = 205, 98
    parts = svg_start(
        width,
        height,
        "Server CPU quota and concurrent offload availability",
        "Each cell reports successful requests / total requests and median wall time",
    )
    for col, concurrency in enumerate(CONCURRENCY_ORDER):
        x = left + col * cell_w + cell_w / 2
        parts.append(f'<text x="{x:.1f}" y="{top - 20}" text-anchor="middle" font-size="11.5" font-family="{FONT}" fill="{COLORS["ink"]}">Concurrency {concurrency}</text>')
    lookup = {(row["cpu_quota_pct"], row["concurrency"]): row for row in quota_summary}
    for row_index, pct in enumerate(QUOTA_ORDER):
        y = top + row_index * cell_h
        parts.append(
            f'<text x="{left - 18}" y="{y + cell_h / 2 + 4:.1f}" text-anchor="end" font-size="11.5" font-family="{FONT}" fill="{COLORS["ink"]}">{QUOTA_LABEL[pct]}</text>'
        )
        for col, concurrency in enumerate(CONCURRENCY_ORDER):
            item = lookup[(pct, concurrency)]
            rate = number(item["success_rate_pct"]) or 0
            color = COLORS["ok"] if rate == 100 else COLORS["fail"]
            x = left + col * cell_w
            parts.append(f'<rect x="{x + 4}" y="{y + 4}" width="{cell_w - 8}" height="{cell_h - 8}" fill="{color}"/>')
            label = f"{item['successes']}/{item['requests_total']} requests"
            if rate == 100 and item["wall_p50_s"]:
                wall = f"P50 {float(item['wall_p50_s']):.1f} s"
            elif item["wall_p50_s"]:
                wall = f"failure P50 {float(item['wall_p50_s']):.1f} s"
            else:
                wall = "no successful run"
            parts.append(
                f'<text x="{x + cell_w / 2:.1f}" y="{y + 45:.1f}" text-anchor="middle" font-size="12" font-family="{FONT}" fill="#FFFFFF">{escape(label)}</text>'
            )
            parts.append(
                f'<text x="{x + cell_w / 2:.1f}" y="{y + 66:.1f}" text-anchor="middle" font-size="10.5" font-family="{FONT}" fill="#FFFFFF">{escape(wall)}</text>'
            )
    parts.append(
        f'<text x="{left + 1.5 * cell_w:.1f}" y="{height - 38}" text-anchor="middle" font-size="10.5" font-family="{FONT}" fill="{COLORS["muted"]}">Green: 100% success; red: failed concurrent offload</text>'
    )
    write_svg(path, parts)


def build_report(grid_summary, confirm, quota_summary, table_summary, manifest):
    host_1m = next(item for item in grid_summary if item["mode"] == "host" and item["cpu"] == "2c" and item["bandwidth"] == "1M")
    off_1m = next(item for item in grid_summary if item["mode"] == "offload" and item["cpu"] == "2c" and item["bandwidth"] == "1M")
    grid_lines = []
    for cpu in CPU_ORDER:
        host = [next(item for item in grid_summary if item["mode"] == "host" and item["cpu"] == cpu and item["bandwidth"] == bw) for bw in BW_ORDER]
        off = [next(item for item in grid_summary if item["mode"] == "offload" and item["cpu"] == cpu and item["bandwidth"] == bw) for bw in BW_ORDER]
        grid_lines.append(
            "| "
            + CPU_LABEL[cpu]
            + " | "
            + " | ".join(
                f"{float(h['median_s']):.1f} / {float(o['median_s']):.1f}"
                for h, o in zip(host, off)
            )
            + " |"
        )
    quota_lines = []
    for row in quota_summary:
        quota_lines.append(
            [
                row["cpu_label"],
                row["concurrency"],
                f"{row['successes']}/{row['requests_total']}",
                f"{float(row['success_rate_pct']):.1f}%",
                (
                    f"{float(row['wall_p50_s']):.2f} s"
                    if row["wall_p50_s"] and float(row["success_rate_pct"]) == 100
                    else f"失败于 {float(row['wall_p50_s']):.2f} s"
                    if row["wall_p50_s"]
                    else "—"
                ),
            ]
        )
    table_matrix = []
    row_order = ("unlim", "2c", "1c", "1c_burn")
    labels = {"unlim": "32 cores", "2c": "2 cores", "1c": "1 core", "1c_burn": "1 core + burn"}
    for cpu in row_order:
        cells = []
        for bw in TABLE_BW_ORDER:
            item = next(row for row in table_summary if row["cpu_tier"] == cpu and row["bandwidth"] == bw)
            cells.append(
                f"{float(item['median_success_s']):.1f} s"
                if item["successes"] == item["attempts"]
                else f"FAIL {item['successes']}/{item['attempts']}"
            )
        table_matrix.append("| " + labels[cpu] + " | " + " | ".join(cells) + " |")
    source_rows = "\n".join(
        f"- `{item['source']}` -> `{item['archived_copy']}` ({item['rows']} rows, SHA-256 `{item['sha256'][:12]}…`)"
        for item in manifest
    )
    return f"""# M5 Server CPU 与上传带宽资源补充实验

> 实验定位：Motivation 阶段补充实验（正式归档既有原始数据）
>
> 数据：`big_numbers.txt`，176 MiB、36,000,000 个整数；正确和 `179986461084`
>
> 算子：Volume 端 `sum.sh` / `rawsum64`，用于分析“计算仅下沉到 Server CPU”的资源边界
>
> 说明：本实验是 Motivation 的历史补充证据，不替代 M1–M4 与 E8 的真实图片 Top-K 主实验。

## 本阶段实验验证了什么

### 已验证的结论

- 在 2 Core 服务端配置、1 MiB/s 上传限速下，8 次确认实验的 Host 路径中位时延为 **{confirm['host_median_s']:.3f} s**，Server CPU offload 为 **{confirm['offload_median_s']:.3f} s**，中位加速比 **{confirm['speedup_median']:.2f}×**；
- Host 路径随 Server 上传带宽下降线性恶化；offload 只回传约 10 B 结果，上传带宽变化几乎不影响其时延；
- 服务端 CPU 配额与并发实验显示：32 Core 下并发 1/2/4 全部成功；2 Core 下并发达到 4 失败；1 Core 下并发 2 即失败；
- 校正后的 `tc tbf + CPUQuota` 矩阵中，无争抢的 32/2/1 Core 各带宽档均成功；1 Core + 32 Burner 的所有带宽档均失败，证明计算停留在 Server CPU 时会形成新的资源瓶颈。

### 未验证的边界

- 本补充实验使用求和脚本和 176 MiB 文本数据，不是图像 Top-K；它只支撑 Motivation 的资源瓶颈链，不用于替代应用实验；
- 网格带宽控制来自 Filer 下载限速；校正表格来自 Filer `tc tbf` 出口限速，两者控制点不同，须在论文中分开说明；
- 失败格保留“被 killed / context canceled”等原因，不把失败时间当作有效性能样本；
- CPU 配额 × 并发实验采用 systemd `CPUQuota`，早期 `taskset` 不能可靠约束 Go 多线程 volume，因此后者只作为方法演进记录；
- 实验每格以 3 次重复为主（1 Core+Burn 为 2 次），用于识别确定性的资源边界，不做低概率尾部分布估计。

### 对论文的作用

该补充实验补上了 Motivation 中“Server 上传带宽”和“Server CPU 争抢”的量化证据，与 M2（客户端下行带宽）和 M3（真实图片 Server CPU 竞争）形成区分：**只下沉到 Server CPU 能减少原始数据回传，但不会消除 Server CPU 作为新瓶颈；这正是进一步引入 CSD 设备执行计算的必要性。**

## 1. Host 与 Server CPU Offload 的带宽敏感性

下表每格为 `Host / Offload` 中位时延（秒），顺序为无限制、6、3、1 MiB/s。

| Server CPU | 无限制 | 6 MiB/s | 3 MiB/s | 1 MiB/s |
| --- | ---: | ---: | ---: | ---: |
{chr(10).join(grid_lines)}

![M5 server bandwidth sensitivity](figures/m5_server_bandwidth_latency.svg)

## 2. CPU 配额与并发 Offload 可用性

| CPU 配额 | 并发 | 成功请求 | 成功率 | 墙钟 P50 |
| --- | ---: | ---: | ---: | ---: |
{chr(10).join('| ' + ' | '.join(map(str, row)) + ' |' for row in quota_lines)}

失败行的“失败于”时间是错误返回或取消发生的墙钟时间，不是成功计算时延。

![M5 server CPU quota heatmap](figures/m5_server_quota_heatmap.svg)

## 3. CPU × 上传带宽校正确认矩阵

| Server CPU | 无限制 | 50 Mbps | 20 Mbps | 10 Mbps |
| --- | ---: | ---: | ---: | ---: |
{chr(10).join(table_matrix)}

表中 `FAIL 0/2` 表示两次请求均未返回正确结果；故障被保留为显式边界，不计算虚假的成功时延。

## 4. 产物与复算

结果目录：

```text
csd-experiments/results/m5-server-resources/
├── README.md
├── raw-server-grid.csv
├── raw-confirm-host-2c-1M.csv
├── raw-confirm-offload-2c-1M.csv
├── raw-cpu-quota-concurrency.csv
├── raw-cpu-bandwidth-table.csv
├── summary.csv
├── cpu_quota_summary.csv
├── table_summary.csv
├── parameters.env
├── source_manifest.json
├── summary.md
└── figures/
    ├── m5_server_bandwidth_latency.svg
    └── m5_server_quota_heatmap.svg
```

原始来源文件：

{source_rows}

对应分析脚本：

```text
csd-experiments/scripts/analyze_m5_server_resources.py
```
"""


def main():
    RESULT_DIR.mkdir(parents=True, exist_ok=True)
    FIG_DIR.mkdir(parents=True, exist_ok=True)
    manifest = copy_sources()
    grid_rows = read_csv(SOURCE_DIR / "results_server.csv")
    quota_rows = read_csv(SOURCE_DIR / "results_server_cpu_quota.csv")
    table_rows = read_csv(SOURCE_DIR / "results_server_table.csv")
    grid_summary = summarize_grid(grid_rows)
    confirm = summarize_confirm(grid_rows)
    quota_summary = summarize_cpu_quota(quota_rows)
    table_summary = summarize_table(table_rows)
    write_csv(
        RESULT_DIR / "summary.csv",
        grid_summary,
        ["mode", "cpu", "bandwidth", "repetitions", "successes", "median_s", "mean_s", "std_s", "cv_pct"],
    )
    write_csv(
        RESULT_DIR / "cpu_quota_summary.csv",
        quota_summary,
        ["cpu_quota_pct", "cpu_label", "concurrency", "repetitions", "requests_total", "successes", "success_rate_pct", "wall_p50_s", "wall_max_s"],
    )
    write_csv(
        RESULT_DIR / "table_summary.csv",
        table_summary,
        ["cpu_tier", "cpu_label", "bandwidth", "attempts", "successes", "failures", "median_success_s"],
    )
    (RESULT_DIR / "source_manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )
    (RESULT_DIR / "parameters.env").write_text(
        "\n".join(
            [
                "experiment_id=M5-server-resources",
                "date_utc=2026-12-23",
                "classification=formal_archival_of_exploratory_motivation_data",
                "dataset=big_numbers_176MiB",
                "record_count=36000000",
                "expected_sum=179986461084",
                "operator=rawsum64_sum_sh",
                "cpu_levels=unlimited,2core,1core,1core+burn",
                "bandwidth_levels=unlimited,50Mbps,20Mbps,10Mbps",
                "main_grid_repetitions=3",
                "confirmation_repetitions=8",
                "cpu_quota_concurrencies=1,2,4",
                "topology=tan09-master+filer;tan10-volume;tan11-volume",
                "note=supplement_to_image_topk_main_experiments",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (RESULT_DIR / "summary.md").write_text(
        build_report(grid_summary, confirm, quota_summary, table_summary, manifest),
        encoding="utf-8",
    )
    (RESULT_DIR / "README.md").write_text(
        """# M5 Server CPU 与上传带宽资源补充实验

本目录将早期散落的 Server 上传带宽、CPU 配额和并发 offload 原始数据正式归档，作为 Motivation 阶段的补充证据。

## 核心产物

- [正式补充报告](summary.md)
- [Host/Offload 网格汇总](summary.csv)
- [CPU 配额 × 并发汇总](cpu_quota_summary.csv)
- [CPU × 上传带宽校正表](table_summary.csv)
- [实验参数](parameters.env)
- [原始文件校验清单](source_manifest.json)
- [Server 上传带宽图](figures/m5_server_bandwidth_latency.svg)
- [CPU 配额可用性图](figures/m5_server_quota_heatmap.svg)
""",
        encoding="utf-8",
    )
    draw_bandwidth_plot(FIG_DIR / "m5_server_bandwidth_latency.svg", grid_summary)
    draw_quota_heatmap(FIG_DIR / "m5_server_quota_heatmap.svg", quota_summary)
    print(
        f"[analyze-m5] grid_groups={len(grid_summary)} quota_groups={len(quota_summary)} "
        f"table_groups={len(table_summary)} result_dir={RESULT_DIR}"
    )


if __name__ == "__main__":
    main()
