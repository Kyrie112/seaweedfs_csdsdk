# E3 主机计算与近存计算对比：正式实验结果

> 实验编号：`E3`
> 实验日期：2026-12-18T10:07:16+00:00
> 测量代码版本：`a0eb00b82+e3-worktree`
> Agent SHA-256：`1b304db7af05b2f4b3b6f3e626f173ae9239c9b2a36f0c0c71b63b21e9bf866e`
> xclbin SHA-256：`eaa1ab32ff1abda3c4190398b8ad8b0a8ddfb90c8014f63e4fa09a7ef749a541`
> 主机基线：优化 C++ `real_image_topk`；算子：真实 CIFAR-10 图像 Top-5
> 总体结果：500/500 条测量通过，0 条失败

## 本阶段实验验证了什么

### 研究假设

- **H1（客户端下行带宽）**：Host C++ 需要接收完整图库，带宽限制应使 Host 时延近似按传输量/带宽增长；只回传 Top-K 的近存路径应基本不随下行带宽变化；
- **H2（客户端 CPU 约束）**：CPU 亲和性限制与争抢会压缩 Host 端计算的可用算力；近存路径的客户端只负责协议与小结果接收；
- **H3（近存路径稳定性）**：CPU Script、P2P direct 和 P2P auto 在客户端资源受限时，仍由存储节点读取数据并执行计算，应降低对主机侧资源的依赖；
- **H4（规模与外推边界）**：在 unlimited 条件下，路径随图库规模的变化可用于判断带宽受限时的收益边界；最坏资源组合需追加确认。

### 已验证的结论

- 完整 `16 MiB × 4 CPU × 5 带宽 × 4 路径 × 5 次` 主矩阵通过，且 16/64/176/256 MiB 规模确认与 `1 Core+Burn × 10 Mbps` 64 MiB 最坏组合确认均通过，总计 **500/500**。
- **基线无压力**：unlimited/unlimited 16 MiB 下，Host、CPU Script、P2P direct、P2P auto 中位时延分别为 **259.1 ms**、**246.8 ms**、**295.2 ms**、**295.8 ms**。此时 CPU Script 略快于 Host，P2P direct/auto 因固定路径开销略慢。
- **带宽效应**：unlimited 到 10 Mbps 的全部带宽档中，Host 的最大/最小中位时延比为 **52.22×**，CPU Script、P2P direct、auto 分别为 **1.02×**、**1.07×**、**1.09×**。10 Mbps 下 Host 为 **13529.9 ms**；10 Mbps 下，CPU Script 为 **252.3 ms**，P2P direct 为 **294.7 ms**，auto 为 **273.1 ms**。Host 的主要退化来自完整图库下行，近存路径只接收 Top-K 小结果。
- **客户端 CPU 效应**：在 unlimited 带宽下，Host 在 unlimited、2 Core、1 Core 的中位时延为 **259.1/259.8/265.9 ms**，单线程 helper 对核数上限不敏感；加入 8 个同核 Burner 后升至 **1636.8 ms**（相对基线 **6.32×**）。同档下 CPU Script、P2P direct、auto 为 **329.3 ms**、**391.6 ms**、**338.2 ms**，相对 Host 的加速比分别为 **4.97×**、**4.18×**、**4.84×**。
- **最坏组合确认**：64 MiB、`1 Core+Burn × 10 Mbps` 下，Host 为 **57691.4 ms**，CPU Script、P2P direct、auto 分别为 **360.2 ms**、**1197.2 ms**、**4543.9 ms**；对应加速比为 **160.16×**、**48.19×**、**12.70×**。
- **规模确认**：unlimited/unlimited 的 256 MiB 下，Host 为 **3952.6 ms**，CPU Script 为 **554.0 ms**，P2P direct 为 **4460.1 ms**，auto 为 **52972.2 ms**。无网络压力时 CPU Script 最快；auto 在 176/256 MiB 命中页缓存后受 P2P 映射写入成本限制而显著退化。
- **路径验收**：P2P direct 的 `direct_hits` 与 chunk 数逐项一致、`cache_hits=0`；auto 的执行模式分布为 `fpga-auto-cache`=10, `fpga-auto-direct`=105, `fpga-auto-mixed`=10，所有 auto 请求均满足 `direct_hits + cache_hits == chunk_count`，没有进入 CPU `hosttopk` 回退。

