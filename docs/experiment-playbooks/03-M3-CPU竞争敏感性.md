# M3：CPU 竞争敏感性

> 实验编号：`M3`  
> 前置文档：00、01  
> 论文用途：支撑 CPU 竞争下的动机分析。

## 1. 目的与假设

**目的**：证明 CPU 配额和竞争会放主机路径瓶颈。

**研究假设**：CPU 受限时 Host/CPU Script 时延显著增加，近存路径的主机侧敏感度较低。

## 2. 前置条件

00 完成；可设置 taskset/CPUQuota；可启动/停止竞争负载。

## 3. 实验变量

- CPU：unlimited、2 核、1 核、1 核+争抢；
- 路径：Host C++、CPU Script、P2P；
- 每档至少 5 次。

## 4. 执行步骤

1. 记录系统基线负载。
2. 配置 CPU 限额。
3. 竞争场景启动固定忙循环。
4. 预热后测量各路径。
5. 采集时延、CPU 时间和失败数。
6. 校验结果。
7. 结束竞争负载并确认恢复。
8. 计算退化率。

## 5. 必记字段

```text
experiment_id=M3
date=
code_commit=
agent_commit=
xclbin_sha256=
dataset_sha256=
file_size=
chunk_count=
replication=
topology=
cpu_limit=
bandwidth_limit=
cache_state=
path=
concurrency=
repetition=
expected_result=
observed_result=
latency_ms=
read_ms=
kernel_ms=
aggregation_ms=
returned_bytes=
status=
failure_reason=
```

## 6. 验收标准

- 配额/竞争生效；
- 所有结果正确；
- Host 路径显著退化；
- CSD 路径主机侧更稳定。

## 7. 产物与归档

- CPU 配置—时延图；
- CPU 时间表。

结果目录：

```text
csd-experiments/results/m3/
├── raw.csv
├── summary.csv
├── parameters.env
├── reference-result.txt
├── run.log
└── summary.md
```

## 8. 失败处理

- 配额未生效：重新验证；
- 系统有其他重负载：停止并记录；
- 超时样本保留。
