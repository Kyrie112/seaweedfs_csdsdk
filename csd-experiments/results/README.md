# 实验结果与原始数据索引

本目录保存可计算存储实验的正式结果、原始测量数据、运行参数和绘图产物。正式实验采用可追溯目录结构；历史探索实验数据保留在根目录，通过文件名和报告交叉定位。

## 正式实验结果

| 阶段 | 研究问题 | 结果入口 |
| --- | --- | --- |
| M1 | 完整数据搬运是否是主要成本 | [M1 数据搬运成本分解](m1/README.md) |
| M2 | 客户端网络带宽受限时，存储侧执行能否消除瓶颈 | [M2 网络带宽敏感性](m2/README.md) |
| M3 | Server CPU 受限时，CPU Script 与 FPGA 路径的差异 | [M3 CPU 竞争敏感性](m3/README.md) |
| M4 | 多查询真实图片应用的正确性、时延与传输量 | [M4 真实图片应用动机](m4/README.md) |
| M5 | Server 上传带宽、CPU 配额与并发 offload 的补充资源边界 | [M5 Server 资源补充实验](m5-server-resources/README.md) |
| E1 | 多接口、跨块、压缩回退、对齐与错误路径语义正确性 | [E1 功能正确性与语义等价性](e1/README.md) |
| E2 | 真实图像算子下 P2P/XRT、缓存状态与 4–256 MiB 规模交叉 | [E2 数据通路微基准](e2/README.md) |
| E3 | 客户端 CPU×带宽压力下 Host、CPU Script、P2P 与 auto 对比 | [E3 主机计算与近存计算对比](e3/README.md) |
| E4 | 多 chunk 与 fan-out 并发扩展、聚合开销及饱和点 | [E4 跨 chunk 与 fan-out 扩展](e4/README.md) |
| E5 | 四类副本调度、负载均衡与 CSD agent 故障切换 | [E5 异构副本调度对比](e5/README.md) |
| E6 | 并发更新、stale、compaction、版本 lease/GC、节点故障与协议混部下的一致性安全 | [E6 一致性与故障注入](e6/README.md) |
| E7 | 页缓存状态感知、Auto 路径选择、探测开销与缓存自举边界 | [E7 自适应缓存策略](e7/README.md) |
| E8 | CIFAR-10 真实图库 1k/5k/10k、chunk、Top-K、Python/C++/FPGA 与返回流量应用实验 | [E8 真实图片 Top-K](e8/README.md) |
| E9 | 八规模点 Host/CSD 成本拟合、留出验证、外部复核与 break-even 边界 | [E9 下沉成本模型验证](e9/README.md) |
| E10 | 跨 chunk、CSD、P2P、自适应、能力/负载调度、版本化与 Top-K 分层归并的真实机制消融 | [E10 机制消融实验](e10/README.md) |
| E11 | 64/256 MiB × 1/4/8/16 并发的 P50–P999、CSD 公平性与 CPU/RSS/NVMe 资源开销 | [E11 尾延迟与资源开销](e11/README.md) |
| E12 | Agent/Volume/Filer 重启、CSD 端点中断、强制超时与恢复时间 | [E12 稳定性与恢复](e12/README.md) |
| 统计审计 | 全实验 bootstrap 95% CI、关键对比与版本一致性 | [实验统计与版本矩阵](statistics/README.md) |

M1–M3 每档、每路径重复 5 次；M4 使用 20 个查询、每查询、每路径重复 3 次，并单独记录 cold start。M5 将既有 Server 上传带宽、CPUQuota 与并发 offload 原始数据正式归档：2 Core + 1 MiB/s 下 Host 178.328 s、offload 17.559 s（10.16×），32/2/1 Core 正常配额均可完成单请求，但 1 Core 并发 2 与 2 Core 并发 4 均失败。E1 进一步覆盖多接口、多 chunk、压缩回退、对齐与异常路径，共 203 条正确性检查。E2 在 SmartSSD 本地 agent 边界完成 4 条路径 × 2 种缓存状态 × 2 种布局 × 4 档规模 × 9 次重复，共 576 条端到端测量。E3 在客户端主机侧施加 4 档 CPU 与 5 档下行带宽限制，完成 500 条分层矩阵测量。E4 完成 2 算子 × 5 档 chunk 数 × 4 档 fan-out × 5 次重复，共 200 条测量。E5 完成 2400 条调度与故障切换请求。E6 完成 69 条一致性实例，结果为 66 PASS、3 SKIPPED、0 FAIL。E7 完成 156 条自适应缓存测量。E8 完成 CIFAR-10 1k/5k/10k、chunk 1/4/5/8、k=1/5/20 共 1159/1159 精确匹配，10k 图库 FPGA 相对 Python/C++ Host 加速 13.55×/1.24×，返回流量由 39.06 MiB 降至 48 B。E9 完成八规模点 96 条成本模型测量，留出最大 MAPE 2.88%、E3 外部验证 MAPE 0.66%。E10 完成 180/180 条机制消融。E11 完成 1600/1600 条并发尾延迟与资源请求，CSD 公平性 Jain≥0.992。E12 完成 5 类故障 × 3 轮共 160/160 PASS，0 静默错误，15/15 次恢复原生 CSD；修复阶段服务恢复 P50 为 1.62–2.41 s。统计审计对全部正式实验计算了 bootstrap 95% CI 并生成版本矩阵。

## 数据分类

| 文件或模式 | 内容 |
| --- | --- |
| `m1/`–`m4/` | 正式 Motivation 实验的参数、原始记录、汇总结果和图表 |
| `m5-server-resources/` | Server 上传带宽、CPUQuota 并发与 CPU×带宽校正表的正式补充归档 |
| `e1/` | 功能正确性、接口等价性、回退与异常路径矩阵 |
| `e2/` | 数据通路微基准的参数、原始记录、聚合统计、数据集清单、三张图和正式总结 |
| `e3/` | 主机/近存 CPU×带宽矩阵、规模确认、最坏组合、三张图和正式总结 |
| `e4/` | 1–32 chunk × 1/2/4/8 fan-out 的 Sum/Top-K 扩展矩阵、正确性矩阵、聚合开销和两张扩展曲线 |
| `e5/` | Random/CSD/CSD+load/failover 四策略、并发尾延迟、节点分布、Jain 指数、故障切换表和三张对比图 |
| `e6/` | 一致性快照、stale/retry、并发覆盖删除、compaction、lease/GC、agent/volume 与混合版本矩阵及三张验证图 |
| `e7/` | buffered/direct/auto × cold/partial50/hot、探测开销与缓存自举矩阵及三张图 |
| `e8/` | 1k/5k/10k 图库 × 1/4/5/8 chunk × k=1/5/20、三基线、冷启动、返回流量与三张图 |
| `e9/` | 八规模点成本模型、留出/外部验证、交叉点表、临界算力表与 break-even 相图 |
| `e10/` | 八类机制消融、自适应策略 cold/hot 矩阵、并发调度对照、三张图和正式总结 |
| `e11/` | 64/256 MiB × 1/4/8/16 并发尾延迟、P2P/xrt-host 资源曲线、CSD 公平性与三节点原始采样 |
| `e12/` | Agent/端点/Volume/Filer 重启、CSD 超时、恢复时间与三张稳定性图 |
| `statistics/` | 全实验置信区间、关键对比、版本矩阵与统计审计报告 |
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
