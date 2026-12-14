# M1 真实图像检索的数据搬运成本分解：正式实验结果

> 实验编号：`M1`
> 实验日期：2026-12-14（UTC）
> 测量代码版本：`fb4fc21e8b36e9f9bc409fc839db8b4dc69e53a9`
> 应用负载：真实 CIFAR-10 图像检索
> 图库规模：16、64、176、256 MiB
> 重复次数：每档、每路径 5 次
> 总体结果：60/60 次测量通过，0 次失败


## 本阶段实验验证了什么

### 已验证的结论

- 在 16、64、176、256 MiB 四档真实 CIFAR-10 图库上，`real_image_topk` 的 Top-5 索引和 L1 距离与独立暴力检索逐项一致，60/60 次测量通过。
- Host 路径必须下载完整图库，下载占端到端时延的 52.28%–59.58%，证明输入回传是该路径的主要组成。
- 存储侧路径只回传约 50 B Top-K；所有 P2P 图库均达到全 chunk O_DIRECT direct hit，证明减少回传和近存执行通路有效。
- 在无网络和 CPU 压力时，CPU Script 在 64 MiB 以上快于单进程 Host C++；P2P 稳定快于 Host，但尚未超过多核 CPU Script。

### 未验证的边界

- 未验证客户端网络受限时三条路径的差异；
- 未验证存储节点 CPU 受限或争抢时 CPU Script 是否成为瓶颈；
- 只使用一个固定查询，尚未验证多查询真实应用、优化 C++ Host 和冷启动。

### 对后续实验的作用

M1 建立了“完整图库回传成本”的基线，说明仅从数据搬运角度，存储侧执行已经合理；M2 和 M3 分别隔离网络与 Server CPU 压力，M4 再验证多查询真实应用。

## 1. 结论摘要

本实验已将 M1 的简单求和负载完全替换为 `real_image_topk` 图像检索算子。
四条规模分别包含 4,096、16,384、45,056 和 65,536 张真实 CIFAR-10
图像记录；查询图像从 test split 固定留出，三条路径必须返回逐项一致的
Top-5 索引和 L1 距离。

主要结论如下。

1. 所有 60 次测量均与独立暴力检索参考逐项一致；
2. Host 路径仍需下载整个图库，下载占端到端时延的 52.28%–59.58%，
   图像描述子和检索计算占 40.42%–47.72%；
3. CPU Script 在 64 MiB 以上利用数据节点多 chunk 并行，较 Host 加速
   4.06×–7.56×；
4. SmartSSD P2P 在四档规模上分别达到 **1.32×、1.43×、1.39×、1.37×**
   相对 Host 的加速，P2P 比 Host 降低 24.01%–30.19% 的端到端时延；
5. 所有 P2P 图库 chunk 均未压缩，并分别达到 1/1、4/4、11/11、16/16
   `O_DIRECT` direct hits；agent 实际路径为
   `direct+fpga-real-image-topk`，没有 `hosttopk` 回退。

与上一版求和实验相比，真实图像检索的计算成本更高，因此 Host 下载不再是
唯一主导项；但图像图库搬运仍然是 Host 路径成本的 50% 以上。更重要的是，
当前 FPGA Top-K 算子已经能在端到端层面稳定胜过 Host，而不再出现求和实验
中“P2P 通路正确但串行内核过慢”的反向结果。

## 2. 研究问题

M1 回答：

> 在真实图像检索负载中，完整图库下载和主机检索是否构成主要端到端成本？
> 将描述子、距离和 Top-K 下沉到 CPU/FPGA 后，是否能减少输入回传并获得收益？

研究假设：

- Host 路径下载完整图库，在客户端执行 144 维描述子和 Top-K；
- CPU Script 仅回传少量 Top-K 命中，但仍在 volume 侧读取数据并消耗 CPU；
- P2P 路径使用 O_DIRECT 将物理区间写入映射到 FPGA 的 XRT P2P buffer，
  在设备内完成描述子、L1 距离和 Top-K；
- 多 chunk 的局部 Top-K 由 filer 合并为全局 Top-5。

## 3. 算子与数据格式

