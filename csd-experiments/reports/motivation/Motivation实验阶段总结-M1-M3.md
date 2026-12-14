# Motivation 阶段实验总结（M1–M3）

> 阶段：Motivation
> 完成时间：2026-12-14
> 应用负载：真实 CIFAR-10 图像检索 `real_image_topk`
> 已完成实验：M1、M2、M3
> 累计有效测量：210 次（60 + 90 + 60），全部通过
> M4：尚未单独执行，状态和后续计划见第 10 节

## 摘要

本阶段围绕一个核心问题展开：在真实图像检索负载中，计算应当放在哪里，才能
同时避免输入数据的长距离搬运和通用 CPU 资源竞争带来的性能下降。

实验使用真实 CIFAR-10 图像、固定 4096 B/记录、144 维整数描述子、L1 距离和
精确 Top-5，比较三条路径：

1. Host C++：下载完整图库后在客户端检索；
2. SeaweedFS CPU Script：在存储节点 volume 侧用 Server CPU 检索；
3. SmartSSD P2P：数据通过 O_DIRECT 进入 XRT P2P buffer，由 FPGA 检索。

三项实验形成递进式证据链：

- M1 表明 Host 路径必须传输完整图库，下载占其端到端时延的 52.28%–59.58%；
  存储侧执行只返回约 50 B Top-K；
- M2 在 10 Mbps 客户端下行下使 Host 时延增至 unlimited 的 53.69×，而
  CPU Script 和 P2P 分别仅增长 1.3% 和 2.9%；
- M3 将 tan10 存储节点压缩至 1 Core 并叠加 32 个 Burner 后，CPU Script
  退化 9.42×，而 P2P 保持稳定；此时 P2P 比 CPU Script 快 1.90×。

因此，Motivation 的核心结论不是“P2P 在所有场景都最快”，而是：

> 随着网络和 Server CPU 成为瓶颈，近存硬件计算的稳定性优势迅速扩大；
> 只将计算下沉到存储服务器 CPU 可以解决网络回传问题，却无法避免 Server
> CPU 成为新的系统瓶颈。将计算继续推进到 SmartSSD/FPGA 是必要的。

## 1. 研究问题

Motivation 阶段回答以下三个问题。

### RQ-M1：输入搬运是否是主要成本？

当 Top-K 输出远小于输入图库时，主机路径是否主要受完整输入下载限制？

### RQ-M2：网络受限时存储侧执行能否消除瓶颈？

当客户端下行带宽下降时，只回传 Top-K 的 CPU/P2P 路径是否显著优于完整图库
下载路径？

### RQ-M3：只下沉到 Server CPU 是否足够？

当存储节点 CPU 被限制或被其他负载争抢时，CPU Script 是否形成新的瓶颈？
FPGA 路径能否规避该瓶颈？

## 2. 统一实验基础

### 2.1 图像检索算子

图库记录固定为 4096 B：

```text
3072 B RGB + 1 B label + 1023 B padding
```

算子在扫描记录时提取 144 维整数描述子：

- 48 维 4×4 RGB 空间均值；
- 32 维水平/垂直边缘强度；
- 64 维 RGB 直方图分箱。

查询描述子按 L1 距离与图库记录比较，按
`(distance, global_image_index)` 选择精确 Top-5。多 chunk 场景由各节点
返回局部 Top-K，filer 归并为全局 Top-5。

### 2.2 三条路径

| 路径 | 执行位置 | 返回客户端的数据 | 主要资源 |
| --- | --- | --- | --- |
| Host C++ | 客户端 | 完整图库 + Top-K | 网络、客户端 CPU |
| CPU Script | tan10 Server CPU | Top-K | 网络、Server CPU、临时文件 |
| P2P SmartSSD | tan11 FPGA | Top-K | 设备读、FPGA kernel |

P2P 路径使用 `O_DIRECT` 读取 needle 对齐窗口并写入 XRT P2P buffer，不创建
独立用户态 CL 输入缓冲区；但数据物理上仍经过主机 PCIe，不表述为绕过主机
控制器的 NVMe-to-FPGA DMA。

### 2.3 硬件与软件

