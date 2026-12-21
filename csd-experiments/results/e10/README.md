# E10 机制消融实验

本目录保存 E10 的八类系统机制消融结果。实验统一使用 64 MiB、8 chunk 的 CIFAR-10 图库和真实图片 Top-5 算子，所有结果均通过独立参考校验。

## 核心产物

- [正式实验报告](summary.md)
- [180 条原始测量](raw.csv)
- [聚合统计](aggregate.csv)
- [机制贡献比较](summary.csv)
- [实验参数](parameters.env)
- [数据集清单](dataset-manifest.json)
- [独立参考结果](reference-result.txt)
- [机制时延比图](figures/e10_mechanism_cost.svg)
- [自适应缓存策略图](figures/e10_adaptive_cache.svg)
- [并发调度消融图](figures/e10_scheduler.svg)

## 配套入口

- [E10 实验手册](../../../docs/experiment-playbooks/14-E10-消融实验.md)
- [实验结果索引](../README.md)
