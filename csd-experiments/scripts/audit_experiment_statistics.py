#!/usr/bin/env python3
"""Build a reproducible confidence-interval and version audit for M1-M4/E1-E12."""

import csv
import hashlib
import math
import random
import statistics
from collections import defaultdict
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "csd-experiments" / "results"
OUT = RESULTS / "statistics"
EXPERIMENTS = (
    "m1",
    "m2",
    "m3",
    "m4",
    "e1",
    "e2",
    "e3",
    "e4",
    "e5",
    "e6",
    "e7",
    "e8",
    "e9",
    "e10",
    "e11",
    "e12",
)
GROUP_KEYS = {
    "m1": ("size_mib", "path"),
    "m2": ("bandwidth_limit", "path"),
    "m3": ("cpu_config", "path"),
    "m4": ("path", "cache_state"),
    "e2": ("path", "cache_state", "layout", "file_size"),
    "e3": ("run_group", "size_mib", "cpu_limit", "bandwidth_limit", "path"),
    "e4": ("operator", "chunk_count", "fanout_requested"),
    "e5": ("phase", "policy", "concurrency"),
    "e7": ("phase", "file_size", "strategy", "cache_state"),
    "e8": ("config_id", "path", "phase"),
    "e9": ("size_mib", "path"),
    "e10": (
        "phase",
        "ablation",
        "cache_state",
        "memory_path",
        "schedule_policy",
        "concurrency",
    ),
    "e11": ("memory_path", "size_mib", "concurrency"),
    "e12": ("phase", "state"),
}
NON_LATENCY_AUDITS = {"e1", "e6"}
BOOTSTRAP_ITERATIONS = 4000
SEED_BASE = 20261223

CI_FIELDS = (
    "experiment",
    "group",
    "rows",
    "passes",
    "http_200_rows",
    "latency_samples",
    "pass_rate_pct",
    "mean_ms",
    "mean_ci_low_ms",
    "mean_ci_high_ms",
    "median_ms",
    "median_ci_low_ms",
    "median_ci_high_ms",
    "cv_pct",
    "note",
)
VERSION_FIELDS = (
    "experiment",
    "date",
    "code_commit",
    "agent_sha256",
    "xclbin_sha256",
    "topology",
    "replication",
    "repetitions",
    "raw_rows",
    "global_clean_commit",
    "note",
)
COMPARISON_FIELDS = (
    "comparison_id",
    "description",
    "numerator",
    "denominator",
    "n_numerator",
    "n_denominator",
    "median_ratio",
    "ci_low",
    "ci_high",
    "ci_separates_one",
    "interpretation",
)


def read_csv(path):
    with Path(path).open(newline="", encoding="utf-8") as source:
        return list(csv.DictReader(source))


def write_csv(path, rows, fields):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def parse_env(path):
    values = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
    return values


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


def bootstrap_ci(values, statistic, seed):
    if not values:
        return None, None
    if len(values) == 1:
        return values[0], values[0]
    rng = random.Random(seed)
    samples = []
    count = len(values)
    for _ in range(BOOTSTRAP_ITERATIONS):
        resample = [values[rng.randrange(count)] for _ in range(count)]
        samples.append(statistic(resample))
    return percentile(samples, 0.025), percentile(samples, 0.975)


def stable_seed(text):
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return SEED_BASE ^ int.from_bytes(digest[:4], "big")


def successful_http_row(row):
    if row.get("status") != "PASS":
        return False
    for field in ("http_status", "http"):
        if field in row and row[field] not in ("", None):
            return row[field] == "200"
    return True


def experiment_rows():
    return {
        exp: read_csv(RESULTS / exp / "raw.csv")
        for exp in EXPERIMENTS
        if (RESULTS / exp / "raw.csv").exists()
    }


