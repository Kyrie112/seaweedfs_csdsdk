# E6 一致性与故障注入：正式实验结果

> 实验编号：`E6`
>
> 实验日期：2026-12-19T10:19:10+00:00
>
> 测量代码版本：`0d8d8cc2f+e6-worktree`
>
> Agent SHA-256：`1b304db7af05b2f4b3b6f3e626f173ae9239c9b2a36f0c0c71b63b21e9bf866e`
>
> Legacy Agent SHA-256：`56d14d4844932fddadb9cad4b3fa0be8860285d6b68855208b2d1fe7eeae18a8`
>
> Top-K xclbin SHA-256：`eaa1ab32ff1abda3c4190398b8ad8b0a8ddfb90c8014f63e4fa09a7ef749a541`
>
> 拓扑：`tan09-master+filer+storage;tan10-smartssd;tan11-smartssd`
>
> 总体结果：**66/69 PASS，3 SKIPPED，0 FAIL；可执行请求通过率 100.0%**

## 本阶段实验验证了什么

### 研究假设

- **H1（快照一致性）**：并发覆盖、删除与 compaction 中，在途计算只能读取完整快照 A 或 B，不能混合不同版本的数据；
- **H2（陈旧区间可检测、可恢复）**：设备读取期间 needle 头被改写时，系统必须检测 `stale_range`；配置 `on_stale=fail` 时显式返回 409，默认模式则刷新清单并重试成功；
- **H3（版本生命周期安全）**：compaction 产生新 generation 后，旧数据仍由版本链接保留；未释放的 lease 必须阻止延迟 GC，释放后旧 generation 才可被回收；
- **H4（故障下不静默错误）**：agent 退出、volume 不可用以及新旧协议混部时，系统只能返回正确快照或有分类的显式错误，不能返回错误聚合或陈旧结果。

### 已验证的结论

- 正式实验共记录 **69** 个场景实例：**66 PASS、3 SKIPPED、0 FAIL**；排除 3 个公开 API 无法安全注入的精确单副本滞后用例后，可执行请求通过率为 **100.0%**，静默错误数为 **0**。
- 稳定单块/多块读取共 **6/6** 返回独立参考一致结果并携带非空 snapshot；期间 `stale_chunks=0`。
- 在 `mutate-on-read` 注入下，**6** 次强制失败全部返回 HTTP 409 与 `stale_range`；**6** 次默认重试全部在刷新 chunk 清单后返回完整快照 A，并在响应中记录 `X-Compute-Retry-Reason: stale_range`，没有产生混合版本。
- 并发覆盖阶段 **6** 次在途请求全部落在允许集合 `complete_snapshot_a=6` 内，覆盖完成后 **6** 次后续读取全部为 B；并发删除阶段结果为 `complete_snapshot_a=6`，删除后元数据均返回 404/410。
- 单卷 compaction 在 **3** 次注入中均观察到 generation 递增（观测转换：0→1, 1→2），与计算并发执行时返回完整快照 B，compaction 后读取仍为 B。
- 版本 lease 实验共锁定 **3** 个历史 generation；在 `retention=0s` 的 GC 后全部保持 pinned，活动版本数为 **8, 8, 8**。依次释放 lease 并再次 GC 后，**3** 个目标 generation 全部被回收，活动版本数按释放顺序下降为 **7, 6, 5**，最终收敛到 current + 4 个历史版本。
- 停止 tan10 的 CSD agent 后，**3/3** 请求均返回完整快照 A，其中 **3** 次通过副本故障切换完成；停止 tan10 volume 后，**3/3** 请求由健康副本完成（显式副本切换 **0** 次），没有产生错误结果。
- 混合版本阶段 **6/6** 通过，L2 返回兼容的完整快照，L1 未出现静默错误；旧协议 agent 已成功启动并完成混合版本场景，说明不含后续管理接口的旧 agent 与当前 Filer/Volume 的核心计算及快照协议兼容。

### 未验证的边界