| 项目 | 配置 |
| --- | --- |
| CPU Script 节点 | tan10，32 核 |
| SmartSSD 节点 | tan11，32 核 |
| Linux | 5.15.0-139-generic |
| XRT | 2.14.354 |
| Vitis | 2022.2 |
| FPGA 平台 | `xilinx_u2_gen3x4_xdma_gc_2_202110_1` |
| 算子 | `real_image_topk` |
| xclbin SHA-256 | `eaa1ab32ff1abda3c4190398b8ad8b0a8ddfb90c8014f63e4fa09a7ef749a541` |
| 分块 | 16 MiB |
| 副本 | 000 |

### 2.4 统计与正确性

- 每档、每路径 5 次有效测量；
- 路径顺序按固定随机种子打乱；
- 预热一次；
- 报告中位数、P05/P95 和变异系数；
- Top-5 必须与独立暴力检索逐项一致；
- P2P 必须满足 `direct_hits == chunk_count` 且 `cache_hits == 0`。

## 3. M1：数据搬运成本分解

### 3.1 设计

- 图库：16、64、176、256 MiB；
- 记录数：4,096、16,384、45,056、65,536；
- 固定查询：CIFAR-10 test 图像；
- 无 CPU/带宽限制。

### 3.2 结果

| 图库 | Host C++ | CPU Script | P2P SmartSSD | CPU 加速比 | P2P 加速比 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 16 MiB | 258.805 ms | 248.854 ms | 196.663 ms | 1.04× | 1.32× |
| 64 MiB | 1062.858 ms | 261.671 ms | 741.964 ms | 4.06× | 1.43× |
| 176 MiB | 3031.272 ms | 518.965 ms | 2177.260 ms | 5.84× | 1.39× |
| 256 MiB | 4079.447 ms | 539.886 ms | 2977.849 ms | 7.56× | 1.37× |

![M1 端到端时延](../../results/m1/figures/m1_end_to_end_latency.svg)

Host 下载占端到端时延的 52.28%–59.58%。在 256 MiB 场景中，完整下载为
2.301 s，本地 C++ 检索为 1.778 s；存储侧仅返回约 53 B Top-K。

### 3.3 解释

- Host 路径的主要单项成本是完整输入图库回传；
- CPU Script 在 32 核节点上并行处理多 chunk，在无资源限制时快于单进程
  Host C++；
- P2P 在所有规模上快于 Host，但由于当前单 agent/串行 kernel 限制，尚未
  超过多核 CPU Script；
- P2P 数据通路正确性成立，所有图库均达到全 chunk O_DIRECT。

M1 说明“减少输入回传”具有明确收益，但单独看 M1 还不能证明必须使用 FPGA：
CPU Script 在当前无资源限制环境下已经很快。这个缺口由 M2 和 M3 补齐。

## 4. M2：网络带宽敏感性

### 4.1 设计

- 固定 176 MiB 图库和 Top-5；
- 客户端下行：unlimited、1000、100、50、20、10 Mbps；
- 三路径使用相同 `curl --limit-rate`；
- CPU 不限制。

100/50/20/10 Mbps 档的 Host 实测速度分别为
100.029/50.009/20.003/10.001 Mbps，限速误差小于 0.04%。

### 4.2 结果

| 带宽 | Host C++ | CPU Script | P2P SmartSSD | CPU 加速比 | P2P 加速比 |
| --- | ---: | ---: | ---: | ---: | ---: |
| unlimited | 2.773 s | 0.517 s | 2.599 s | 5.36× | 1.07× |
| 100 Mbps | 15.948 s | 0.517 s | 2.628 s | 30.87× | 6.07× |
| 50 Mbps | 30.719 s | 0.525 s | 2.698 s | 58.52× | 11.39× |
| 20 Mbps | 75.045 s | 0.524 s | 2.650 s | 143.15× | 28.32× |
| 10 Mbps | 148.876 s | 0.524 s | 2.673 s | 284.37× | 55.69× |

![M2 带宽—时延](../../results/m2/figures/m2_latency_vs_bandwidth.svg)

### 4.3 解释

- Host 在 10 Mbps 下相对 unlimited 增长 53.69×，增量几乎全部来自下载；
- CPU Script 仅增长 1.3%，P2P 仅增长 2.9%；
- 当输出只有 Top-K 时，网络限制对存储侧执行的收益被放大；
- CPU/P2P 的返回数据量相比 176 MiB 输入缩小超过 3.4×10^6 倍。

M2 证明“只回传结果”的体系结构能够规避客户端下行瓶颈，但尚未回答存储
节点自身 CPU 是否会被计算压垮。

