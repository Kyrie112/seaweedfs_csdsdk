# E9 下沉成本模型验证

本目录保存 E9 的八规模点、四路径成本模型实验。实验覆盖 4/8/16/32/64/128/176/256 MiB，拟合 `T(S)=L0+aS`，使用 176/256 MiB 作留出验证，并用 E3 的 CPU×带宽网格和 E4 的 Top-K fan-out 数据作外部复核。

## 核心结果

- [正式实验报告](summary.md)
- [原始测量数据](raw.csv)
- [按路径/规模汇总](summary.csv)
- [模型拟合结果](models.csv)
- [逐规模预测误差](predictions.csv)
- [派生参数](derived-parameters.csv)
- [外部验证数据](external-validation.csv)
- [Break-even 网格](break-even.csv)
- [交叉点表](crosspoints.csv)
- [临界主机算力表](critical-compute-rate.csv)
- [数据集清单](dataset-manifest.json)
- [成本曲线](figures/e9_scale_models.svg)
- [Break-even 相图](figures/e9_break_even_phase.svg)
- [误差对比](figures/e9_validation_errors.svg)

## 结果摘要

- **96/96** 条规模测量通过；8 个规模点的 Top-5 与独立参考一致，布局均验证为 3 副本、2 个 CSD 副本；
- 四个实测路径的线性模型训练 R² 均大于 **0.99**，176/256 MiB 留出最大 MAPE 为 **2.88%**；
- C++ Host 等效链路 **83.98 MiB/s**、算力 **150.35 MiB/s**；Python Host 算力 **4.57 MiB/s**；
- CSD 串行斜率 **16.66 ms/MiB**，并发斜率 **8.88 ms/MiB**，相对串行获得约 **1.88×** 边际收益；
- 理想流水线投影仅比并发再降低 **2.26%**，说明当前逐 chunk 调度/控制成本比读-算未重叠更突出；
- E3 外部主机网格 MAPE **0.66%**，E4 跨实验复核显示 CSD 串行/并发的数量级与斜率可复现；
- 在实测工作点上 CSD 并发占优；提高 `B_link` 与 `P_host` 后，相图给出主机反超边界，避免把“下沉”表述为无条件最优。

## 配套入口

- [E9 实验手册](../../../docs/experiment-playbooks/13-E9-成本模型验证.md)
- [实验结果索引](../README.md)
