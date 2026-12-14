# M4 真实图片应用动机：正式实验结果

> 实验编号：`M4`
> 实验日期：2026-12-14T09:50:50+00:00
> 测量代码版本：`70f7e8b3d+run_m4_worktree`
> Agent SHA-256：`51110f30a088f0e796ce85a5a73af3f177c371b162e595bc1f7ca55f7ee33739`
> xclbin SHA-256：`eaa1ab32ff1abda3c4190398b8ad8b0a8ddfb90c8014f63e4fa09a7ef749a541`
> 图库：5,000 张真实 CIFAR-10 图像，20,480,000 B，2 个 chunk
> 查询：20 个留出图像，Top-5
> 总体结果：183/183 条测量通过，0 失败


## 本阶段实验验证了什么

### 已验证的结论

- 20 个留出 CIFAR-10 查询、Top-5、2 个 chunk 下，三条路径 183/183 条 cold/warm 测量通过，Top-5 索引和 L1 距离逐项一致。
- FPGA 路径每次只返回 48 B，而 Host 路径下载 20,480,000 B 完整图库，外部传输量降低 99.999766%。
- FPGA warm 中位时延 0.315 s，相对优化 C++ Host 的 0.329 s 降低 4.37%，相对 Python Host 的 6.797 s 加速 21.57×。
- 所有 FPGA 测量均为 2/2 chunk direct hit、`cache_hits=0`，agent 为 `real_image_topk FPGA=ready`，没有 `hosttopk` 回退。
- Cold start 与 warm 测量已分离，证明首次设备请求成本可以被单独识别。

### 未验证的边界

- 未联合施加 CPU 与带宽限制；
- 未覆盖 Top-K=1/20、更大图库或多 FPGA 并行；
- FPGA 的 P95 为 0.397 s，高于优化 C++ Host 的 0.345 s，因此尚未证明所有时延分位均占优；
- 每路径 cold start 只有 1 个样本，不用于显著性判断。

### 对后续实验的作用

M4 验证了近存方案适用于真实多查询图片检索，并将收益边界明确为“结果正确、传输显著压缩、相对 Python 显著加速、相对优化 C++ 中位小幅改善但尾延迟仍待优化”。后续 E4/E8/E11/E9 应分别扩展跨块规模、Top-K 应用、尾延迟和成本交叉点。

## 1. 结论摘要

本实验使用真实 CIFAR-10 图像检索应用，而不是合成求和负载。三条路径对 20 个查询给出逐项一致的 Top-5 索引和 L1 距离，所有 180 条 warm 测量均通过正确性与 FPGA direct-read 验收。

主要结果如下：

1. FPGA 近存热路径中位时延为 **0.315 s**，相对优化 C++ Host 的 **0.329 s** 降低 **4.37%**，相对 Python Host 的 **6.797 s** 加速 **21.57×**。
2. 每次近存查询只返回 **48 B**，而 Host 路径下载 **20480000 B** 完整图库；外部传输量降低 **99.999766%**，约为 **426,666.7×**。
3. 20 个查询的批量平均 precision@5 为 **0.340**。三条路径结果完全相同，precision 差异因此为零；0.340 反映当前 144 维描述子的类内检索质量，而不是路径正确性差异。
4. 所有 FPGA 请求均达到 **2/2 chunk direct hit**，`cache_hits=0`；agent 日志确认 `real_image_topk FPGA=ready`，没有进入 `hosttopk` 回退。
5. FPGA 路径相对优化 C++ Host 的中位数和均值改善较小，且本次无限带宽、单查询串行设置下 P95 仍高于 C++ Host。M4 因此证明真实应用可正确下沉和显著降低传输量，但不能将其表述为在所有时延分位上均优于优化本地 CPU。

## 2. 实验目标

M4 回答以下问题：

> 近存图像检索收益是否适用于真实自然图像应用，而非只适用于合成求和？
> 在完整图库下载、优化 CPU 检索和 FPGA 近存检索之间，端到端成本与结果质量如何变化？

研究假设为：FPGA 在线计算图像描述子和 Top-K 可以减少完整图库回传，并在真实应用中获得端到端收益。

## 3. 实验方法

图库由 CIFAR-10 test split 前 5,000 张图像构成，每张记录固定为 4,096 B：

```text
[0, 3072)      32×32×3 RGB 像素
[3072]         CIFAR-10 类别标签
[3073, 4096)   零填充
```

查询来自紧随图库的 20 张留出图像。每条记录计算 144 维描述子，并使用 L1 距离选择 Top-5。文件通过 Filer 的 `dataNode=192.168.0.11:8080` 参数定向放置到 tan11 本地 NVMe，副本策略为 `000`。

