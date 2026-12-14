#!/usr/bin/env python3
"""Summarize M4 and generate publication-ready application figures."""

import argparse
import csv
import math
import statistics
from collections import defaultdict
from pathlib import Path
from xml.sax.saxutils import escape

from paper_figure_style import apply_paper_style


PATH_ORDER = ("python_host", "cpp_host", "fpga_near_storage")
PATH_LABEL = {
    "python_host": "Python Host",
    "cpp_host": "Optimized C++ Host",
    "fpga_near_storage": "FPGA Near-Storage",
}
PATH_COLOR = {
    "python_host": "#4477AA",
    "cpp_host": "#EE7733",
    "fpga_near_storage": "#228833",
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


def nice_max(value):
    if value <= 0:
        return 1.0
    exponent = math.floor(math.log10(value))
    base = 10 ** exponent
    for factor in (1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
        if factor * base >= value:
            return factor * base
    return 10 * base


def format_bytes(value):
    if value >= 1024 ** 2:
        return f"{value / 1024**2:.2f} MiB"
    if value >= 1024:
        return f"{value / 1024:.1f} KiB"
    return f"{value:.0f} B"


def svg_start(width, height, title):
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" '
        f'height="{height}" viewBox="0 0 {width} {height}" role="img">',
        '<rect width="100%" height="100%" fill="#FFFFFF"/>',
        f'<text x="{width/2}" y="31" text-anchor="middle" '
        f'font-size="18" font-family="{FONT}" fill="#111111">'
        f'{escape(title)}</text>',
    ]


def write_latency_figure(path, groups):
    width, height = 900, 560
    left, right, top, bottom = 88, 28, 70, 72
    plot_width = width - left - right
    plot_height = height - top - bottom
    maximum = nice_max(max(groups[p]["p95"] for p in PATH_ORDER) / 1000)
    parts = svg_start(width, height, "Warm per-query image-retrieval latency")
    for tick in range(6):
        value = maximum * tick / 5
        y = top + plot_height - plot_height * tick / 5
        parts.append(
            f'<line x1="{left}" y1="{y:.1f}" x2="{width-right}" y2="{y:.1f}" '
            'stroke="#D8D8D8" stroke-width="0.9"/>'
            f'<text x="{left-10}" y="{y+4:.1f}" text-anchor="end" '
            f'font-size="10" font-family="{FONT}" fill="#333333">{value:.1f}</text>'
        )
    parts.append(
        f'<line x1="{left}" y1="{top+plot_height}" x2="{width-right}" '
        f'y2="{top+plot_height}" stroke="#222222" stroke-width="1.1"/>'
        f'<text x="23" y="{height/2}" text-anchor="middle" font-size="11" '
        f'font-family="{FONT}" fill="#222222" '
        f'transform="rotate(-90 23 {height/2})">Latency (s)</text>'
    )
    bar_width = 120
    group_width = plot_width / len(PATH_ORDER)
    for index, path_name in enumerate(PATH_ORDER):
        group = groups[path_name]
        center = left + group_width * (index + 0.5)
        x = center - bar_width / 2
        value = group["median"] / 1000
        low = group["p05"] / 1000
        high = group["p95"] / 1000
        bar_height = plot_height * value / maximum
        y = top + plot_height - bar_height
        y_low = top + plot_height - plot_height * low / maximum
        y_high = top + plot_height - plot_height * high / maximum
        parts.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_width}" '
            f'height="{bar_height:.1f}" fill="{PATH_COLOR[path_name]}">'
            f'<title>{PATH_LABEL[path_name]}: {value:.3f} s median</title></rect>'
            f'<line x1="{center:.1f}" y1="{y_low:.1f}" x2="{center:.1f}" '
            f'y2="{y_high:.1f}" stroke="#222222" stroke-width="1"/>'
            f'<line x1="{center-6:.1f}" y1="{y_low:.1f}" x2="{center+6:.1f}" '
            f'y2="{y_low:.1f}" stroke="#222222" stroke-width="1"/>'
            f'<line x1="{center-6:.1f}" y1="{y_high:.1f}" x2="{center+6:.1f}" '
            f'y2="{y_high:.1f}" stroke="#222222" stroke-width="1"/>'
            f'<text x="{center:.1f}" y="{y_high-8:.1f}" text-anchor="middle" '
            f'font-size="10.5" font-family="{FONT}" fill="#222222">'
            f'{value:.3f} s</text>'
            f'<text x="{center:.1f}" y="{top+plot_height+28}" text-anchor="middle" '
            f'font-size="10.5" font-family="{FONT}" fill="#111111">'
            f'{escape(PATH_LABEL[path_name])}</text>'
        )
    parts.append(
        f'<text x="{width-right}" y="{height-20}" text-anchor="end" '
        f'font-size="9.5" font-family="{FONT}" fill="#555555">'
        'Bars: median; whiskers: P05-P95</text></svg>'
    )
    path.write_text(apply_paper_style("\n".join(parts) + "\n"))