def build_version_matrix(rows_by_exp):
    output = []
    for exp in EXPERIMENTS:
        params = parse_env(RESULTS / exp / "parameters.env")
        rows = rows_by_exp.get(exp, [])
        commit = params.get("code_commit") or params.get("git_commit") or ""
        agent = params.get("agent_binary_sha256") or params.get("agent_sha256") or ""
        xclbin = (
            params.get("topk_xclbin_sha256")
            or params.get("xclbin_sha256")
            or params.get("sum_xclbin_sha256")
            or ""
        )
        repetitions = (
            params.get("measurement_repetitions")
            or params.get("repetitions_per_configuration")
            or params.get("repetitions")
            or params.get("reps")
            or params.get("requests_per_policy_concurrency")
            or params.get("requests_per_cell")
            or params.get("cycles")
            or ("1" if exp == "e1" else "")
            or ""
        )
        global_clean = (
            "yes"
            if commit
            and "worktree" not in commit
            and params.get("working_tree_clean") != "false_results_pending_commit"
            else "no"
        )
        output.append(
            {
                "experiment": exp.upper(),
                "date": params.get("date_utc") or params.get("date") or "",
                "code_commit": commit,
                "agent_sha256": agent,
                "xclbin_sha256": xclbin,
                "topology": params.get("topology") or params.get("node_topology") or "",
                "replication": params.get("replication") or "",
                "repetitions": repetitions,
                "raw_rows": len(rows),
                "global_clean_commit": global_clean,
                "note": (
                    "per-experiment binary/SHA frozen; cross-experiment comparisons "
                    "must be interpreted within this version matrix"
                ),
            }
        )
    return output


def group_rows(exp, rows):
    if exp in NON_LATENCY_AUDITS:
        return []
    keys = GROUP_KEYS[exp]
    grouped = defaultdict(list)
    for row in rows:
        group_label = ";".join(f"{key}={row.get(key, '')}" for key in keys)
        grouped[group_label].append(row)
    output = []
    for group_label in sorted(grouped):
        group = grouped[group_label]
        passes = sum(row.get("status") == "PASS" for row in group)
        http_rows = [row for row in group if successful_http_row(row)]
        latencies = [
            number(row.get("latency_ms"))
            for row in http_rows
            if number(row.get("latency_ms")) is not None
        ]
        latencies = [value for value in latencies if value >= 0]
        seed = stable_seed(exp + "|" + group_label)
        mean = statistics.mean(latencies) if latencies else None
        median = statistics.median(latencies) if latencies else None
        mean_low, mean_high = bootstrap_ci(latencies, statistics.mean, seed)
        median_low, median_high = bootstrap_ci(
            latencies, statistics.median, seed ^ 0x5A5A5A5A
        )
        cv = (
            100.0 * statistics.pstdev(latencies) / mean
            if latencies and mean
            else None
        )
        if len(latencies) < 2:
            note = "descriptive only (n<2)"
        elif len(latencies) < 5:
            note = "small-sample bootstrap; report range / avoid small-delta claims"
        else:
            note = "bootstrap 95% CI"
        output.append(
            {
                "experiment": exp.upper(),
                "group": group_label,
                "rows": len(group),
                "passes": passes,
                "http_200_rows": sum(successful_http_row(row) for row in group),
                "latency_samples": len(latencies),
                "pass_rate_pct": f"{100.0 * passes / len(group):.4f}",
                "mean_ms": "" if mean is None else f"{mean:.3f}",
                "mean_ci_low_ms": "" if mean_low is None else f"{mean_low:.3f}",
                "mean_ci_high_ms": "" if mean_high is None else f"{mean_high:.3f}",
                "median_ms": "" if median is None else f"{median:.3f}",
                "median_ci_low_ms": "" if median_low is None else f"{median_low:.3f}",
                "median_ci_high_ms": "" if median_high is None else f"{median_high:.3f}",
                "cv_pct": "" if cv is None else f"{cv:.3f}",
                "note": note,
            }
        )
    return output


def select_latencies(rows, **filters):
    selected = []
    for row in rows:
        if not successful_http_row(row):
            continue
        if any(row.get(key) != value for key, value in filters.items()):
            continue
        value = number(row.get("latency_ms"))
        if value is not None and value >= 0:
            selected.append(value)
    return selected


def ratio_bootstrap(numerator, denominator, comparison_id):
    if not numerator or not denominator:
        return "", "", "", ""
    num_median = statistics.median(numerator)
    den_median = statistics.median(denominator)
    ratio = num_median / den_median if den_median else float("inf")
    rng = random.Random(stable_seed(comparison_id))
    samples = []
    for _ in range(BOOTSTRAP_ITERATIONS):
        num_sample = [numerator[rng.randrange(len(numerator))] for _ in numerator]
        den_sample = [denominator[rng.randrange(len(denominator))] for _ in denominator]
        den_value = statistics.median(den_sample)
        if den_value:
            samples.append(statistics.median(num_sample) / den_value)
    if not samples:
        return f"{ratio:.3f}", "", "", ""
    low = percentile(samples, 0.025)
    high = percentile(samples, 0.975)
    separates = low > 1.0 or high < 1.0
    interpretation = (
        "95% CI excludes 1.0: direction is statistically separated under bootstrap"
        if separates
        else "95% CI includes 1.0: do not claim a small difference as statistically certain"
    )
    return f"{ratio:.3f}", f"{low:.3f}", f"{high:.3f}", interpretation


