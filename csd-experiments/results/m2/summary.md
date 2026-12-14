# M2 网络带宽敏感性：真实图像检索正式实验结果

> 实验编号：`M2`
> 实验日期：2026-12-14（UTC）
> 测量代码版本：`f92a3e5b8ccba841a739c93bfec0e84503593cd4`
> 固定负载：176 MiB CIFAR-10，45,056 张图像记录
> 算子：`real_image_topk`，Top-5
> 带宽档：unlimited、1000、100、50、20、10 Mbps
> 重复次数：每档、每路径 5 次
> 总体结果：90/90 次测量通过，0 次失败


## 本阶段实验验证了什么

### 已验证的结论

- 客户端下行限速在 100/50/20/10 Mbps 档准确生效，实测误差小于 0.04%。
- Host 在 10 Mbps 下相对 unlimited 退化 53.69×，而 CPU Script 和 P2P 分别只增长 1.3% 和 2.9%。
- 六档带宽下所有路径 Top-5 都逐项一致；P2P 请求全部达到 11/11 direct hit 且 `cache_hits=0`。
- 只要返回 Top-K 小结果，存储侧执行就能把端到端成本从随完整图库下行带宽增长，转变为主要由存储侧读取和计算决定。

### 未验证的边界

- 未限制存储节点 CPU，因此不能说明 CPU Script 在资源竞争下仍然可用；
- 使用一个固定查询和固定 176 MiB 图库；
- 未比较 Python Host、优化 C++ Host 和多查询真实应用。

### 对后续实验的作用

M2 隔离并验证了客户端网络瓶颈，是引入存储侧计算的关键动机；M3 进一步检验计算转移到 Server 后是否产生新的 CPU 瓶颈。

## 1. 结论摘要

本实验使用与 M1 相同的真实图像检索负载，对 Host C++、SeaweedFS CPU
Script 和 SmartSSD P2P 三条路径施加相同的客户端下行限速。

核心结论如下：

1. Host 中位时延从 unlimited 的 2.773 s 增至 10 Mbps 的 148.876 s，
   增长 **53.69 倍**，下载时间占据几乎全部增量；
2. CPU Script 在六档带宽下保持 0.515–0.525 s，10 Mbps 相对 unlimited
   仅增长 1.3%；
3. P2P 保持 2.599–2.734 s，10 Mbps 相对 unlimited 仅增长 2.9%；
4. 10 Mbps 下 CPU Script 相对 Host 加速 **284.37×**，P2P 加速
   **55.69×**；
5. 100/50/20/10 Mbps 四档的实测 Host 下行速度分别为
   100.029/50.009/20.003/10.001 Mbps，主动限速误差小于 0.04%；
6. 所有路径的 Top-5 索引和 L1 距离逐项一致；所有 P2P 请求均为
   11/11 chunk direct hits，`cache_hits=0`。

该实验直接证明：当输出为少量 Top-K 结果时，存储侧计算能够把端到端成本从
“随完整图库下行带宽线性增长”转变为“主要由存储侧读取与计算决定”。

## 2. 研究问题与假设

研究问题：

> 在相同客户端下行带宽限制下，完整图库下载路径是否会显著恶化，而只回传
> Top-K 的 CPU/P2P 路径是否保持近似恒定？

实验假设：

- Host 需要传输 176 MiB 完整图库，时延近似按 `1/B` 增长；
- CPU Script 与 P2P 仅返回约 53 B Top-K，结果传输受带宽限制影响极小；
- 带宽越低，存储侧执行相对 Host 的加速比越高。

## 3. 固定负载与实现

图库来自真实 CIFAR-10 train/test 图像，固定 4096 B/记录：

```text
3072 B RGB + 1 B label + 1023 B padding
```

规模为 176 MiB，共 45,056 条记录、11 个 16 MiB chunk。查询为固定留出的
CIFAR-10 test 图像描述子，共 144 维 int32。参考 Top-5：

```text
22812:2305,22364:2411,23376:2450,33209:2467,2116:2602
```

