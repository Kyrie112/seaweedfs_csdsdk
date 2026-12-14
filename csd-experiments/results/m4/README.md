# M4 真实图片应用动机结果

本目录保存 M4 正式实验材料。M4 使用 5,000 张真实 CIFAR-10 图像和 20 个留出查询，比较 Python Host、优化 C++ Host 与 FPGA Near-Storage 三条路径。

## 核心结果

- [正式实验总结](summary.md)
- [Warm 端到端时延图](figures/m4_warm_latency.svg)
- [外部传输量图](figures/m4_transfer_bytes.svg)

## 结果摘要

- warm 测量：180/180 通过；
- cold 测量：3/3 通过；
- FPGA warm 中位时延：315.099 ms；
- 优化 C++ Host 中位时延：329.487 ms；
- Python Host 中位时延：6796.622 ms；
- FPGA 每次返回 48 B，完整图库为 20,480,000 B；
- FPGA 路径全部达到 2/2 chunk direct hit，`cache_hits=0`；
- 20 个查询的平均 precision@5：0.340。

## 文件说明

| 文件 | 用途 |
| --- | --- |
| `summary.md` | 研究问题、方法、环境、正确性、冷热结果和讨论 |
| `parameters.env` | 图库、查询、路径、集群和版本参数 |
| `raw.csv` | 183 条 cold/warm 逐查询测量 |
| `summary.csv` | 按 cache state 与路径聚合的统计 |
| `reference-result.txt` | 20 个查询的独立参考 Top-5 |
| `dataset-manifest.json` | 图库、查询、chunk 和哈希清单 |
| `run.log` | 完整运行日志 |
| `figures/` | 论文图表 |

## 配套入口

- [Motivation M1–M4 综合总结](../../reports/motivation/Motivation实验阶段总结-M1-M4.md)
- [实验报告目录](../../reports/README.md)
- [M4 执行手册](../../../docs/experiment-playbooks/04-M4-真实应用动机.md)

上级索引：[实验结果与原始数据索引](../README.md)。