### 未验证的边界

- E3 的 CPU/带宽限制位于**客户端/主机侧**；Server CPU 限制和服务器上传带宽限制分别由 M3 与服务端资源实验单独评估，不能把两者混为同一瓶颈；
- 使用一个固定 CIFAR-10 查询和一条查询描述子；多查询应用级差异属于 M4/E8；
- 当前客户端 Host C++ helper 为单线程实现，因此 `2core`/`1core` 亲和性主要验证资源上限，`1core+burn` 才能直接测到单核争抢；
- E3 的 P2P/auto 使用单一 SmartSSD 节点，跨节点多副本、故障切换和 E4 的并发扩展不在本实验范围内；
- auto 路径在页面缓存已驻留时可能选择 `cache`/混合路径，其性能边界与 E2 的页缓存/映射发现相关，不能把 auto 当作独立于内存放置的万能策略；
- 同机共享宿主负载可能导致中小差异波动，因此结论以大数量级资源效应、跨规模方向一致性和 P05–P95 为依据。

### 对后续实验的作用

E3 建立了主机路径与近存路径在 CPU×带宽网格上的统一成本基线，为 E4 的跨 chunk 并发、E5 的副本调度、E10 的消融和 E9 的决策成本模型提供可复算数据。E3 也把两条优化轴分开：**减少数据回传**（带宽维度）与**减少主机 CPU 计算**（CPU 维度）可以分别获得收益，而 P2P/auto 的实际收益还会受到页缓存与映射实现影响。

## 1. 实验设计

### 1.1 分层矩阵

直接运行 4 CPU × 5 带宽 × 4 图库规模 × 4 路径 × 5 次会产生大量低带宽长尾（256 MiB@10 Mbps 单次约 3.5 分钟），因此采用可复算的分层设计：

- **grid**：固定 16 MiB，完整 4 CPU × 5 带宽 × 4 路径 × 5 次；
- **scale**：unlimited/unlimited，16/64/176/256 MiB × 4 路径 × 5 次；
- **stress**：64 MiB，固定 `1 Core+Burn × 10 Mbps` × 4 路径 × 5 次，确认最坏资源组合。

这一设计覆盖 E3 手册要求的 CPU、带宽、路径与 16–256 MiB 数据范围，同时保持每个正式组合 5 次重复。

### 1.2 路径与拓扑

| 路径 | 执行位置 | 客户端接收量 | 计算实现 |
| --- | --- | --- | --- |
| Host C++ | 客户端主机 | 完整图库 | 优化 C++ `real_image_topk` |
| CPU Script | tan10 CPU volume | Top-5 | SeaweedFS CPU Script + C++ helper |
| P2P direct | tan11 SmartSSD | Top-5 | O_DIRECT → SmartSSD P2P buffer → FPGA kernel |
| P2P auto | tan11 SmartSSD | Top-5 | P2P buffer + `mincore` cache-aware 策略 → FPGA kernel |

CPU/Host 集群为 tan10 单节点 master/filer/volume；SmartSSD 集群为 tan11 单节点 master/filer/volume/agent。两集群使用 16 MiB chunk 上限、副本 `000` 和独立 Filer（tan10:8888、tan11:8888）。

### 1.3 客户端 CPU 限制

CPU 限制只作用于运行实验的客户端进程及其 `curl`/Host C++ 子进程：

1. `unlimited`：恢复客户端全部可用 CPU（本机 120 核）；
2. `2core`：客户端进程树限制在 2 个可用 CPU；
3. `1core`：限制在 1 个可用 CPU；
4. `1core+burn`：限制在 1 个 CPU，并在同一 CPU 上启动 8 个忙循环进程制造争抢。

