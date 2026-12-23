# E8：真实图片 Top-K

> 实验编号：`E8`
>
> 前置文档：04（M4）、05（E1）、06（E2）、07（E3）
>
> 状态：已完成（1159/1159 PASS，1159/1159 exact，0 FAIL）
>
> 论文用途：真实图片应用闭环、端到端时延与返回流量削减的核心实验
>
> 正式结果：[E8 真实图片 Top-K](../../csd-experiments/results/e8/summary.md)

## 1. 目的与假设

**目的**：在真实 CIFAR-10 图库上闭环验证 SmartSSD 在线描述子、距离计算、设备侧 Top-K 与 Filer 跨 chunk 归并的正确性和性能，同时量化近存计算相对 Python Host 和优化 C++ Host 的端到端收益及边界条件。

**研究假设**：

- H1（应用正确性）：设备内描述子、距离计算与 Top-K 在真实图片上应与独立暴力参考逐项一致；
- H2（应用性能）：当图库足够大时，FPGA Near-Storage 应相对 Python Host 和优化 C++ Host 降低端到端时延；
- H3（传输裁剪）：近存路径只返回 Top-K，应避免回传完整图库，并显著降低返回字节量；
- H4（chunk 扩展）：同一图库拆分为多个 chunk 后，Filer 归并的全局 Top-K 仍应精确；
- H5（Top-K 扩展）：`k=1/5/20` 均应由硬件语义支持，且返回字节与计算开销随 k 可解释；
- H6（冷启动）：每个新对象、每条路径的首请求时延应与 warm 重复测量分开记录。

## 2. 前置条件

- M4 与 E1–E3 已完成，具备真实图片 Top-K 算子、跨 chunk 归并、P2P direct 通路和副本验证基础；
- CIFAR-10 train/test Parquet 数据可用，图库记录固定为 4,096 B，查询描述子为 144 维整数向量；
- SmartSSD 侧具备 XRT/Vitis 2022.2 真机环境，`real_image_topk` xclbin 可加载且 agent 报告 `real_image_topk FPGA=ready`；
- FPGA 源码与服务端支持 `MAX_K=20`；旧 `MAX_K=16` xclbin 不得用于 `k=20`；
- 正式运行前检查全部 SmartSSD 节点占用；不得终止其他用户任务；
- 本次正式实验期间 tan10 的 FPGA 被其他用户 `host_compare.py --backend hw` 占用，因此使用等价双 Volume 拓扑：
  - tan09：master、filer、storage-only volume；
  - tan11：SmartSSD volume；
  - `replication=001`，每个 chunk 共 2 副本，其中 1 个为 CSD 副本；
  - `fanout=1`，与单 CSD 设备的能力边界保持一致。

## 3. 实验变量与控制变量

| 变量 | 取值 |
| --- | --- |
| 图库规模 | 1k、5k、10k 张 CIFAR-10 train 图像 |
| 查询集 | 20 张 held-out CIFAR-10 test 图像 |
| 重复次数 | 每查询、每路径 3 次 warm 测量；每配置、每路径 1 次独立 cold start |
| chunk 数 | 1、4、5、8 |
| Top-K | 1、5、20 |
| 路径 | Python Host、优化 C++ Host、FPGA Near-Storage |
| 拓扑 | tan09 master/filer/storage；tan11 SmartSSD |
| 副本 | 每 chunk 2 副本，其中 1 个 CSD 副本（`replication=001`） |
| Fan-out | 1 |
| 缓存策略 | `cache_policy=direct` |
| 内存通路 | `memory_path=p2p` |
| 服务 CPU 亲和 | `16-30` |
| 客户端 CPU 亲和 | `96-111` |
| 总测量 | 1159 条（1140 warm + 19 cold start） |

## 4. 指标定义

