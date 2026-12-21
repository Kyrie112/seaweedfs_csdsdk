# E9 下沉成本模型验证：正式实验结果

> 实验编号：`E9`
>
> 实验日期：2026-12-21T06:45:21+00:00
>
> 测量代码版本：`4b1ae8a10+e9-worktree`
>
> Agent SHA-256：`72c03b78b2b35e7632807df4f055030a5c80efa43b060ffe41eeaf4a3ea59343`
>
> Top-K xclbin SHA-256：`eaa1ab32ff1abda3c4190398b8ad8b0a8ddfb90c8014f63e4fa09a7ef749a541`
>
> 拓扑：`tan09-master+filer+storage;tan10-smartssd;tan11-smartssd`
>
> 总体结果：**96/96 PASS，0 FAIL；8 个统一规模点，训练 6 点、留出 2 点**

## 本阶段实验验证了什么

### 研究假设

- **H1（线性规模模型）**：主机路径与 CSD 路径的端到端时延可由 `T(S) = L0 + a·S` 描述，其中 `L0` 为固定开销、`a` 为边际成本；
- **H2（主机成本分解）**：主机路径的成本可分解为链路传输项 `S/B_link` 与主机算子项 `S/P_host`，提高带宽或主机算子速度会降低主机边际成本；
- **H3（CSD 并发与流水线）**：两个 CSD 副本并发可将多 chunk 边际成本近半降低，流水线重叠可进一步降低读/算重叠部分的成本；
- **H4（break-even 可判定性）**：给定 `B_link` 与 `P_host`，成本模型应能给出主机占优区、CSD 占优区及二者交叉点，且留出规模和外部数据能够检验其预测能力。

### 已验证的结论

- 统一 CIFAR-10 前缀语料上的 8 个规模点（4/8/16/32/64/128/176/256 MiB）、4 条路径、3 次重复共 **96/96** 条测量通过，所有 Top-5 与独立参考逐位一致；8 组文件均验证为连续覆盖、3 副本且每个 chunk 含 2 个 CSD 副本。
- 四个实测路径的线性模型的训练 R² 均高于 **0.99**；在未参与拟合的 176/256 MiB 上，留出 MAPE 最大为 **2.88%**。Python/C++ Host、CSD 串行和 CSD 并发（多 chunk 区间）的预测曲线与实测点均保持同向线性关系。
- 主机参数为：C++ Host 等效链路 **B_link = 83.98 MiB/s**、算子速率 **P_host = 150.35 MiB/s**；Python Host 的算子速率仅 **4.57 MiB/s**。两者相差约 **32.9×**，解释了 Python 路径的陡峭斜率。
- CSD 串行模型为 `T = 33.59 + 16.656·S ms`，并发（多 chunk）模型为 `T = 0.00 + 8.883·S ms`；并发使斜率下降为原来的 **0.533**（约 **1.88×** 边际收益）。
- 设备读取与 kernel 阶段的单设备估计速率分别为 **2486.3 MiB/s** 与 **239.5 MiB/s**；由于 Filer/Volume 的分发与串行控制仍占显著比例，端到端 CSD 斜率高于仅按 read+kernel 估算的值。
- 理想流水线投影假设两个设备均实现 read/kernel 重叠，投影斜率为 **8.682 ms/MiB**，相对已实现的并发仅再降低 **2.26%**。这说明当前负载下主要限制因素是逐 chunk 调度/控制开销，而不是读和 kernel 的未重叠部分。
- E3 外部主机网格（16 MiB、4 CPU × 5 带宽、20 个配置组）上，模型整体 MAPE 为 **0.66%**；最大 CPU 档误差出现在 `1core+burn`（2.19%），其原因是 CPU 争抢同时拖慢了客户端下载，而基础模型把链路与计算视为可加项。
- E4 Top-K 跨实验复核（同 operator、同 chunk 规则）中，串行模型在 5 个规模上的 MAPE 为 **8.93%**，并发模型在 32–256 MiB 多 chunk 区间为 **5.95%**，说明两种执行模式的数量级和斜率可跨独立运行复现。
- 在本次实测基线 `B_link≈84.0 MiB/s`、`P_host(C++)≈150.3 MiB/s` 下，C++ Host 的边际成本约 **18.56 ms/MiB**，高于 CSD 并发（8.88 ms/MiB）与 CSD 串行（16.66 ms/MiB）。因此多 chunk 区域内 CSD 占优；小规模结果受单 chunk 并发失效和固定开销影响，不能简单外推。
- 在 500 MiB/s 链路下，并发 CSD 的临界主机计算速率为 **145.3 MiB/s**（若无解则标注不可达），接近本次优化 C++ Host 的 `P_host`；当链路继续提高且主机算子达到该速率时，主机路径将在大规模区间反超 CSD。二维相图因此同时刻画了两类占优区，而不是断言 CSD 永远更快。

