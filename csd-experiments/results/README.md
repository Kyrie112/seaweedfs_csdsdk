# 实验结果与原始数据索引

本目录保存可计算存储实验的正式结果、原始测量数据、运行参数和绘图产物。正式实验采用可追溯目录结构；历史探索实验数据保留在根目录，通过文件名和报告交叉定位。

## 正式实验结果

| 阶段 | 研究问题 | 结果入口 |
| --- | --- | --- |
| M1 | 完整数据搬运是否是主要成本 | [M1 数据搬运成本分解](m1/README.md) |
| M2 | 客户端网络带宽受限时，存储侧执行能否消除瓶颈 | [M2 网络带宽敏感性](m2/README.md) |
| M3 | Server CPU 受限时，CPU Script 与 FPGA 路径的差异 | [M3 CPU 竞争敏感性](m3/README.md) |
| M4 | 多查询真实图片应用的正确性、时延与传输量 | [M4 真实图片应用动机](m4/README.md) |
| E1 | 多接口、跨块、压缩回退、对齐与错误路径语义正确性 | [E1 功能正确性与语义等价性](e1/README.md) |
| E2 | 真实图像算子下 P2P/XRT、缓存状态与 4–256 MiB 规模交叉 | [E2 数据通路微基准](e2/README.md) |
| E3 | 客户端 CPU×带宽压力下 Host、CPU Script、P2P 与 auto 对比 | [E3 主机计算与近存计算对比](e3/README.md) |

M1–M3 每档、每路径重复 5 次；M4 使用 20 个查询、每查询、每路径重复 3 次，并单独记录 cold start。E1 进一步覆盖多接口、多 chunk、压缩回退、对齐与异常路径，共 203 条正确性检查。E2 在 SmartSSD 本地 agent 边界完成 4 条路径 × 2 种缓存状态 × 2 种布局 × 4 档规模 × 9 次重复，共 576 条端到端测量，并区分了 agent 内部执行跨度、请求尾部开销和端到端时延。E3 在客户端主机侧施加 4 档 CPU 与 5 档下行带宽限制，完成 500 条分层矩阵测量，覆盖 Host C++、CPU Script、P2P direct、P2P auto 与 16–256 MiB 数据规模。

## 数据分类

| 文件或模式 | 内容 |
| --- | --- |
| `m1/`–`m4/` | 正式 Motivation 实验的参数、原始记录、汇总结果和图表 |
| `e1/` | 功能正确性、接口等价性、回退与异常路径矩阵 |
| `e2/` | 数据通路微基准的参数、原始记录、聚合统计、数据集清单、三张图和正式总结 |
| `e3/` | 主机/近存 CPU×带宽矩阵、规模确认、最坏组合、三张图和正式总结 |
| `image_search*.csv`、`cifar10_real_image_search*.csv` | 早期图像检索规模、描述子维度和 Top-K 实验 |
| `cifar10_fpga_*.csv`、`cifar10_fpga_*.log` | FPGA 算子功能、性能、并发与多 chunk 验证 |
| `results*.csv`、`confirm_*.csv` | 主机计算、计算下沉和 Server 资源限制实验 |
| `results_csd_contention.csv` | CSD 算子部署与 CPU 争抢实验 |
| `phase1_*.csv`、`phase1_*summary.txt` | P2P、页缓存策略和调度路径验证 |
| `consistency_*.csv`、`m4_matrix.csv` | 一致性不变量、故障注入与版本回收验证 |
| `m2_*.csv`、`m3_multinode.csv`、`mixed_cluster_image_search.csv` | 多节点混部和后续补强实验 |

## 正式实验目录约定

每个 `mN/` 目录包含：

- `summary.md`：实验结论、方法、数据表、讨论，以及“本阶段实验验证了什么”的结论与边界；
- `parameters.env`：实验时间、代码版本、数据集和硬件参数；
- `raw.csv`：逐次测量原始数据；
- `summary.csv`：按配置聚合的统计结果；
- `reference-result.txt`：独立参考实现输出；
- `dataset-manifest.json`：数据集记录、哈希和查询信息；
- `run.log`：实验运行日志；
- `figures/`：由结果数据生成的论文图表。

## 相关索引

- [Motivation 实验阶段总结](../reports/motivation/README.md)
- [实验报告总索引](../reports/README.md)
- [实验设计与评估方案](../../docs/experiments/README.md)
- [论文图表模块](../scripts/paper_figure_style.py)

原始 CSV 和日志由实验脚本生成，不应手工修改；结论性解释应写入对应 `summary.md` 或实验报告。