- 公开 volume API 无法在不破坏三副本一致性的前提下只让单个副本产生精确区间滞后，因此 `replica_lag_partial` 被显式记为 **SKIPPED**；该路径的 `not_found` 重试逻辑仍由单元测试覆盖；
- 未注入磁盘掉线、网络分区、两个及以上节点同时故障、长时间时钟漂移与租约自然过期后的崩溃恢复；
- 混合版本实验覆盖的是“旧计算协议仍可用、但缺少后续管理与观测接口”的 agent 版本，不覆盖任意不兼容 wire protocol 或不同 FPGA kernel ABI；
- 一致性实验以 4 MiB 单块和 64 MiB/8 chunk 文件为主，重复次数为 3，尚未覆盖持续高频写入与长时间 GC 压力。

### 对后续实验的作用

E6 为 E3–E5 建立的性能路径补上了正确性与故障安全前提：跨 chunk fan-out、副本调度和计算下沉只有在并发更新、compaction 与节点故障下仍不返回混合数据时才具有系统意义。版本 lease 与延迟 GC 的验证结果将直接作为 E7 缓存策略、E9 成本模型和 E12 稳定性恢复的上界假设；而 `stale_range`、显式失败和 failover 的边界，将作为后续协议优化与工程化健康缓存的输入。

## 1. 实验设计

### 1.1 拓扑与数据

| 节点 | 角色 | 数据目录 | CSD |
| --- | --- | --- | --- |
| tan09 | master、filer、storage-only volume | `/home/dess/seaweed-e6/data` | 关闭 |
| tan10 | SmartSSD volume + agent | `/mnt/smartssd/seaweed-e6-data` | 开启 |
| tan11 | SmartSSD volume + agent | `/mnt/smartssd/seaweed-m1-p2p-data/e6-data` | 开启 |

实验使用 4 MiB、单 chunk 的 A/B 文件与 64 MiB、8 chunk 的 A/B 文件，`replication=002` 使每个 chunk 在三个节点各有一个副本，其中两个为 CSD 计算副本。算子为真实 CIFAR-10 图像 Top-5 检索；agent 使用 `cache_policy=direct` 与 `memory_path=p2p`。

### 1.2 一致性语义和故障机制

- **L0**：尽力读取，不要求所有 chunk 确认同一快照；缺失或不同的 snapshot 被如实标注并降级为 L0；
- **L1**：记录已提交版本并标注陈旧 chunk，但允许返回结果；用于多副本逐步升级和混合版本观察；
- **L2**：所有 chunk 必须确认同一 snapshot token；任何 chunk 返回不同 token、缺失 token 或 `stale_range`，Filer 都不得返回部分聚合结果；
- **stale 检测**：agent 在读取 needle 前后校验头信息；若读取窗口内头字段改变，返回 `stale_range`；
- **版本保留与延迟 GC**：compaction 前对当前 `.dat` 建立硬链接 `<base>.dat.g<generation>`；计算读取时持版本 lease，GC 同时受租约、宽限期和每卷历史版本上限约束；
- **显式失败**：故障注入打开 `-volume.compute.csd.strict=1`，agent 不可达时返回节点错误，由 Filer 的副本排除逻辑重试，而不会静默回退到脚本路径。

### 1.3 场景矩阵

Core 阶段覆盖稳定读取、`mutate-on-read` 强制失败/重试、并发覆盖、并发删除、单卷 compaction、lease/GC，以及无法安全注入的单副本选择性滞后；故障阶段依次停止 tan10 的 agent 与 volume；混合版本阶段在 tan11 切换为旧协议 agent。每个可重复场景执行 3 次，GC 阶段对 3 个目标 generation 执行精确断言。

## 2. 总体结果

| 阶段 | 请求数 | PASS | SKIPPED | FAIL | 执行路径通过率 |
| --- | --- | --- | --- | --- | --- |
| Core 一致性 | 57 | 54 | 3 | 0 | 100.0% |
| CSD agent 退出 | 3 | 3 | 0 | 0 | 100.0% |
| Volume 不可用 | 3 | 3 | 0 | 0 | 100.0% |
| 协议混合版本 | 6 | 6 | 0 | 0 | 100.0% |