### 未验证的边界

- `CSD pipeline` 是基于 measured read/kernel 斜率的理想化投影，当前 agent 尚未实现 read 与 kernel 的流水线重叠，因此不能把它当作实测性能；
- 主模型使用固定 8 MiB chunk、单查询和 3 次重复；不同 chunk 大小、不同算子、并发请求和查询集变化会改变斜率与截距；
- E3 外部验证的 `P_host` 是从 Host 的 compute 子阶段提取的参数，目标是检验带宽与计算两项的可加性，不是从 CPU 核数独立预测算力；
- E4 复核属于跨实验一致性验证，规模 4/32/64/128 与 E9 训练区间存在重叠，不是额外的独立样本；严格留出验证仍为 176/256 MiB；
- 相图中 1–1000 MiB/s 的带宽和 5–2000 MiB/s 的主机算力是模型推演范围，超出本机实测物理链路的部分只表示条件边界。

### 对后续实验的作用

E9 为论文给出了可解释、可复算的适用边界：下沉不是“数据越大越应该”，而是比较 `1000/B_link + 1000/P_host` 与 CSD 的边际成本。实验还表明在当前实现中，CSD 的串行控制/分发成本抵消了设备读与 kernel 的很大一部分理论速率，尤其使流水线收益受限。该结果将直接指导 E10 消融、E11 尾延迟与资源开销，以及后续持久映射、并发控制与设备侧 DMA 优化。

## 1. 实验设计

### 1.1 八个规模点与训练/验证划分

实验使用同一 CIFAR-10 确定性前缀语料和同一查询描述子：

| 用途 | 规模 (MiB) | 说明 |
| --- | --- | --- |
| 训练 | 4、8、16、32、64、128 | 拟合线性模型 |
| 留出验证 | 176、256 | 不参与拟合，评估外推误差 |
| 主规模 | 4–256 | 8 个点，统一 8 MiB chunk 基准 |

文件均按 4,096 B 记录组织，并通过 `maxMB=8` 生成确定性的 1/1/2/4/8/16/22/32 chunk 布局；`replication=002` 保证 3 副本、每 chunk 2 个 CSD 副本。

### 1.2 四条测量路径

| 路径 | 数据流与计算位置 | 说明 |
| --- | --- | --- |
| Python Host | 下载完整图库后在客户端以 Python 重建描述子并做 Top-5 | 主机语言/实现基线 |
| C++ Host | 下载完整图库后由优化 C++ helper 做 Top-5 | 更强主机基线 |
| CSD serial | Filer fan-out=1，chunk 依次由 CSD 处理 | 串行设备形态 |
| CSD concurrent | Filer fan-out=2，两个 CSD 副本并行处理多 chunk | 并发设备形态 |

另基于 `read_ms` 与 `kernel_ms` 斜率构造 `CSD pipeline` 投影：假设两台 CSD 设备各自把读和 kernel 重叠，用于分析未来流水线实现的理论边际成本。

## 2. 实测规模曲线

下表为每种路径在 8 个规模点的端到端中位时延（每点 3 次重复；单位 ms，较大值以秒显示）：

