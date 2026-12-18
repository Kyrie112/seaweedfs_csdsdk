# P2P 直通 vs XRT 搬移对比

## 1. 比较对象

- **V2(XRT migrate)**:`CL_MEM_USE_HOST_PTR` 创建 host buffer,
  数据先 `pread` 到主机内存,再 `enqueueMigrateMemObjects` 搬进 FPGA;
- **V3(P2P)**:`XCL_MEM_EXT_P2P_BUFFER` 创建 FPGA 内存映射,
  `pread` 直接写入映射地址,不创建等大的 host CL buffer。

## 2. 硬件/软件环境(.9)

- 设备:xilinx_u2_gen3x4_xdma_gc_2_202110_1;
- XRT 2.14.354;xclbin:file_sum64(串行累加内核);
- 数据文件:普通系统盘 `/home/dess/...` 上的 256MB 对齐文件。

## 3. 功能验证

| 场景 | V2 | V3 |
| --- | --- | --- |
| 8×uint64(offset 0) | 54 | 54 |
| 8×uint64(offset 32) | 220 | 220 |
| 512B O_DIRECT+P2P | — | 1760 |
| 256MB 全零 | 0 | 0 |

V3 日志不再出现 `unaligned host pointer ... extra memcpy`。

## 4. 256MB 端到端初步测量

| 轮次 | V2 host CL buffer | V3 P2P |
| --- | --- | --- |
| 1 | 10.30s | 12.39s |
| 2 | 10.14s | 10.86s |
| 3 | 10.14s | 10.87s |

## 5. 为什么初步测量不能证明“P2P 更慢”

### 5.1 数据源不同

V3 对齐时使用 O_DIRECT,绕过 page cache 反复读真实磁盘;
V2 使用普通 read,256MB 文件第二次起大部分命中 page cache。
因此 V2 的后两轮比较“缓存+搬移”,V3 比较“磁盘+映射”,不是同一 I/O 条件。

### 5.2 不是设备到设备 P2P

测试文件位于普通系统盘,并非 SmartSSD 自带 NVMe 的 peer-to-peer 数据通路。
当前 V3 仍由 CPU 发起 pread 写入 FPGA BAR 映射,并未验证真正的
`NVMe → FPGA` 设备 DMA。

### 5.3 内核计算主导

串行 file_sum64 内核 256MB 约 10s;数据搬移阶段的差异被计算时间掩盖,
无法通过端到端耗时单独评估搬移方案优劣。

## 6. 科学对比需要控制的条件

1. 数据位于 SmartSSD 本地 NVMe;
2. 文件/offset/size 512B 或 4K 对齐;
3. cold/warm 分开测量,或统一 drop caches;
4. 内核改为高吞吐可并行版本,让数据搬移成为可测瓶颈;
5. 分阶段计时:pread、XRT migrate、kernel、结果回传;
6. 各重复 ≥10 次,报告均值、P50/P99。

## 7. 结论写法建议

当前结论应表述为:

> P2P 已消除 host CL buffer 与 XRT 二次搬移,并消除了 unaligned extra memcpy;
> 但由于尚未在 SmartSSD 本地 NVMe、受控冷热缓存与并行内核条件下测量,
> 当前端到端数据不能用于否定 P2P 的搬移收益,该对比需要按 §6 重做。

## 8. 下一步实验矩阵

| 数据源 | cache 状态 | 内核 | 指标 |
| --- | --- | --- | --- |
| 系统盘 | cold/warm | 串行 | pread/kernel 分阶段 |
| SmartSSD NVMe | cold/warm | 串行 | 同上 |
| SmartSSD NVMe | cold/warm | 并行 16 路 | 同上 |

## 9. E2 真机正式结果（2026-12-18）

上述受控对比已在 E2 中完成：使用 tan11 SmartSSD 本地 NVMe 与真实图像
Top-K 算子，覆盖 4 条路径、cold/warm、4/16/64/256 MiB、aligned/needle
两种布局，每配置 9 次，共 576/576 条通过。正式数据见
[E2 数据通路微基准](../results/e2/summary.md)。

### 9.1 关键结论

- **V2/V3 名称需要拆分为两个维度**：`buffered`、`direct`、`auto` 描述页缓存策略；`P2P` 与 `XRT host-buffer` 描述输入内存放置。它们不是互斥的单一模式。
- **P2P buffered 并不快**：256 MiB warm 时为 50.8 s，而 XRT host-buffer 为 2.25 s；agent 阶段分解显示约 49.5 s 位于页缓存写入 P2P 映射，FPGA Top-K 仅约 1.07 s。
- **P2P direct 随规模显现优势**：4 MiB warm 时 P2P direct 为 246.0 ms、XRT host-buffer 为 33.7 ms；到 64 MiB 后 P2P direct 反超（501.2 ms 对 579.0 ms），256 MiB 时为 1456.8 ms 对 2253.4 ms，说明存在小请求固定映射成本与线性 host-buffer 成本之间的交叉。
- **`auto` 不是全局最优**：`p2p-auto` 在 warm 时选择页缓存路径，与 `p2p-buffered` 基本一致，256 MiB 达 50.88 s；cold 时选择 `O_DIRECT`，与 `p2p-direct` 基本一致，约 1.45 s。因此，“命中页缓存”只有在目标内存写入通路足够快时才转化为收益。
- **当前 P2P 仍不是 NVMe→FPGA 设备侧 DMA**：它消除了显式 XRT H2D，但仍由主机 CPU 发起 `pread`，并承担请求级映射/解映射和缓冲生命周期成本。
- **对齐额外读取很小**：needle 真实布局只增加 512 B 对齐窗口（4 MiB 占 0.0122%，256 MiB 占 0.000191%）；agent 内部读取/kernel 无系统性增加。外部请求在 256 MiB 个别 P2P 组出现的最大差异位于请求尾部缓冲生命周期，而非数据计算语义。

因此，正式结论不再表述为笼统的“P2P 更快”或“XRT 更快”。更准确的表述是：

> 在当前原型中，数据通路收益由缓存状态、内存放置和请求规模共同决定。XRT host-buffer 在小请求下具有较低固定成本，P2P direct 在大请求下通过避免 host buffer 初始化与显式 H2D 获得优势；而页缓存到 P2P 映射的 CPU 写入会使 `p2p-buffered` 与 `p2p-auto` warm 严重退化。要真正实现近存直通，仍需持久映射与设备侧 DMA，而不能仅依赖 `XCL_MEM_EXT_P2P_BUFFER` 这一接口标志。
