# 论文实验统计置信区间与版本一致性审计

> 统计日期：2026-12-23
>
> 方法：对每个实验的分层配置进行固定随机种子的 bootstrap 重采样（4000 次），报告均值/中位数的 95% 置信区间；同时从 `parameters.env` 提取代码、Agent、xclbin、拓扑与重复次数。

## 1. 结论摘要

- 共审计 **16** 个主实验目录（M1–M4、E1–E12），所有目录均具备 `raw.csv` 与 `parameters.env`；M5 Server 资源补充实验使用独立异构原始表，其完整归档见 `results/m5-server-resources/`，不与图像 Top-K latency bootstrap 混算。
- 版本矩阵包含 **16** 个代码提交标识、**5** 个 Agent SHA-256、**3** 个 xclbin SHA-256；每个实验内部固定，但跨实验结果不等价于一次统一最终构建。
- 论文主结论应以数量级清晰、置信区间不跨越 1 的对比为主要证据；对于小差异，按实验报告的限制表述，不作强显著性声称。
- E12 已补齐稳定性恢复实验，实验体系不再有“缺失阶段”；后续更重要的是统一最终构建确认和论文写作整合。

## 2. 实验数据完整性

| 实验 | 原始行数 | PASS | SKIPPED | 预期显式失败 | FAIL | 其他 | 统计用途 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| M1 | 60 | 60 | 0 | 0 | 0 | 0 | latency CI |
| M2 | 90 | 90 | 0 | 0 | 0 | 0 | latency CI |
| M3 | 60 | 60 | 0 | 0 | 0 | 0 | latency CI |
| M4 | 183 | 183 | 0 | 0 | 0 | 0 | latency CI |
| E1 | 203 | 203 | 0 | 0 | 0 | 0 | correctness/fault matrix only |
| E2 | 576 | 576 | 0 | 0 | 0 | 0 | latency CI |
| E3 | 500 | 500 | 0 | 0 | 0 | 0 | latency CI |
| E4 | 200 | 200 | 0 | 0 | 0 | 0 | latency CI |
| E5 | 2400 | 1955 | 0 | 445 | 0 | 0 | latency CI |
| E6 | 69 | 66 | 3 | 0 | 0 | 0 | correctness/fault matrix only |
| E7 | 156 | 156 | 0 | 0 | 0 | 0 | latency CI |
| E8 | 1159 | 1159 | 0 | 0 | 0 | 0 | latency CI |
| E9 | 96 | 96 | 0 | 0 | 0 | 0 | latency CI |
| E10 | 180 | 180 | 0 | 0 | 0 | 0 | latency CI |
| E11 | 1600 | 1600 | 0 | 0 | 0 | 0 | latency CI |
| E12 | 160 | 160 | 0 | 0 | 0 | 0 | latency CI |

E1 是功能正确性矩阵，E6 是确定性故障注入矩阵；二者不做性能显著性推断。E5 的 445 条 `EXPLICIT_FAILURE` 属于故障注入阶段的预期失败语义，而非实验异常。其余实验按原始配置分层计算 bootstrap 置信区间。M5 使用求和负载和不同的原始表结构，单独归档并报告成功率与时延，不与本节图像 Top-K 置信区间合并。

## 3. 关键对比与不确定性

| 对比 | n1 | n2 | 中位时延比 | Bootstrap 95% CI | CI 是否排除 1 |
| --- | ---: | ---: | ---: | --- | --- |
| M2 10 Mbps 下 Host / CPU Script 中位时延比 | 5 | 5 | 284.370 | [259.656, 285.512] | yes |
| M2 10 Mbps 下 Host / P2P 中位时延比 | 5 | 5 | 55.688 | [51.420, 59.122] | yes |
| M3 1 Core+Burn 下 CPU Script / P2P 中位时延比 | 5 | 5 | 1.903 | [1.642, 1.950] | yes |
| E3 16 MiB、1 Core+Burn、10 Mbps 下 Host / P2P 中位时延比 | 5 | 5 | 39.090 | [36.873, 42.098] | yes |
| E8 10k 图库 C++ Host / FPGA 中位时延比 | 60 | 60 | 1.238 | [1.203, 1.259] | yes |
| E8 10k 图库 Python Host / FPGA 中位时延比 | 60 | 60 | 13.548 | [13.260, 13.686] | yes |
| E10 CSD 开启 / 关闭的中位时延比 | 5 | 5 | 0.952 | [0.911, 1.066] | no |
| E10 完整调度 / 忽略负载调度的中位时延比 | 40 | 40 | 0.515 | [0.479, 0.543] | yes |
| E11 64 MiB、并发 16 下 P2P / xrt-host 中位时延比 | 100 | 100 | 3.075 | [3.037, 3.110] | yes |

比值为“分子中位时延 / 分母中位时延”。大于 1 表示分子路径更慢；小于 1 表示分子路径更快。该表只对已正式归档的原始样本进行重采样，不添加新的性能实验。

## 4. 版本一致性矩阵