## 5. M3：存储节点 CPU 竞争敏感性

### 5.1 设计

M3 对 tan10 的 master、filer、volume 及 CPU Script 子进程施加启动时
`taskset` 亲和性：

- unlimited：0–31；
- 2 Core：0–1；
- 1 Core：0；
- 1 Core+Burn：0，同时运行 32 个忙循环进程。

客户端 Host C++ 本地计算不被绑定；P2P FPGA 计算位于 tan11。该设计验证的是
“存储节点 CPU 受限时，继续在 Server CPU 上计算是否合理”。

### 5.2 资源生效验证

| CPU 配置 | master/filer/volume 亲和性 | Burner | Load average |
| --- | --- | ---: | --- |
| unlimited | 0–31 | 0 | 0.74 / 0.81 / 0.35 |
| 2 Core | 0–1 | 0 | 0.55 / 0.76 / 0.36 |
| 1 Core | 0 | 0 | 0.95 / 0.88 / 0.43 |
| 1 Core+Burn | 0 | 32 | 20.85 / 6.62 / 2.47 |

### 5.3 结果

| CPU 配置 | Host C++ | CPU Script | P2P SmartSSD | CPU Script 相对不限 | P2P 相对不限 |
| --- | ---: | ---: | ---: | ---: | ---: |
| unlimited | 3.101 s | 0.512 s | 2.730 s | 1.00× | 1.00× |
| 2 Core | 2.761 s | 1.381 s | 2.525 s | **2.70×** | 0.93× |
| 1 Core | 2.760 s | 2.668 s | 2.492 s | **5.21×** | 0.91× |
| 1 Core+Burn | 2.790 s | 4.823 s | 2.535 s | **9.42×** | 0.93× |

![M3 CPU—时延](../../results/m3/figures/m3_latency_vs_cpu.svg)

### 5.4 解释

- CPU Script 对 Server CPU 限制高度敏感；
- P2P 不随 Server CPU 限制单调退化；
- `1 Core+Burn` 下 P2P 比 CPU Script 快 1.90×；
- Host 本地 C++ 搜索不受 tan10 CPU 亲和性限制，保持约 2.76–2.79 s，
  未出现与 CPU 限制对应的单调恶化；
- 因此“只下沉到 Server CPU”可以解决网络问题，却不能解决 Server CPU
  成为新瓶颈的问题。

## 6. 三项实验的交叉综合

为避免混用不同实验的绝对时延，下表使用**各自相对 unlimited 的倍数**：

| 压力维度 | Host C++ | CPU Script | P2P SmartSSD | 主要含义 |
| --- | ---: | ---: | ---: | --- |
| M2：10 Mbps 下行 | **53.69×** | 1.013× | 1.029× | 完整图库回传受网络限制 |
| M3：1 Core+Burn | 0.900× | **9.423×** | 0.928× | Server CPU 计算成为新瓶颈 |

Host 的 0.900× 不是“CPU 限制加速”，而是不同轮次缓存状态和运行波动造成的
非单调变化；其本地计算未被施加 CPU 限制。

交叉结果可以概括为：

1. 网络受限时，CPU Script 与 P2P 都能消除输入回传；
2. CPU 受限时，CPU Script 受到严重影响，而 P2P 保持稳定；
3. 只有同时满足“数据不回传 + 计算不依赖 Server CPU”的 P2P/FPGA 路径，
   能覆盖网络和 Server CPU 两类瓶颈。

## 7. 对系统设计的启示

### 7.1 数据位置应与计算位置共同设计

M1 和 M2 说明，只改变网络协议或增加缓存，无法解决完整输入必须回传的问题。
计算应尽可能靠近数据，并只返回小结果。

### 7.2 Server CPU 下沉不是终点

M3 说明 CPU Script 虽然消除了网络回传，但仍与存储服务共享 Server CPU。
CPU 资源紧张时，CPU Script 反而可能比 Host 路径更慢，形成新的中心瓶颈。

### 7.3 CSD 的价值是稳定性和资源解耦

P2P 在无资源压力时不一定是最快路径：M1 的 176 MiB 场景中，
CPU Script 为 0.519 s，P2P 为 2.177 s。其核心价值在于：

- 不向客户端返回完整图库；
- 不依赖 Server CPU 完成算子；
- 在网络或 Server CPU 受限时保持稳定；
- 可通过多 agent、流水化和并行归约继续提升设备吞吐。

