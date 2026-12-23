# Motivation 实验报告索引

本目录集中保存“为什么需要计算下沉”和“为什么需要进一步下沉到 SmartSSD”的证据链。建议先阅读 M1–M4 综合总结，再按需要查看各历史实验细节。

## 推荐入口

1. [Motivation 实验阶段总结（M1–M4）](Motivation实验阶段总结-M1-M4.md)：完整证据链、关键数据、图表和论文写作建议。
2. [M1 正式结果](../../results/m1/README.md)：完整图库回传成本。
3. [M2 正式结果](../../results/m2/README.md)：客户端网络带宽敏感性。
4. [M3 正式结果](../../results/m3/README.md)：Server CPU 竞争敏感性。
5. [M4 正式结果](../../results/m4/README.md)：多查询真实图片应用正确性、时延和传输量。
6. [M5 Server 资源补充实验](../../results/m5-server-resources/README.md)：Server 上传带宽、CPUQuota 并发与校正矩阵的正式归档。

## 支撑报告

- [主机计算与计算下沉对比实验](主机计算与计算下沉对比实验.md)：主机与 Server 侧执行的全网格对比。
- [服务端资源受限实验](服务端资源受限实验.md)：Server CPU 和上传带宽限制方法及数据。
- [服务端 CPU 与带宽受限实验](服务端CPU与带宽受限实验.md)：计算仅下沉至 Server 端时的瓶颈分析。
- [服务端 CPU 带宽时延表](服务端CPU带宽时延表.md)：CPU 配额与上传带宽组合结果。
- [CSD 算子部署与 CPU 争抢验证](CSD算子部署与CPU争抢验证.md)：CSD 算子部署和 CPU 争抢梯度。
- [CSD 争抢影响分析](CSD争抢影响分析.md)：资源受限对当前架构的影响总结。

上级索引：[实验报告总索引](../README.md)。
