# E8 真实图片 Top-K：正式实验结果

> 实验编号：`E8`
>
> 实验日期：2026-12-23
>
> 测量代码版本：`c122a8456+e8-worktree`
>
> Agent SHA-256：`faca8de803b41a17b586d2522a6eaf2e912c24b6c62b7580e527e85b6793f607`
>
> Top-K xclbin SHA-256：`b35286d37a96f0c642efdd8ea2ff079745f54dec8dc5ada6a68a1be714ca8404`
>
> 数据：CIFAR-10 train 图库 1k/5k/10k；20 张 held-out test 查询；固定 4,096 B 记录；Top-K 1/5/20。
>
> 总体结果：**1159/1159 PASS，1159/1159 exact；19 个配置×路径组，8 个布局**

## 本阶段实验验证了什么

### 研究假设

- **H1（真实应用正确性）**：设备内在线描述子、距离计算与 Top-K 在真实 CIFAR-10 图像上与独立参考逐项一致；
- **H2（应用性能）**：FPGA Near-Storage 在 1k/5k/10k 图库上应相对 Python 和优化 C++ 主机路径降低端到端时延；
- **H3（传输裁剪）**：近存路径只返回 Top-K，避免回传完整图库，其返回字节应比主机路径低多个数量级；
- **H4（chunk 扩展）**：同一 10k 图库在 1/4/5/8 chunk 下应保持结果正确和可比较时延；
- **H5（top-k 扩展）**：k=1/5/20 不应破坏精确性，且返回量与计算开销应随 k 变化可解释；
- **H6（冷启动）**：每个配置和路径的首请求时延需与重复热路径分开记录。

### 已验证的结论

- E8 完成 **1159/1159 PASS，1159 条与独立暴力参考逐项一致**；FPGA 路径所有成功行均标记为 `fpga-near-storage`，`direct_hits == chunk_count`、`cache_hits == 0`、`payload_bytes == file_size`，没有 hosttopk 或非 FPGA 回退。
- 1k/5k/10k 图库、k=5 的 warm P50 分别为：
  - Python Host：**899.1 ms / 4.46 s / 8.98 s**；
  - C++ Host：**90.9 ms / 423.6 ms / 820.2 ms**；
  - FPGA Near-Storage：**121.9 ms / 383.9 ms / 662.7 ms**。
- 在 10k 图库上，FPGA Near-Storage 相对 Python Host 加速 **13.55×**，相对优化 C++ Host 加速 **1.24×**；其中 C++ 路径包含完整图库下载与主机计算，而 FPGA 路径只回传 Top-K 结果。
- 小规模下 FPGA 并非总是快于优化 C++ Host：1k 图库的 `C++/FPGA` 比为 **0.75×**（FPGA 较慢），5k 与 10k 分别为 **1.10×** 与 **1.24×**。交叉点位于 1k 与 5k 之间，说明请求级 P2P 映射固定成本在小图库上占主导。
- 传输裁剪效果明确：10k 图库的 FPGA 返回字节中位数仅 **48 B**，相对完整图库降低 **99.99988159%**；在所有配置中最低传输削减为 **99.99892578%**。
- chunk 轴在 10k 图库、k=5、1/4/5/8 chunk 下，FPGA warm P50 分别为 **294.8 ms / 571.8 ms / 662.7 ms / 984.9 ms**；对应 C++ Host 为 **840.5 ms / 885.5 ms / 820.2 ms / 885.0 ms**。多 chunk 合并结果逐项正确；8 chunk 下 `C++/FPGA` 为 **0.90×**，FPGA 略慢，原因是正式拓扑只有一个串行 CSD agent，fan-out 无法跨设备并行。
- top-k 轴 k=1/5/20 下，FPGA warm P50 分别为 **662.8 ms / 662.7 ms / 674.2 ms**，C++ Host 为 **864.5 ms / 820.2 ms / 867.6 ms**；k=20 仍保持与独立参考逐项一致。
- 10k、5 chunk 的 FPGA 阶段中位为：dispatch **656.5 ms**、设备 read **16.0 ms**、kernel **176.0 ms**、Filer aggregation **0.0 ms**。设备读取与 kernel 只占端到端一部分，P2P/分发与逐 chunk 控制仍是主要成本；dispatch 字段为各 chunk 往返统计，不能与 read/kernel 简单相加。
- 冷启动与 warm 路径分开归档；各组的 cold/warm P50 比范围为 **0.780–2.131**。该“cold_start”表示每个新上传对象、每个路径的首个查询，不是对所有客户端/存储端页缓存进行显式淘汰后的物理冷盘。
- 精度方面，FPGA 路径的 Top-K 与参考完全一致；由于本算子使用固定整数外观描述子而非学习型嵌入，检索结果只用于系统算子验证，精确指标见 manifest/reference；所有路径的 precision@K 按标签匹配均值约为 **0.250–0.370**，因此本实验的核心结论是算子语义正确与传输/计算卸载，而不是视觉检索算法精度。