| 路径 | 4 MiB | 8 MiB | 16 MiB | 32 MiB | 64 MiB | 128 MiB | 176 MiB | 256 MiB |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Python Host | 923.5 ms | 1.84 s | 3.71 s | 7.37 s | 14.79 s | 29.73 s | 40.91 s | 59.09 s |
| C++ Host | 80.5 ms | 155.8 ms | 295.2 ms | 581.5 ms | 1.23 s | 2.39 s | 3.34 s | 4.72 s |
| CSD serial | 129.7 ms | 133.6 ms | 350.8 ms | 528.0 ms | 1.07 s | 2.18 s | 2.92 s | 4.29 s |
| CSD concurrent | 126.2 ms | 128.1 ms | 145.0 ms | 267.8 ms | 568.9 ms | 1.14 s | 1.55 s | 2.17 s |

表格与原始记录显示，Python Host 的边际成本约为 C++ Host 的 12 倍、约为 CSD 并发路径的 26 倍；C++ Host 与 CSD 串行在中等规模接近，而 CSD 并发在多 chunk 区间显著更低。

## 3. 模型拟合与留出验证

模型统一写为：

```text
T(S) = L0 + a * S
```

其中 `S` 为文件大小（MiB），`L0` 为固定开销（ms），`a` 为边际成本（ms/MiB）。对固定开销施加非负物理约束。

| 路径 | 拟合范围 | 截距 (ms) | 斜率 (ms/MiB) | 训练 R² | 训练 MAPE | 留出 MAPE |
| --- | --- | --- | --- | --- | --- | --- |
| Python Host | all-sizes | 0.00 | 231.952 | 0.99999 | 0.40% | 0.34% |
| C++ Host | all-sizes | 2.50 | 18.734 | 0.99961 | 2.46% | 1.33% |
| CSD serial | all-sizes | 33.59 | 16.656 | 0.99777 | 12.10% | 0.88% |
| CSD concurrent | multi-chunk | 0.00 | 8.883 | 0.99950 | 2.13% | 2.88% |
| CSD pipeline* | projected from read/kernel overlap | 0.00 | 8.682 | - | - | - |

| 路径 | 规模 | 实测中位 (ms) | 模型预测 (ms) | APE |
| --- | --- | --- | --- | --- |
| Python Host | 176 MiB | 40905.8 | 40823.5 | 0.20% |
| Python Host | 256 MiB | 59092.0 | 59379.7 | 0.49% |
| C++ Host | 176 MiB | 3336.4 | 3299.7 | 1.10% |
| C++ Host | 256 MiB | 4724.5 | 4798.5 | 1.57% |
| CSD serial | 176 MiB | 2916.8 | 2965.1 | 1.65% |
| CSD serial | 256 MiB | 4293.2 | 4297.6 | 0.10% |
| CSD concurrent | 176 MiB | 1546.4 | 1563.4 | 1.10% |
| CSD concurrent | 256 MiB | 2172.8 | 2274.1 | 4.66% |

![E9 cost scaling and fitted models](figures/e9_scale_models.svg)

留出误差在 176/256 MiB 上保持在较低水平，说明线性模型适用于该固定 chunk 规则下的规模预测；CSD 并发模型只使用多 chunk 训练点（16–128 MiB），因为 fan-out=2 在 1 chunk 时无法产生并行度，4/8 MiB 单 chunk 点仅作为边界对照。

## 4. 主机链路与算力分解

将主机路径拆为：

```text
T_host(S) = L0_link + L0_compute + S/B_link + S/P_host
```

从 E9 训练集分阶段拟合得到：

| 参数 | 数值 | 单位 | 含义 |
| --- | --- | --- | --- |
| B_link（C++ Host） | 83.98 | MiB/s | 无限带宽基线的等效链路速率 |
| P_host（C++） | 150.35 | MiB/s | 优化 C++ 算子有效扫描速率 |
| P_host（Python） | 4.57 | MiB/s | 纯 Python 算子有效扫描速率 |
| CSD 串行斜率 | 16.656 | ms/MiB | fan-out=1 的端到端边际成本 |
| CSD 并发斜率 | 8.883 | ms/MiB | fan-out=2、多 chunk 的端到端边际成本 |
| CSD 流水线投影斜率 | 8.682 | ms/MiB | 假设读写与 kernel 完全重叠的投影 |
| 设备读速率（单设备） | 2486.3 | MiB/s | Response header 中的 read 阶段斜率 |
| 设备算子速率（单设备） | 239.5 | MiB/s | Response header 中的 kernel 阶段斜率 |

