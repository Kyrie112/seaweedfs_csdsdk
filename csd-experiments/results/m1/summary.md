# M1 数据搬运成本分解：正式实验结果

> 实验编号：`M1`  
> 实验日期：2026-12-10（UTC）  
> 测量代码版本：`8760fcad0549b85fadf24cf39f19390c3e74a580`  
> 数据规模：16、64、176、256 MiB  
> 重复次数：每档、每路径 5 次  
> 总体结果：60/60 次测量通过，0 次失败

## 1. 结论摘要

本实验在真实三节点环境中比较 Host C++、SeaweedFS CPU Script 和 SmartSSD
v2 近存求和三条路径。核心结论如下。

1. Host 路径的输入下载时间占端到端时延的 **87.29%–91.75%**。随着文件从
   16 MiB 增至 256 MiB，下载阶段由 155.084 ms 增至 2297.221 ms，而主机
   C++ 求和仅由 22.585 ms 增至 203.834 ms，说明大文件场景的主要成本是输入
   数据向客户端搬运。
2. SeaweedFS CPU Script 将输入留在数据节点侧，只返回约 20 B 的数值结果。
   中位端到端时延相对 Host 路径降低 55.21%–91.93%，对应
   **2.23×、6.74×、9.56×、12.39×** 加速。该结果证明“只回传小结果”的
   下沉接口能够消除客户端输入下载开销。
3. SmartSSD 路径对每个 chunk 均实施了 `O_DIRECT` 直读，并把数据写入映射到
   FPGA 的 XRT P2P 缓冲区；16/64/176/256 MiB 分别达到
   **1/1、4/4、11/11、16/16** direct hits，缓存命中均为 0。
4. 当前串行 `file_sum64` 内核使 P2P 路径处于计算受限状态，吞吐稳定在约
   22 MiB/s。其端到端时延是 Host 路径的 4.06–4.57 倍。该结果不能解释为
   P2P 数据通路无效，而是表明“数据搬运优化”与“设备计算效率”必须同时成立；
   后续需要流水化或分块并行化 FPGA 求和内核。
5. 因此，M1 支持研究动机中的核心判断：**输入数据搬运是高时延的主要来源**；
   但当前 FPGA 算子效率不足，尚不能仅凭近存通路获得端到端加速。

## 2. 研究问题与假设

M1 要回答的问题不是“FPGA 求和是否已经快于 CPU”，而是：

> 当输出远小于输入时，Host 路径的端到端成本是否主要由输入数据搬运构成？

研究假设为：

- 若输出只有几十字节，则 Host 路径包含“完整下载 + 本地计算”，下载应主导时延；
- CPU Script 路径应消除客户端输入流量，只承担数据节点内部读取与计算；
- P2P 路径应让设备缓冲区直接接收磁盘区间，避免独立用户态 CL 缓冲区和
  输入 migrate，但最终时延仍可能受设备内核效率限制。

这三条路径分别回答“搬运成本是否存在”“消除客户端回传是否有收益”和
“设备执行是否已成新瓶颈”。

## 3. 实验环境

| 项目 | 配置 |
| --- | --- |
| 构建节点 | tan09，192.168.0.9 |
| Host/CPU 数据节点 | tan10，192.168.0.10 |
| P2P 数据节点 | tan11，192.168.0.11 |
| CPU | 每节点 32 核 |
| 操作系统内核 | Linux 5.15.0-139-generic |
| XRT | 2.14.354 |
| Vitis | 2022.2 |
| FPGA 平台 | `xilinx_u2_gen3x4_xdma_gc_2_202110_1` |
| SmartSSD | Samsung `144d:a825` + Xilinx `10ee:6988` |
| P2P 数据盘 | tan11 `/dev/nvme0n1` 挂载至 `/mnt/smartssd` |
| SeaweedFS 分块 | 16 MiB/chunk |
| 副本数 | `000` |
| Agent 读策略 | `--cache-policy=direct` |

测量时 tan10 运行独立 CPU Script filer/volume，tan11 运行独立 SmartSSD
filer/volume/agent。tan09 仅用于 FPGA 构建和签名检查，不参与本次计时。

## 4. 数据集与算子

`rawsum64` 将输入解释为小端 `uint64` 序列，在模 2^64 意义下求和；
末尾不足 8 B 时补零。为避免 SeaweedFS 自动压缩导致部分 chunk 回退到 CPU
脚本，本次数据使用固定种子的不可压缩伪随机字节流。该改动是正式实验开始前
发现并消除的混杂因素。

| 数据大小 | SHA-256 | 参考结果 |
| ---: | --- | ---: |
| 16 MiB | `bc383182e7883714d295f397b702c2b16b1fe88d1363126c09950027faa1173b` | 12765599486135382719 |
| 64 MiB | `e9a6f48dfef63b492610ebe03c38064bc8803a56d188df4d6247220ecf7eebbf` | 18175799131067337262 |
| 176 MiB | `9b2e10f53e18c81860f61be28af87e335bc57369d68bb17275aed628dc42f11d` | 13537429938140973757 |
| 256 MiB | `623084deaed2e4d80dfe17d76d34478fae1573672891fd0c3d144b100cb932da` | 2543450674281112712 |

