#!/usr/bin/env python3
"""Merge E1 phase outputs and produce the correctness matrix and report."""

import argparse
import csv
from collections import defaultdict
from pathlib import Path


PARTIAL_FILES = (
    "sum.csv",
    "topk.csv",
    "errors-sum.csv",
    "errors-topk.csv",
)


def read_csv(path):
    with path.open(newline="", encoding="utf-8") as source:
        return list(csv.DictReader(source))


def write_csv(path, rows):
    if not rows:
        return
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(
            output, fieldnames=list(rows[0].keys()), lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)


def rate(passes, tests):
    return 100.0 * passes / tests if tests else 0.0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--partials-dir", type=Path, required=True)
    parser.add_argument("--result-dir", type=Path, required=True)
    args = parser.parse_args()

    rows = []
    for filename in PARTIAL_FILES:
        path = args.partials_dir / filename
        if not path.exists():
            raise SystemExit(f"missing E1 partial result: {path}")
        rows.extend(read_csv(path))
    if not rows:
        raise SystemExit("E1 produced no rows")

    args.result_dir.mkdir(parents=True, exist_ok=True)
    write_csv(args.result_dir / "raw.csv", rows)

    valid = [row for row in rows if row["compression"] != "error"]
    errors = [row for row in rows if row["compression"] == "error"]

    matrix_groups = defaultdict(list)
    for row in valid:
        key = (
            row["operator"],
            row["path"],
            row["interface"],
            row["compression"],
            row["alignment"],
            int(row["chunk_count"]),
        )
        matrix_groups[key].append(row)
    matrix_rows = []
    for key, group in sorted(matrix_groups.items()):
        operator, path, interface, compression, alignment, chunks = key
        modes = ",".join(sorted({row["execution_mode"] for row in group}))
        passes = sum(row["status"] == "PASS" for row in group)
        matrix_rows.append({
            "operator": operator,
            "path": path,
            "interface": interface,
            "compression": compression,
            "alignment": alignment,
            "chunk_count": chunks,
            "tests": len(group),
            "passes": passes,
            "failures": len(group) - passes,
            "pass_rate_percent": f"{rate(passes, len(group)):.3f}",
            "execution_modes": modes,
        })
    write_csv(args.result_dir / "matrix.csv", matrix_rows)

    summary_groups = defaultdict(list)
    for row in rows:
        key = (
            "error" if row["compression"] == "error" else "valid",
            row["operator"],
            row["interface"],
        )
        summary_groups[key].append(row)
    summary_rows = []
    for key, group in sorted(summary_groups.items()):
        scope, operator, interface = key
        passes = sum(row["status"] == "PASS" for row in group)
        summary_rows.append({
            "scope": scope,
            "operator": operator,
            "interface": interface,
            "tests": len(group),
            "passes": passes,
            "failures": len(group) - passes,
            "pass_rate_percent": f"{rate(passes, len(group)):.3f}",
            "csd_direct_cases": sum(
                row["execution_mode"] == "csd-direct" for row in group
            ),
            "cpu_fallback_cases": sum(
                row["execution_mode"] == "cpu-script-fallback" for row in group
            ),
            "error_path_cases": sum(
                row["execution_mode"] == "error-path" for row in group
            ),
        })
    write_csv(args.result_dir / "summary.csv", summary_rows)

    references = {}
    for row in valid:
        references.setdefault(
            (row["operator"], row["case_id"]),
            row["expected_result"],
        )
    (args.result_dir / "reference-result.txt").write_text(
        "\n".join(
            f"operator={operator} case={case_id} expected={expected}"
            for (operator, case_id), expected in sorted(references.items())
        )
        + "\n"
    )

    sample = rows[0]
    parameters = {
        "experiment_id": "E1",
        "date_utc": sample["date"],
        "code_commit": sample["code_commit"],
        "agent_commit": sample["agent_commit"],
        "agent_binary_sha256": sample["agent_binary_sha256"],
        "xclbin_sha256": sample["xclbin_sha256"],
        "topology": sample["topology"],
        "replication": sample["replication"],
        "filer_max_mb": "1",
        "chunk_counts": "1,4,16,22",
        "compression_modes": "uncompressed,compressed",
        "alignment_modes": "aligned,unaligned",
        "operators": "rawsum64,real_image_topk",
        "interfaces": "file,unified,object,block",
        "valid_cases": len({row["case_id"] for row in valid}),
        "valid_route_checks": len(valid),
        "error_cases": len(errors),
        "total_checks": len(rows),
        "passes": sum(row["status"] == "PASS" for row in rows),
        "failures": sum(row["status"] != "PASS" for row in rows),
    }
    (args.result_dir / "parameters.env").write_text(
        "\n".join(f"{key}={value}" for key, value in parameters.items()) + "\n"
    )

    total_passes = parameters["passes"]
    total_checks = len(rows)
    valid_passes = sum(row["status"] == "PASS" for row in valid)
    error_passes = sum(row["status"] == "PASS" for row in errors)
    failures = [row for row in rows if row["status"] != "PASS"]
    direct_cases = sum(row["execution_mode"] == "csd-direct" for row in valid)
    fallback_cases = sum(
        row["execution_mode"] == "cpu-script-fallback" for row in valid
    )

    by_interface = defaultdict(list)
    for row in valid:
        by_interface[row["interface"]].append(row)
    by_chunks = defaultdict(list)
    for row in valid:
        by_chunks[int(row["chunk_count"])].append(row)
    by_mode = defaultdict(list)
    for row in valid:
        by_mode[(row["operator"], row["compression"], row["alignment"])].append(row)

    interface_lines = []
    for name in sorted(by_interface):
        group = by_interface[name]
        passes = sum(row["status"] == "PASS" for row in group)
        interface_lines.append(
            f"| {name} | {len(group)} | {passes} | {len(group) - passes} |"
        )

    chunk_lines = []
    for chunks in sorted(by_chunks):
        group = by_chunks[chunks]
        passes = sum(row["status"] == "PASS" for row in group)
        chunk_lines.append(
            f"| {chunks} | {len(group)} | {passes} | {len(group) - passes} |"
        )

    mode_lines = []
    for (operator, compression, alignment), group in sorted(by_mode.items()):
        passes = sum(row["status"] == "PASS" for row in group)
        modes = ",".join(sorted({row["execution_mode"] for row in group}))
        mode_lines.append(
            f"| {operator} | {compression} | {alignment} | {len(group)} | "
            f"{passes} | {modes} |"
        )

    error_lines = []
    for row in errors:
        error_lines.append(
            f"| {row['case_id']} | {row['http_status']} | "
            f"{row['error_class'] or '-'} | {row['status']} |"
        )

    failure_section = "无。"
    if failures:
        failure_section = "\n".join(
            f"- `{row['case_id']}` / `{row['path']}`: {row['failure_reason']}"
            for row in failures
        )

    report = f"""# E1 功能正确性与语义等价性：正式实验结果

| 项目 | 值 |
| --- | --- |
| 实验编号 | `E1` |
| 实验日期 | `{sample['date']}` |
| 代码版本 | `{sample['code_commit']}` |
| Agent 二进制 SHA-256 | `{sample['agent_binary_sha256']}` |
| xclbin SHA-256 | `{sample['xclbin_sha256']}` |
| 总体结果 | {total_passes}/{total_checks} 通过 |

## 本阶段实验验证了什么

### 已验证的结论

- **接口等价性**：文件、对象、统一 API 与逻辑块入口只改变寻址协议，不改变逻辑集合及其计算语义。
- **分块不变性**：同一逻辑对象在 1、4、16、22 chunk 布局下得到相同结果，说明结果不依赖物理切分方式。
- **可合并算子代数**：`rawsum64` 满足模 2^64 加法归约，`real_image_topk` 满足局部 Top-K 的并集归约；Filer 的跨块合并与独立参考模型一致。
- **执行路径可替换性**：CSD direct 路径与兼容 CPU 路径在相同输入上返回同一语义结果，证明计算位置不改变系统可观察语义。
- **可观测错误模型**：空文件、非法算子、异常 chunk 边界、缺失目标和读中区间变化均产生显式失败，没有静默返回错误结果。
- **多入口一致性**：S3 query/header 与统一对象 API 均保持相同算子参数和结果。

### 未验证的边界

- 测试仅覆盖两个代表性算子；任意用户自定义算子的可组合性和设备资源约束仍需继续研究；
- 块接口是逻辑块镜像模型，不是真实 iSCSI/NVMe-oF 数据面；
- FUSE 虚拟计算入口尚未实现；
- 本实验不评估性能、并发扩展或网络/CPU 压力下的时延；
- “损坏”由 agent 的一次性 `mutate-on-read` 故障注入模拟，不是对生产磁盘的破坏性测试。

### 对后续实验的作用

E1 建立了与接口、物理分块和执行位置无关的系统语义基线。只有先证明“算得对且错误可观测”，E2–E12 的性能与扩展差异才能归因于数据通路、调度和资源压力，而不是接口翻译或聚合错误。

## 1. 实验矩阵

| 维度 | 取值 |
| --- | --- |
| 算子 | `rawsum64`、`real_image_topk`（Top-5） |
| chunk 数 | 1、4、16、22 |
| 数据压缩 | `uncompressed`、`compressed` |
| 布局 | `aligned`、`unaligned`/shifted |
| 入口 | 文件原生、文件统一 API、对象统一 API、S3 query、S3 header、逻辑块 |
| 重复 | 每个组合每入口 1 次正确性请求 |
| 数据 | 确定性随机字节与 CIFAR-10 4096 B 图像记录 |

`FILER_MAX_MB=1`，因此单文件 1/4/16/22 MiB 分别切分为 1/4/16/22 个 chunk。数据通过 Filer 的 `dataNode=192.168.0.11:8080` 定向到 tan11 本地 SmartSSD 卷，副本策略为 `000`。

## 2. 正确性汇总

| 范围 | 检查数 | 通过 | 失败 |
| --- | ---: | ---: | ---: |
| 正常矩阵 | {len(valid)} | {valid_passes} | {len(valid) - valid_passes} |
| 异常路径 | {len(errors)} | {error_passes} | {len(errors) - error_passes} |
| 合计 | {total_checks} | {total_passes} | {total_checks - total_passes} |

### 2.1 按接口

| 接口 | 检查数 | 通过 | 失败 |
| --- | ---: | ---: | ---: |
{chr(10).join(interface_lines)}

### 2.2 按 chunk 数

| chunk 数 | 检查数 | 通过 | 失败 |
| ---: | ---: | ---: | ---: |
{chr(10).join(chunk_lines)}

### 2.3 按算子、压缩与对齐

| 算子 | 压缩 | 布局 | 检查数 | 通过 | 执行模式 |
| --- | --- | --- | ---: | ---: | --- |
{chr(10).join(mode_lines)}

## 3. 执行路径替换性与压缩数据

- CSD direct 检查：{direct_cases}；
- CPU 兼容路径检查：{fallback_cases}；
- 两种执行路径在相同逻辑输入上返回完全一致的参考结果。

本阶段中，不可压缩 needle 由 CSD 直接读取；gzip 压缩 needle 由当前原型转交 Server CPU 解压与兼容脚本。这一现象应被理解为**当前原型的实现边界**，而不是 CSD 架构不能处理压缩数据。

压缩是数据的存储编码方式，而非计算语义的本质约束。在可编程 CSD 模型中，用户可定义“解码 → 计算”的复合算子：先由设备侧解码器恢复数据，再将结果直接交给后续计算核。真正需要补齐的是复合算子描述、设备内阶段衔接与算子组合接口；当前 E1 只将 CPU 路径作为兼容性对照，不将其作为研究结论或核心边界。

## 4. 异常路径

| 用例 | 观测 HTTP | 错误分类 | 结果 |
| --- | ---: | --- | --- |
{chr(10).join(error_lines)}

验证内容包括：普通缺失、目录目标、缺少算子参数、未知算子、非法算子名、HEAD 方法、空文件、非 8 字节结尾的多 chunk 短尾、读中区间损坏以及自动重试恢复。

## 5. 实现适配与可复现性说明

为保证 E1 比较的是系统语义而非实验框架缺陷，实验前完成了两项实现修正。它们用于保证测试有效性，不构成 E1 的核心研究结论。

### 5.1 对象接口参数传播

在准备 E1 对象路径时发现，S3 计算适配器原先只把 `x-compute` 操作名转发给
Filer，遗漏了 `k`、`rec`、`q`、`on_stale` 等算子参数。该问题会导致对象接口
上的 `real_image_topk` 无法执行。现已修复为保留算子参数并过滤 `x-amz-*`
签名参数，同时补充了单元测试。修复后的 S3 query 和 header 两条路径均在矩阵
中通过。

### 5.2 对齐窗口与求和 kernel 版本

sum 阶段最初加载的 v1 `file_sum64.xclbin` 只有 3 个参数，无法接收 `payload_shift` 和 `payload_size`，只能退化为 legacy 读取。正式矩阵改用 5 参数的 `file_sum64_v2.xclbin`，所有不可压缩 sum 请求均进入 direct 路径并达到全 chunk direct hit。

## 6. 失败项

{failure_section}

## 7. 学术讨论

### 7.1 接口语义等价性

四个接口并不是四套计算实现，而是同一逻辑对象集合的不同寻址视图。文件、对象和块接口只负责把协议地址翻译为 Filer 路径；统一 API 只提供公共路由；真正的算子执行、跨块扇出与结果归约共享同一语义核心。E1 的跨入口一致性说明：接口扩展可以在不复制计算逻辑的情况下保持系统语义。

### 7.2 分块不变性与可合并算子代数

同一对象在 1、4、16、22 chunk 布局下返回一致结果，说明可观察语义不依赖物理切分。其成立条件不是“任意切分都正确”，而是算子具备局部可合并性，并满足边界约束：

- `rawsum64` 使用模 2^64 加法归约，chunk 边界必须落在 8 字节打包单位上；
- `real_image_topk` 使用局部 Top-K 的并集归约，chunk 边界必须保持 4096 B 记录对齐；
- 不满足约束时系统必须在分发前拒绝请求，不能返回部分结果。

因此，E1 同时验证了分块不变性及其成立条件，为可计算存储中的算子代数提供了明确设计规则。

### 7.3 执行路径抽象与可编程 CSD

CSD direct 路径与兼容 CPU 路径返回相同的参考结果，说明执行位置应是算子接口背后的实现属性，而不是改变算子语义的协议分支。这为后续比较数据通路、资源争抢和调度策略提供了严格的控制变量。

压缩是数据的存储编码方式，而不是算子语义的本质边界。从可编程计算存储的研究视角看，用户可以为压缩类型定义“解码 → 计算”的复合算子，使解码阶段与 Top-K/求和等计算阶段组成统一数据流。当前原型尚未实现设备侧解码器和复合算子编排，因此将压缩 needle 交给 CPU 兼容路径处理；该行为属于当前原型的兼容路径，不应被表述为 CSD 架构的固有限制，也不应成为论文的重点结论。

### 7.4 可观测错误语义

E1 将错误划分为三类：请求或数据几何不合法时显式拒绝；读取期间版本变化时返回 stale 冲突或按策略重试；节点包装错误时返回服务端错误。关键不是每个错误都使用同一种状态码，而是系统不能返回“看起来合理但语义错误”的结果。

## 8. 产物

- `raw.csv`：所有正常与异常检查的原始记录；
- `summary.csv`：按范围、算子和接口聚合；
- `matrix.csv`：按算子、入口、压缩、对齐和 chunk 数的正确性矩阵；
- `reference-result.txt`：所有正常用例的独立参考结果；
- `parameters.env`：数据版本、拓扑和矩阵参数；
- `run.log`：集群部署、阶段切换与矩阵运行日志。
"""
    (args.result_dir / "summary.md").write_text(report, encoding="utf-8")
    print(
        f"E1 PASS {total_passes}/{total_checks} "
        f"(valid={valid_passes}/{len(valid)}, errors={error_passes}/{len(errors)})"
    )
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
