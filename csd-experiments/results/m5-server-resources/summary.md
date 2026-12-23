# M5 Server CPU 与上传带宽资源补充实验

> 实验定位：Motivation 阶段补充实验（正式归档既有原始数据）
>
> 数据：`big_numbers.txt`，176 MiB、36,000,000 个整数；正确和 `179986461084`
>
> 算子：Volume 端 `sum.sh` / `rawsum64`，用于分析“计算仅下沉到 Server CPU”的资源边界
>
> 说明：本实验是 Motivation 的历史补充证据，不替代 M1–M4 与 E8 的真实图片 Top-K 主实验。

## 本阶段实验验证了什么

### 已验证的结论

- 在 2 Core 服务端配置、1 MiB/s 上传限速下，8 次确认实验的 Host 路径中位时延为 **178.328 s**，Server CPU offload 为 **17.559 s**，中位加速比 **10.16×**；
- Host 路径随 Server 上传带宽下降线性恶化；offload 只回传约 10 B 结果，上传带宽变化几乎不影响其时延；
- 服务端 CPU 配额与并发实验显示：32 Core 下并发 1/2/4 全部成功；2 Core 下并发达到 4 失败；1 Core 下并发 2 即失败；
- 校正后的 `tc tbf + CPUQuota` 矩阵中，无争抢的 32/2/1 Core 各带宽档均成功；1 Core + 32 Burner 的所有带宽档均失败，证明计算停留在 Server CPU 时会形成新的资源瓶颈。

### 未验证的边界

- 本补充实验使用求和脚本和 176 MiB 文本数据，不是图像 Top-K；它只支撑 Motivation 的资源瓶颈链，不用于替代应用实验；
- 网格带宽控制来自 Filer 下载限速；校正表格来自 Filer `tc tbf` 出口限速，两者控制点不同，须在论文中分开说明；
- 失败格保留“被 killed / context canceled”等原因，不把失败时间当作有效性能样本；
- CPU 配额 × 并发实验采用 systemd `CPUQuota`，早期 `taskset` 不能可靠约束 Go 多线程 volume，因此后者只作为方法演进记录；
- 实验每格以 3 次重复为主（1 Core+Burn 为 2 次），用于识别确定性的资源边界，不做低概率尾部分布估计。

### 对论文的作用

该补充实验补上了 Motivation 中“Server 上传带宽”和“Server CPU 争抢”的量化证据，与 M2（客户端下行带宽）和 M3（真实图片 Server CPU 竞争）形成区分：**只下沉到 Server CPU 能减少原始数据回传，但不会消除 Server CPU 作为新瓶颈；这正是进一步引入 CSD 设备执行计算的必要性。**

## 1. Host 与 Server CPU Offload 的带宽敏感性

下表每格为 `Host / Offload` 中位时延（秒），顺序为无限制、6、3、1 MiB/s。

| Server CPU | 无限制 | 6 MiB/s | 3 MiB/s | 1 MiB/s |
| --- | ---: | ---: | ---: | ---: |
| 32 cores | 11.1 / 17.5 | 38.6 / 17.4 | 66.4 / 17.2 | 178.4 / 17.7 |
| 2 cores | 11.1 / 17.4 | 38.4 / 17.5 | 66.6 / 17.4 | 178.3 / 17.6 |
| 1 core | 11.0 / 17.5 | 38.5 / 17.4 | 66.5 / 17.3 | 178.3 / 17.7 |

![M5 server bandwidth sensitivity](figures/m5_server_bandwidth_latency.svg)

## 2. CPU 配额与并发 Offload 可用性

| CPU 配额 | 并发 | 成功请求 | 成功率 | 墙钟 P50 |
| --- | ---: | ---: | ---: | ---: |
| 32 cores | 1 | 3/3 | 100.0% | 17.63 s |
| 32 cores | 2 | 6/6 | 100.0% | 17.68 s |
| 32 cores | 4 | 12/12 | 100.0% | 17.94 s |
| 2 cores | 1 | 3/3 | 100.0% | 17.51 s |
| 2 cores | 2 | 6/6 | 100.0% | 17.61 s |
| 2 cores | 4 | 0/12 | 0.0% | 失败于 7.38 s |
| 1 core | 1 | 3/3 | 100.0% | 18.14 s |
| 1 core | 2 | 0/6 | 0.0% | 失败于 7.22 s |
| 1 core | 4 | 0/12 | 0.0% | 失败于 14.37 s |

失败行的“失败于”时间是错误返回或取消发生的墙钟时间，不是成功计算时延。

![M5 server CPU quota heatmap](figures/m5_server_quota_heatmap.svg)

## 3. CPU × 上传带宽校正确认矩阵

| Server CPU | 无限制 | 50 Mbps | 20 Mbps | 10 Mbps |
| --- | ---: | ---: | ---: | ---: |
| 32 cores | 17.7 s | 17.7 s | 17.9 s | 17.8 s |
| 2 cores | 17.6 s | 17.5 s | 17.7 s | 17.6 s |
| 1 core | 18.2 s | 17.8 s | 18.0 s | 17.8 s |
| 1 core + burn | FAIL 0/2 | FAIL 0/2 | FAIL 0/2 | FAIL 0/2 |

表中 `FAIL 0/2` 表示两次请求均未返回正确结果；故障被保留为显式边界，不计算虚假的成功时延。

## 4. 产物与复算

结果目录：

```text
csd-experiments/results/m5-server-resources/
├── README.md
├── raw-server-grid.csv
├── raw-confirm-host-2c-1M.csv
├── raw-confirm-offload-2c-1M.csv
├── raw-cpu-quota-concurrency.csv
├── raw-cpu-bandwidth-table.csv
├── summary.csv
├── cpu_quota_summary.csv
├── table_summary.csv
├── parameters.env
├── source_manifest.json
├── summary.md
└── figures/
    ├── m5_server_bandwidth_latency.svg
    └── m5_server_quota_heatmap.svg
```

原始来源文件：

- `results_server.csv` -> `raw-server-grid.csv` (72 rows, SHA-256 `eb1525f523f0…`)
- `confirm_server_host_2c_1M.csv` -> `raw-confirm-host-2c-1M.csv` (5 rows, SHA-256 `189e0fcebdcd…`)
- `confirm_server_offload_2c_1M.csv` -> `raw-confirm-offload-2c-1M.csv` (5 rows, SHA-256 `f3bdf52c39d6…`)
- `results_server_cpu_quota.csv` -> `raw-cpu-quota-concurrency.csv` (27 rows, SHA-256 `3c19402df38e…`)
- `results_server_table.csv` -> `raw-cpu-bandwidth-table.csv` (44 rows, SHA-256 `1ea7537684fb…`)

对应分析脚本：

```text
csd-experiments/scripts/analyze_m5_server_resources.py
```