![E6 phase safety](figures/e6_phase_safety.svg)

全部可执行请求返回正确快照或显式错误，未观测到静默错误。Core 阶段的 3 条 SKIPPED 均来自 `replica_lag_partial`，属于实验可注入性边界，不是功能失败。

## 3. 故障注入矩阵与恢复时延

| 阶段 | 场景 | 注入/控制方式 | 预期不变量 | 结果 |
| --- | --- | --- | --- | --- |
| Core 一致性 | `compaction_multi` | single-volume vacuum + compute | 目标卷 generation 递增且在途结果完整 | 3/3 PASS |
| Core 一致性 | `compaction_post_multi` | post-compaction read | compaction 完成后返回完整 B | 3/3 PASS |
| Core 一致性 | `delete_multi` | concurrent delete | 在途请求返回完整 A 或显式不存在 | 3/3 PASS |
| Core 一致性 | `delete_post_multi` | delete then metadata | 删除完成后返回 HTTP 404/410 | 3/3 PASS |
| Core 一致性 | `delete_post_single` | delete then metadata | 删除完成后返回 HTTP 404/410 | 3/3 PASS |
| Core 一致性 | `delete_single` | concurrent delete | 在途请求返回完整 A 或显式不存在 | 3/3 PASS |
| Core 一致性 | `gc_pinned` | lease + retention=0s GC | 未释放的 lease 阻止旧 generation 回收 | 3/3 PASS |
| Core 一致性 | `gc_released` | release lease + retention=0s GC | 释放 lease 后超过保留上限的 generation 被回收 | 3/3 PASS |
| Core 一致性 | `overwrite_multi` | concurrent overwrite A->B | 在途请求只返回完整 A 或完整 B | 3/3 PASS |
| Core 一致性 | `overwrite_post_multi` | overwrite then read | 覆盖完成后稳定返回完整 B | 3/3 PASS |
| Core 一致性 | `overwrite_post_single` | overwrite then read | 覆盖完成后稳定返回完整 B | 3/3 PASS |
| Core 一致性 | `overwrite_single` | concurrent overwrite A->B | 在途请求只返回完整 A 或完整 B | 3/3 PASS |
| Core 一致性 | `replica_lag_partial` | selective one-replica lag | 公开 volume API 无法安全注入，明确记为 SKIPPED | 0/3 PASS, 3 SKIPPED |
| Core 一致性 | `stable_multi` | none | 结果等于独立参考，snapshot 非空，stale_chunks=0 | 3/3 PASS |
| Core 一致性 | `stable_single` | none | 结果等于独立参考，snapshot 非空，stale_chunks=0 | 3/3 PASS |
| Core 一致性 | `stale_fail_multi` | mutate-on-read; on_stale=fail | 返回 HTTP 409 + stale_range，不返回混合结果 | 3/3 PASS |
| Core 一致性 | `stale_fail_single` | mutate-on-read; on_stale=fail | 返回 HTTP 409 + stale_range，不返回混合结果 | 3/3 PASS |
| Core 一致性 | `stale_retry_multi` | mutate-on-read; default retry | 识别 stale_range 后刷新并重试，返回完整 A | 3/3 PASS |
| Core 一致性 | `stale_retry_single` | mutate-on-read; default retry | 识别 stale_range 后刷新并重试，返回完整 A | 3/3 PASS |
| CSD agent 退出 | `agent_exit` | stop CSD agent on 192.168.0.10 | 切换到其他副本或显式失败，不返回错误结果 | 3/3 PASS |
| Volume 不可用 | `replica_unavailable` | stop volume server on 192.168.0.10 | 使用其他副本成功或显式失败 | 3/3 PASS |
| 协议混合版本 | `mixed_version_l1` | older protocol agent + L1 | 旧协议 agent 不造成静默错误，可降级标注 | 3/3 PASS |
| 协议混合版本 | `mixed_version_l2` | older protocol agent + L2 | 旧协议 agent 结果兼容或显式失败 | 3/3 PASS |

![E6 recovery latency](figures/e6_recovery_latency.svg)