- **端到端时延**：客户端发出 Top-K 请求到收到完整结果的墙钟时间，分别统计 warm P50/P95/P99/max、均值、标准差和独立 cold start；
- **阶段时延**：记录主机下载/计算时间，以及 FPGA 路径的 `read_ms`、`kernel_ms`、`dispatch_ms`、`aggregation_ms`，用于解释时延构成；
- **返回流量**：记录 `returned_bytes`，与完整图库 `file_size` 比较，计算 `transfer_reduction_pct`；
- **正确性**：将每条路径的 Top-K 与独立暴力参考按序号和距离逐项比较，记录 `exact`；
- **路径真实性**：FPGA 行必须为 `fpga-near-storage`，并满足 `direct_hits=chunk_count`、`cache_hits=0`、`payload_bytes=file_size`；
- **chunk 布局**：验证各 chunk 连续覆盖完整文件，且每 chunk 的副本数、CSD 副本数和 `fanout_effective` 符合配置；
- **precision@K**：按查询标签匹配计算，仅作为算子结果的可解释性指标；本实验重点不是学习型视觉检索精度。

## 5. 执行步骤

1. 探测三台节点 SSH、XRT、NVMe 与 FPGA 占用；记录 tan10 被其他用户任务占用的时间窗口，不终止该任务。
2. 将 FPGA 源码中的 `MAX_K` 扩展至 20，构建新的 `real_image_topk_k20.xclbin`，记录 xclbin 与 agent 的 SHA-256；先在真机执行 `k=20` smoke，确认无 hosttopk/CPU 回退。
3. 运行 `prepare_e8_dataset.py`，从 CIFAR-10 生成 1k/5k/10k 图库、20 个 held-out 查询、独立描述子和暴力参考。
4. 以 `e8-tan11-cluster.nodes` 部署 tan09 + tan11 隔离集群，确认 master 看见 2 个 volume、tan11 数据目录落在 `/mnt/smartssd` 且 agent 报告 Top-K ready。
5. 运行 `run_e8.py`，构造 8 个配置布局：规模 1k/5k/10k、chunk 1/4/5/8、Top-K 1/5/20。
6. 对每个布局按 Python Host、C++ Host、FPGA Near-Storage 顺序执行查询；每对象每路径保留独立 cold start，再执行 20 查询 × 3 次 warm 重复。
7. 上传后从 master/filer 读取实际 chunk 布局，逐 chunk 校验 2 副本、1 CSD 副本、连续覆盖与所选 host。
8. 记录每次请求的端到端时延、阶段时延、返回字节、执行路径、direct/cache 计数、chunk 数、参考结果与响应头。
9. 运行 `analyze_e8.py`，校验 1159 条记录、8 个布局和 19 个配置×路径组；复算汇总表并生成三张论文图。
10. 停止 E8 集群，恢复 E1 集群并执行 `verify`，确认 tan11 Top-K ready；最后移除一次性 SSH 公钥与本地临时私钥。

## 6. 必记字段

```text
experiment_id=E8
phase=cold_start|warm
config_id=
factor_axes=
date=
code_commit=
agent_commit=
agent_binary_sha256=
xclbin_sha256=
dataset_sha256=
gallery_images=
file_size=
chunk_count=
configured_chunk_size_mb=
top_k=
query_count=
query_index=
query_label=
replication=
topology=
cache_state=
path=python_host|cpp_host|fpga_near_storage
execution_path=
concurrency=
repetition=
sequence=
expected_result=
observed_result=
latency_ms=
download_ms=
read_ms=
kernel_ms=
aggregation_ms=
dispatch_ms=
fanout_ms=
returned_bytes=
result_bytes=
precision_at_k=
exact=
chunks_reported=
direct_hits=
cache_hits=
payload_bytes=
fanout_requested=
fanout_effective=
selected_hosts=
failed_hosts=
status=PASS|FAIL
failure_reason=
```

## 7. 验收标准与实际结果

**验收标准**：

- 每个配置、每条路径均有正确性、冷启动与至少 3 次 warm 重复；
- 所有成功结果与独立暴力参考逐项一致；
- FPGA 路径不存在 hosttopk 或 CPU 回退；
- 同时报告端到端时延、阶段时延、返回字节、chunk 布局和 precision@K；
- 对正向收益与负向边界同时报告，不隐藏小规模或单设备限制。

**正式结果**：