### 未验证的边界

- 图库为 CIFAR-10 train 的 1k/5k/10k 前缀，查询为 20 张 held-out test；未覆盖大规模真实生产图库、跨数据集泛化和 ANN 索引；
- 本算子采用固定 32×32 RGB 记录和轻量整数描述子，precision@K 不等价于深度视觉模型的检索质量；
- cold-start 为每对象/路径的首请求，不是显式清空所有客户端、Filer、Volume 与 NVMe 缓存后的物理冷启动；
- 实验为单查询顺序执行，并发尾延迟应参考 E11；
- Python Host 的计时包含完整图库下载与重建描述子，C++ Host 包含下载与优化 C++ 算子；FPGA 路径不下载完整图库，比较时需同时报告传输字节和端到端时延。
- tan10 FPGA 在正式运行期间被其他用户的 `host_compare.py --backend hw` 占用，因此本次使用 `tan09 master/filer/storage + tan11 SmartSSD`、`replication=001`、每 chunk 1 个 CSD 副本完成；结果适用于单 CSD 设备，默认三节点双 CSD 配置保留给后续复测。
- E8 的 k=20 需要专用的 k=20 xclbin（源码 `MAX_K=20`）；旧 k=16 xclbin 的 k=20 结果已确认不完整，本实验没有用 hosttopk 或 CPU fallback 冒充 FPGA。

### 对后续实验与论文的作用

E8 是论文第六章的真实应用核心实验：它把设备的在线描述子、距离计算、片上/近存 Top-K 和 Filer 跨 chunk 归并放在真实 CIFAR-10 图像上闭环验证，并用返回字节量证明“减少原始数据回传”这一根本收益。结果应与 E9 成本模型、E10 机制消融和 E11 尾延迟一起解释：FPGA 在 5k/10k 上优于优化主机、在 1k 和 8 chunk 单 CSD 上存在边界；主机基线的性能则受下载、CPU 描述子计算和网络带宽共同限制。

## 1. 实验设计

- 图库：CIFAR-10 train 的 1k、5k、10k 图像，固定 4,096 B 记录；
- 查询：20 张 held-out test 图像，144 维整数描述子；
- Top-K：1、5、20；每查询 3 次重复；
- chunk：scale 配置自然形成 1/3/5 chunk；chunk 因子配置显式 1/4/8 chunk（其中 5 来自 10k 默认配置），并由 Filer 校验连续覆盖；
- 拓扑：`tan09-master+filer+storage;tan11-smartssd`；每 chunk 2 副本、其中 1 个 CSD 副本；`replication=001`；
- Filer fan-out：`1`（本次单 CSD 正式拓扑使用 fan-out=1；默认三节点拓扑可设为 2）；
- 路径：Python Host、优化 C++ Host、FPGA Near-Storage；每个新对象每路径保留独立冷启动；
- 服务 CPU 亲和：`16-30`；客户端：`96-111`；
- xclbin：`real_image_topk`，Agent 必须报告 FPGA ready 并使用 direct/P2P CSD 路径。

## 2. 规模、基线与传输结果

| 图库 | 镜像数 | Python warm | C++ warm | FPGA warm | Python cold | C++ cold | FPGA cold | Python/C++ | C++/FPGA | FPGA 返回 | FPGA 传输削减 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1k | 1000 | 899.1 ms | 90.9 ms | 121.9 ms | 916.1 ms | 92.1 ms | 224.1 ms | 9.89× | 0.75× | 44 B | 99.998926% |
| 5k | 5000 | 4.46 s | 423.6 ms | 383.9 ms | 4.52 s | 330.6 ms | 376.3 ms | 10.54× | 1.10× | 48 B | 99.999766% |
| 10k | 10000 | 8.98 s | 820.2 ms | 662.7 ms | 8.98 s | 722.9 ms | 689.6 ms | 10.95× | 1.24× | 48 B | 99.999882% |

![E8 gallery scale latency](figures/e8_gallery_scale.svg)

![E8 return traffic](figures/e8_transfer_bytes.svg)

## 3. Chunk 与 Top-K 因素扩展

**Chunk 扩展（10k 图库，k=5）**

| Chunk | C++ warm P50 | FPGA warm P50 | C++/FPGA | FPGA cold | FPGA direct 命中 |
| --- | --- | --- | --- | --- | --- |
| 1 | 840.5 ms | 294.8 ms | 2.85× | 305.0 ms | 100.000000% |
| 4 | 885.5 ms | 571.8 ms | 1.55× | 611.7 ms | 100.000000% |
| 5 | 820.2 ms | 662.7 ms | 1.24× | 689.6 ms | 100.000000% |
| 8 | 885.0 ms | 984.9 ms | 0.90× | 1.06 s | 100.000000% |