每个 CPU 档在切换时记录父子进程 `sched_getaffinity`、Burner 数、Load average 和一次 4 路 CPU 容量探测；该探测只用于验证限制生效，不进入 E3 请求时延。

### 1.4 客户端下行带宽限制

使用与 M2 相同的 `curl --limit-rate` 对四条路径统一施加客户端下行限速：

| 档位 | 字节/秒 |
| --- | ---: |
| unlimited | 无限限速，受物理链路约束 |
| 100 Mbps | 12,500,000 |
| 50 Mbps | 6,250,000 |
| 20 Mbps | 2,500,000 |
| 10 Mbps | 1,250,000 |

Host 的实测带宽由完整下载字节数和 `curl time_total` 计算；近存路径的响应只有 Top-K 文本，带宽限制对其小结果传输影响极小。

## 2. 正确性与资源限制校准

### 2.1 CPU 限制状态

| CPU 档 | 客户端 cpuset | 子进程 cpuset | Burners | 容量探测 (ms) | Load average |
| --- | --- | --- | ---: | ---: | --- |
| Unlimited | 0-119 | 0-119 | 0 | 196.869 | 0.03 0.61 0.85 |
| 2 Core | 0-1 | 0-1 | 0 | 343.220 | 0.14 1.05 1.01 |
| 1 Core | 0 | 0 | 0 | 726.280 | 1.03 1.78 1.21 |
| 1 Core+Burn | 0 | 0 | 8 | 2253.953 | 1.14 0.61 0.79 |

### 2.2 带宽限制状态

| 配置带宽 | Host 实测中位 Mbps |
| --- | ---: |
| Unlimited | 918.337 |
| 100 Mbps | 100.118 |
| 50 Mbps | 50.081 |
| 20 Mbps | 20.019 |
| 10 Mbps | 10.008 |

| 检查项 | 结果 |
| --- | ---: |
| 总测量数 | 500 |
| 通过 | 500 |
| 失败 | 0 |
| Host Top-5 | 125/125 |
| CPU Script Top-5 | 125/125 |
| P2P direct Top-5 / direct hits | 125/125 |
| P2P auto Top-5 / direct+cache hits | 125/125 |
| 每个正式组合重复 | 5 |
| P2P 回退到 CPU | 0 |

## 3. 16 MiB CPU × 带宽主矩阵

### 3.1 中位端到端时延（ms）

| 路径 | CPU | 无限制 | 100 Mbps | 50 Mbps | 20 Mbps | 10 Mbps |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Host C++ | Unlimited | 259.1 | 1454.0 | 2795.5 | 6818.4 | 13529.9 |
| Host C++ | 2 Core | 259.8 | 1450.3 | 2793.0 | 6819.5 | 13527.1 |
| Host C++ | 1 Core | 265.9 | 1452.4 | 2793.9 | 6828.6 | 13537.2 |
| Host C++ | 1 Core+Burn | 1636.8 | 2359.5 | 3706.0 | 7743.6 | 14449.9 |
| CPU Script | Unlimited | 246.8 | 249.9 | 251.6 | 251.2 | 252.3 |
| CPU Script | 2 Core | 246.6 | 246.4 | 246.3 | 249.0 | 248.2 |
| CPU Script | 1 Core | 245.9 | 247.4 | 249.2 | 248.0 | 252.3 |
| CPU Script | 1 Core+Burn | 329.3 | 321.4 | 324.2 | 319.2 | 334.6 |
| P2P direct | Unlimited | 295.2 | 275.9 | 278.6 | 276.0 | 294.7 |
| P2P direct | 2 Core | 287.9 | 291.4 | 284.5 | 311.4 | 294.1 |
| P2P direct | 1 Core | 293.2 | 298.1 | 286.2 | 301.5 | 290.4 |
| P2P direct | 1 Core+Burn | 391.6 | 353.0 | 367.1 | 372.6 | 369.7 |
| P2P auto | Unlimited | 295.8 | 298.5 | 283.8 | 280.3 | 273.1 |
| P2P auto | 2 Core | 279.9 | 279.5 | 295.6 | 318.1 | 291.6 |
| P2P auto | 1 Core | 271.9 | 303.6 | 311.7 | 287.3 | 285.0 |
| P2P auto | 1 Core+Burn | 338.2 | 387.8 | 382.3 | 365.4 | 352.3 |

