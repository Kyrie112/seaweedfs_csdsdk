# 实验统计与版本一致性审计

本目录对 M1–M4、E1–E12 的原始数据补充 bootstrap 95% 置信区间，并汇总代码、Agent、xclbin、拓扑和重复次数的版本矩阵。

## 产物

- [统计与版本审计报告](summary.md)
- [分层置信区间](confidence_intervals.csv)
- [关键对比](key_comparisons.csv)
- [版本矩阵](version_matrix.csv)

## 复算

```bash
python3 csd-experiments/scripts/audit_experiment_statistics.py
```
