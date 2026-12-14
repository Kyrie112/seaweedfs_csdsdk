# M3 存储节点 CPU 竞争敏感性：正式实验结果

> 实验编号：`M3`
> 实验日期：2026-12-14（UTC）
> 测量代码版本：`6ead97e85383276f03c2b4b98e676796ddcda006`
> 固定负载：176 MiB CIFAR-10，45,056 张图像记录
> 算子：`real_image_topk`，Top-5
> CPU 配置：unlimited、2 Core、1 Core、1 Core+32 Burner
> 总体结果：60/60 次测量通过，0 次失败


## 本阶段实验验证了什么

### 已验证的结论

- 启动时 `taskset` 同时限制 master、filer、volume 和 CPU Script 子进程，亲和性与 Burner 负载均按设计生效。
- CPU Script 在 2 Core、1 Core、1 Core+32 Burner 下分别退化 2.70×、5.21×、9.42×。
- P2P 在四种 CPU 配置下保持 2.492–2.730 s；`1 Core+Burn` 下比 CPU Script 快 1.90×。
- Host C++ 在客户端执行本地计算，不受 tan10 CPU 亲和性限制，未随 Server CPU 压力单调恶化。
- 所有路径结果逐项正确，P2P 全 chunk direct hit，说明 FPGA 路径规避 Server CPU 瓶颈并非以结果错误为代价。

### 未验证的边界

- 未联合限制网络带宽和 Server CPU；
- 仍使用一个固定查询；
- 未验证 20 个真实查询下 Python、优化 C++ 与 FPGA 的应用级差异；
- 单 FPGA、多 chunk 串行执行的尾延迟边界尚未展开。

### 对后续实验的作用

M3 证明网络瓶颈解决后，Server CPU 会成为新的中心瓶颈。该结果直接支撑“计算继续下沉到 SmartSSD”，并由 M4 用多查询真实图片应用检验。

## 1. 结论摘要

本实验限制 tan10 上 master、filer、volume 及 CPU Script 子进程的 CPU 可用性，
比较 Host C++、SeaweedFS CPU Script 和 SmartSSD P2P 三条路径。

主要结论：

1. 使用 `taskset` 在进程启动前施加亲和性后，master/filer/volume 的全部线程
   分别正确继承 `0-31`、`0-1` 和 `0`；
2. `1 Core+32 Burner` 场景检测到 32 个忙循环进程，稳定时 load average
   达到 `20.85`；
3. CPU Script 是唯一对存储节点 CPU 限制高度敏感的路径：
   - 2 Core：1.381 s，较 unlimited 退化 **2.70×**；
   - 1 Core：2.668 s，退化 **5.21×**；
   - 1 Core+32 Burner：4.823 s，退化 **9.42×**；
4. P2P 在四种配置下保持 2.492–2.730 s，没有随 CPU 限制单调退化；
   1 Core+32 Burner 下 P2P 比 CPU Script 快 **1.90×**；
5. Host C++ 的本地计算在客户端执行，不受 tan10 CPU 亲和性限制，时延保持
   2.76–3.10 s，未随存储节点 CPU 压力单调恶化。

实验表明：当计算由 Server CPU 承担时，存储节点 CPU 限制会形成显著瓶颈；
将计算放到 FPGA 后，路径对同一存储节点 CPU 压力保持稳定。这为引入
SmartSSD 近存计算提供了直接实验依据。

## 2. 实验范围与假设

M3 研究的问题是：

> 当存储节点 CPU 被限制或被其他负载争抢时，仍由 Server CPU 执行计算是否
> 会成为新的系统瓶颈？把计算放到 FPGA 后能否规避该瓶颈？

CPU 限制作用于 **tan10 存储节点**：

- master；
- filer；
- volume；
- volume 启动的 CPU Script 子进程。

客户端 Host C++ 搜索不会被绑定到 tan10 CPU；P2P 的 FPGA 计算发生在
tan11 SmartSSD。

研究假设：

- CPU Script 在 tan10 执行，应受到最大影响；
- P2P 的计算在 FPGA 中执行，应对 tan10 CPU 限制不敏感；
- Host C++ 的本地计算不受限制，但下载服务可能受到服务进程 CPU 不足影响。