生成器参考值、Host C++ 和部署在 tan10 的 CPU helper 对四组数据逐一交叉
校验，结果全部一致。

## 5. 三条数据通路

### 5.1 Host C++

客户端通过 filer 下载完整文件，再在本机执行 C++ `host_rawsum64`。该路径
显式记录 `download_ms` 和 `compute_ms`，端到端时延为两者之和。

### 5.2 SeaweedFS CPU Script

客户端发送 `?compute=rawsum64`。volume 将 chunk 读取为临时文件，调用
`/home/dess/compute_program/rawsum64.sh`，由 Server CPU 计算，filer 汇总各
chunk 的数值结果。该路径仍包含“盘上数据读到临时文件”的一次搬运，但它不从
数据节点向客户端传输完整输入。

### 5.3 SmartSSD P2P Near-Storage

filer 将每个 chunk 的物理 needle 区间分派到 tan11 volume。agent 按 512 B
边界构造可读窗口，使用 `O_DIRECT` 读取，并直接写入通过
`CL_MEM_EXT_PTR_XILINX` 映射的 XRT P2P 输入缓冲区。v2 内核利用
`payload_shift` / `payload_size` 从对齐窗口中正确提取原始 payload。

这里的“P2P”指数据直接进入映射到设备的 P2P buffer，不创建独立用户态 CL
缓冲，也不执行输入 payload 的 XRT migrate。数据物理上仍经过 host PCIe
根复杂路径进入设备；本文不将其表述为绕过主机控制器的 NVMe-to-FPGA DMA。

## 6. 实验方法

1. 生成四档确定性、不可压缩数据，并独立计算参考值；
2. 将同一数据分别上传至 CPU 集群和 P2P 集群；
3. 记录 filer 元数据中的 chunk 数；
4. 每个“路径 × 大小”先预热 1 次；
5. 每档、每路径计时 5 次；
6. 每轮将路径顺序按固定随机种子打乱；
7. 校验 HTTP 状态、返回值和 P2P direct-hit 数；
8. 记录 Host 下载/计算时间及近存响应头中的分块阶段指标；
9. 使用中位数、5%/95% 分位数和变异系数汇总。

CPU 配额和带宽在 M1 中均不限制，并发固定为 1。M1 关注常态下的搬运成本分解，
资源争抢场景由后续 M2/M3 实验承担。

## 7. 正确性结果

最终 `raw.csv` 包含 60 条测量，全部 `PASS`。

| 数据 | CPU chunk | P2P chunk | P2P direct hits | P2P cache hits | 结果 |
| ---: | ---: | ---: | ---: | ---: | --- |
| 16 MiB | 1 | 1 | 1/1 | 0 | 与参考值一致 |
| 64 MiB | 4 | 4 | 4/4 | 0 | 与参考值一致 |
| 176 MiB | 11 | 11 | 11/11 | 0 | 与参考值一致 |
| 256 MiB | 16 | 16 | 16/16 | 0 | 与参考值一致 |

v2 xclbin 的签名经 `xclbinutil --info` 验证为：

```text
file_sum64(void* file_data,
           unsigned int byte_count,
           unsigned int payload_shift,
           unsigned int payload_size,
           void* sum_out)
```

## 8. 端到端时延

下表为 5 次测量的中位数，单位为 ms。

| 输入 | Host C++ | CPU Script | P2P SmartSSD | CPU 相对 Host | P2P 相对 Host |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 16 MiB | 177.669 | 79.579 | 721.401 | 2.23× | 0.246× |
| 64 MiB | 645.972 | 95.888 | 2899.577 | 6.74× | 0.223× |
| 176 MiB | 1733.336 | 181.370 | 7857.264 | 9.56× | 0.221× |
| 256 MiB | 2503.722 | 202.138 | 11447.706 | 12.39× | 0.219× |

“相对 Host”大于 1 表示加速，小于 1 表示减速。P2P 当前相对 Host 慢
4.06–4.57 倍，原因是其内核时间随输入大小线性增长，而 Host 路径在预热后
可获得较高网络与缓存吞吐。

![M1 端到端时延](figures/m1_end_to_end_latency.svg)

## 9. 阶段成本

Host 阶段可严格相加；近存阶段来自多个并发 chunk 的响应头，是各 chunk 的
求和值，不对应墙钟时间。尤其 `dispatch` 包含远端调用整体时延，与
device-read、kernel 不是互斥阶段，不能堆叠成总时延。

| 输入 | Host 下载 | Host 计算 | CPU dispatch 求和 | P2P dispatch 求和 | P2P 设备读求和 | P2P kernel 求和 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 16 MiB | 155.084 | 22.585 | 70 | 711 | 6 | 611 |
| 64 MiB | 582.409 | 62.575 | 332 | 7204 | 25 | 2444 |
| 176 MiB | 1589.377 | 143.846 | 989 | 42927 | 73 | 6721 |
| 256 MiB | 2297.221 | 203.834 | 1469 | 71315 | 102 | 9776 |

单位均为 ms。Host 下载占比分别为 87.29%、90.16%、91.69% 和 91.75%。

