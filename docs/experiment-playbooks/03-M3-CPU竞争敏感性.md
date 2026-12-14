# M3：存储节点 CPU 竞争敏感性

> 实验编号：`M3`
> 前置文档：00、01、02
> 论文用途：验证存储节点 CPU 资源不足时，计算下沉到设备侧的必要性。

## 1. 目的与假设

**目的**：在真实 CIFAR-10 图像检索负载上限制存储节点 CPU 核数和竞争强度，
比较 Host C++、SeaweedFS CPU Script、SmartSSD P2P 三条路径对 CPU 资源的
敏感性。

**研究假设**：

- CPU Script 在存储节点执行，受 CPU 限制和争抢影响最大；
- Host 路径的本地 C++ 计算不受存储节点 CPU 限制，但从存储节点下载图库会受
  服务进程 CPU 不足影响；
- P2P 的描述子、距离和 Top-K 在 FPGA 内执行，主机侧只承担协议与调度开销，
  对存储节点 CPU 限制最不敏感。

M3 验证的是**存储节点 CPU 压力**，不是客户端本地 CPU 压力。客户端 CPU 在
所有配置中保持一致。

## 2. 前置条件

- 00–02 完成；
- 176 MiB CIFAR-10 图库和固定查询描述子可复现；
- tan10 master/filer/volume 和 CPU Script helper 可工作；
- tan11 `real_image_topk` agent 报告 `FPGA=ready`；
- tan10 可用 `taskset` 在启动阶段约束整个 SeaweedFS 进程树；
- 可用 32 个用户态忙循环进程构造 CPU 争抢。

## 3. 实验变量

- 图库：固定 176 MiB，45,056 条 4096 B 图像记录；
- 算子：`real_image_topk`，Top-K=5；
- 路径：Host C++、SeaweedFS CPU Script、SmartSSD P2P；
- CPU 配置：
  1. `unlimited`：tan10 CPU 0–31；
  2. `2core`：tan10 master/filer/volume 及 CPU Script 子进程限制在 CPU 0–1；
  3. `1core`：限制在 CPU 0；
  4. `1core+burn`：限制在 CPU 0，同时启动 32 个忙循环进程覆盖全部核心。
- 带宽：不限；
- 并发：1；
- 每档、每路径至少 5 次。

CPU 限制在**启动之前**通过 `taskset -c` 施加，使 Go 进程的全部线程和之后
创建的 CPU Script 子进程都继承亲和性。不得在进程启动后仅修改主线程。

## 4. 执行步骤

1. 固定版本、图库、查询和参考 Top-5。
2. 上传 176 MiB 图库到 CPU 与 P2P 集群，并确认 11 个 chunk 未压缩。
3. 清理旧 Burner，重启 tan10 集群到 unlimited 配置。
4. 对每个 CPU 配置：
   1. 停止 tan10 SeaweedFS 进程；
   2. 按目标 CPU 亲和性重新启动 master、filer、volume；
   3. 检查所有线程的 `Cpus_allowed_list`；
   4. `1core+burn` 配置启动 32 个忙循环并检查进程数和负载；
   5. 每条路径预热一次；
   6. 每轮随机化路径顺序，执行 5 次测量；
   7. 记录 Host 下载/计算、CPU Script、P2P 阶段耗时及客户端 CPU 时间；
   8. 校验 Top-5 和 P2P direct hits；
   9. 停止 Burner。
5. 恢复 tan10 到无 CPU 亲和性限制的 normal 配置。
6. 计算相对 unlimited 的退化倍数和相对 Host 的加速比。

## 5. 必记字段

```text
experiment_id=M3
benchmark=cifar10_real_image_topk
operator=real_image_topk
date=
code_commit=
agent_sha256=
xclbin_sha256=
dataset_sha256=
query_descriptor_sha256=
size_mib=176
record_count=45056
topk=5
cpu_config=
cpu_affinity=
role_affinity=
burner_count=
node_loadavg=
path=
bandwidth_limit=unlimited
cache_state=warm
concurrency=1
repetition=
expected_result=
observed_result=
latency_ms=
download_ms=
compute_ms=
client_cpu_ms=
read_ms=
kernel_ms=
dispatch_ms=
direct_hits=
cache_hits=
returned_bytes=
status=
failure_reason=
```

## 6. 验收标准

- 每个 CPU 配置下 master/filer/volume 的所有线程均继承预期亲和性；
- `1core+burn` 确实运行 32 个 Burner 并显著提高节点负载；
- 所有 60 次测量 Top-5 逐项一致；
- P2P 每次 `direct_hits == chunk_count` 且 `cache_hits == 0`；
- 记录失败样本，不得静默重试或混入其它配置；
- 实验结束后 Burner 全部停止，集群恢复 unlimited 配置。

## 7. 产物与归档

```text
csd-experiments/results/m3/
├── raw.csv
├── summary.csv
├── parameters.env
├── reference-result.txt
├── dataset-manifest.json
├── cpu-config.csv
├── run.log
├── summary.md
└── figures/
    └── m3_latency_vs_cpu.svg
```

图只保留一张“CPU 配置—端到端时延”分组柱状图；CPU 时间以正文表格给出，
避免复杂可视化。

## 8. 失败处理

- 亲和性不符：停止实验，检查进程是否在 `taskset` 下启动；
- Burner 数不为 32：清理后重启该档；
- 存储节点失联：降低外部干扰，保留失败样本与节点状态；
- Top-K 错误：停止计时，先检查共享数据和算法；
- P2P 出现非 direct 路径：该结果不计入 P2P 统计。