`real_image_topk` 使用 4096 B 固定记录：

```text
[0,3072)     32x32x3 RGB 图像
[3072]       CIFAR-10 类别标签
[3073,4096)  零填充
```

描述子共 144 维：

- 4x4 空间网格内的 48 个 RGB 单元均值；
- 32 个水平/垂直边缘强度；
- 64 个 RGB 颜色直方图分箱。

每条记录计算描述子与 576 B 查询描述子的 L1 距离，按
`(distance, global_image_index)` 升序选择 Top-5。

本次查询来自 CIFAR-10 test split 的最后一个图像：test 索引 `9999`，
标签为 horse（标签值 7）。查询描述子 SHA-256 为
`445a4da8a463ae239441a9855f72db44906239a5fc61a2a75b0916aa5ba54b8b`。

## 4. 数据规模

| 图库大小 | 图像记录数 | 图库 SHA-256 |
| ---: | ---: | --- |
| 16 MiB | 4,096 | `da6a28d18fb8f49343578b3a177402955088289911f0bf5faf8e7ecc06470f80` |
| 64 MiB | 16,384 | `9736f1799080220a6fb9b0d7f0d3c10248f7d5c052837052ced377adf46b1b39` |
| 176 MiB | 45,056 | `34ddd68fd69a0939914e0a5ecded2a07ba450ee7fe480cac295b4152cc6f2bbe` |
| 256 MiB | 65,536 | `0dd17113846fcef3e42416a835d354c279c6a5c9ca53ca8dcf18e49f3242ea57` |

数据来自 CIFAR-10 的 60,000 张真实 train/test 图像。查询图像从图库池中
排除，因此有 59,999 张可循环使用的不同图像。64 MiB 及以下规模不使用重复；
176 MiB 也不重复；256 MiB 因记录数超过可用图像池，按固定顺序复用 5,537
张真实图像。复用的位置仍作为不同图库索引参与精确 Top-K。

## 5. 实验环境

| 项目 | 配置 |
| --- | --- |
| CPU Script 节点 | tan10，192.168.0.10 |
| SmartSSD 节点 | tan11，192.168.0.11 |
| CPU | 每节点 32 核 |
| Linux | 5.15.0-139-generic |
| XRT | 2.14.354 |
| Vitis | 2022.2 |
| FPGA 平台 | `xilinx_u2_gen3x4_xdma_gc_2_202110_1` |
| FPGA 算子 | `real_image_topk` |
| xclbin SHA-256 | `eaa1ab32ff1abda3c4190398b8ad8b0a8ddfb90c8014f63e4fa09a7ef749a541` |
| Agent | `--cache-policy=direct` |
| P2P 数据盘 | `/dev/nvme0n1` 挂载到 `/mnt/smartssd` |
| SeaweedFS 分块 | 16 MiB/chunk |
| 副本数 | `000` |
| 并发 | 1 |

Agent 启动日志确认：

```text
csd_agent: real_image_topk FPGA=ready
csd_agent: file_sum64 disabled; top-k uses aligned window
```

## 6. 三条执行路径

### 6.1 Host C++

客户端下载完整图库，再使用优化 C++ `real_image_topk_host_bench` 执行同一
144 维描述子和 Top-5。统计中显式记录 `download_ms` 和 `compute_ms`。

### 6.2 SeaweedFS CPU Script

客户端只发送查询描述子及 `k/rec`。volume 将每个 chunk 读取为临时文件，
调用 `real_image_topk.sh`。SeaweedFS 将查询参数通过
`SEAWEED_COMPUTE_PARAM_*` 环境变量传入脚本，C++ helper 使用 base offset
输出全局可比较的局部 Top-5，filer 再完成多 chunk 归并。

### 6.3 P2P Near-Storage

volume 将 needle 物理区间和查询描述子发送给本地 agent。agent 使用 O_DIRECT
读取对齐窗口，将数据写入 `CL_MEM_EXT_PTR_XILINX` 映射的 XRT P2P buffer，
由 `real_image_topk` FPGA 内核完成描述子、距离和局部 Top-K。