时延图显示，`stale_range` 强制失败路径能快速终止而不继续聚合；默认重试、多 chunk 恢复与故障副本切换则承担了额外的刷新和重新分发成本。该结果说明一致性校验没有把错误隐藏在成功响应中，同时恢复路径保持了有界的端到端时延。

## 4. 版本保留、Compaction 与延迟 GC

单卷 compaction 使用管理员锁与 `volume.vacuum -volumeId=<vid>`，避免全集群 vacuum 干扰其他卷。为触发确定性 compaction 且不搬迁在途文件，实验向目标卷写入并删除一个专用 needle，使该卷产生可测垃圾比例；随后在计算请求并发执行期间执行单卷 vacuum。

| 控制点 | 保留代次数（三个目标代次） | generation 后值范围 | 结论 |
| --- | --- | --- | --- |
| 持有 lease 后执行 retention=0s GC | 8, 8, 8 | 7–7 | 全部目标版本保持 pinned，GC 未回收任一目标 |
| 依次释放 lease 并再次 GC | 7, 6, 5 | 7–7 | 目标 generation 逐个被回收，最终收敛至 current + 4 historical |

![E6 version lifecycle](figures/e6_version_lifecycle.svg)

Lease 的语义是“先保证安全，再保证空间回收”：未释放的 lease 使目标 generation 在 `retention=0s` 的 GC 下仍然保留；释放 lease 后，超过每卷历史版本上限的最旧 generation 才被回收。当前实现每卷最多保留 4 个历史版本，因此稳态为 1 个当前版本加 4 个历史版本。

## 5. 学术讨论

### 5.1 快照一致性与重试语义

多 chunk 聚合的核心风险不是单个 chunk 读失败，而是部分 chunk 已读新版本、部分仍读旧版本，进而生成语义上不存在的混合结果。E6 通过 `stale_range` 与 snapshot token 把这种原本不可观测的竞态转化为可分类、可重试的控制事件。强制失败路径暴露了错误，默认重试路径则在同一请求内刷新 chunk 清单后恢复，两者共同构成“不静默错误”的证明链。

### 5.2 Lease 解决安全性，低水位解决活性

仅依靠长宽限期会放大空间占用，仅依赖最近使用时间又可能在长读取结束前误删旧 generation。E6 的结果表明，lease 使在途读取的安全性不依赖经验阈值；当 lease 释放后，`retention=0s` 的低水位 GC 能立即回收超出上限的版本。安全性与空间回收由不同机制解耦，适合在持续写入和长任务并存的可计算存储系统中推广。

### 5.3 故障切换与显式失败的必要性

如果 agent 不可达时 volume 静默回退到 CPU Script，Filer 将无法区分 CSD 执行与降级执行，也不能触发副本切换。E6 在 strict 模式下验证了显式失败、副本排除与重试的三段式路径；同时 mix-version 场景表明，旧协议只要仍能返回正确的快照语义，就可在滚动升级期间继续服务；若不能，则应显式失败或降级标注，而不是返回未经验证的结果。

### 5.4 实验边界

公开 API 无法安全制造“仅一个副本发生局部刷新”的状态，因此该场景只能通过单元测试与后续故障注入代理验证。E6 当前证明了单副本退出、agent 退出、单卷 compaction 和版本回收下的安全性，但网络分区、磁盘损坏与多故障并发仍需 E12 稳定性实验补强。

## 6. 可复现性与产物

- `raw.csv`：69 条原始记录，覆盖 4 个阶段；
- `summary.csv`：按阶段和场景聚合的 PASS/SKIPPED/FAIL、时延、代数与版本数；
- `fault-matrix.csv`：注入方式、预期不变量与实际结果矩阵；
- `parameters.env`：代码版本、二进制哈希、拓扑和参数；
- `dataset-manifest.json`：4 个 A/B 文件的哈希、大小、chunk 数与参考 Top-K；
- `reference-result.txt`：逐文件独立参考结果；
- `figures/`：阶段安全性、恢复时延和版本生命周期三组图；
- `run.log`：部署、注入、恢复与新版本分析日志。
