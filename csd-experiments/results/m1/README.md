# M1 数据搬运成本分解结果

本目录保存 M1 正式实验的可复现材料。M1 比较完整图库下载、Server CPU Script 和 SmartSSD P2P 三条路径，覆盖 16、64、176、256 MiB 图库规模。

## 核心结果

- [正式实验总结](summary.md)
- [端到端时延图](figures/m1_end_to_end_latency.svg)
- [Host 阶段耗时分解](figures/m1_host_stage_breakdown.svg)
- [外部传输量对比](figures/m1_transfer_volume.svg)

## 文件说明

| 文件 | 用途 |
| --- | --- |
| `summary.md` | 研究问题、实验方法、正确性和性能结论 |
| `parameters.env` | 数据集、代码、硬件、路径和重复次数 |
| `raw.csv` | 每档规模、每条路径的逐次测量 |
| `summary.csv` | 各配置的聚合统计 |
| `reference-result.txt` | 独立参考 Top-5 |
| `dataset-manifest.json` | 图库和查询描述子清单 |
| `run.log` | 完整运行日志 |

上级索引：[实验结果](../README.md)；动机综合总结：[Motivation 实验阶段总结](../../reports/motivation/Motivation实验阶段总结-M1-M3.md)。