本路径不创建独立用户态 CL 输入缓冲，也不对输入 payload 执行 XRT migrate；
但其数据物理上仍通过 host PCIe 根复杂路径进入 FPGA，因此不表述为绕过
主机控制器的 NVMe-to-FPGA DMA。

## 7. 实验方法

1. 从真实 CIFAR-10 train/test Parquet 生成四档 4096 B 记录图库；
2. 固定留出 test 索引 9999 的查询图像；
3. 使用 Python 描述子实现对每个规模独立计算 Top-5；
4. 使用优化 C++ 参考实现交叉校验四档参考值；
5. 以 `image/x-cifar10-rgb32` 上传，防止 zero padding 触发自动压缩；
6. 每路径预热一次；
7. 每档、每路径执行 5 次；
8. 每轮按固定随机种子打乱路径顺序；
9. 校验 Top-K 索引和距离、P2P direct hits、cache hits 和返回字节；
10. 汇总中位数、P05/P95、变异系数、吞吐和相对 Host 加速比。

CPU 和带宽在 M1 中均不限制。资源敏感性由 M2/M3 承担。

## 8. 正确性结果

| 图库 | CPU chunk | P2P chunk | P2P direct hits | 返回结果 |
| ---: | ---: | ---: | ---: | --- |
| 16 MiB | 1 | 1 | 1/1 | 与参考 Top-5 逐项一致 |
| 64 MiB | 4 | 4 | 4/4 | 与参考 Top-5 逐项一致 |
| 176 MiB | 11 | 11 | 11/11 | 与参考 Top-5 逐项一致 |
| 256 MiB | 16 | 16 | 16/16 | 与参考 Top-5 逐项一致 |

所有 60 次测量均为 `PASS`。P2P 的 `cache_hits` 均为 0；agent 统计最终为
`direct_hits=194`、`direct_misses=0`、`cache_hits=0`，对应正式实验的
192 个 chunk 请求（预热和计时）以及开始前的 2 个冒烟请求。

## 9. 端到端时延

单位为 ms，数值为 5 次中位数：

| 图库 | Host C++ | CPU Script | P2P SmartSSD | CPU 加速比 | P2P 加速比 |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 16 MiB | 258.805 | 248.854 | 196.663 | 1.04× | **1.32×** |
| 64 MiB | 1062.858 | 261.671 | 741.964 | 4.06× | **1.43×** |
| 176 MiB | 3031.272 | 518.965 | 2177.260 | 5.84× | **1.39×** |
| 256 MiB | 4079.447 | 539.886 | 2977.849 | 7.56× | **1.37×** |

P2P 相对 Host 的时延降低分别为 24.01%、30.19%、28.17% 和 27.00%。

![图像检索端到端时延](figures/m1_end_to_end_latency.svg)

## 10. 阶段成本

Host 的下载与 C++ 检索阶段可严格相加。近存响应头中的 dispatch/read/kernel
是多个并发 chunk 的求和值，且 dispatch 包含远端调用整体时延，不能当作互斥
墙钟阶段相加。

| 图库 | Host 下载 | Host 检索 | CPU dispatch 求和 | P2P dispatch 求和 | P2P 设备读求和 | P2P kernel 求和 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 16 MiB | 154.205 | 105.109 | 239 | 187 | 6 | 67 |
| 64 MiB | 583.620 | 480.535 | 994 | 1876 | 25 | 268 |
| 176 MiB | 1584.642 | 1446.727 | 2845 | 11729 | 70 | 737 |
| 256 MiB | 2301.103 | 1778.344 | 4150 | 18965 | 110 | 1072 |

单位均为 ms。Host 下载占比为 59.58%、54.91%、52.28% 和 56.41%。
与求和负载相比，真实描述子和 Top-K 计算使主机计算占比提升到约 40%–48%。

![Host 图像检索阶段分解](figures/m1_host_stage_breakdown.svg)


P2P 单 chunk kernel 中位时间约 67 ms。filer 对 chunk 并发扇出，而 agent
顺序处理请求，因此 dispatch 求和随 chunk 数线性增长；端到端时延仍明显低于
Host 的完整下载与单进程 C++ 全图库扫描。

