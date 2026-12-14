# 环境与使用指南索引

本目录记录部署环境事实、运行状态探测结果和早期使用测试方法。面向用户的完整接口调用规范已迁移到 [多接口使用指南](../../csd-experiments/guides/README.md) 和 [SOP 目录](../../sop/README.md)。

## 文档入口

| 文档 | 内容 | 使用建议 |
| --- | --- | --- |
| [三节点 SmartSSD 硬件与运行状态](三节点SmartSSD硬件与运行状态.md) | tan09/tan10/tan11 的 PCIe、NVMe、XRT、挂载与 CSD 服务探测记录 | 部署前核对环境、排查设备能力差异 |
| [可计算存储使用与测试](可计算存储使用与测试.md) | 请求格式、脚本查找规则、输入契约和早期运行测试 | 理解脚本计算接口的历史实现 |

## 相关入口

- [多接口使用指南](../../csd-experiments/guides/README.md)：文件、对象、块和统一接口的当前调用方式；
- [SOP 索引](../../sop/README.md)：上传、读取、修改、删除和计算调用的标准操作流程；
- [混合集群部署与验证报告](../../csd-experiments/reports/system-validation/SmartSSD混合集群重建与混部验证.md)：真机部署和运行验证结果；
- [SmartSSD 模块说明](../../smartssd/README.md)：设备侧 agent、内核与构建方式。