![E3 latency heatmap](figures/e3_latency_heatmap.svg)

### 3.2 相对 Host C++ 的加速比

| 路径 | CPU | 无限制 | 100 Mbps | 50 Mbps | 20 Mbps | 10 Mbps |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| CPU Script | Unlimited | 1.05× | 5.82× | 11.11× | 27.14× | 53.63× |
| CPU Script | 2 Core | 1.05× | 5.89× | 11.34× | 27.38× | 54.51× |
| CPU Script | 1 Core | 1.08× | 5.87× | 11.21× | 27.53× | 53.65× |
| CPU Script | 1 Core+Burn | 4.97× | 7.34× | 11.43× | 24.26× | 43.18× |
| P2P direct | Unlimited | 0.88× | 5.27× | 10.03× | 24.70× | 45.92× |
| P2P direct | 2 Core | 0.90× | 4.98× | 9.82× | 21.90× | 46.00× |
| P2P direct | 1 Core | 0.91× | 4.87× | 9.76× | 22.65× | 46.61× |
| P2P direct | 1 Core+Burn | 4.18× | 6.68× | 10.09× | 20.78× | 39.09× |
| P2P auto | Unlimited | 0.88× | 4.87× | 9.85× | 24.33× | 49.54× |
| P2P auto | 2 Core | 0.93× | 5.19× | 9.45× | 21.44× | 46.40× |
| P2P auto | 1 Core | 0.98× | 4.78× | 8.96× | 23.77× | 47.49× |
| P2P auto | 1 Core+Burn | 4.84× | 6.08× | 9.69× | 21.19× | 41.01× |

![E3 speedup heatmap](figures/e3_speedup_heatmap.svg)

加速比定义为同一 CPU、带宽和规模下 `Host 中位时延 / 当前路径中位时延`；大于 1 表示当前路径更快，小于 1 表示当前路径更慢。热力图使用离散纯色色块，不以渐变表达数值。

## 4. 规模确认与最坏资源组合

### 4.1 unlimited/unlimited 规模确认（ms）

| 路径 | 16 MiB | 64 MiB | 176 MiB | 256 MiB |
| --- | ---: | ---: | ---: | ---: |
| Host C++ | 262.7 | 997.3 | 2778.7 | 3952.6 |
| CPU Script | 246.8 | 261.0 | 533.6 | 554.0 |
| P2P direct | 314.8 | 1068.0 | 2988.2 | 4460.1 |
| P2P auto | 299.9 | 4300.0 | 36815.8 | 52972.2 |

### 4.2 64 MiB `1 Core+Burn × 10 Mbps` 确认（ms）

| 路径 | 中位时延 (ms) | P05–P95 (ms) | 相对 Host 加速比 | 执行模式 |
| --- | ---: | ---: | ---: | --- |
| Host C++ | 57691.4 | 57575.2–57949.7 | 1.00× | optimized-cpp-host |
| CPU Script | 360.2 | 333.9–377.0 | 160.16× | cpu-script |
| P2P direct | 1197.2 | 1174.8–1258.8 | 48.19× | fpga-p2p-direct |
| P2P auto | 4543.9 | 4416.3–5177.7 | 12.70× | fpga-auto-mixed |

## 5. 阶段耗时

下表为 16 MiB unlimited/unlimited 基线下的可见阶段中位数（ms）。CPU/P2P 的 dispatch/read/kernel 是各 chunk 响应头的汇总量，不能直接相加为墙钟时延；Host 的下载与本地计算则直接组成端到端时延。