**Top-K 扩展（10k 图库，5 chunk）**

| Top-k | C++ warm P50 | FPGA warm P50 | C++/FPGA | C++ 返回 | FPGA 返回 | FPGA precision@k 均值 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | 864.5 ms | 662.8 ms | 1.30× | 39.06 MiB | 9 B | 0.350 |
| 5 | 820.2 ms | 662.7 ms | 1.24× | 39.06 MiB | 48 B | 0.370 |
| 20 | 867.6 ms | 674.2 ms | 1.29× | 39.06 MiB | 196 B | 0.333 |

![E8 factor scaling](figures/e8_factor_scaling.svg)

## 4. 全部配置×路径汇总

| 配置 | 路径 | 图库 | Chunk | Top-k | Warm P50 | Cold | Warm P99 | 返回中位 | Precision@k |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| scale_1k_k5 | Python | 1000 | 1 | 5 | 899.1 ms | 916.1 ms | 908.8 ms | 3.91 MiB | 0.250 |
| scale_1k_k5 | C++ | 1000 | 1 | 5 | 90.9 ms | 92.1 ms | 546.2 ms | 3.91 MiB | 0.250 |
| scale_1k_k5 | FPGA | 1000 | 1 | 5 | 121.9 ms | 224.1 ms | 173.2 ms | 44 B | 0.250 |
| scale_5k_k5 | Python | 5000 | 3 | 5 | 4.46 s | 4.52 s | 4.54 s | 19.53 MiB | 0.340 |
| scale_5k_k5 | C++ | 5000 | 3 | 5 | 423.6 ms | 330.6 ms | 685.3 ms | 19.53 MiB | 0.340 |
| scale_5k_k5 | FPGA | 5000 | 3 | 5 | 383.9 ms | 376.3 ms | 529.3 ms | 48 B | 0.340 |
| scale_10k_k5 | Python | 10000 | 5 | 5 | 8.98 s | 8.98 s | 9.90 s | 39.06 MiB | 0.370 |
| scale_10k_k5 | C++ | 10000 | 5 | 5 | 820.2 ms | 722.9 ms | 1.21 s | 39.06 MiB | 0.370 |
| scale_10k_k5 | FPGA | 10000 | 5 | 5 | 662.7 ms | 689.6 ms | 872.1 ms | 48 B | 0.370 |
| chunk_1_k5 | C++ | 10000 | 1 | 5 | 840.5 ms | 700.7 ms | 3.10 s | 39.06 MiB | 0.370 |
| chunk_1_k5 | FPGA | 10000 | 1 | 5 | 294.8 ms | 305.0 ms | 348.6 ms | 48 B | 0.370 |
| chunk_4_k5 | C++ | 10000 | 4 | 5 | 885.5 ms | 1.89 s | 2.88 s | 39.06 MiB | 0.370 |
| chunk_4_k5 | FPGA | 10000 | 4 | 5 | 571.8 ms | 611.7 ms | 745.4 ms | 48 B | 0.370 |
| chunk_8_k5 | C++ | 10000 | 8 | 5 | 885.0 ms | 709.2 ms | 2.31 s | 39.06 MiB | 0.370 |
| chunk_8_k5 | FPGA | 10000 | 8 | 5 | 984.9 ms | 1.06 s | 1.34 s | 48 B | 0.370 |
| topk_1 | C++ | 10000 | 5 | 1 | 864.5 ms | 719.1 ms | 3.01 s | 39.06 MiB | 0.350 |
| topk_1 | FPGA | 10000 | 5 | 1 | 662.8 ms | 729.5 ms | 929.4 ms | 9 B | 0.350 |
| topk_20 | C++ | 10000 | 5 | 20 | 867.6 ms | 860.8 ms | 3.00 s | 39.06 MiB | 0.333 |
| topk_20 | FPGA | 10000 | 5 | 20 | 674.2 ms | 709.5 ms | 912.9 ms | 196 B | 0.333 |

## 5. 产物与复现

- `raw.csv`：1159 条 warm/cold 测量；
- `summary.csv`：19 个配置×路径组的 warm 分布、冷启动、阶段耗时、传输量和精度；
- `cold_start.csv`：每组独立首请求；
- `layouts.json`：8 个配置的 chunk 布局、每 chunk 2 副本与 1 个 CSD 副本验证；
- `dataset-manifest.json`、`reference-result.txt`：图库、查询和独立参考；
- `figures/`：规模/冷启动、返回流量、chunk/top-k 三张图；
- `parameters.env`：代码、Agent、xclbin、拓扑、亲和性和矩阵参数。