三条路径执行相同算法：

- Host：下载完整图库后运行优化 C++ `real_image_topk`；
- CPU Script：volume 临时文件 + Server CPU helper；
- P2P：O_DIRECT 写入 XRT P2P buffer，由 FPGA `real_image_topk` 执行。

## 4. 带宽控制方法

限速位于客户端下行，三路径使用相同 `curl --limit-rate` 字节率：

| 标称带宽 | 字节/秒 |
| ---: | ---: |
| 1000 Mbps | 125,000,000 |
| 100 Mbps | 12,500,000 |
| 50 Mbps | 6,250,000 |
| 20 Mbps | 2,500,000 |
| 10 Mbps | 1,250,000 |

unlimited 档不添加限速参数。Host 实测带宽由完整下载字节数和
`curl time_total` 计算。

## 5. 限速校验

| 档位 | 配置 Mbps | Host 实测中位 Mbps | 有效率 | 说明 |
| --- | ---: | ---: | ---: | --- |
| unlimited | 0 | 937.416 | – | 当前物理链路约 1 Gbps |
| 1000 Mbps | 1000 | 937.097 | 0.937 | 由物理链路先达到上限 |
| 100 Mbps | 100 | 100.029 | 1.0003 | 限速生效 |
| 50 Mbps | 50 | 50.009 | 1.0002 | 限速生效 |
| 20 Mbps | 20 | 20.003 | 1.0001 | 限速生效 |
| 10 Mbps | 10 | 10.001 | 1.0001 | 限速生效 |

1000 Mbps 档并没有额外压低当前约 937 Mbps 的物理下行能力，因此该档可视为
“客户端物理链路饱和”，而不是主动限速档。

## 6. 端到端时延

单位为 ms，数值为每档每路径 5 次中位数：

| 带宽 | Host C++ | CPU Script | P2P SmartSSD | CPU 加速比 | P2P 加速比 | Host 相对 unlimited |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| unlimited | 2772.816 | 516.956 | 2599.284 | 5.36× | 1.07× | 1.00× |
| 1000 Mbps | 2756.275 | 514.923 | 2733.517 | 5.35× | 1.01× | 0.99× |
| 100 Mbps | 15947.577 | 516.634 | 2628.394 | 30.87× | 6.07× | 5.75× |
| 50 Mbps | 30718.544 | 524.961 | 2698.229 | 58.52× | 11.39× | 11.08× |
| 20 Mbps | 75044.809 | 524.249 | 2650.163 | 143.15× | 28.32× | 27.06× |
| 10 Mbps | 148876.121 | 523.529 | 2673.388 | **284.37×** | **55.69×** | **53.69×** |

![带宽—时延](figures/m2_latency_vs_bandwidth.svg)

![带宽—加速比](figures/m2_speedup_vs_bandwidth.svg)

## 7. 实测带宽

Host 实测带宽与 100/50/20/10 Mbps 配置几乎完全一致，说明客户端限速准确。
unlimited 与 1000 Mbps 档均约 937 Mbps，说明实验环境的物理链路上限约为
1 Gbps。

## 8. 阶段成本与稳定性

Host 在 unlimited 档的下载为 1583.497 ms，在 10 Mbps 档增至
147,628.828 ms；主机图像检索仅从 1191.552 ms 变为 1246.673 ms。
因此 Host 的恶化几乎全部由输入数据搬运造成。

CPU Script 的 dispatch 求和在各档约为 2823–2933 ms，但 chunk 并发执行后
墙钟时延稳定在约 0.52 s。P2P 的单 chunk kernel 约 67 ms，11 个 chunk 的
kernel 时间求和约 737 ms；响应头中的 dispatch/read/kernel 是各 chunk
聚合值，不能直接相加为端到端时延。

各配置的时延变异系数：

- Host：0.04%–0.55%；
- CPU：0.57%–3.79%；
- P2P：2.79%–6.26%。

P2P 的抖动高于 CPU，但不会随客户端下行带宽下降而系统性恶化。

