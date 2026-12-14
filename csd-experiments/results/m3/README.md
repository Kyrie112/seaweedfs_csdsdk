# M3 Server CPU 竞争敏感性结果

本目录保存 M3 正式实验材料。M3 固定 176 MiB 图库和无限带宽，对 tan10 的 master、filer、volume 及 CPU Script 子进程施加 unlimited、2 Core、1 Core、1 Core+Burn 四档 CPU 约束。

## 核心结果

- [正式实验总结](summary.md)
- [CPU 配置—端到端时延图](figures/m3_latency_vs_cpu.svg)

## 文件说明

| 文件 | 用途 |
| --- | --- |
| `summary.md` | 研究问题、CPU 限制方法、正确性和性能结论 |
| `parameters.env` | 节点、CPU 亲和性、Burner 和实验版本 |
| `cpu-config.csv` | 各服务线程的 CPU 亲和性验证记录 |
| `raw.csv` | 每次测量原始数据 |
| `summary.csv` | 各路径和 CPU 配置的汇总统计 |
| `reference-result.txt` | 独立参考 Top-5 |
| `dataset-manifest.json` | 图库、查询和分块信息 |
| `run.log` | 完整运行日志 |

上级索引：[实验结果](../README.md)；动机综合总结：[Motivation 实验阶段总结](../../reports/motivation/Motivation实验阶段总结-M1-M3.md)。
