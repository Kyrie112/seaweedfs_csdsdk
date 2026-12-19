# E6 一致性与故障注入

本目录保存 E6 正式结果。实验在 tan09 storage-only、tan10/tan11 CSD 的三副本混合集群上，验证并发生成/覆盖/删除、`stale_range`、compaction、版本 lease 与延迟 GC、agent/volume 故障和新旧协议混部。

## 核心结果

- [正式实验报告](summary.md)
- [原始测量数据](raw.csv)
- [聚合统计](summary.csv)
- [故障注入矩阵](fault-matrix.csv)
- [数据清单](dataset-manifest.json)
- [阶段安全性](figures/e6_phase_safety.svg)
- [恢复时延](figures/e6_recovery_latency.svg)
- [版本生命周期](figures/e6_version_lifecycle.svg)

## 结果摘要

- 共 **69** 条实例：**66 PASS、3 SKIPPED、0 FAIL**；可执行请求通过率 **100.0%**；
- 静默错误数为 **0**；强制 stale 检测返回 409 + `stale_range`，默认重试全部恢复为完整快照 A；
- 并发覆盖只返回完整 A 或完整 B；并发删除后所有读取均确认路径不存在；
- 单卷 compaction 观察到 generation 递增，计算期间与 compaction 后均返回完整 B；
- **3/3** 个 lease 目标未被回收，释放后 **3/3** 个目标 generation 被正常回收；
- 停止 tan10 agent 后 **3/3** 请求通过故障切换成功；停止 tan10 volume 后 **3/3** 请求使用健康副本成功；
- 混合协议场景 **6/6** 通过，没有出现静默错误。

## 配套入口

- [E6 实验手册](../../../docs/experiment-playbooks/10-E6-一致性故障注入.md)
- [实验结果索引](../README.md)