## 9. 正确性与 P2P 路径验收

| 项目 | 结果 |
| --- | --- |
| 总测量数 | 90 |
| PASS | 90 |
| Host Top-5 | 30/30 一致 |
| CPU Script Top-5 | 30/30 一致 |
| P2P Top-5 | 30/30 一致 |
| P2P chunk | 每请求 11/11 |
| P2P direct hits | 每请求 11/11 |
| P2P cache hits | 每请求 0 |
| FPGA 路径 | `direct+fpga-real-image-topk` |
| 非 FPGA 回退 | 无 `hosttopk` |

图库全部 chunk 以 `image/x-cifar10-rgb32` 上传，未被自动压缩，因此 P2P
结果没有混合 CPU Script 回退。

## 10. 讨论

### 10.1 Host 的带宽敏感性

176 MiB 输入在 10 Mbps 下的理论传输时间约为：

```text
176 × 1024 × 1024 × 8 / 10,000,000 ≈ 147.6 s
```

实测 Host 总时延为 148.876 s，与理论值及 147.629 s 的下载阶段高度一致。
这证明 Host 性能几乎完全由完整输入回传决定。

### 10.2 近存路径的低敏感性

CPU/P2P 的客户端正确性输出约 53 B，与 176 MiB 输入的比值超过
3.4×10^6。即使下行被限制到 10 Mbps，Top-K 传输时间也可忽略，因此
端到端时延保持稳定。

### 10.3 对 Motivation 的意义

网络越受限，存储侧执行收益越大：

- 100 Mbps：CPU/P2P 加速 30.87× / 6.07×；
- 50 Mbps：58.52× / 11.39×；
- 20 Mbps：143.15× / 28.32×；
- 10 Mbps：284.37× / 55.69×。

两种存储侧路径都能规避完整图库下行。CPU Script 在当前 32 核节点上更快，
因为它可以并行执行多个 chunk；P2P 则证明真实 SmartSSD 同样不受客户端
低带宽影响，并为后续设备并行度优化提供基线。

## 11. 实验中的排除项

第一轮 10 Mbps 测试中，5 次 Host 请求都在约 43.5 s、传输约 53.9 MB 后被
中断。实测限速仍为 10 Mbps，但 SeaweedFS volume 默认
`-idleTimeout=30s` 在 filer 反压下触发连接超时。

随后设置：

```text
volume -idleTimeout=0
```

并通过 64 MiB、10 Mbps 跨断点验证。最终正式实验在 CPU/P2P 两套集群均使用
相同 `idleTimeout=0` 配置重新执行，第一轮失败数据未进入最终 `raw.csv`。

## 12. 有效性与限制

1. 带宽限制位于客户端下行，不模拟服务器内部网络故障；
2. 当前环境物理链路约 1 Gbps，因此 1000 Mbps 档由物理上限主导；
3. 固定一个真实查询图像，查询多样性属于后续 E8；
4. 数据全部预热，结果反映热接口、热元数据和稳定服务状态；
5. CPU/P2P 的响应头阶段值为并发 chunk 求和，不是互斥墙钟阶段；
6. P2P 抖动为 2.79%–6.26%，结论采用中位数和分位数而非单次极值。

## 13. 可复现产物

| 产物 | 文件 |
| --- | --- |
| 原始测量 | [raw.csv](raw.csv) |
| 汇总统计 | [summary.csv](summary.csv) |
| 限速校验 | [bandwidth-calibration.csv](bandwidth-calibration.csv) |
| 冻结参数 | [parameters.env](parameters.env) |
| 参考 Top-5 | [reference-result.txt](reference-result.txt) |
| 数据清单 | [dataset-manifest.json](dataset-manifest.json) |
| 运行日志 | [run.log](run.log) |
| 带宽—时延 | [m2_latency_vs_bandwidth.svg](figures/m2_latency_vs_bandwidth.svg) |
| 带宽—加速比 | [m2_speedup_vs_bandwidth.svg](figures/m2_speedup_vs_bandwidth.svg) |