| 实验 | 日期 | 代码版本 | Agent SHA 前缀 | xclbin SHA 前缀 | 拓扑 | 副本 | 重复 | 原始行 |
| --- | --- | --- | --- | --- | --- | --- | ---: | ---: |
| M1 | 2026-12-14T07:28:10 | fb4fc21e8b36e9f9bc409fc839db8b4dc69e53a9 | de77b5685b4f | eaa1ab32ff1a | tan10-filer+cpu-volume;tan11-filer+smartssd+volume | 000 | 5 | 60 |
| M2 | 2026-12-14T08:16:00 | f92a3e5b8ccba841a739c93bfec0e84503593cd4 | de77b5685b4f | eaa1ab32ff1a | tan10-filer+cpu-volume;tan11-filer+smartssd+volume | 000 | 5 | 90 |
| M3 | 2026-12-14T09:23:31 | 6ead97e85383276f03c2b4b98e676796ddcda006 | de77b5685b4f | eaa1ab32ff1a | tan10-filer+cpu-volume;tan11-filer+smartssd+volume | 000 | 5 | 60 |
| M4 | 2026-12-14T09:50:50 | 70f7e8b3d+run_m4_worktree | 51110f30a088 | eaa1ab32ff1a | tan09-master+filer+storage;tan10-storage;tan11-smartssd | 000 | 3 | 183 |
| E1 | 2026-12-18T07:14:55 | 22360b276+e1-worktree | 51110f30a088 | 14f871483046 | tan09-master+filer+storage;tan10-storage;tan11-smartssd | 000 | 1 | 203 |
| E2 | 2026-12-18T07:53:28 | 7ccea4fb0+e2-worktree | 1b304db7af05 | eaa1ab32ff1a | tan11-smartssd-agent;cpu-affinity=24;bandwidth=unlimited |  | 9 | 576 |
| E3 | 2026-12-18T10:07:16 | a0eb00b82+e3-worktree | 1b304db7af05 | eaa1ab32ff1a | tan10-cpu-cluster;tan11-smartssd-cluster | 000 | 5 | 500 |
| E4 | 2026-12-19T06:12:03 | e488d8c48+e4-worktree | 1b304db7af05 | eaa1ab32ff1a | tan09-master+filer+storage;tan10-smartssd;tan11-smartssd | 002 | 5 | 200 |
| E5 | 2026-12-19T06:52:37 | e488d8c48+e5-worktree | 1b304db7af05 | eaa1ab32ff1a | tan09-master+filer+storage;tan10-smartssd;tan11-smartssd | 002 | 100 | 2400 |
| E6 | 2026-12-19T10:19:10 | 0d8d8cc2f+e6-worktree | 1b304db7af05 | eaa1ab32ff1a | tan09-master+filer+storage;tan10-smartssd;tan11-smartssd | 002 | 3 | 69 |
| E7 | 2026-12-19T11:33:58 | 2eea3a0c6+e7-worktree | 72c03b78b2b3 | eaa1ab32ff1a | tan11-smartssd-agent;cpu-affinity=24;memory_path=p2p |  | 3 | 156 |
| E8 | 2026-12-23 | c122a8456+e8-worktree | faca8de803b4 | b35286d37a96 | tan09-master+filer+storage;tan11-smartssd | 001 | 3 | 1159 |
| E9 | 2026-12-21T06:45:21 | 4b1ae8a10+e9-worktree | 72c03b78b2b3 | eaa1ab32ff1a | tan09-master+filer+storage;tan10-smartssd;tan11-smartssd | 002 | 3 | 96 |
| E10 | 2026-12-21 | c3f6e8fd2+e10-worktree | 72c03b78b2b3 | eaa1ab32ff1a | tan09-master+filer+storage;tan10-smartssd;tan11-smartssd | 002 | 5 | 180 |
| E11 | 2026-12-23 | 3a208d2af+e11-worktree | 72c03b78b2b3 | eaa1ab32ff1a | tan09-master+filer+storage;tan10-smartssd;tan11-smartssd | 002 | 100 | 1600 |
| E12 | 2026-12-23 | 76721748d+e12-worktree | faca8de803b4 | b35286d37a96 | tan09-master+filer+storage;tan11-smartssd | 001 | 3 | 160 |

## 5. 对论文写作的要求

1. 在实验环境章节完整列出上表，说明不同实验为独立版本冻结；禁止把带 `+worktree` 的历史结果表述为“一次完全相同的最终构建”。
2. 关键性能结论引用本表 95% CI；对 CI 跨越 1 的小差异，以“处于运行波动范围”表述。
3. E8 全矩阵使用 `MAX_K=20` 的 k20 xclbin；E4/E5/E7/E9/E10/E11 使用历史 `MAX_K=16` xclbin（均只验证 k=5）。论文中必须区分两类 xclbin。
4. 文献工作的绝对时延不与本集群直接比较，只在机制、数据通路、接口与调度层次上进行定位。
5. 若要进一步提高版本一致性，可在最终冻结 commit 上对主干结论执行确认性 smoke：M2 10Mbps、M3 1core+burn、E8 10k、E10 调度/E11 并发。

## 6. 产物

- `confidence_intervals.csv`：全部可计算实验的分层 latency bootstrap 统计（4000 次重采样）；
- `key_comparisons.csv`：关键对比中位时延比与 95% CI；
- `version_matrix.csv`：16 个正式实验的代码、Agent、xclbin、拓扑与样本矩阵；
- `summary.md`：本报告。
