# E5 异构副本调度对比：正式实验结果

> 实验编号：`E5`
> 实验日期：2026-12-19T06:52:37+00:00
> 测量代码版本：`e488d8c48+e5-worktree`
> Agent SHA-256：`1b304db7af05b2f4b3b6f3e626f173ae9239c9b2a36f0c0c71b63b21e9bf866e`
> Top-K xclbin SHA-256：`eaa1ab32ff1abda3c4190398b8ad8b0a8ddfb90c8014f63e4fa09a7ef749a541`
> 拓扑：`tan09-master+filer+storage;tan10-smartssd;tan11-smartssd`
> 故障注入：停止 `192.168.0.10` 的 CSD agent，并启用 `-volume.compute.csd.strict`
> 总体结果：健康阶段 **1600/1600 通过**，故障阶段 **800/800 为正确结果或显式失败**

## 本阶段实验验证了什么

### 研究假设

- **H1（能力感知）**：在健康集群中，CSD-aware、CSD+load 与 CSD+load+failover 应始终选择 CSD 副本，CSD 命中率为 100%，而 Random 会在 CSD 与 storage-only 副本之间随机选择；
- **H2（负载感知）**：高并发下 CSD+load 应按在途负载把请求分散到两个 CSD 节点，降低 CSD-aware 的单节点热点和尾延迟；
- **H3（故障切换）**：停止一个 CSD agent 后，CSD+load+failover 应把失败副本加入本次请求的排除集，并在另一个 CSD 副本上成功完成；不启用 failover 的策略应显式失败而不是静默错误；
- **H4（随机基线边界）**：Random 可能获得更高的节点分布均匀性，但以降低 CSD 命中率为代价，不能单独用 Jain 指数判断策略优劣。

### 已验证的结论

- 健康阶段 4 策略 × 4 并发 × 100 请求共 **1600/1600** 正确；故障阶段 4 策略 × 2 并发 × 100 请求共 **800/800** 得到正确结果或显式失败，静默错误为 0。
- 健康阶段 CSD 命中率：Random 为 **65.2%**，CSD-aware、CSD+load、CSD+load+failover 均为 **100.0%**，验证能力感知策略不会误选 storage-only 副本。
- 在并发 8 下，CSD-aware 的 tan10/tan11 请求占比为 **100.0% / 0.0%**，CSD+load 为 **50.0% / 50.0%**；并发 16 下 P99 分别为 **1880.4 ms** 和 **962.9 ms**，CSD+load 降低尾延迟 **48.8%**。
- 故障期间 csd-load-failover 在并发 1/8 下分别成功 **100.0% / 100.0%**；共发生 **192** 次重试，重试成功 **192** 次（100.0%）。逐请求记录均显示失败主机为 `192.168.0.10`，最终落点为另一 CSD 副本，没有立即重选失败副本。
- 在并发 1 的故障阶段，未启用 failover 的 CSD 与 CSD+load 都产生 **100.0% / 100.0%** 显式失败；Random 在并发 8 的成功率为 **67.0%**，其余请求显式失败，没有返回错误结果。
- 在并发 16 下，CSD+load 的 P99 为 **962.9 ms**，不高于 Random 的 **1090.2 ms**（降低 **11.7%**），同时 CSD 命中率为 **100.0%**，而 Random 为 **69.0%**。
- 综上，能力感知与负载感知在 CSD 命中率、热点均衡、尾延迟和故障可用性上均取得预期效果；对 Random 的比较结论为：满足“尾延迟不劣于随机”的验收要求（并发 16 的 P99 降低 11.7%）。

### 未验证的边界

- 任务固定为 4 MiB、1 chunk、单查询 CIFAR-10 Top-K，不能将 4 MiB 下 CPU Script 与 CSD 路径的成本关系外推到所有文件大小和算子；
- 客户端 worker 并发测试了 1/4/8/16，但没有长时间稳态流量和跨机架网络故障；
- 仅停止一个 CSD agent，未测试 volume 进程退出、磁盘故障、网络分区和多个同时故障；
- 排除集是单次请求作用域；Filer 未实现跨请求的熔断/健康缓存，因此后续请求仍可能先尝试刚恢复或仍失败的节点；
- 当前 agent 串行执行请求，fan-out 与并发扩展边界已在 E4 单独分析。

### 对后续实验的作用

E5 直接支撑 RQ3：能力感知保证 CSD 语义，字节负载感知避免单节点热点，failover 保证节点故障时仍可选择其他合法 CSD 副本。该结果将作为 E6 故障场景、E9 成本模型、E10 消融和 E11 尾延迟分析的基线；其中“Random 通过 CPU fallback 获得额外执行节点”的观察，也说明调度目标必须显式区分“低时延”和“CSD 执行占比”，不能只优化单一指标。

## 1. 实验设计

### 1.1 拓扑与数据