| 路径 | 数据流 | 接收方计算 |
| --- | --- | --- |
| Python Host | 下载完整图库 | Python 描述子、L1 距离和 Top-5 |
| Optimized C++ Host | 下载完整图库 | 优化 C++ 描述子、L1 距离和 Top-5 |
| FPGA Near-Storage | O_DIRECT 读取两个 chunk | SmartSSD FPGA `real_image_topk` |

每条路径、每个查询执行 3 次；路径顺序在每个查询内随机化。另设每条路径首次请求为 cold start，cold 单独记录，不混入 warm 统计。

## 4. 实验环境

| 项目 | 配置 |
| --- | --- |
| 拓扑 | tan09 master/filer/storage；tan10 storage；tan11 SmartSSD |
| SmartSSD 数据目录 | `/mnt/smartssd/seaweed-m1-p2p-data/m4-data` |
| 实际设备 | `/dev/nvme0n1` |
| Agent | `csd_agent_consistency_v2` |
| Agent 模式 | hardware，direct cache policy |
| FPGA 算子 | `real_image_topk` |
| CPU 限制 | unlimited |
| 带宽限制 | unlimited |
| 并发 | 1 |
| 重复次数 | 3 |
| 图库 chunk | 2 × 16 MiB 上限 |
| 图库 SHA-256 | `01a277601f2c4c4c8ddce5bb4a2ff58e5fc960883289c63e57a5eadb98964d9a` |

## 5. 正确性

| 检查项 | 结果 |
| --- | --- |
| 参考结果 | 20 个查询的独立暴力检索 Top-5 |
| 每条路径 warm 测量 | 60/60、60/60、60/60 全部通过 |
| FPGA 路径 | 2 direct hits，cache hits=0 |
| hosttopk 回退 | 未出现 |
| 平均 precision@5 | 0.340 |

完整参考结果见 `reference-result.txt`，逐查询结果和状态见 `raw.csv`。

## 6. Warm 端到端性能

| 路径 | 样本数 | 中位时延 | 均值 | P05 | P95 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Python Host | 60 | 6.797 s | 6.797 s | 6.774 s | 6.826 s | 20.628× | 1.000× |
| Optimized C++ Host | 60 | 0.329 s | 0.333 s | 0.323 s | 0.345 s | 1.000× | 20.63× |
| FPGA Near-Storage | 60 | 0.315 s | 0.321 s | 0.278 s | 0.397 s | 1.046× | 21.57× |

![Warm image-retrieval latency](figures/m4_warm_latency.svg)

FPGA 的中位和均值相对优化 C++ Host 略有改善，但 P95 仍有约 1.15× 差距。该结果说明当前单 FPGA 串行执行加多 chunk 调度的尾延迟仍需优化，不能只依据中位数宣称全面领先。

## 7. Cold start

| 路径 | Cold latency | 说明 |
| --- | ---: | --- |
| Python Host | 6.798 s | 首次完整图库下载和 Python 检索 |
| Optimized C++ Host | 0.344 s | 首次完整图库下载和 C++ 检索 |
| FPGA Near-Storage | 0.471 s | agent 首次真实图像请求和首次设备执行 |

FPGA cold start 高于其 warm 中位数，包含首次请求与设备路径初始化成本。Cold 只有每路径 1 个样本，不用于统计显著性判断。

## 8. 外部传输量

| 路径 | 每次请求外部字节 | 相对完整图库 |
| --- | ---: | ---: |
| Python Host | 20480000 | 100% |
| Optimized C++ Host | 20480000 | 100% |
| FPGA Near-Storage | 48 | 0.000234% |

![External bytes per request](figures/m4_transfer_bytes.svg)

近存路径将完整图库换成了仅包含 Top-5 的小结果，外部传输量降低 99.999766%，流量倍率约 426,666.7×。

## 9. 讨论

M4 支持“真实图片应用可以下沉到 SmartSSD”的结论：

- 20 个真实留出查询逐项正确；
- FPGA 路径消除了完整图库下行；
- 相对 Python Host 的端到端收益显著；
- 相对于已经高度优化的本地 C++ Host，无限带宽环境下中位收益较小，但近存路径同时释放客户端 CPU 和网络资源。

因此，论文中应将 M4 的创新证据表述为“真实应用正确性 + 显著传输压缩 + 资源解耦”，而不是“FPGA 在所有分位上无条件快于优化 C++”。后续 E8/E4 等实验应继续关注单设备并行度、尾延迟、网络受限和大规模图库下的交叉点。

## 10. 产物

- `raw.csv`：全部 cold、warm 逐查询测量和验收字段；
- `summary.csv`：按 cache state 与路径聚合的结果；
- `parameters.env`：环境、版本、数据和集群参数；
- `dataset-manifest.json`：图库、查询、chunk 和哈希清单；
- `reference-result.txt`：20 个查询的独立参考 Top-5；
- `run.log`：完整运行日志；
- `figures/m4_warm_latency.svg`：warm 端到端时延；
- `figures/m4_transfer_bytes.svg`：外部传输字节。