- 共完成 19 个配置×路径组、8 个布局、1159 条测量，结果为 **1159/1159 PASS、1159/1159 exact**；
- 所有 FPGA 成功行均满足 `execution_path=fpga-near-storage`、`direct_hits=chunk_count`、`cache_hits=0`、`payload_bytes=file_size`，未出现 hosttopk 或 CPU fallback；
- 1k/5k/10k 图库、`k=5` 的 warm P50：
  - Python Host：**899.1 ms / 4.46 s / 8.98 s**；
  - C++ Host：**90.9 ms / 423.6 ms / 820.2 ms**；
  - FPGA Near-Storage：**121.9 ms / 383.9 ms / 662.7 ms**；
- 10k 图库上 FPGA 相对 Python Host 加速 **13.55×**，相对优化 C++ Host 加速 **1.24×**；
- 10k 图库 FPGA 返回中位仅 **48 B**，完整图库为 **39.06 MiB**，返回流量削减 **99.999882%**；所有配置最低削减仍为 **99.998926%**；
- chunk 1/4/5/8（10k、`k=5`）的 FPGA warm P50 为 **294.8 / 571.8 / 662.7 / 984.9 ms**，多 chunk 归并全部精确；
- `k=1/5/20` 的 FPGA warm P50 为 **662.8 / 662.7 / 674.2 ms**，全部精确；`k=20` 使用新构建的 `MAX_K=20` xclbin；
- cold_start 与 warm 分开记录，各组 cold/warm P50 比为 **0.780–2.131**；该 cold_start 是每对象/路径首请求，不是显式清空所有页缓存后的物理冷盘；
- 负向边界：1k 图库中 FPGA 慢于优化 C++ Host（`C++/FPGA=0.75×`），说明请求级 P2P 映射固定成本在小图库占主导；8 chunk 单 CSD 中 FPGA 慢于 C++（`0.90×`），说明单设备串行处理多个 chunk 会成为约束。

## 8. 未验证边界

- 图库为 CIFAR-10 train 的 1k/5k/10k 前缀，查询为 20 张 test 图像，未覆盖生产级大规模图库、跨数据集泛化和 ANN 索引；
- 本算子采用固定 32×32 RGB 记录和轻量整数描述子，precision@K 不等价于深度视觉模型检索质量；
- 正式拓扑为单 CSD 设备；8 chunk 结果不能外推为双 CSD 并行扩展；
- cold_start 未清空所有客户端、Filer、Volume 与 NVMe 缓存；
- 本实验为单查询顺序执行，并发尾延迟与资源开销由 E11 单独评估；
- Python Host 与 C++ Host 均需回传完整图库，FPGA 路径只返回 Top-K，因此解释时延收益时必须同时报告返回字节。

## 9. 产物与归档

结果目录：

```text
csd-experiments/results/e8/
├── README.md
├── raw.csv
├── summary.csv
├── cold_start.csv
├── parameters.env
├── layouts.json
├── dataset-manifest.json
├── reference-result.txt
├── run.log
├── summary.md
├── filer-main.log
├── volume-tan09-main.log
├── volume-tan11-main.log
├── agent-tan11-main.log
└── figures/
    ├── e8_gallery_scale.svg
    ├── e8_transfer_bytes.svg
    └── e8_factor_scaling.svg
```

对应脚本与部署配置：

```text
csd-experiments/scripts/prepare_e8_dataset.py
csd-experiments/scripts/run_e8.py
csd-experiments/scripts/run_e8.sh
csd-experiments/scripts/analyze_e8.py
csd-experiments/deploy/e8-mixed-cluster.nodes
csd-experiments/deploy/e8-tan11-cluster.nodes
```

## 10. 失败处理

- 任一 FPGA 行使用 hosttopk、CPU fallback 或错误 `execution_path`：该行作废并停止该阶段；
- `k=20` 使用旧 `MAX_K=16` xclbin 或结果少于 20 项：作废，切换至 `MAX_K=20` xclbin 后重测；
- chunk 布局不连续、副本数不足或 CSD 副本数不符：不进入正式汇总，重上传并复核；
- 返回结果与独立参考不完全一致：保留失败原始行，停止分析器汇总并排查设备或归并逻辑；
- SmartSSD 被其他用户占用：不得终止其他任务；可改用等价单 CSD 拓扑，但必须在报告中明确边界；
- 背景任务变化导致单次时延异常：保留原始极值并记录环境说明；只有在配置或路径系统性错误时才重跑受影响组。
