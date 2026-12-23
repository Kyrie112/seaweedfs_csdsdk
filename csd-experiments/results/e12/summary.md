# E12 稳定性与恢复：正式实验结果

> 实验编号：`E12`
>
> 实验日期：2026-12-23
>
> 代码版本：`76721748d+e12-worktree`
>
> Agent SHA-256：`faca8de803b41a17b586d2522a6eaf2e912c24b6c62b7580e527e85b6793f607`
>
> Top-K xclbin SHA-256：`b35286d37a96f0c642efdd8ea2ff079745f54dec8dc5ada6a68a1be714ca8404`
>
> 负载：CIFAR-10 64 MiB、8 chunk、真实图片 Top-5；每 chunk 2 副本，其中 1 个 CSD 副本。
>
> 总体结果：**160/160 PASS，静默数据错误 0，15/15 次重启后恢复原生 CSD**

## 本阶段实验验证了什么

### 研究假设

- **H1（组件重启可恢复）**：CSD Agent、tan11 Volume 和 Filer 重启后，系统能重新进入原生 CSD direct 路径；
- **H2（端点中断可恢复）**：Volume 到 Agent 的连接中断不需要重启 Agent 或 Volume，链路恢复后请求可自动回到 CSD；
- **H3（超时安全）**：强制 CSD 超时必须被转化为可观测失败，不得返回错误 Top-K；配置恢复后应重新使用 CSD；
- **H4（故障期间无静默错误）**：故障期间允许 CPU Script 安全降级或明确错误，但 HTTP 200 的结果必须与独立参考逐项一致；
- **H5（恢复可量化）**：分别记录进程就绪时间、正确配置恢复到首个 CSD 结果的时间，以及从故障开始计数的总中断时间。

### 已验证的结论

- 三轮正式循环覆盖 5 类故障，共 **160/160 PASS、0 个静默错误**；所有 HTTP 200 响应均满足精确匹配（151 条）；
- **15/15 次**恢复事件在修复动作后重新命中原生 CSD direct 路径，且 `direct_hits=8`、`cache_hits=0`；
- Agent 停止、CSD 端点中断、tan11 Volume 离线时，Filer/Volume 能返回正确 Top-K 的安全 CPU fallback，而不是错误结果；
- Filer 停止期间请求表现为明确的传输失败，不会返回陈旧或混合数据；Filer 恢复后首个请求即恢复 CSD；
- 强制 `csd.timeout=10ms` 时，响应头记录失败主机 `192.168.0.11:8080=8`，Filer 切换到 tan09 CPU Script 并返回精确 Top-K；恢复 `60s` 超时后重新回到 CSD；
- 修复阶段到首个正确 CSD 结果的中位恢复时间范围为 **1.48 s–3.17 s**，具体场景见下表。故障保持时间与修复时间分开统计。

### 未验证的边界

- tan10 的 FPGA 正被其他用户任务占用，本实验使用 tan09 storage-only + tan11 SmartSSD 的单 CSD 拓扑；双 CSD 容量与故障切换仍由 E5/E6 承担；
- “端点中断”通过 tan11 本机 TCP 中继断开 Volume→Agent 连接实现，模拟的是 CSD 服务端点不可达，不是物理网卡断开或跨机网络分区；
- `csd.timeout=10ms` 是人为缩短的超时阈值，用于验证超时处理和恢复，不代表真实应用的默认超时策略；
- Filer 重启验证的是单 Filer 进程恢复；当前原型仍只有一个 Filer，未验证 Filer 高可用和主备切换；
- 每类故障执行 3 个恢复循环，报告范围和中位数；不足以估计极低概率长期故障率，长期 soak 测试仍属于后续工作。

### 对论文的作用

E6 证明了长计算任务在覆盖、删除、compaction、lease/GC 和节点故障下不会产生静默错误；E12 进一步补上“故障后恢复能力”的正向证据。两者结合后，论文可以区分三类语义：**安全降级**（CPU fallback 且结果正确）、**显式失败**（不伪装成功）和**服务恢复**（重新回到原生 CSD）。这比只报告成功率更能说明系统在真实部署中的可用性边界。

