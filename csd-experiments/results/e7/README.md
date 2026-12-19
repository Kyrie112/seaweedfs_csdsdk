# E7 自适应缓存策略

本目录保存 E7 正式结果。实验在 tan11 SmartSSD 本地 agent 边界上，对 `buffered`、`direct`、`auto` 三种策略执行 4/16/64/256 MiB × cold/partial50/hot 的系统矩阵，并补充 compute-only 与普通读预热的缓存自举验证。

## 核心结果

- [正式实验报告](summary.md)
- [原始测量数据](raw.csv)
- [聚合统计](summary.csv)
- [策略矩阵](matrix.csv)
- [路径选择表](selection.csv)
- [探测开销表](probe-overhead.csv)
- [缓存自举表](bootstrap.csv)
- [数据清单](dataset-manifest.json)
- [Auto 与固定策略](figures/e7_auto_vs_reference.svg)
- [P2P 缓存路径惩罚](figures/e7_cache_penalty.svg)
- [缓存自举](figures/e7_bootstrap.svg)

## 结果摘要

- **156/156** 条测量通过，0 失败；Top-5 结果与独立参考一致；
- `auto` 路径选择准确率为 **100%**：cold/partial50 选择 direct，hot 与普通读预热后选择 cache；
- 探测开销为微秒至毫秒级，最大 P95 约 **8020 us**，探针错误为 **0**；
- 仅 compute 连续访问不能自举页缓存；普通 read 可以把整个窗口预热到 100% 驻留；
- 当前 P2P buffered/cache 路径比 direct 慢 **5.69–25.96 倍**，说明“状态选择正确”和“端到端最优”必须分开评估。

## 配套入口

- [E7 实验手册](../../../docs/experiment-playbooks/11-E7-自适应缓存策略.md)
- [实验结果索引](../README.md)
