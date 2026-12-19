# E4 跨 chunk 与 fan-out 扩展

本目录保存 E4 正式结果。实验在两个本地 NVMe CSD 节点和 3 副本布局上，对 1/4/8/16/32 chunk 与 1/2/4/8 fan-out 进行 Sum 和 Top-K 对比。

## 核心结果

- [正式实验报告](summary.md)
- [原始测量数据](raw.csv)
- [聚合统计](summary.csv)
- [正确性矩阵](correctness.csv)
- [数据清单](dataset-manifest.json)
- [fan-out 加速比](figures/e4_fanout_speedup.svg)
- [chunk 扩展曲线](figures/e4_chunk_scaling.svg)

## 结果摘要

- 正式测量 **200/200** 通过；
- 1 chunk、4/8/16/32 chunk 分别对应 4/32/64/128/256 MiB 文件；
- 每个 chunk 均验证为 3 个副本、2 个 CSD 计算副本；
- 32 chunk 下 Sum 中位时延：fan-out 1 为 **12710.9 ms**，fan-out 2 为 **6500.5 ms**，fan-out 8 为 **6464.5 ms**；
- 32 chunk 下 Top-K 中位时延：fan-out 1 为 **3998.5 ms**，fan-out 2 为 **2103.0 ms**，fan-out 8 为 **2074.9 ms**；
- 全部 8 个多 chunk 组合的经验饱和点均为 **fan-out=2**；
- 最大中位聚合耗时为 **0.086 ms**；聚合不是当前瓶颈；
- 当前单线程 agent 使有效扩展主要受可用 CSD 设备数量约束。

## 配套入口

- [E4 实验手册](../../../docs/experiment-playbooks/08-E4-跨块扩展性.md)
- [实验结果索引](../README.md)