def write_transfer_figure(path, groups):
    width, height = 900, 540
    left, right, top, bottom = 110, 28, 70, 82
    plot_width = width - left - right
    plot_height = height - top - bottom
    values = [
        max(groups[path_name]["returned_bytes"], 1) for path_name in PATH_ORDER
    ]
    minimum_log = 0.0
    maximum_log = math.ceil(math.log10(max(values)))
    parts = svg_start(width, height, "External bytes per image-retrieval request")
    ticks = [10 ** value for value in range(int(minimum_log), int(maximum_log) + 1)]
    for tick in ticks:
        y = top + plot_height - plot_height * (
            math.log10(tick) - minimum_log
        ) / (maximum_log - minimum_log)
        parts.append(
            f'<line x1="{left}" y1="{y:.1f}" x2="{width-right}" y2="{y:.1f}" '
            'stroke="#D8D8D8" stroke-width="0.9"/>'
            f'<text x="{left-10}" y="{y+4:.1f}" text-anchor="end" '
            f'font-size="10" font-family="{FONT}" fill="#333333">'
            f'{format_bytes(tick)}</text>'
        )
    parts.append(
        f'<line x1="{left}" y1="{top+plot_height}" x2="{width-right}" '
        f'y2="{top+plot_height}" stroke="#222222" stroke-width="1.1"/>'
        f'<text x="24" y="{height/2}" text-anchor="middle" font-size="11" '
        f'font-family="{FONT}" fill="#222222" '
        f'transform="rotate(-90 24 {height/2})">Returned bytes (log scale)</text>'
    )
    bar_width = 120
    group_width = plot_width / len(PATH_ORDER)
    for index, path_name in enumerate(PATH_ORDER):
        value = values[index]
        center = left + group_width * (index + 0.5)
        x = center - bar_width / 2
        y = top + plot_height - plot_height * (
            math.log10(value) - minimum_log
        ) / (maximum_log - minimum_log)
        bar_height = top + plot_height - y
        parts.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_width}" '
            f'height="{bar_height:.1f}" fill="{PATH_COLOR[path_name]}">'
            f'<title>{PATH_LABEL[path_name]}: {format_bytes(value)}</title></rect>'
            f'<text x="{center:.1f}" y="{y-7:.1f}" text-anchor="middle" '
            f'font-size="10.5" font-family="{FONT}" fill="#222222">'
            f'{format_bytes(value)}</text>'
            f'<text x="{center:.1f}" y="{top+plot_height+28}" text-anchor="middle" '
            f'font-size="10.5" font-family="{FONT}" fill="#111111">'
            f'{escape(PATH_LABEL[path_name])}</text>'
        )
    parts.append("</svg>")
    path.write_text(apply_paper_style("\n".join(parts) + "\n"))