![Host 阶段分解](figures/m1_host_stage_breakdown.svg)

![近存阶段指标](figures/m1_near_storage_stage_metrics.svg)

P2P 设备读取很快，但串行内核计算约 611 ms/16 MiB，成为主导项。单 agent
顺序处理多个 chunk，同时 volume 的 fan-out 请求会排队，因此当前设备算子是
端到端性能瓶颈。

## 10. 返回数据量

Host 路径每次向客户端传输完整输入；CPU Script 和 P2P 只返回一个约 20 B 的
十进制结果。16 MiB 输入的输入/输出比超过 8×10^5，256 MiB 时
超过 1.3×10^7。

![外部传输量](figures/m1_transfer_volume.svg)

## 11. 讨论

### 11.1 对 Motivation 的支持

Host 路径的数据给出了明确分解证据：计算本身只占 8%–13%，其余主要是输入
下载。文件越大，固定计算成本占比越低，传输成本越突出。这支持将计算靠近数据
放置，并以小结果替代完整输入回传。

### 11.2 CPU Script 加速的来源

CPU Script 路径同时具备两个优势：客户端不再接收完整输入；filer 可把多个
chunk 并行分派到 32 核节点的本地 CPU helper。它在 256 MiB 达到约
1266 MiB/s 的有效吞吐。该结果证明体系结构方向有效，但它仍消耗数据节点
CPU，并且包含临时文件路径，因而不能替代硬件 CSD 的长期目标。

### 11.3 P2P 的反向结果

P2P 路径成功消除了客户端输入流量，真实实现了全 chunk `O_DIRECT` 和直接映射
设备缓冲区，但串行 FPGA 内核使吞吐稳定在约 22 MiB/s。这个反向结果同样重要：
近存系统不能只优化“数据到哪里”，还必须优化“设备如何并行计算”。后续版本
应从以下方向改进：

- 将单一串行累加器改为多通道、分块并行归约；
- 流水化 AXI 读取与累加；
- 让 agent 并发处理多个 chunk，或使单请求直接消费完整多 chunk 任务；
- 在不增加主机拷贝的前提下提升 FPGA 有效工作集与吞吐。

因此 M1 不应被总结为“当前 P2P 已全面胜过 Host/CPU”，而应总结为：
**输入搬运成本已得到定量证明，CPU 下沉验证了消除回传的架构收益，P2P 暴露了
下一阶段必须解决的内核效率瓶颈。**

## 12. 有效性与限制

1. 数据集为确定性伪随机二进制流，代表不可压缩负载；文本或高度可压缩数据的
   绝对时延会不同。
2. 所有路径预热一次，测量反映热接口、热元数据和稳定网络下的服务时延。
3. CPU 和带宽未限制，因此本文不将 M1 数据解释为资源争抢结论。
4. Host 与 CPU Script 共用 tan10 数据集群；P2P 使用 tan11 单节点集群。两套
   环境硬件同级，但不是同一套多副本分布式集群。
5. v2 xclbin 完成布局布线并成功运行，但静态时序报告显示
   `WNS=-0.061 ns`、`TNS=-3.418 ns`、129 个失败端点；保持时间满足
   `WHS=+0.006 ns`。正式实验 60/60 正确，但时序违例仍需在论文中如实列为
   当前硬件原型的限制。
6. `dispatch`、设备读和 kernel 响应头是并发 chunk 的求和值，不是互斥墙钟
   阶段，不能直接相加得到端到端时延。

## 13. 实验过程中的排除项

正式结果生成前排除了三组无效配置，均未写入最终 `raw.csv`：

- 可压缩模式数据使部分 chunk 被 SeaweedFS 压缩，64 MiB P2P 仅 1/4 chunk
  进入 CSD；
- 原 Perl uint64 脚本在超过有符号 64 位范围时饱和，替换为精确 C++ helper；
- 客户端 `/tmp` 峰值空间不足造成 256 MiB 写入失败，改为 workspace 临时目录
  并逐档清理。

这些修正保证最终数据反映同一算子、同一输入且 P2P 没有隐式脚本回退。

## 14. 可复现产物

| 产物 | 文件 |
| --- | --- |
| 原始测量 | [raw.csv](raw.csv) |
| 汇总统计 | [summary.csv](summary.csv) |
| 冻结参数 | [parameters.env](parameters.env) |
| 参考结果 | [reference-result.txt](reference-result.txt) |
| 运行归档 | [run.log](run.log) |
| 端到端图 | [m1_end_to_end_latency.svg](figures/m1_end_to_end_latency.svg) |
| Host 阶段图 | [m1_host_stage_breakdown.svg](figures/m1_host_stage_breakdown.svg) |
| 近存阶段图 | [m1_near_storage_stage_metrics.svg](figures/m1_near_storage_stage_metrics.svg) |
| 传输量图 | [m1_transfer_volume.svg](figures/m1_transfer_volume.svg) |

生成与分析命令分别由
`csd-experiments/scripts/run_m1.py` 和
`csd-experiments/scripts/analyze_m1.py` 提供。所有数据、参考值和 P2P 直读
验收均可在同一 commit 下重建。
