# E2 数据通路微基准

本目录保存真实图像 Top-K 算子在 SmartSSD 本地 agent 边界上的正式数据通路微基准。实验比较 P2P 映射与 XRT host-buffer 两种内存放置，以及 buffered、`O_DIRECT`、`mincore` 自适应三种页缓存策略。

## 核心结果

- [正式实验报告](summary.md)
- [原始测量记录](raw.csv)
- [聚合统计](summary.csv)
- [分阶段占比图](figures/e2_stage_breakdown.svg)
- [Cold/Warm 对比图](figures/e2_cold_warm_latency.svg)
- [规模与延迟曲线](figures/e2_scale_warm.svg)

## 结果摘要

- 总计 576/576 条测量通过，失败 0 条；
- 4 MiB warm 对齐时 XRT host-buffer 为 33.7 ms，64 MiB 起 `p2p-direct`（501.2 ms）开始反超；
- 256 MiB warm 时 `p2p-buffered` 为 50826.4 ms，XRT host-buffer 为 2253.4 ms，`p2p-auto` warm 为 50878.5 ms；
- 256 MiB 对齐 warm 最快路径为 **P2P direct**（1456.8 ms）；
- 256 MiB 对齐 cold 时 P2P auto（1453.6 ms）与 P2P direct（1457.9 ms）在 0.5% 内持平；
- `p2p-auto` 能正确依据页缓存驻留状态切换 `cache`/`direct`，但 warm 路径受 P2P 映射写入成本制约；全局最优需要同时考虑内存放置与请求规模；
- 真实 needle 布局相对 aligned 仅增加 512 B 对齐窗口读取，4 MiB 与 256 MiB 下分别占 0.0122% 与 0.000191%。

## 文件说明

| 文件 | 用途 |
| --- | --- |
| `summary.md` | 正式结果、假设、分阶段分析、学术讨论和结论 |
| `raw.csv` | 576 条正式测量记录 |
| `summary.csv` | 按路径、缓存状态、布局和规模聚合的统计 |
| `parameters.env` | 版本、硬件哈希、拓扑、CPU 亲和性和总体计数 |
| `dataset-manifest.json` | 四档载荷与两种布局的路径、偏移、大小和哈希 |
| `reference-result.txt` | 四档独立 Top-5 参考结果 |
| `figures/` | 归一化阶段占比图、cold/warm 对比图与 warm 规模曲线 |
| `run.log` | 构建、部署、路径切换和正式执行日志 |
| `agent-*.log` | 四条路径的 FPGA 就绪信息与逐请求分阶段日志 |

## 配套入口

- [实验执行手册](../../../docs/experiment-playbooks/06-E2-数据通路微基准.md)
- [实验结果索引](../README.md)

上级索引：[实验结果与原始数据索引](../README.md)。
