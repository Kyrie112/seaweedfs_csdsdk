# E11 尾延迟与资源开销

本目录保存 E11 在并发 1/4/8/16、64/256 MiB、P2P/xrt-host 两通路下的尾延迟、资源与公平性正式结果。

## 核心产物

- [正式实验报告](summary.md)
- [1600 条请求原始记录](raw.csv)
- [逐单元尾延迟/资源汇总](summary.csv)
- [资源汇总](resource_summary.csv)
- [每个单元最慢 5 条请求](extremes.csv)
- [测量时间窗口](window.csv)
- [实验参数](parameters.env)
- [数据集清单](dataset-manifest.json)
- [独立参考结果](reference-result.txt)
- [尾延迟图](figures/e11_tail_latency.svg)
- [资源使用图](figures/e11_resource_usage.svg)
- [公平性图](figures/e11_fairness.svg)
- [原始资源采样](resources)

## 配套入口

- [E11 实验手册](../../../docs/experiment-playbooks/15-E11-尾延迟与资源开销.md)
- [实验结果索引](../README.md)