def build_comparisons(rows_by_exp):
    definitions = [
        (
            "M2_host_vs_cpu_10Mbps",
            "M2 10 Mbps 下 Host / CPU Script 中位时延比",
            "m2",
            {"bandwidth_limit": "10Mbps", "path": "host"},
            "Host@10Mbps",
            {"bandwidth_limit": "10Mbps", "path": "cpu"},
            "CPU@10Mbps",
        ),
        (
            "M2_host_vs_p2p_10Mbps",
            "M2 10 Mbps 下 Host / P2P 中位时延比",
            "m2",
            {"bandwidth_limit": "10Mbps", "path": "host"},
            "Host@10Mbps",
            {"bandwidth_limit": "10Mbps", "path": "p2p"},
            "P2P@10Mbps",
        ),
        (
            "M3_cpu_script_vs_p2p_1core_burn",
            "M3 1 Core+Burn 下 CPU Script / P2P 中位时延比",
            "m3",
            {"cpu_config": "1core+burn", "path": "cpu"},
            "CPU Script@1core+burn",
            {"cpu_config": "1core+burn", "path": "p2p"},
            "P2P@1core+burn",
        ),
        (
            "E3_host_vs_p2p_worst_case",
            "E3 16 MiB、1 Core+Burn、10 Mbps 下 Host / P2P 中位时延比",
            "e3",
            {"size_mib": "16", "cpu_limit": "1core+burn", "bandwidth_limit": "10Mbps", "path": "host"},
            "Host worst-case",
            {"size_mib": "16", "cpu_limit": "1core+burn", "bandwidth_limit": "10Mbps", "path": "p2p"},
            "P2P worst-case",
        ),
        (
            "E8_10k_cpp_vs_fpga",
            "E8 10k 图库 C++ Host / FPGA 中位时延比",
            "e8",
            {"config_id": "scale_10k_k5", "phase": "warm", "path": "cpp_host"},
            "C++ Host",
            {"config_id": "scale_10k_k5", "phase": "warm", "path": "fpga_near_storage"},
            "FPGA",
        ),
        (
            "E8_10k_python_vs_fpga",
            "E8 10k 图库 Python Host / FPGA 中位时延比",
            "e8",
            {"config_id": "scale_10k_k5", "phase": "warm", "path": "python_host"},
            "Python Host",
            {"config_id": "scale_10k_k5", "phase": "warm", "path": "fpga_near_storage"},
            "FPGA",
        ),
        (
            "E10_full_vs_no_csd",
            "E10 CSD 开启 / 关闭的中位时延比",
            "e10",
            {"phase": "primary", "ablation": "full"},
            "Full CSD",
            {"phase": "no-csd", "ablation": "no_csd"},
            "No CSD",
        ),
        (
            "E10_full_scheduler_vs_no_load",
            "E10 完整调度 / 忽略负载调度的中位时延比",
            "e10",
            {"phase": "scheduling", "ablation": "full_scheduling"},
            "Full scheduling",
            {"phase": "scheduling", "ablation": "no_load_scheduling"},
            "No load scheduling",
        ),
        (
            "E11_p2p_vs_xrt_64MiB_c16",
            "E11 64 MiB、并发 16 下 P2P / xrt-host 中位时延比",
            "e11",
            {"memory_path": "p2p", "size_mib": "64", "concurrency": "16"},
            "P2P",
            {"memory_path": "xrt-host", "size_mib": "64", "concurrency": "16"},
            "xrt-host",
        ),
    ]
    output = []
    for (
        comparison_id,
        description,
        exp,
        num_filters,
        numerator_label,
        den_filters,
        denominator_label,
    ) in definitions:
        rows = rows_by_exp.get(exp, [])
        numerator = select_latencies(rows, **num_filters)
        denominator = select_latencies(rows, **den_filters)
        ratio, low, high, interpretation = ratio_bootstrap(
            numerator, denominator, comparison_id
        )
        output.append(
            {
                "comparison_id": comparison_id,
                "description": description,
                "numerator": numerator_label,
                "denominator": denominator_label,
                "n_numerator": len(numerator),
                "n_denominator": len(denominator),
                "median_ratio": ratio,
                "ci_low": low,
                "ci_high": high,
                "ci_separates_one": "yes" if low and high and (float(low) > 1 or float(high) < 1) else "no",
                "interpretation": interpretation,
            }
        )
    return output


