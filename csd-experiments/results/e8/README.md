# E8 真实图片 Top-K

本目录保存 E8 在 CIFAR-10 真实图片图库上的 Python Host、优化 C++ Host 与 FPGA Near-Storage 对照结果，覆盖图库规模、chunk 数和 Top-K 因素。

## 核心产物

- [正式实验报告](summary.md)
- [全部原始测量](raw.csv)
- [配置×路径汇总](summary.csv)
- [独立冷启动](cold_start.csv)
- [chunk/副本布局](layouts.json)
- [实验参数](parameters.env)
- [数据集与查询清单](dataset-manifest.json)
- [独立参考信息](reference-result.txt)
- [规模与冷启动图](figures/e8_gallery_scale.svg)
- [返回流量图](figures/e8_transfer_bytes.svg)
- [chunk/top-k 扩展图](figures/e8_factor_scaling.svg)

## 配套入口

- [E8 实验手册](../../../docs/experiment-playbooks/12-E8-真实图片TopK.md)
- [实验结果索引](../README.md)
