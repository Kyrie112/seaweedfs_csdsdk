# E5 异构副本调度对比

本目录保存 E5 正式结果。实验在 tan09 storage-only、tan10/tan11 CSD 的三副本混合集群上，比较 Random、CSD-aware、CSD+load 与 CSD+load+failover 四种策略，并在停止主用 CSD agent 后验证故障切换。

## 核心结果

- [正式实验报告](summary.md)
- [原始测量数据](raw.csv)
- [聚合统计](summary.csv)
- [故障切换表](failover.csv)
- [数据清单](dataset-manifest.json)
- [命中率与可用性](figures/e5_hit_availability.svg)
- [尾延迟](figures/e5_tail_latency.svg)
- [负载均衡](figures/e5_load_balance.svg)

## 结果摘要

- 健康阶段 **1600/1600** 通过，故障阶段 **800/800** 为正确结果或显式失败；
- CSD-aware、CSD+load、CSD+load+failover 健康阶段 CSD 命中率均为 **100%**，Random 为 **65.2%**；
- 并发 8 下，CSD-aware 与 CSD+load 的请求分布分别为 tan10/tan11 **100% / 0%** 与 **50% / 50%**；
- CSD+load 相对 CSD-aware 在并发 16 下 P99 降低 **48.8%**；
- 停止 `192.168.0.10` 后，CSD+load+failover 成功率为 **100.0% / 100.0%**（并发 1/8），重试成功率 **100.0%**；
- 未启用 failover 的策略在故障阶段返回显式失败，没有静默错误；
- 满足“尾延迟不劣于随机”的验收要求（并发 16 的 P99 降低 11.7%）。

## 配套入口

- [E5 实验手册](../../../docs/experiment-playbooks/09-E5-副本调度对比.md)
- [实验结果索引](../README.md)
