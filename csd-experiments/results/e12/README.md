# E12 稳定性与恢复

本目录保存 E12 在组件重启、CSD 端点中断与强制超时下的恢复实验，验证安全降级、显式失败和重新恢复原生 CSD 行为。

## 核心产物

- [正式实验报告](summary.md)
- [全部原始测量](raw.csv)
- [状态汇总](summary.csv)
- [逐轮恢复时间](recovery.csv)
- [场景汇总](scenario_summary.csv)
- [实验参数](parameters.env)
- [chunk/副本布局](layouts.json)
- [恢复时间图](figures/e12_recovery_time.svg)
- [故障响应分类图](figures/e12_fault_outcomes.svg)
- [恢复前后时延图](figures/e12_latency_recovery.svg)

## 配套入口

- [E12 实验手册](../../../docs/experiment-playbooks/16-E12-稳定性与恢复.md)
- [实验结果索引](../README.md)