| 节点 | 角色 | 数据目录 | CSD |
| --- | --- | --- | --- |
| tan09 | master、filer、storage-only volume | `/home/dess/seaweed-e5/data` | 关闭 |
| tan10 | SmartSSD volume + agent | `/mnt/smartssd/seaweed-e5-data` | 开启 |
| tan11 | SmartSSD volume + agent | `/mnt/smartssd/seaweed-m1-p2p-data/e5-data` | 开启 |

实验使用 4 MiB、1 个 chunk 的真实 CIFAR-10 文件，`replication=002` 使每个 chunk 在三个节点各有一个副本。CSD agent 加载 `real_image_topk.xclbin`，采用 `cache_policy=direct, memory_path=p2p`。原有 E5 规划以 tan09/tan11 为 CSD；本实验根据当前可用的本地 NVMe 挂载选择 tan10/tan11 为 CSD、tan09 为 storage-only，拓扑语义仍为 **2 CSD + 1 storage-only**。

### 1.2 四种调度策略

| 策略 | 副本候选 | 负载反馈 | 失败排除 |
| --- | --- | --- | --- |
| Random | 所有副本随机选择 | 否 | 否 |
| CSD-aware | 优先 CSD，再按探测延迟/主机稳定排序 | 否 | 否 |
| CSD+load | 优先 CSD，再按在途字节、在途请求数、探测延迟排序 | 是 | 否 |
| CSD+load+failover | 同 CSD+load | 是 | 是，失败副本加入本次请求排除集并重试 |

请求通过统一计算入口附加 `schedule_policy=<policy>&fanout=1`。Filer 返回 `X-Compute-Schedule-Policy`、`X-Compute-Host-Hits`、`X-Compute-Failed-Hosts`、`X-Compute-Retries` 与 `X-Compute-Retry-Successes`，用于逐请求验证实际落点和切换过程。

### 1.3 负载与故障注入

- 健康阶段：4 策略 × 并发 `{1,4,8,16}` × 每组合 100 请求，共 1600 请求；每 20 个请求为一轮、共 5 轮，策略顺序按固定随机种子打乱；
- 故障阶段：先根据健康阶段 CSD-aware 的实际落点选出主用 CSD 节点，再停止该节点 agent；随后 4 策略 × 并发 `{1,8}` × 100 请求，共 800 请求；
- E5 集群在 volume 上启用 `-volume.compute.csd.strict`，使 agent 不可达返回显式 503 节点错误，供 Filer 失败排除逻辑识别；普通部署默认关闭该开关，保持 E1–E4 的 CPU 回退语义。

## 2. 健康阶段结果

| 策略 | 并发 | CSD 命中率 | P50 (ms) | P95 (ms) | P99 (ms) | Jain | 主要落点 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Random | 1 | 67.0% | 107.2 | 152.8 | 194.9 | 0.982 | tan09 33% / tan10 28% / tan11 39% |
| Random | 4 | 63.0% | 121.6 | 360.2 | 459.8 | 0.976 | tan09 37% / tan10 37% / tan11 26% |
| Random | 8 | 62.0% | 178.1 | 688.7 | 783.9 | 0.990 | tan09 38% / tan10 31% / tan11 31% |
| Random | 16 | 69.0% | 245.9 | 946.0 | 1090.2 | 0.990 | tan09 31% / tan10 38% / tan11 31% |
| CSD-aware | 1 | 100.0% | 115.6 | 135.8 | 143.8 | 0.333 | tan09 0% / tan10 100% / tan11 0% |
| CSD-aware | 4 | 100.0% | 459.8 | 496.3 | 500.0 | 0.333 | tan09 0% / tan10 100% / tan11 0% |
| CSD-aware | 8 | 100.0% | 861.8 | 960.2 | 976.4 | 0.333 | tan09 0% / tan10 100% / tan11 0% |
| CSD-aware | 16 | 100.0% | 1205.6 | 1832.1 | 1880.4 | 0.333 | tan09 0% / tan10 100% / tan11 0% |
| CSD+load | 1 | 100.0% | 115.7 | 132.5 | 136.1 | 0.333 | tan09 0% / tan10 100% / tan11 0% |
| CSD+load | 4 | 100.0% | 237.9 | 304.0 | 346.7 | 0.666 | tan09 0% / tan10 52% / tan11 48% |
| CSD+load | 8 | 100.0% | 447.9 | 520.3 | 543.9 | 0.667 | tan09 0% / tan10 50% / tan11 50% |
| CSD+load | 16 | 100.0% | 648.6 | 948.2 | 962.9 | 0.667 | tan09 0% / tan10 50% / tan11 50% |
| CSD+load+failover | 1 | 100.0% | 111.8 | 139.5 | 144.2 | 0.333 | tan09 0% / tan10 100% / tan11 0% |
| CSD+load+failover | 4 | 100.0% | 228.1 | 316.1 | 328.3 | 0.666 | tan09 0% / tan10 52% / tan11 48% |
| CSD+load+failover | 8 | 100.0% | 439.3 | 516.0 | 541.9 | 0.666 | tan09 0% / tan10 52% / tan11 48% |
| CSD+load+failover | 16 | 100.0% | 631.1 | 936.6 | 972.3 | 0.667 | tan09 0% / tan10 50% / tan11 50% |