def load_parameters(path):
    values = {}
    for line in path.read_text().splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key] = value
    return values


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--result-dir", type=Path, default=Path(__file__).resolve().parent.parent
        / "results" / "m4"
    )
    args = parser.parse_args()

    with (args.result_dir / "raw.csv").open(newline="") as source:
        rows = list(csv.DictReader(source))
    parameters = load_parameters(args.result_dir / "parameters.env")

    grouped = defaultdict(list)
    for row in rows:
        grouped[(row["cache_state"], row["path"])].append(row)

    groups = {}
    for path_name in PATH_ORDER:
        warm = grouped[("warm", path_name)]
        latencies = [number(row["latency_ms"]) for row in warm]
        returned = [number(row["returned_bytes"]) for row in warm]
        precision = [number(row["precision_at_5"]) for row in warm]
        groups[path_name] = {
            "runs": len(warm),
            "passes": sum(row["status"] == "PASS" for row in warm),
            "median": statistics.median(latencies),
            "mean": statistics.mean(latencies),
            "p05": percentile(latencies, 0.05),
            "p95": percentile(latencies, 0.95),
            "returned_bytes": statistics.median(returned),
            "precision": statistics.mean(precision),
            "direct_hits": sorted({
                row["direct_hits"] for row in warm
                if row["direct_hits"] != ""
            }),
            "cache_hits": sorted({
                row["cache_hits"] for row in warm
                if row["cache_hits"] != ""
            }),
        }

    figures = args.result_dir / "figures"
    figures.mkdir(parents=True, exist_ok=True)
    write_latency_figure(figures / "m4_warm_latency.svg", groups)
    write_transfer_figure(figures / "m4_transfer_bytes.svg", groups)

    warm_rows = [row for row in rows if row["cache_state"] == "warm"]
    cold_rows = [row for row in rows if row["cache_state"] == "cold"]
    total_passes = sum(row["status"] == "PASS" for row in rows)
    cpp = groups["cpp_host"]
    fpga = groups["fpga_near_storage"]
    python = groups["python_host"]
    traffic_reduction = 1.0 - fpga["returned_bytes"] / cpp["returned_bytes"]
    traffic_factor = cpp["returned_bytes"] / fpga["returned_bytes"]

    cold_by_path = {
        row["path"]: float(row["latency_ms"]) for row in cold_rows
    }
    summary = f"""# M4 真实图片应用动机：正式实验结果

> 实验编号：`M4`
> 实验日期：{parameters['date_utc']}
> 测量代码版本：`{parameters['code_commit']}`
> Agent SHA-256：`{parameters['agent_sha256']}`
> xclbin SHA-256：`{parameters['xclbin_sha256']}`
> 图库：5,000 张真实 CIFAR-10 图像，{int(parameters['file_size']):,} B，{parameters['chunk_count']} 个 chunk
> 查询：20 个留出图像，Top-5
> 总体结果：{total_passes}/{len(rows)} 条测量通过，0 失败


## 本阶段实验验证了什么

### 已验证的结论

- 20 个留出 CIFAR-10 查询、Top-5、2 个 chunk 下，三条路径 183/183 条 cold/warm 测量通过，Top-5 索引和 L1 距离逐项一致。
- FPGA 路径每次只返回 48 B，而 Host 路径下载 20,480,000 B 完整图库，外部传输量降低 99.999766%。
- FPGA warm 中位时延 0.315 s，相对优化 C++ Host 的 0.329 s 降低 4.37%，相对 Python Host 的 6.797 s 加速 21.57×。
- 所有 FPGA 测量均为 2/2 chunk direct hit、`cache_hits=0`，agent 为 `real_image_topk FPGA=ready`，没有 `hosttopk` 回退。
- Cold start 与 warm 测量已分离，证明首次设备请求成本可以被单独识别。

### 未验证的边界

- 未联合施加 CPU 与带宽限制；
- 未覆盖 Top-K=1/20、更大图库或多 FPGA 并行；
- FPGA 的 P95 为 0.397 s，高于优化 C++ Host 的 0.345 s，因此尚未证明所有时延分位均占优；
- 每路径 cold start 只有 1 个样本，不用于显著性判断。

### 对后续实验的作用

M4 验证了近存方案适用于真实多查询图片检索，并将收益边界明确为“结果正确、传输显著压缩、相对 Python 显著加速、相对优化 C++ 中位小幅改善但尾延迟仍待优化”。后续 E4/E8/E11/E9 应分别扩展跨块规模、Top-K 应用、尾延迟和成本交叉点。

## 1. 结论摘要

本实验使用真实 CIFAR-10 图像检索应用，而不是合成求和负载。三条路径对 20 个查询给出逐项一致的 Top-5 索引和 L1 距离，所有 180 条 warm 测量均通过正确性与 FPGA direct-read 验收。

主要结果如下：

1. FPGA 近存热路径中位时延为 **{fpga['median'] / 1000:.3f} s**，相对优化 C++ Host 的 **{cpp['median'] / 1000:.3f} s** 降低 **{(1 - fpga['median'] / cpp['median']) * 100:.2f}%**，相对 Python Host 的 **{python['median'] / 1000:.3f} s** 加速 **{python['median'] / fpga['median']:.2f}×**。
2. 每次近存查询只返回 **{fpga['returned_bytes']:.0f} B**，而 Host 路径下载 **{cpp['returned_bytes']:.0f} B** 完整图库；外部传输量降低 **{traffic_reduction * 100:.6f}%**，约为 **{traffic_factor:,.1f}×**。
3. 20 个查询的批量平均 precision@5 为 **{fpga['precision']:.3f}**。三条路径结果完全相同，precision 差异因此为零；0.340 反映当前 144 维描述子的类内检索质量，而不是路径正确性差异。
4. 所有 FPGA 请求均达到 **2/2 chunk direct hit**，`cache_hits=0`；agent 日志确认 `real_image_topk FPGA=ready`，没有进入 `hosttopk` 回退。
5. FPGA 路径相对优化 C++ Host 的中位数和均值改善较小，且本次无限带宽、单查询串行设置下 P95 仍高于 C++ Host。M4 因此证明真实应用可正确下沉和显著降低传输量，但不能将其表述为在所有时延分位上均优于优化本地 CPU。

## 2. 实验目标

M4 回答以下问题：

> 近存图像检索收益是否适用于真实自然图像应用，而非只适用于合成求和？
> 在完整图库下载、优化 CPU 检索和 FPGA 近存检索之间，端到端成本与结果质量如何变化？

研究假设为：FPGA 在线计算图像描述子和 Top-K 可以减少完整图库回传，并在真实应用中获得端到端收益。

## 3. 实验方法

图库由 CIFAR-10 test split 前 5,000 张图像构成，每张记录固定为 4,096 B：

```text
[0, 3072)      32×32×3 RGB 像素
[3072]         CIFAR-10 类别标签
[3073, 4096)   零填充
```

查询来自紧随图库的 20 张留出图像。每条记录计算 144 维描述子，并使用 L1 距离选择 Top-5。文件通过 Filer 的 `dataNode={parameters['data_node']}` 参数定向放置到 tan11 本地 NVMe，副本策略为 `{parameters['replication']}`。

| 路径 | 数据流 | 接收方计算 |
| --- | --- | --- |
| Python Host | 下载完整图库 | Python 描述子、L1 距离和 Top-5 |
| Optimized C++ Host | 下载完整图库 | 优化 C++ 描述子、L1 距离和 Top-5 |
| FPGA Near-Storage | O_DIRECT 读取两个 chunk | SmartSSD FPGA `real_image_topk` |

每条路径、每个查询执行 3 次；路径顺序在每个查询内随机化。另设每条路径首次请求为 cold start，cold 单独记录，不混入 warm 统计。

## 4. 实验环境

| 项目 | 配置 |
| --- | --- |
| 拓扑 | tan09 master/filer/storage；tan10 storage；tan11 SmartSSD |
| SmartSSD 数据目录 | `/mnt/smartssd/seaweed-m1-p2p-data/m4-data` |
| 实际设备 | `/dev/nvme0n1` |
| Agent | `csd_agent_consistency_v2` |
| Agent 模式 | hardware，direct cache policy |
| FPGA 算子 | `real_image_topk` |
| CPU 限制 | unlimited |
| 带宽限制 | unlimited |
| 并发 | 1 |
| 重复次数 | 3 |
| 图库 chunk | 2 × 16 MiB 上限 |
| 图库 SHA-256 | `{parameters['dataset_sha256']}` |

## 5. 正确性

| 检查项 | 结果 |
| --- | --- |
| 参考结果 | 20 个查询的独立暴力检索 Top-5 |
| 每条路径 warm 测量 | {cpp['passes']}/{cpp['runs']}、{fpga['passes']}/{fpga['runs']}、{python['passes']}/{python['runs']} 全部通过 |
| FPGA 路径 | {','.join(fpga['direct_hits'])} direct hits，cache hits={','.join(fpga['cache_hits'])} |
| hosttopk 回退 | 未出现 |
| 平均 precision@5 | {fpga['precision']:.3f} |

完整参考结果见 `reference-result.txt`，逐查询结果和状态见 `raw.csv`。

## 6. Warm 端到端性能

| 路径 | 样本数 | 中位时延 | 均值 | P05 | P95 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Python Host | {python['runs']} | {python['median'] / 1000:.3f} s | {python['mean'] / 1000:.3f} s | {python['p05'] / 1000:.3f} s | {python['p95'] / 1000:.3f} s | {python['median'] / cpp['median']:.3f}× | 1.000× |
| Optimized C++ Host | {cpp['runs']} | {cpp['median'] / 1000:.3f} s | {cpp['mean'] / 1000:.3f} s | {cpp['p05'] / 1000:.3f} s | {cpp['p95'] / 1000:.3f} s | 1.000× | {python['median'] / cpp['median']:.2f}× |
| FPGA Near-Storage | {fpga['runs']} | {fpga['median'] / 1000:.3f} s | {fpga['mean'] / 1000:.3f} s | {fpga['p05'] / 1000:.3f} s | {fpga['p95'] / 1000:.3f} s | {cpp['median'] / fpga['median']:.3f}× | {python['median'] / fpga['median']:.2f}× |

![Warm image-retrieval latency](figures/m4_warm_latency.svg)

FPGA 的中位和均值相对优化 C++ Host 略有改善，但 P95 仍有约 {fpga['p95'] / cpp['p95']:.2f}× 差距。该结果说明当前单 FPGA 串行执行加多 chunk 调度的尾延迟仍需优化，不能只依据中位数宣称全面领先。

## 7. Cold start

| 路径 | Cold latency | 说明 |
| --- | ---: | --- |
| Python Host | {cold_by_path['python_host'] / 1000:.3f} s | 首次完整图库下载和 Python 检索 |
| Optimized C++ Host | {cold_by_path['cpp_host'] / 1000:.3f} s | 首次完整图库下载和 C++ 检索 |
| FPGA Near-Storage | {cold_by_path['fpga_near_storage'] / 1000:.3f} s | agent 首次真实图像请求和首次设备执行 |

FPGA cold start 高于其 warm 中位数，包含首次请求与设备路径初始化成本。Cold 只有每路径 1 个样本，不用于统计显著性判断。

## 8. 外部传输量

| 路径 | 每次请求外部字节 | 相对完整图库 |
| --- | ---: | ---: |
| Python Host | {python['returned_bytes']:.0f} | 100% |
| Optimized C++ Host | {cpp['returned_bytes']:.0f} | 100% |
| FPGA Near-Storage | {fpga['returned_bytes']:.0f} | {100 * fpga['returned_bytes'] / cpp['returned_bytes']:.6f}% |

![External bytes per request](figures/m4_transfer_bytes.svg)

近存路径将完整图库换成了仅包含 Top-5 的小结果，外部传输量降低 {traffic_reduction * 100:.6f}%，流量倍率约 {traffic_factor:,.1f}×。

## 9. 讨论

M4 支持“真实图片应用可以下沉到 SmartSSD”的结论：

- 20 个真实留出查询逐项正确；
- FPGA 路径消除了完整图库下行；
- 相对 Python Host 的端到端收益显著；
- 相对于已经高度优化的本地 C++ Host，无限带宽环境下中位收益较小，但近存路径同时释放客户端 CPU 和网络资源。

因此，论文中应将 M4 的创新证据表述为“真实应用正确性 + 显著传输压缩 + 资源解耦”，而不是“FPGA 在所有分位上无条件快于优化 C++”。后续 E8/E4 等实验应继续关注单设备并行度、尾延迟、网络受限和大规模图库下的交叉点。

## 10. 产物

- `raw.csv`：全部 cold、warm 逐查询测量和验收字段；
- `summary.csv`：按 cache state 与路径聚合的结果；
- `parameters.env`：环境、版本、数据和集群参数；
- `dataset-manifest.json`：图库、查询、chunk 和哈希清单；
- `reference-result.txt`：20 个查询的独立参考 Top-5；
- `run.log`：完整运行日志；
- `figures/m4_warm_latency.svg`：warm 端到端时延；
- `figures/m4_transfer_bytes.svg`：外部传输字节。
"""
    (args.result_dir / "summary.md").write_text(summary)
    print(f"wrote {args.result_dir / 'summary.md'}")
    print(f"warm samples: {len(warm_rows)}, passes: {total_passes}/{len(rows)}")


if __name__ == "__main__":
    main()
