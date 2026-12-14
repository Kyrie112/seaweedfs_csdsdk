# 实验报告与论文材料索引

本目录集中存放 SeaweedFS + SmartSSD 项目的实验报告、系统验证材料、研究设计和论文写作材料。文档按研究阶段与用途分为六类，避免在根目录平铺。

## 目录结构

```text
reports/
├── motivation/           # 研究动机与资源瓶颈实验
├── image-search/         # 图像检索算子设计与实验
├── system-validation/    # 部署、接口、跨块与系统能力验证
├── research-design/      # 一致性证明与成本模型设计
├── project-summary/      # 项目总览与毕业论文初稿
└── planning/             # 后续工作价值与选题规划
```

## 推荐阅读顺序

1. [项目总览汇报](project-summary/项目总览汇报.md)：快速了解系统背景、完成工作与核心结论；
2. [Motivation 实验阶段总结（M1–M4）](motivation/Motivation实验阶段总结-M1-M4.md)：理解为什么需要面向网络的存储侧计算和面向计算设备的进一步下沉；
3. [真实图片以图搜图硬件算子设计与实验结果](image-search/真实图片以图搜图硬件算子设计与实验结果.md)：查看核心算子的硬件实现与正确性验证；
4. [阶段一验证报告-对齐通路与调度加固](system-validation/阶段一验证报告-对齐通路与调度加固.md)：查看系统实现与真机验证；
5. [毕业论文初稿](project-summary/毕业论文初稿.md)：获取面向论文写作的完整论述与实验材料。

## [Motivation 实验](motivation/README.md)

- [Motivation 实验阶段总结（M1–M4）](motivation/Motivation实验阶段总结-M1-M4.md)：数据搬运、网络带宽、Server CPU 与真实应用四项动机实验的综合证据链，**本阶段的总结入口**。
- [主机计算与计算下沉对比实验](motivation/主机计算与计算下沉对比实验.md)：主机计算与计算下沉的全网格对比。
- [服务端资源受限实验](motivation/服务端资源受限实验.md)：Server 端 CPU 与带宽受限实验。
- [服务端 CPU 与带宽受限实验](motivation/服务端CPU与带宽受限实验.md)：计算仅下沉至 Server 端时的资源瓶颈分析。
- [服务端 CPU 带宽时延表](motivation/服务端CPU带宽时延表.md)：Server CPU 配额与上传带宽组合实验的时延表。
- [CSD 算子部署与 CPU 争抢验证](motivation/CSD算子部署与CPU争抢验证.md)：`file_sum64` 部署及 Server CPU 争抢梯度验证。
- [CSD 争抢影响分析](motivation/CSD争抢影响分析.md)：Server 端 CPU 与上传带宽受限的影响分析。

## [图像检索算子](image-search/README.md)

- [真实图片以图搜图硬件算子设计与实验结果](image-search/真实图片以图搜图硬件算子设计与实验结果.md)：CIFAR-10 图片库的 FPGA 扫描、片上 Top-K、资源时序、正确性与冷热性能。
- [真实图片以图搜图主机原型实验记录](image-search/真实图片以图搜图主机原型实验记录.md)：硬件算子实现前的主机原型、数据格式及历史设计记录。

## [系统与能力验证](system-validation/README.md)

- [SmartSSD 混合集群重建与混部验证](system-validation/SmartSSD混合集群重建与混部验证.md)：三节点异构集群重建、混部部署与端到端验证。
- [阶段一验证报告-对齐通路与调度加固](system-validation/阶段一验证报告-对齐通路与调度加固.md)：P2P 对齐通路、短读校验与调度加固的实施和验证。
- [跨块计算实现与验证](system-validation/跨块计算实现与验证.md)：多 chunk 计算分派、并行执行与结果聚合验证。
- [多模态计算接口实验](system-validation/多模态计算接口实验.md)：文件、对象和块接口调用计算能力的验证。

## [研究设计](research-design/README.md)

- [第一阶段：一致性证明与消融设计](research-design/第一阶段-一致性证明与消融设计.md)：分布式一致性不变量、安全性/活性证明与消融方案。
- [第二阶段：下沉判决成本模型](research-design/第二阶段-下沉判决成本模型.md)：主机路径与近存路径的成本模型及 break-even 分析。

## [项目总结与论文材料](project-summary/README.md)

- [项目总览汇报](project-summary/项目总览汇报.md)：面向汇报与答辩的项目全貌、完成工作、实验结论和讲稿。
- [毕业论文初稿](project-summary/毕业论文初稿.md)：面向毕业论文写作的系统设计、机制、算子、实验与结论。

## [后续规划](planning/README.md)

- [后续工作价值分析](planning/后续工作价值分析.md)：逐项评估后续工作的研究价值、风险和推荐优先级。
- [后续工作选题清单](planning/后续工作选题清单.md)：可扩展的研究选题、工作量与论文映射。

## 归档约定

- 新的实验总结、部署记录和正确性验证放入 `system-validation/`；
- 新的 Motivation 或资源瓶颈实验放入 `motivation/`；
- 新的算子设计与应用实验放入 `image-search/`；
- 新的理论设计、证明和模型放入 `research-design/`；
- 新文档归档后，应同步更新本索引及 `csd-experiments/README.md`。
