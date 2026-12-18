# E3 主机计算与近存计算对比

本目录保存 E3 正式 CPU × 带宽实验数据。实验在客户端主机侧施加 CPU 与下行带宽限制，比较 Host C++、SeaweedFS CPU Script、P2P direct 和 P2P auto 四条路径。

## 核心结果

- [正式实验报告](summary.md)
- [原始测量记录](raw.csv)
- [聚合统计](summary.csv)
- [时延热力图](figures/e3_latency_heatmap.svg)
- [加速比热力图](figures/e3_speedup_heatmap.svg)
- [阶段耗时图](figures/e3_stage_breakdown.svg)

## 结果摘要

- 总计 500/500 条测量通过，失败 0 条；
- 主矩阵：16 MiB、4 CPU 档 × 5 带宽档 × 4 路径 × 5 次 = 400 条；
- 规模确认：16/64/176/256 MiB，unlimited/unlimited，4 路径 × 5 次 = 80 条；
- 最坏组合确认：64 MiB、1 Core+Burn、10 Mbps，4 路径 × 5 次 = 20 条；
- 10 Mbps 下 Host 为 13529.9 ms，CPU Script/P2P direct/auto 为 252.3/294.7/273.1 ms；
- unlimited 带宽下 Host 在 `1 Core+Burn` 时从 259.1 ms 增至 1636.8 ms，而 CPU Script/P2P direct/auto 为 329.3/391.6/338.2 ms；
- unlimited/unlimited 256 MiB 下 CPU Script 为 554.0 ms，Host 为 3952.6 ms，P2P direct 为 4460.1 ms；auto 在 256 MiB 命中页缓存时退化至 52972.2 ms；
- auto 执行模式分布：`fpga-auto-cache`=10, `fpga-auto-direct`=105, `fpga-auto-mixed`=10；未发生 CPU `hosttopk` 回退；
- 详细讨论见 [summary.md](summary.md)。

## 文件说明

| 文件 | 用途 |
| --- | --- |
| `summary.md` | 正式结果、资源校准、矩阵、规模与学术讨论 |
| `raw.csv` | 500 条正式测量记录 |
| `summary.csv` | 按运行阶段、CPU、带宽、规模与路径聚合 |
| `parameters.env` | 版本、哈希、拓扑、矩阵和资源限制参数 |
| `reference-result.txt` | 四档 CIFAR-10 独立 Top-5 参考 |
| `figures/` | 时延热力图、加速比热力图与阶段耗时图 |
| `run.log` | 双集群部署、切换、测量与分析日志 |

## 配套入口

- [E3 实验手册](../../../docs/experiment-playbooks/07-E3-主机与近存计算对比.md)
- [实验结果索引](../README.md)