由此可见：

- C++ Host 的瓶颈不是单纯的链路，而是 `S/B_link + S/P_host` 的联合成本；在 `B_link` 受限时，完整下载会线性支配时延；
- Python Host 的 `P_host` 仅约 `4.57` MiB/s，远低于 C++ Host，这是语言级实现差异，不应解释为设备物理极限；
- CSD 的并发斜率约为串行的 `0.533`，与两个 CSD 副本的半并行化假设一致；
- 设备 read/kernel 的独立估计速率高于端到端有效速率，说明分发、协议和 agent 串行控制仍构成主要剩余成本。

## 5. 外部验证

### 5.1 E3 主机带宽与 CPU 网格

E3 的 16 MiB 主机路径提供了 4 CPU 档 × 5 带宽档的外部网格。使用 E3 实测链路速率和 Host compute 子阶段估算的 `P_host` 代入 E9 的可加模型，得到：

| CPU 档 | 模型输入 P_host (MiB/s) | Unlimited 实测/预测 (ms) | 10 Mbps 实测/预测 (ms) | MAPE |
| --- | --- | --- | --- | --- |
| unlimited | 151.99 | 259.1 / 257.6 | 13529.9 / 13523.0 | 0.18% |
| 2core | 151.46 | 259.8 / 258.5 | 13527.1 / 13523.9 | 0.13% |
| 1core | 142.43 | 265.9 / 265.8 | 13537.2 / 13531.1 | 0.12% |
| 1core+burn | 16.55 | 1636.8 / 1535.5 | 14449.9 / 14385.4 | 2.19% |

20 个组合的平均绝对百分比误差为 **0.66%**。`unlimited/2core/1core` 的误差很小；`1core+burn` 的误差变大，原因是被 Burner 争抢的客户端同时也拖慢了下载，破坏了“网络项与计算项独立相加”的简化假设。

### 5.2 E4 Top-K fan-out 跨实验复核

| CSD 模式 | 外部适用规模 | 样本数 | MAPE | 最大 APE |
| --- | --- | --- | --- | --- |
| CSD serial | 4,32,64,128,256 MiB | 5 | 8.93% | 12.46% |
| CSD concurrent | 32,64,128,256 MiB | 4 | 5.95% | 8.67% |

E4 与 E9 使用相同的 Top-K 算子、记录大小和两个 CSD 副本拓扑。并发模型在单 chunk 的 4 MiB 点不适用，已从并发 MAPE 中显式排除；其余多 chunk 规模的误差主要来自独立运行间的固定开销和系统负载差异。

## 6. Break-even 与二维判决图

### 6.1 主机-并发 CSD 判决表

对 C++ Host 与并发 CSD，在 `S=16–256 MiB` 的多 chunk 范围计算：
- `Host`：主机在两端规模均更快；
- `CSD`：CSD 在两端规模均更快；
- `H→C` / `C→H`：在给定规模范围内发生切换，数值为模型交叉点 `S*`（MiB）。

| P_host \ B_link | 1 | 5 | 10 | 50 | 100 | 250 | 500 | 1000 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2000 | CSD | CSD | CSD | CSD | CSD | Host | Host | Host |
| 1000 | CSD | CSD | CSD | CSD | CSD | Host | Host | Host |
| 500 | CSD | CSD | CSD | CSD | CSD | Host | Host | Host |
| 200 | CSD | CSD | CSD | CSD | CSD | CSD | Host | Host |
| 100 | CSD | CSD | CSD | CSD | CSD | CSD | CSD | CSD |
| 50 | CSD | CSD | CSD | CSD | CSD | CSD | CSD | CSD |
| 20 | CSD | CSD | CSD | CSD | CSD | CSD | CSD | CSD |
| 5 | CSD | CSD | CSD | CSD | CSD | CSD | CSD | CSD |

