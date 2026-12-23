# 实验设计与评估索引

本目录存放研究层面的实验设计，说明研究问题、假设、变量、基线和评估指标。具体执行步骤放在实验手册中，原始数据与阶段总结放在实验结果目录。

## 文档入口

- [SeaweedFS + SmartSSD 可计算存储系统实验设计与评估方案](毕业设计实验设计与评估方案.md)
  - 面向毕业论文定义功能正确性、Motivation、数据通路、扩展性、调度、一致性和尾延迟等研究问题；
  - 给出内部基线、文献基线、实验矩阵和统计评估方法。

## 配套资源

- [实验执行手册索引](../experiment-playbooks/README.md)：按 00–16 编号给出可直接执行的实验步骤；
- [实验结果索引](../../csd-experiments/results/README.md)：M1–M5、E1–E12 正式结果、原始 CSV、参数与图表；
- [实验统计与版本矩阵](../../csd-experiments/results/statistics/README.md)：bootstrap 95% 置信区间、关键对比与版本一致性审计；
- [Motivation 实验总结](../../csd-experiments/reports/motivation/Motivation实验阶段总结-M1-M4.md)：已完成的动机实验证据链；
- [实验报告索引](../../csd-experiments/reports/README.md)：系统验证、算子实验和论文材料。

## 使用约定

- 研究问题、变量和评价指标发生变化时，先更新本目录的实验设计；
- 新增可执行实验时，在 `../experiment-playbooks/` 下新增编号文档；
- 实验完成后，将参数、原始数据和汇总结果归档到 `csd-experiments/results/`，并在报告目录形成结论文档。