![E5 hit rate and availability](figures/e5_hit_availability.svg)

![E5 tail latency](figures/e5_tail_latency.svg)

![E5 load balance](figures/e5_load_balance.svg)

在并发 1 下，CSD-aware 与 CSD+load 的在途负载均在请求完成后归零，负载感知缺少分流信号，两者会稳定落在同一个固定 CSD 节点；负载感知的收益主要体现在并发 ≥4 时。Random 的 Jain 指数可能较高，但其中约三分之一请求落到 tan09 的 CPU Script，CSD 命中率只有 **65.2%**，因此不能仅凭 Jain 指数判定 Random 更优。

## 3. 故障切换结果

| 策略 | 并发 | 成功率 | 显式失败 | CSD 命中率 | 重试次数 | 重试成功 | Jain |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Random | 1 | 76.0% | 24.0% | 37.0% | 0 | 0 | 0.666 |
| Random | 8 | 67.0% | 33.0% | 32.0% | 0 | 0 | 0.665 |
| CSD-aware | 1 | 0.0% | 100.0% | 0.0% | 0 | 0 | N/A |
| CSD-aware | 8 | 0.0% | 100.0% | 0.0% | 0 | 0 | N/A |
| CSD+load | 1 | 0.0% | 100.0% | 0.0% | 0 | 0 | N/A |
| CSD+load | 8 | 12.0% | 88.0% | 12.0% | 0 | 0 | 0.333 |
| CSD+load+failover | 1 | 100.0% | 0.0% | 100.0% | 100 | 100 | 0.333 |
| CSD+load+failover | 8 | 100.0% | 0.0% | 100.0% | 92 | 92 | 0.333 |

故障注入选择停止 **192.168.0.10** 的 CSD agent。启用 failover 的策略在下一次尝试中记录失败主机并转向另一 CSD 副本；未启用 failover 的策略返回显式 HTTP 500，并在响应体中携带 volume 的 503 原因。所有请求均满足“正确结果或显式失败”，没有发现静默错误或错误聚合。

## 4. 学术讨论

### 4.1 能力感知解决“是否使用 CSD”，负载感知解决“使用哪个 CSD”

能力感知是硬约束：只要存在 CSD 副本，就不应把任务分派到 storage-only 节点。本实验中三种 CSD 策略的健康阶段 CSD 命中率均为 100%，而 Random 仅为 65.2%。字节负载感知进一步在多个 CSD 副本之间分流，避免 CSD-aware 在并发下持续压向单一节点。

### 4.2 故障切换必须与显式失败语义配合

如果 agent 故障被 volume 静默吸收并回退到临时文件 CPU 脚本，Filer 会把请求视为成功，无法触发副本切换，也无法区分“CSD 执行”与“CPU 降级”。E5 使用 strict 模式将 agent 不可达显式化，Filer 才能用失败排除集完成重试。该设计把“可用性”和“执行语义”联系起来：系统可以在另一 CSD 副本上恢复，但不应在用户不知情的情况下改变执行路径。

### 4.3 随机策略的公平性指标与目标函数

Jain 指数只度量节点请求分布的均匀性，不包含执行路径语义。Random 在三节点上分布较均匀时，Jain 指数可能接近 1，但它把部分请求交给 CPU Script，既降低了 CSD 命中率，也在故障阶段产生随机分布的成功/失败。因此，多目标评估应同时报告 CSD 命中率、P99、Jain 指数和成功/重试率，而不应只报告负载均衡。

### 4.4 单请求排除集的局限

当前 failover 排除集只在一次请求内部生效，下一次请求仍可能先选择尚未恢复的节点再重试。虽然这保证了正确性与可用性，但会引入额外失败尝试和延迟。后续应引入跨请求的短期失败缓存、熔断半开探测和健康评分衰减，这也是 E6 与后续工程化工作的方向。

## 5. 可复现性与产物

- `raw.csv`：2400 条请求记录（健康 1600，故障 800）；
- `summary.csv`：按阶段、策略、并发聚合的命中率、P50/P95/P99、节点分布、Jain 与重试统计；
- `failover.csv`：故障阶段策略汇总；
- `parameters.env`：版本、硬件哈希、拓扑、策略与故障注入参数；
- `dataset-manifest.json`：4 MiB 数据及 Top-K 参考；
- `reference-result.txt`：独立 Top-K 参考结果；
- `figures/`：命中率与可用性、尾延迟、负载均衡三组图；
- `run.log`：部署、健康阶段、故障注入、故障阶段和分析日志（默认本地保留）。
