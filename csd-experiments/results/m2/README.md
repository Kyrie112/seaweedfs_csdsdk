# M2 网络带宽敏感性结果

本目录保存 M2 正式实验材料。M2 固定 176 MiB 图库，对客户端下行带宽施加 unlimited、1000、100、50、20、10 Mbps 六档限制，比较 Host、CPU Script 和 P2P 三条路径。

## 核心结果

- [正式实验总结](summary.md)
- [带宽—时延曲线](figures/m2_latency_vs_bandwidth.svg)
- [带宽—加速比曲线](figures/m2_speedup_vs_bandwidth.svg)

## 文件说明

| 文件 | 用途 |
| --- | --- |
| `summary.md` | 研究问题、限速校验、正确性和性能结论 |
| `parameters.env` | 固定负载、限速档位和实验版本 |
| `bandwidth-calibration.csv` | 标称带宽与实际传输速率校验 |
| `raw.csv` | 每次测量原始数据 |
| `summary.csv` | 各路径和带宽档位的汇总统计 |
| `reference-result.txt` | 独立参考 Top-5 |
| `dataset-manifest.json` | 图库、查询和分块信息 |
| `run.log` | 完整运行日志 |

上级索引：[实验结果](../README.md)；动机综合总结：[Motivation 实验阶段总结](../../reports/motivation/Motivation实验阶段总结-M1-M4.md)。