因此，论文中不应将结论表述为“FPGA 在所有配置下都快于 CPU”，而应表述为
“CSD 提供了对网络和 Server CPU 双重瓶颈的资源解耦能力”。

## 8. Motivation 证据链

本阶段形成如下递进式论证：

```text
完整图库回传成本高（M1）
        ↓
减少回传可消除网络瓶颈（M2）
        ↓
CPU-only 方案将压力转移到 Server CPU（M3）
        ↓
需要将计算继续下沉到 SmartSSD/FPGA
```

这组证据支持学位论文中的 Motivation 章节，而不是替代后续机制实验：

- M1 提供数据搬运分解；
- M2 提供网络敏感性；
- M3 提供 Server CPU 敏感性；
- E1–E12 继续验证功能、调度、一致性、扩展性和稳定性。

## 9. 有效性与限制

1. M1–M3 均使用真实 CIFAR-10 图像，但主实验使用一个固定查询描述子；
2. 测量均为 warm 状态，不包含冷启动；
3. M1/M2 使用 tan10 与 tan11 的独立单节点集群；
4. M2 限制客户端下行，当前物理链路上限约 1 Gbps；
5. M3 限制 tan10 存储节点 CPU，未限制客户端 CPU；
6. M3 使用启动阶段 `taskset`，不是 cgroup CPUQuota；
7. Burner 为 32 个普通优先级忙循环；
8. P2P 当前由单 agent 顺序处理 chunk，设备并行度仍有优化空间；
9. P2P 的“P2P”表示 XRT 映射设备缓冲区直读，数据仍经过主机 PCIe；
10. 所有结论基于中位数及 P05/P95，不应用单次极值替代整体趋势。

## 10. M4 状态与后续工作

按照实验规划，M4 是独立的“真实应用动机”实验。当前尚未生成
`csd-experiments/results/m4/` 正式结果，因此本总结不将其列为已完成。

不过，M1–M3 已经采用真实图像检索负载，覆盖了 M4 的部分应用真实性目标。
M4 仍需补充：

- 多个留出查询图像；
- Top-K=1、5、20；
- precision@K 与逐项一致率；
- 冷/热启动分离；
- Python Host、优化 C++ Host、FPGA 三条基线的应用级比较；
- 更大图库和 chunk 数扩展。

建议下一步将 M4 与 E8 合并执行，避免重复准备同一 CIFAR-10 图库和查询集。

## 11. 论文写作建议

Motivation 章节可按以下逻辑组织：

1. 用 M1 说明主机路径需要搬运完整输入，Top-K 返回极小；
2. 用 M2 说明带宽受限时 Host 时延近似线性恶化，而存储侧路径稳定；
3. 用 M3 说明 Server CPU-only 下沉形成新瓶颈，FPGA 路径更稳定；
4. 汇总为“网络瓶颈 → Server CPU 瓶颈 → CSD 资源解耦”的研究动机；
5. 再进入系统设计章节，介绍 CSD-aware 调度、跨 chunk、P2P 和一致性机制。

图表建议：

- M1 使用端到端分组柱状图与 Host 成本分解图；
- M2 使用带宽—时延折线图和加速比折线图；
- M3 使用 CPU 配置—时延分组柱状图；
- 正文保留一张实验汇总表和一张证据链示意图。

## 12. 引用入口

### 正式结果

- [M1 数据搬运成本分解](../../results/m1/summary.md)
- [M2 网络带宽敏感性](../../results/m2/summary.md)
- [M3 存储节点 CPU 竞争敏感性](../../results/m3/summary.md)

### 原始数据与参数

- [M1 raw.csv](../../results/m1/raw.csv)
- [M2 raw.csv](../../results/m2/raw.csv)
- [M3 raw.csv](../../results/m3/raw.csv)

### 执行文档

- [M1 实验方案](../../../docs/experiment-playbooks/01-M1-数据搬运成本分解.md)
- [M2 实验方案](../../../docs/experiment-playbooks/02-M2-网络带宽敏感性.md)
- [M3 实验方案](../../../docs/experiment-playbooks/03-M3-CPU竞争敏感性.md)

### 系统设计

- [总体架构与详细设计](../../../docs/architecture/SeaweedFS-SmartSSD可计算存储系统总体架构与详细设计.md)