## 1. 实验设计

- 拓扑：`tan09-master+filer+storage;tan11-smartssd`；
- 副本：`replication=001`，每 chunk 2 副本，tan09 与 tan11 各 1 副本；
- CSD 副本：每 chunk 1 个，位于 tan11 本地 NVMe；
- Filer 调度：`schedule_policy=csd-load-failover`，`fanout=1`；
- 内存通路：`cache_policy=direct`、`memory_path=p2p`；
- 循环：每类故障 3 轮；每轮包含故障前、故障中、首次恢复、恢复后四个状态；
- 故障类型：Agent restart、Endpoint interrupt、Volume restart、Filer restart、CSD timeout；
- 总测量：健康基线 10 次 + 5 类故障 × 3 轮 × 10 次 = **160 次请求**。

## 2. 故障中响应分类

| 场景 | 请求数 | 原生 CSD | CPU fallback | 显式失败 | 静默错误 |
| --- | --- | --- | --- | --- | --- |
| Agent restart | 9 | 0 | 9 | 0 | 0 |
| Endpoint interrupt | 9 | 0 | 9 | 0 | 0 |
| Volume restart | 9 | 0 | 9 | 0 | 0 |
| Filer restart | 9 | 0 | 0 | 9 | 0 |
| CSD timeout recovery | 9 | 0 | 9 | 0 | 0 |

该表说明故障期间系统优先保持结果正确；无法由 CSD 执行时，Filer/Volume 通过 CPU fallback 或显式错误保持语义，不把失败伪装成成功。

## 3. 恢复时间

| 场景 | 循环数 | PASS | 服务恢复 P50（范围） | CPU fallback | 显式失败 | 恢复后 P50 |
| --- | ---: | ---: | --- | ---: | ---: | ---: |
| Agent restart | 3 | 30/30 | 1.83 s (1.64 s–2.34 s) | 9 | 0 | 1.10 s |
| Endpoint interrupt | 3 | 30/30 | 1.62 s (1.48 s–1.95 s) | 9 | 0 | 1.11 s |
| Volume restart | 3 | 30/30 | 1.64 s (1.62 s–1.73 s) | 9 | 0 | 1.05 s |
| Filer restart | 3 | 30/30 | 2.41 s (2.35 s–3.17 s) | 0 | 9 | 1.10 s |
| CSD timeout recovery | 3 | 30/30 | 1.66 s (1.58 s–1.66 s) | 9 | 0 | 1.06 s |

![E12 component recovery time](figures/e12_recovery_time.svg)

![E12 fault-state outcomes](figures/e12_fault_outcomes.svg)

![E12 latency before and after recovery](figures/e12_latency_recovery.svg)

## 4. 状态与执行路径

- 健康基线、故障前、首次恢复和恢复后状态均要求 `execution=CSD direct`；
- 故障状态允许三类安全结果：原生 CSD、精确 CPU fallback 或显式错误；
- `outcome=fallback_script` 行由 `X-Compute-Direct-Hits=0` 和完整 Top-K 精确匹配共同判定；
- 显式错误行的 `http_status` 为 0 或非 200，且保留传输错误或 HTTP 错误信息；
- 任何 HTTP 200 但 Top-K 与独立参考不一致的行都会使分析器直接拒绝汇总。

## 5. 产物与复现

结果目录：

```text
csd-experiments/results/e12/
├── README.md
├── raw.csv
├── summary.csv
├── recovery.csv
├── scenario_summary.csv
├── parameters.env
├── layouts.json
├── summary.md
└── figures/
    ├── e12_recovery_time.svg
    ├── e12_fault_outcomes.svg
    └── e12_latency_recovery.svg
```

对应脚本：

```text
csd-experiments/deploy/e12-mixed-cluster.nodes
csd-experiments/tools/tcp_relay.py
csd-experiments/scripts/run_e12.py
csd-experiments/scripts/run_e12.sh
csd-experiments/scripts/analyze_e12.py
```