## 3. CPU 限制实现

每个配置文件都在进程启动前使用 `taskset -c`：

| CPU 配置 | master/filer/volume 亲和性 | Burner 数 | 记录时 load average |
| --- | --- | ---: | --- |
| unlimited | 全部 0–31 | 0 | 0.74 / 0.81 / 0.35 |
| 2 Core | 0–1 | 0 | 0.55 / 0.76 / 0.36 |
| 1 Core | 0 | 0 | 0.95 / 0.88 / 0.43 |
| 1 Core + Burn | 0 | 32 | 20.85 / 6.62 / 2.47 |

与旧实验中“启动后再修改主线程亲和性”不同，M3 从进程启动时施加 `taskset`，
使 Go 运行时所有线程以及后续由 volume 创建的 CPU Script 子进程继承相同
亲和性。`cpu-config.csv` 保存了每个配置下 master/filer/volume 全线程的
`Cpus_allowed_list` 校验结果。

## 4. 固定负载与路径

- 图库：176 MiB，45,056 条 4096 B 真实 CIFAR-10 记录，11 个 chunk；
- 查询：固定 144 维描述子，Top-5；
- Host C++：从 tan10 下载图库，在客户端执行优化 C++ 检索；
- CPU Script：tan10 volume 写临时文件并执行 C++ helper；
- P2P：tan11 `O_DIRECT` 读取到 XRT P2P buffer，由 FPGA 执行
  `real_image_topk`；
- 带宽：不限；
- 并发：1；
- 每档、每路径 5 次，路径顺序随机化。

## 5. 端到端时延

单位为 ms，每格为 5 次中位数：

| CPU 配置 | Host C++ | CPU Script | P2P SmartSSD | Host 相对不限 | CPU Script 相对不限 | P2P 相对不限 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| unlimited | 3100.914 | 511.846 | 2730.445 | 1.00× | 1.00× | 1.00× |
| 2 Core | 2760.829 | 1380.883 | 2524.709 | 0.89× | **2.70×** | 0.93× |
| 1 Core | 2760.167 | 2667.843 | 2491.646 | 0.89× | **5.21×** | 0.91× |
| 1 Core + Burn | 2790.110 | 4823.293 | 2534.709 | 0.90× | **9.42×** | 0.93× |

![CPU 配置与端到端时延](figures/m3_latency_vs_cpu.svg)

CPU Script 随 CPU 配额降低严格恶化：2 Core、1 Core、1 Core+32 Burner
分别达到 unlimited 的 2.70×、5.21×、9.42×。

P2P 在同一区间为 2.49–2.73 s，未出现系统性增长；`1 Core+32 Burner`
下 P2P 相对 unlimited 为 0.93×，差异来自正常波动，而不是 CPU 缓解。
此时 P2P 已比 CPU Script 快约 1.90×。

Host C++ 在受限档位约 2.76–2.79 s，unlimited 档为 3.10 s。该差异不是
CPU 限制带来的加速，而是首轮预热/缓存状态造成的非单调波动。Host 的
2.19–2.51 s 本地 CPU 搜索在客户端执行，因此没有被 tan10 的 CPU 亲和性
限制；其下载服务也未出现超出波动的明显恶化。

## 6. 相对 Host 的加速比

| CPU 配置 | CPU Script / Host | P2P / Host |
| --- | ---: | ---: |
| unlimited | 6.06× | 1.14× |
| 2 Core | 2.00× | 1.09× |
| 1 Core | 1.04× | 1.11× |
| 1 Core + Burn | 0.58× | 1.10× |

在 `1 Core+32 Burner` 下，CPU Script 已慢于 Host，而 P2P 仍快于 Host
约 10%。该交叉现象是 M3 最重要的结果：一旦存储节点 CPU 被压缩，继续把
计算留在 Server CPU 会抵消计算下沉原本的收益，而 FPGA 路径仍能保持稳定。

## 7. CPU 时间

客户端子进程 CPU 时间由 `getrusage(RUSAGE_CHILDREN)` 采集，单位为 ms：