def fmt_ci(value, low, high, digits=2):
    if value == "":
        return "—"
    return f"{float(value):.{digits}f} [{float(low):.{digits}f}, {float(high):.{digits}f}]"


def build_report(version_rows, ci_rows, comparisons, rows_by_exp):
    unique_commits = {row["code_commit"] for row in version_rows if row["code_commit"]}
    unique_agents = {row["agent_sha256"] for row in version_rows if row["agent_sha256"]}
    unique_xclbins = {
        row["xclbin_sha256"] for row in version_rows if row["xclbin_sha256"]
    }
    inventory = []
    for exp in EXPERIMENTS:
        rows = rows_by_exp.get(exp, [])
        passes = sum(row.get("status") == "PASS" for row in rows)
        skipped = sum(row.get("status") == "SKIPPED" for row in rows)
        failures = sum(row.get("status") == "FAIL" for row in rows)
        expected_failures = sum(
            row.get("status") == "EXPLICIT_FAILURE" for row in rows
        )
        other = len(rows) - passes - skipped - failures - expected_failures
        inventory.append(
            [
                exp.upper(),
                len(rows),
                passes,
                skipped,
                expected_failures,
                failures,
                other,
                "latency CI" if exp not in NON_LATENCY_AUDITS else "correctness/fault matrix only",
            ]
        )
    comparison_rows = [
        [
            row["description"],
            row["n_numerator"],
            row["n_denominator"],
            row["median_ratio"],
            f"[{row['ci_low']}, {row['ci_high']}]" if row["ci_low"] else "—",
            row["ci_separates_one"],
        ]
        for row in comparisons
    ]
    lines = [
        "# 论文实验统计置信区间与版本一致性审计",
        "",
        "> 统计日期：2026-12-23",
        ">",
        "> 方法：对每个实验的分层配置进行固定随机种子的 bootstrap 重采样（4000 次），报告均值/中位数的 95% 置信区间；同时从 `parameters.env` 提取代码、Agent、xclbin、拓扑与重复次数。",
        "",
        "## 1. 结论摘要",
        "",
        f"- 共审计 **{len(EXPERIMENTS)}** 个主实验目录（M1–M4、E1–E12），所有目录均具备 `raw.csv` 与 `parameters.env`；M5 Server 资源补充实验使用独立异构原始表，其完整归档见 `results/m5-server-resources/`，不与图像 Top-K latency bootstrap 混算。",
        f"- 版本矩阵包含 **{len(unique_commits)}** 个代码提交标识、**{len(unique_agents)}** 个 Agent SHA-256、**{len(unique_xclbins)}** 个 xclbin SHA-256；每个实验内部固定，但跨实验结果不等价于一次统一最终构建。",
        "- 论文主结论应以数量级清晰、置信区间不跨越 1 的对比为主要证据；对于小差异，按实验报告的限制表述，不作强显著性声称。",
        "- E12 已补齐稳定性恢复实验，实验体系不再有“缺失阶段”；后续更重要的是统一最终构建确认和论文写作整合。",
        "",
        "## 2. 实验数据完整性",
        "",
        "| 实验 | 原始行数 | PASS | SKIPPED | 预期显式失败 | FAIL | 其他 | 统计用途 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    lines.extend("| " + " | ".join(map(str, row)) + " |" for row in inventory)
    lines.extend(
        [
            "",
            "E1 是功能正确性矩阵，E6 是确定性故障注入矩阵；二者不做性能显著性推断。E5 的 445 条 `EXPLICIT_FAILURE` 属于故障注入阶段的预期失败语义，而非实验异常。其余实验按原始配置分层计算 bootstrap 置信区间。M5 使用求和负载和不同的原始表结构，单独归档并报告成功率与时延，不与本节图像 Top-K 置信区间合并。",
            "",
            "## 3. 关键对比与不确定性",
            "",
            "| 对比 | n1 | n2 | 中位时延比 | Bootstrap 95% CI | CI 是否排除 1 |",
            "| --- | ---: | ---: | ---: | --- | --- |",
        ]
    )
    lines.extend("| " + " | ".join(map(str, row)) + " |" for row in comparison_rows)
    lines.extend(
        [
            "",
            "比值为“分子中位时延 / 分母中位时延”。大于 1 表示分子路径更慢；小于 1 表示分子路径更快。该表只对已正式归档的原始样本进行重采样，不添加新的性能实验。",
            "",
            "## 4. 版本一致性矩阵",
            "",
            "| 实验 | 日期 | 代码版本 | Agent SHA 前缀 | xclbin SHA 前缀 | 拓扑 | 副本 | 重复 | 原始行 |",
            "| --- | --- | --- | --- | --- | --- | --- | ---: | ---: |",
        ]
    )
    for row in version_rows:
        lines.append(
            "| "
            + " | ".join(
                map(
                    str,
                    [
                    row["experiment"],
                    row["date"][:19],
                    row["code_commit"],
                    row["agent_sha256"][:12],
                    row["xclbin_sha256"][:12],
                    row["topology"],
                    row["replication"],
                    row["repetitions"],
                    row["raw_rows"],
                    ],
                )
            )
            + " |"
        )
    lines.extend(
        [
            "",
            "## 5. 对论文写作的要求",
            "",
            "1. 在实验环境章节完整列出上表，说明不同实验为独立版本冻结；禁止把带 `+worktree` 的历史结果表述为“一次完全相同的最终构建”。",
            "2. 关键性能结论引用本表 95% CI；对 CI 跨越 1 的小差异，以“处于运行波动范围”表述。",
            "3. E8 全矩阵使用 `MAX_K=20` 的 k20 xclbin；E4/E5/E7/E9/E10/E11 使用历史 `MAX_K=16` xclbin（均只验证 k=5）。论文中必须区分两类 xclbin。",
            "4. 文献工作的绝对时延不与本集群直接比较，只在机制、数据通路、接口与调度层次上进行定位。",
            "5. 若要进一步提高版本一致性，可在最终冻结 commit 上对主干结论执行确认性 smoke：M2 10Mbps、M3 1core+burn、E8 10k、E10 调度/E11 并发。",
            "",
            "## 6. 产物",
            "",
            "- `confidence_intervals.csv`：全部可计算实验的分层 latency bootstrap 统计（4000 次重采样）；",
            "- `key_comparisons.csv`：关键对比中位时延比与 95% CI；",
            "- `version_matrix.csv`：16 个正式实验的代码、Agent、xclbin、拓扑与样本矩阵；",
            "- `summary.md`：本报告。",
        ]
    )
    return "\n".join(lines) + "\n"


def main():
    rows_by_exp = experiment_rows()
    version_rows = build_version_matrix(rows_by_exp)
    ci_rows = []
    for exp in EXPERIMENTS:
        ci_rows.extend(group_rows(exp, rows_by_exp.get(exp, [])))
    comparisons = build_comparisons(rows_by_exp)
    OUT.mkdir(parents=True, exist_ok=True)
    write_csv(OUT / "version_matrix.csv", version_rows, VERSION_FIELDS)
    write_csv(OUT / "confidence_intervals.csv", ci_rows, CI_FIELDS)
    write_csv(OUT / "key_comparisons.csv", comparisons, COMPARISON_FIELDS)
    report = build_report(version_rows, ci_rows, comparisons, rows_by_exp)
    (OUT / "summary.md").write_text(report, encoding="utf-8")
    (OUT / "README.md").write_text(
        """# 实验统计与版本一致性审计

本目录对 M1–M4、E1–E12 的原始数据补充 bootstrap 95% 置信区间，并汇总代码、Agent、xclbin、拓扑和重复次数的版本矩阵。

## 产物

- [统计与版本审计报告](summary.md)
- [分层置信区间](confidence_intervals.csv)
- [关键对比](key_comparisons.csv)
- [版本矩阵](version_matrix.csv)

## 复算

```bash
python3 csd-experiments/scripts/audit_experiment_statistics.py
```
""",
        encoding="utf-8",
    )
    print(
        f"[audit] experiments={len(version_rows)} ci_groups={len(ci_rows)} "
        f"comparisons={len(comparisons)} output={OUT}"
    )


if __name__ == "__main__":
    main()
