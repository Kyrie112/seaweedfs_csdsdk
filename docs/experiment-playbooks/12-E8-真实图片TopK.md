# E8：真实图片 Top-K

> 实验编号：`E8`  
> 前置文档：04、05  
> 论文用途：论文真实应用章节核心实验。

## 1. 目的与假设

**目的**：完整评估 FPGA Top-K 的正确性、性能和规模扩展。

**研究假设**：FPGA 在线描述子与 Top-K 在真实图片上正确，并相对优化主机路径降低时延。

## 2. 前置条件

M4 完成；real_image_topk ready；CIFAR-10 与参考实现可用。

## 3. 实验变量

- 图库：1k、5k、10k；
- chunk：1、4、5、8；
- top-k：1、5、20；
- 查询：≥20。

## 4. 执行步骤

1. 生成并校验图库。
2. 生成描述子和暴力参考。
3. 上传并确认 chunk。
4. 启动 Top-K xclbin。
5. 运行 Python/C++/FPGA。
6. 每查询至少 3 次，冷启动独立。
7. 记录时延、kernel、传输字节、precision@K。
8. 逐项比较 Top-K。
9. 扩展图库/chunk/top-k。
10. 生成应用性能图。

## 5. 必记字段

```text
experiment_id=E8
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

- 结果逐项一致；
- FPGA 路径标识正确；
- 冷/热分开；
- precision 与性能同时报告；
- 多 chunk 合并正确。

## 7. 产物与归档

- 应用时延图；
- 传输字节图；
- 规模/top-k 图。

结果目录：

```text
csd-experiments/results/e8/
├── raw.csv
├── summary.csv
├── parameters.env
├── reference-result.txt
├── run.log
└── summary.md
```

## 8. 失败处理

- 使用 hosttopk 冒充 FPGA：作废；
- 压缩回退：记录为边界；
- 规模超时：拆分后重测。