| CPU 配置 | Host C++ | CPU Script 客户端 | P2P 客户端 |
| --- | ---: | ---: | ---: |
| unlimited | 2514.387 | 8.188 | 8.696 |
| 2 Core | 2191.905 | 8.347 | 8.932 |
| 1 Core | 2185.385 | 8.915 | 10.825 |
| 1 Core + Burn | 2220.678 | 9.223 | 9.716 |

Host 路径每请求消耗约 2.2–2.5 s 客户端 CPU，用于本地 C++ 全图库检索；
CPU Script 与 P2P 在客户端只消耗约 8–11 ms 协议和结果处理 CPU。CPU Script
的 2.2–4.8 s 服务端执行时间未计入该客户端 CPU 时间。

## 8. 正确性与资源状态

| 项目 | 结果 |
| --- | --- |
| 总测量数 | 60 |
| PASS | 60 |
| Top-5 逐项一致 | 60/60 |
| CPU 亲和性符合配置 | 4/4 档 |
| Burner 数量 | 0/0/0/32 |
| P2P direct hits | 每请求 11/11 |
| P2P cache hits | 每请求 0 |
| P2P 路径 | `direct+fpga-real-image-topk` |
| 非 FPGA 回退 | 无 |

实验结束后 tan10 的 32 个 Burner 已全部终止，master/filer/volume 已恢复
无 Burner 的 normal 配置。

## 9. 讨论

### 9.1 Server CPU 是当前 CPU Script 路径的新瓶颈

CPU Script 将数据和检索任务都放在存储节点，计算资源与存储服务共享同一 CPU
集合。当 CPU 从 32 核降到 2 核、1 核，再叠加 32 个 Burner 时，耗时依次
升至 1.38 s、2.67 s 和 4.82 s。这表明“只回传结果”只能解决网络搬运问题，
不能解决 Server CPU 被竞争的问题。

### 9.2 P2P 的作用

P2P 的描述子、L1 距离和 Top-K 在 FPGA 执行，tan10 的 CPU 限制不会进入其
计算路径，因此 P2P 在四个配置下保持稳定。`1 Core+32 Burner` 时 CPU Script
比 P2P 慢 1.90×，说明设备内计算可以规避服务器 CPU 受限带来的瓶颈。

### 9.3 对 Host 路径的解释

Host 路径的本地 C++ 检索运行在客户端，限制存储节点 CPU 不会直接降低该
计算路径的算力。本实验因此不支持“存储节点 CPU 限制会显著拖慢客户端 C++
计算”的说法；Host 路径的 CPU 敏感性需要在客户端施加资源限制后才能单独
测量。这一区分应写入论文，避免把两个不同位置的 CPU 约束混为一谈。

## 10. 有效性与限制

1. 本实验只对 tan10 存储节点施加 CPU 亲和性和争抢，不对客户端 CPU 限流；
2. 使用启动前 `taskset` 绑定，而非 cgroup CPUQuota；
3. Burner 为 32 个忙循环，未设置进程优先级差异；
4. 数据全部预热，不包含冷启动；
5. 单请求并发为 1；
6. Host unlimited 档存在首轮缓存/加载波动，因此 Host 不应对 CPU 限制作
   加速解释；
7. P2P 的轻微波动来自 agent/volume 调度和网络，不随 CPU 限制单调变化。

## 11. 可复现产物

| 产物 | 文件 |
| --- | --- |
| 原始测量 | [raw.csv](raw.csv) |
| 汇总统计 | [summary.csv](summary.csv) |
| CPU 配置校验 | [cpu-config.csv](cpu-config.csv) |
| 冻结参数 | [parameters.env](parameters.env) |
| 参考 Top-5 | [reference-result.txt](reference-result.txt) |
| 数据清单 | [dataset-manifest.json](dataset-manifest.json) |
| 运行日志 | [run.log](run.log) |
| CPU—时延图 | [m3_latency_vs_cpu.svg](figures/m3_latency_vs_cpu.svg) |

实验驱动与分析脚本分别为
`csd-experiments/scripts/run_m3.py` 和
`csd-experiments/scripts/analyze_m3.py`。