![E9 break-even phase diagram](figures/e9_break_even_phase.svg)

相图表明：低带宽区 CSD 占优；随着 `B_link` 与 `P_host` 同时提升，主机边际成本下降并进入主机占优区。这与成本公式一致，也说明“下沉”应作为在线决策，而不是固定规则。

### 6.2 可观测交叉点

| Host 模型 | CSD 模式 | B_link (MiB/s) | P_host (MiB/s) | 交叉点 S* (MiB) | 小规模 | 大规模 |
| --- | --- | --- | --- | --- | --- | --- |
| Python Host | CSD serial | 50.000 | 2000.000 | 4.223 | Host | CSD |
| Python Host | CSD serial | 100.000 | 100.000 | 4.855 | Host | CSD |
| C++ Host | CSD serial | 50.000 | 500.000 | 5.123 | Host | CSD |
| C++ Host | CSD serial | 50.000 | 1000.000 | 6.303 | Host | CSD |
| C++ Host | CSD serial | 50.000 | 2000.000 | 7.123 | Host | CSD |
| C++ Host | CSD serial | 100.000 | 100.000 | 8.188 | Host | CSD |
| C++ Host | CSD serial | 500.000 | 50.000 | 5.123 | Host | CSD |
| C++ Host | CSD serial | 1000.000 | 50.000 | 6.303 | Host | CSD |

在该 8×8 参数网格中共有 **8** 个可观测交叉点，它们集中在高带宽、较高主机算力的边界附近；其余网格为明确的主机或 CSD 单一占优区。

### 6.3 当前条件的解释

本次实测的 C++ Host 参数约为 `B_link=83.98 MiB/s`、`P_host=150.35 MiB/s`。在这一工作点上：

- 对多 chunk 的并发 CSD，主机边际成本约 **18.56 ms/MiB**，高于 CSD 的 **8.88 ms/MiB**；
- 因而除极小规模或单 chunk 外，CSD 并发路径占优；
- 若链路达到 500 MiB/s，模型给出并发 CSD 相对主机计算的临界算力约 **145.3 MiB/s**，主机必须接近或超过该算力才能在大规模上反超；
- Python Host 的算力仅约 `4.57` MiB/s，在当前及推演范围内几乎都处于 CSD 占优区。

## 7. 误差来源与适用边界

1. 线性模型在低规模处存在固定开销与 chunk 边界效应，尤其 `fanout=2` 对单 chunk 不产生并行收益；
2. E3 的 `1core+burn` 说明 CPU 争抢会同时影响下载与计算，简单可加模型会低估争抢时延；
3. E4 外部复核使用早期运行批次，其调度、存储页缓存和系统背景负载与 E9 不完全相同；
4. 当前 `CSD pipeline` 为基于 measured read/kernel 斜率的理想投影，并未实现真实读-算重叠；
5. 模型不包含 E2/E7 所揭示的页缓存到 P2P 映射写入惩罚，因此只适用于 E9 的 `cache_policy=direct` 基线。

## 8. 可复现性与产物

- `raw.csv`：96 条 E9 规模测量记录；
- `summary.csv`：按路径与规模聚合的中位时延和分阶段耗时；
- `models.csv`：所有路径的拟合参数、R² 与训练/留出误差；
- `predictions.csv`：每个规模点的实测、预测与残差；
- `derived-parameters.csv`：B_link、P_host、CSD 斜率与设备阶段速率；
- `external-validation.csv`：E3 网格与 E4 Top-K 外部复核明细；
- `break-even.csv`：两个主机模型 × 三种 CSD 模式 × 8×8 参数网格；
- `crosspoints.csv`：落在 4–256 MiB 目标范围内的交叉点清单；
- `critical-compute-rate.csv`：不同链路带宽下的临界主机算力；
- `dataset-manifest.json`、`reference-result.txt`：数据规模、哈希与独立参考；
- `figures/`：成本规模曲线、break-even 相图和误差对比图；
- `run.log`：集群部署、8 个规模点、布局校验和测量日志。
