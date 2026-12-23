# SeaweedFS + SmartSSD 项目文档索引

本目录汇总项目自有的架构、使用指南和一致性设计。SeaweedFS 上游开源文档
仍保留在仓库根目录及各自模块目录。

## 文档地图

```text
docs/
├── architecture/                 总体架构与核心机制
├── guides/                       使用、运行与测试说明
├── experiments/                  科研实验设计与评估方案
├── experiment-playbooks/         按顺序执行的单项实验手册
└── README.md

distributed-consistency/          一致性问题分析、里程碑与开发日志
csd-experiments/                  实验报告、脚本、原始数据与版本迭代
sop/                              文件/对象/块接口操作规范
smartssd/                         SmartSSD agent、FPGA kernel 与构建说明
```

## 架构设计

- [架构与设计文档索引](architecture/README.md)
  - 汇总总体架构、模块设计、数据流与实现边界
- [SeaweedFS-SmartSSD 可计算存储系统总体架构与详细设计](architecture/SeaweedFS-SmartSSD可计算存储系统总体架构与详细设计.md)
  - 面向毕业论文的完整系统架构、模块设计、数据流、关键算法和当前边界
- [可计算存储融合设计](architecture/可计算存储融合设计.md)
  - 早期 SeaweedFS compute 集成架构与基本请求路径

## 使用指南

- [环境与使用指南索引](guides/README.md)
  - 汇总硬件探测、环境事实和早期使用测试
- [可计算存储使用与测试](guides/可计算存储使用与测试.md)
  - 计算请求格式、三节点验证和早期使用说明
- [多接口使用指南](../csd-experiments/guides/多接口使用指南.md)
  - 文件、对象、块三种接口的上传、读取、修改、删除与计算调用
- [SOP 索引](../sop/README.md)
  - 各接口标准操作流程
- [三节点 SmartSSD 硬件与运行状态](guides/三节点SmartSSD硬件与运行状态.md)
  - tan09/tan10/tan11 的 PCIe、NVMe、XRT、挂载和 CSD 服务探测记录

## 实验设计

- [实验设计与评估索引](experiments/README.md)
  - 汇总研究问题、实验矩阵、基线与评估方法
- [毕业设计实验设计与评估方案](experiments/毕业设计实验设计与评估方案.md)
  - 研究问题、内部基线、文献基线、Motivation 实验、核心实验矩阵、统计方法与预期图表
- [实验执行手册索引](experiment-playbooks/README.md)
  - 按 00–16 顺序拆分的单项实验执行文档；以后可直接指定某个实验文档进行执行

## 一致性

- [一致性问题分析与开发计划](../distributed-consistency/问题分析与开发计划.md)
  - 问题定义、方案设计、里程碑和风险分析
- [一致性开发记录](../distributed-consistency/README.md)
  - M1–M4 实施过程、故障注入、租约和低水位回收

## 实验与迭代

- [实验总索引](../csd-experiments/README.md)
  - 报告、脚本、结果以及历史实验
- [实验报告主题索引](../csd-experiments/reports/README.md)
  - 按 Motivation、图像检索、系统验证、研究设计与论文材料分类
- [Motivation 实验阶段总结（M1–M4）](../csd-experiments/reports/motivation/Motivation实验阶段总结-M1-M4.md)
  - 数据搬运、网络带宽、Server CPU 与真实应用四类实验的综合结论与论文写作建议
- [M5 Server 资源补充实验](../csd-experiments/results/m5-server-resources/summary.md)
  - Server 上传带宽、CPUQuota 并发与 CPU×带宽校正矩阵的正式归档
- [E12 稳定性与恢复](../csd-experiments/results/e12/summary.md)
  - Agent/端点/Volume/Filer 重启与 CSD 超时后的恢复时间、安全降级和静默错误验证
- [实验统计与版本矩阵](../csd-experiments/results/statistics/summary.md)
  - 全部正式实验的 bootstrap 95% 置信区间与跨实验版本审计
- [版本迭代索引](../csd-experiments/iterations/README.md)
  - V0 脚本基线到当前 CSD 原生路径、P2P、调度演进
- [相对上游创新点](../csd-experiments/相对上游的创新点说明.md)
- [后续工作路线图](../csd-experiments/后续工作路线图.md)

## SmartSSD 模块

- [SmartSSD CSD Agent 与 FPGA 算子](../smartssd/README.md)
  - `file_sum64`、图片描述子、Top-K、P2P/O_DIRECT、自适应数据通路

## 推荐阅读顺序

1. 总体架构与详细设计;
2. 版本迭代 V0–V5;
3. 一致性方案;
4. 实验报告和原始结果;
5. SOP 与 SmartSSD 构建说明。

## 论文写作提示

论文中应统一以下口径:

- 文件/S3/FUSE 的普通数据语义不变,计算是独立控制面;
- 当前图片主算子是 `real_image_topk`(FPGA),
  `img_topk + hosttopk` 仅作为早期软件原型/消融基线;
- P2P 收益与冷热缓存有关,不能笼统写成“始终更快”;
- 已完成实验、受环境限制场景和未提交改动必须分别标注版本。