| 路径 | 下载 | Host 计算 | 聚合/分发 | 设备读取 | Kernel | 端到端 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Host C++ | 153.56 | 104.45 | - | - | - | 259.08 |
| CPU Script | - | - | 237.00 | 0.00 | 0.00 | 246.79 |
| P2P direct | - | - | 284.00 | 10.00 | 68.00 | 295.21 |
| P2P auto | - | - | 286.00 | 10.00 | 67.00 | 295.81 |

![E3 stage timing](figures/e3_stage_breakdown.svg)

## 6. 学术讨论

### 6.1 带宽维度：输入回传与结果回传的差异

Host C++ 必须把完整图库从存储节点搬到客户端，因此其总时延随 `数据量 / 下行带宽` 增长。CPU Script、P2P direct 和 P2P auto 只返回一个 Top-5 文本结果，输入读取和设备计算留在存储节点，客户端带宽从完整图库传输问题转化为小结果传输问题。

### 6.2 CPU 维度：减少主机计算与减少主机资源占用

Host C++ 的描述子、距离和 Top-K 扫描在客户端执行，CPU 亲和性限制与 Burner 争抢会压缩其可用计算时间；近存路径把这部分工作移到存储节点或 FPGA。需要注意，单线程 Host helper 在 `2core`/`1core` 下未必比 `unlimited` 慢，真正能造成显著退化的是 `1core+burn` 的争抢状态；因此实验应区分“核数上限”和“CPU 实际竞争”。

本实验中，Host 在 unlimited/2 Core/1 Core/1 Core+Burn 的 unlimited 带宽中位时延分别为 **259.1/259.8/265.9/1636.8 ms**；CPU 容量探测也由 **196.869 ms** 增至 **2253.953 ms**。这直接支持“单线程算子在 CPU 争抢下才会显著退化”的解释。

### 6.3 近存路径的两类收益

- **带宽收益**：完整图库下行被消除，低带宽时 Host 与近存路径的差距随带宽降低而扩大；
- **CPU 收益**：客户端不再承担完整图库的描述子与 Top-K 扫描，存储节点 CPU Script 与 FPGA 分别代表 CPU 侧和可编程设备侧的执行基线。

### 6.4 auto、页缓存与内存放置

E2 已证明“页缓存命中”在当前 P2P 映射实现下不一定带来端到端收益；E3 中的 auto 路径进一步验证了该边界。auto 能按页缓存状态选择 `direct` 或 `cache`，但它仍然受 P2P 映射写入成本约束，因此不能把 auto 等同于全场景最优。后续应将内存放置、缓存状态和请求规模纳入统一的执行层决策。

E3 的 auto 执行模式分布为 `fpga-auto-cache`=10, `fpga-auto-direct`=105, `fpga-auto-mixed`=10；在 unlimited/unlimited 256 MiB 中，auto 因选择 cache 路径达到 **52972.2 ms**，远高于同规模 P2P direct 的 **4460.1 ms** 和 CPU Script 的 **554.0 ms**。这说明“缓存命中率”不能单独作为执行层决策目标，必须同时建模目标内存写入成本。

### 6.5 与 Server 端实验的边界

M3 与服务端资源实验限制的是存储节点 CPU/上传带宽，用来验证“计算只下沉到 Server CPU 时会形成新的 Server 瓶颈”；E3 限制的是主机客户端 CPU/下行带宽，用来比较 Host 与存储侧执行。两类结果合起来才构成完整论证：既需要把计算从主机移走，也需要在 Server 资源不足时进一步把计算移入 CSD 设备。

## 7. 可复现性与产物

- `raw.csv`：直联与 auto 两阶段合并后的全部测量记录；
- `summary.csv`：按模式、CPU、带宽、规模和路径聚合的统计与相对 Host 加速比；
- `parameters.env`：版本、硬件哈希、矩阵与资源限制口径；
- `reference-result.txt`：四档图库的独立 Top-5 参考；
- `figures/`：时延热力图、加速比热力图和阶段耗时图；
- `run.log`：部署、集群切换、两阶段测量和汇总日志；
- `agent-*.log`：P2P direct/auto 阶段 agent 日志。