## 11. 返回数据量

Host 每次向客户端传输 16–256 MiB 的完整图库。CPU Script 和 P2P 仅返回
约 49–55 B 的 Top-5 索引/距离文本。

| 图库 | Host 外部字节 | Top-K 返回字节 | 输入/输出比 |
| ---: | ---: | ---: | ---: |
| 16 MiB | 16,777,216 | 约 50 B | 约 3.36×10^5 |
| 64 MiB | 67,108,864 | 约 50 B | 约 1.34×10^6 |
| 176 MiB | 184,549,376 | 约 53 B | 约 3.48×10^6 |
| 256 MiB | 268,435,456 | 约 54 B | 约 4.97×10^6 |

![图像检索外部传输量](figures/m1_transfer_volume.svg)

## 12. 讨论

### 12.1 Motivation 证据

Host 路径在 256 MiB 图库上需要 4.08 s，其中 2.30 s 用于下载完整输入，
1.78 s 用于主机 C++ 图像检索。只回传 Top-K 的 P2P 路径将端到端时延降至
2.98 s。真实图像检索同时包含较高计算成本，因此下载并非唯一成分，但仍是
Host 路径最大的单项成本。

### 12.2 CPU 与 P2P 的不同扩展性

CPU Script 在 64 MiB 后明显快于 P2P。原因是 filer 并发分派多个 chunk，而
32 核数据节点可并行执行多个 C++ helper；P2P 当前由单 agent 顺序处理所有
chunk，单次 kernel 又需要扫描整个 16 MiB 窗口。故 CPU 路径在 64 MiB 以上
获得 4.06×–7.56× 加速。

P2P 仍然稳定胜过 Host：它消除了客户端完整图库下载，并将计算放入 FPGA。
这说明真实图像 Top-K 算子已具备应用价值。但要进一步接近 Server CPU 的
多核并行吞吐，后续应实现多 agent/多请求并发、内核流水化和更大片上并行度。

### 12.3 与旧版求和 M1 的区别

旧版求和算子计算极轻，P2P 的串行内核成为主导瓶颈；新版真实图像 Top-K
在设备内完成描述子、距离和 Top-K，计算密度更高且与硬件结构更匹配，因此
P2P 在所有四档规模上均优于 Host。M1 的最终 Motivation 证据应以本图像检索
结果为准，不再引用求和结果。

## 13. 有效性与限制

1. 本实验使用一个固定留出查询，重复 5 次；多查询精度和 Top-K 参数敏感性
   属于 E8 的扩展实验。
2. 256 MiB 图库记录数超过 59,999 张不同图像池，固定循环复用真实图像；
   其余三档不含重复。
3. 所有路径预热一次，结果代表热接口和稳定服务状态，不包含冷启动。
4. tan10 与 tan11 使用同级硬件，但分别运行独立单节点 SeaweedFS 集群；
   本实验比较执行路径，不比较分布式副本调度。
5. 近存阶段响应头包含并发 chunk 的求和值，不能直接相加得到端到端时延。
6. P2P 的“P2P”表示 XRT 映射设备缓冲区直读；数据仍物理经过主机 PCIe。

## 14. 可复现产物

| 产物 | 文件 |
| --- | --- |
| 原始测量 | [raw.csv](raw.csv) |
| 汇总统计 | [summary.csv](summary.csv) |
| 冻结参数 | [parameters.env](parameters.env) |
| 参考 Top-K | [reference-result.txt](reference-result.txt) |
| 数据清单 | [dataset-manifest.json](dataset-manifest.json) |
| 运行归档 | [run.log](run.log) |
| 端到端图 | [m1_end_to_end_latency.svg](figures/m1_end_to_end_latency.svg) |
| Host 阶段图 | [m1_host_stage_breakdown.svg](figures/m1_host_stage_breakdown.svg) |
| 传输量图 | [m1_transfer_volume.svg](figures/m1_transfer_volume.svg) |

实验驱动和参考生成器分别为
`csd-experiments/scripts/run_m1.py` 和
`csd-experiments/tools/gen_cifar_m1.py`。
