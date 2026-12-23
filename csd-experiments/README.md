# CSD 计算实验与文档目录

本目录是 SeaweedFS + SmartSSD 可计算存储工作的实验、文档与结果归档。

## 创新说明

面向论文的创新点总述与论证见 [相对上游的创新点说明.md](相对上游的创新点说明.md)。

## 目录结构

```text
csd-experiments/
├── 相对上游的创新点说明.md            # 相对上游 SeaweedFS 的创新点说明
├── reports/
│   ├── motivation/           # 研究动机与资源瓶颈实验
│   ├── image-search/         # 图像检索算子设计与实验
│   ├── system-validation/    # 部署、接口与系统能力验证
│   ├── research-design/      # 一致性证明与成本模型
│   ├── project-summary/      # 项目总览与论文初稿
│   └── planning/             # 后续工作规划
├── guides/                   # 多接口使用指南
├── scripts/                  # 实验驱动、分析与数据生成脚本
├── results/                  # 实验原始数据 CSV
└── iterations/               # V0-V4 迭代记录与 P2P/XRT 对比文档
```

## 内容索引

### 一致性

- [一致性开发日志目录](../distributed-consistency/journal/README.md):按里程碑和实验阶段组织的日志入口
- [2026-10-26-真实图片硬件算子一致性实验.md](../distributed-consistency/journal/2026-10-26-真实图片硬件算子一致性实验.md):FPGA 并发覆盖、stale 检测、重试、租约与 GC,12 个场景 0 失败
- [2026-10-26-多块双计算节点一致性实验.md](../distributed-consistency/journal/2026-10-26-多块双计算节点一致性实验.md):20,000 张真实图片、5 个 chunk、双 FPGA 与单节点退出验证
- [../distributed-consistency/问题分析与开发计划.md](../distributed-consistency/问题分析与开发计划.md):分布式一致性问题的挑战分析与开发计划(挑战 C1–C7、方案 5.1–5.7、里程碑 M1–M4)

### 设备侧模块

- [`../smartssd/`](../smartssd/README.md):CSD agent、FPGA 内核、主机侧参考测试(已并入本仓库,`make -C smartssd test`)

### 混合集群部署

- [`deploy/mixed-cluster.nodes`](deploy/mixed-cluster.nodes):SmartSSD 节点与普通存储节点清单
- [`scripts/deploy_mixed_cluster.sh`](scripts/deploy_mixed_cluster.sh):清理、安装、启动、检查和验证异构集群
- [SmartSSD混合集群重建与混部验证.md](reports/system-validation/SmartSSD混合集群重建与混部验证.md):本次真机重建、混部与以图搜图验证结果
- [`../skills/deploy-mixed-smartssd-cluster/SKILL.md`](../skills/deploy-mixed-smartssd-cluster/SKILL.md):可复用的 Codex Skill


### 规划

- [后续工作路线图.md](后续工作路线图.md):后续工作计划(阶段一机制修复 / 阶段二调度模型 / 阶段三算子与实验)
- [tools/csd-agent-sim](tools/csd-agent-sim):无 FPGA 的软件 CSD agent(同协议、同语义)
- [scripts/run_phase1_local.sh](scripts/run_phase1_local.sh):本地部署 + 读路径/自适应策略性能实验
- [scripts/run_image_search_experiment.sh](scripts/run_image_search_experiment.sh):近存以图搜图(top-k)实验
  (图库规模/k 可参数化,内置暴力检索参考实现与传输量对比;
  `SCRIPT=image_search_mnist_experiment.py` 可切换到真实数据集 MNIST)
- [scripts/make_figures.py](scripts/make_figures.py):从结果 CSV 重绘论文图表(Pillow)
- [results/figures/](results/figures):论文图 6-1 ~ 6-7
  (`MODES="direct auto"` 可跑自适应缓存策略对比)

### 创新点

- [相对上游的创新点说明.md](相对上游的创新点说明.md)

### 报告(reports/)

完整主题索引与推荐阅读顺序见 [reports/README.md](reports/README.md)。

- [Motivation 实验目录](reports/motivation/README.md):数据搬运、网络带宽与 Server CPU 三类动机实验的综合证据链
- [图像检索算子目录](reports/image-search/README.md):真实 CIFAR-10 图片的 FPGA 扫描、片上 Top-K 与端到端验证
- [系统与能力验证目录](reports/system-validation/README.md):混合集群、P2P 对齐通路、跨块计算与多模态接口验证
- [研究设计目录](reports/research-design/README.md):一致性证明、消融设计与下沉判决成本模型
- [项目总结与论文材料目录](reports/project-summary/README.md):项目总览、毕业论文初稿与论文写作材料
- [后续研究规划目录](reports/planning/README.md):后续工作价值分析与选题清单

### 使用指南(guides/)

- [多接口使用指南目录](guides/README.md):文件、对象、块接口的调用入口与 SOP 导航

### 脚本(scripts/)

- `cifar10_image_search_experiment.py`:CIFAR-10 自然图片 top-k 实验
- `run_m4.py` / `analyze_m4.py`:M4 多查询应用实验与绘图
- `run_e1.py` / `run_e1.sh` / `analyze_e1.py`:E1 功能正确性矩阵与报告
- `prepare_e2_dataset.py` / `run_e2.sh` / `run_e2.py` / `analyze_e2.py`:E2 数据通路微基准、缓存控制、跨规模分析与报告
- `run_e3.sh` / `run_e3.py` / `analyze_e3.py`:E3 客户端 CPU×带宽压力、双集群控制、分层矩阵与报告
- `prepare_e4_dataset.py` / `run_e4.sh` / `run_e4.py` / `analyze_e4.py`:E4 跨 chunk fan-out、双 CSD 三副本扩展矩阵与报告
- `run_e5.sh` / `run_e5.py` / `analyze_e5.py`:E5 异构副本调度、四策略对比、strict 故障注入与故障切换报告
- `prepare_e6_dataset.py` / `run_e6.sh` / `run_e6.py` / `analyze_e6.py`:E6 一致性快照、stale 重试、compaction、lease/GC 与故障注入报告
- `prepare_e7_dataset.py` / `run_e7.sh` / `run_e7.py` / `analyze_e7.py`:E7 自适应缓存策略、partial50 状态、探测开销与缓存自举实验报告
- `prepare_e8_dataset.py` / `run_e8.sh` / `run_e8.py` / `analyze_e8.py`:E8 真实 CIFAR-10 1k/5k/10k Top-K、三基线、chunk/top-k 因素与冷启动实验
- `prepare_e9_dataset.py` / `run_e9.sh` / `run_e9.py` / `analyze_e9.py`:E9 八规模点主机/CSD 成本模型、留出验证与 break-even 相图
- `prepare_e10_dataset.py` / `run_e10.sh` / `run_e10.py` / `analyze_e10.py`:E10 八类机制消融、冷热缓存矩阵、并发调度对照与客户端合并验证
- `prepare_e11_dataset.py` / `sample_e11_resources.py` / `run_e11.sh` / `run_e11.py` / `analyze_e11.py`:E11 64/256 MiB 并发尾延迟、节点公平性与 CPU/内存/NVMe 资源测量
- `run_e12.sh` / `run_e12.py` / `analyze_e12.py` / `tools/tcp_relay.py`:E12 组件重启、CSD 端点中断、强制超时与恢复时间实验
- `analyze_m5_server_resources.py`:M5 Server CPU/上传带宽既有原始数据的正式归档、统计与绘图
- `audit_experiment_statistics.py`:M1–M5、E1–E12 的 bootstrap 95% 置信区间、关键对比与版本矩阵审计
- `download_cifar10_parquet.sh`:下载并校验 CIFAR-10 测试集分片
- `run_experiments.sh` / `run_server_experiments.sh`:主实验驱动
- `run_server_cpu_quota.sh` / `run_server_table2.sh`:CPU/带宽限定实验
- `run_csd_contention.sh`:CSD 争抢实验
- `gen_data.sh`:测试数据生成
- `burner.sh`:CPU 争抢负载
- `analyze_*.py` / `final_*.py` / `make_server_table.py`:统计与成表

### 结果(results/)

- [实验结果与原始数据索引](results/README.md):正式结果、参数、原始 CSV 与图表导航
- [M1 真实 CIFAR-10 图像检索数据搬运实验](results/m1/README.md):16/64/176/256 MiB、Host/CPU Script/P2P 三路径、真实 Top-5，每配置 5 次，共 60/60 通过
- [M2 网络带宽敏感性正式实验](results/m2/README.md):176 MiB 图库、6 档客户端下行带宽、3 路径各 5 次，共 90/90 通过
- [M3 存储节点 CPU 竞争敏感性正式实验](results/m3/README.md):176 MiB 图库、4 档 CPU 配置、3 路径各 5 次，共 60/60 通过
- [M4 真实图片应用动机](results/m4/README.md):5,000 张图库、20 个查询、3 条路径各 3 次，共 183/183 通过
- [M5 Server CPU 与上传带宽补充实验](results/m5-server-resources/README.md):176 MiB 求和负载、Host/Offload 带宽网格、CPUQuota 并发矩阵与校正表正式归档
- [E1 功能正确性与语义等价性](results/e1/README.md):4 类接口、2 类算子、1/4/16/22 chunk、压缩/对齐与异常路径，共 203/203 通过
- [E2 数据通路微基准](results/e2/README.md):真实图像 Top-K、P2P/XRT、cold/warm、4–256 MiB、aligned/needle，共 576/576 通过
- [E3 主机计算与近存计算对比](results/e3/README.md):Host/CPU/P2P/auto、4 CPU×5 带宽、16–256 MiB 规模与最坏组合，共 500/500 通过
- [E4 跨 chunk 与 fan-out 扩展](results/e4/README.md):双 CSD、3 副本、1–32 chunk、1/2/4/8 fan-out、Sum/Top-K，共 200/200 通过
- [E5 异构副本调度对比](results/e5/README.md):四策略、1/4/8/16 并发、停止 CSD agent 故障注入，共 2400/2400 有效请求
- [E6 一致性与故障注入](results/e6/README.md):69 条实例、stale/retry、并发覆盖删除、compaction、版本 lease/GC、agent/volume 与混合协议，66 PASS/3 SKIPPED/0 FAIL
- [E7 自适应缓存策略](results/e7/README.md):4–256 MiB × cold/partial50/hot × buffered/direct/auto，含 Probe 开销与缓存自举，156/156 通过
- [E8 真实图片 Top-K](results/e8/README.md):1k/5k/10k 图库、1/4/5/8 chunk、k=1/5/20、20 查询×3 重复、三基线与冷启动，1159/1159 通过
- [E9 下沉成本模型验证](results/e9/README.md):4–256 MiB 八规模点、Python/C++ Host、CSD 串行/并发与流水线投影，96/96 通过
- [E10 机制消融实验](results/e10/README.md):64 MiB/8 chunk 下跨 chunk、CSD、P2P、自适应、调度、版本化与 Top-K 归并消融，180/180 通过
- [E11 尾延迟与资源开销](results/e11/README.md):64/256 MiB × 1/4/8/16 并发 × P2P/xrt-host，每单元 100 请求，1600/1600 通过
- [E12 稳定性与恢复](results/e12/README.md):Agent、端点、Volume、Filer 与 CSD 超时共 15 个恢复循环，160/160 PASS、0 静默错误
- [实验统计与版本矩阵](results/statistics/README.md):全部正式实验的分层 bootstrap 95% CI、关键对比与版本一致性审计
- `results.csv`:主机 vs 下沉全网格
- `results_server*.csv`:Server 端实验
- `results_csd_contention.csv`:CSD 争抢
- `confirm_*.csv`:最优配置确认

### 版本迭代(iterations/)

- [ITERATION-00](iterations/迭代00-脚本基线.md):脚本+临时文件基线
- [ITERATION-01](iterations/迭代01-多模态接口.md):跨 chunk + 多模态
- [ITERATION-02](iterations/迭代02-CSD原生区间分派.md):CSD 原生分派
- [ITERATION-03](iterations/迭代03-P2P近存通路.md):P2P 数据通路
- [ITERATION-04](iterations/迭代04-CSD感知调度.md):CSD-aware 调度
- [P2P与XRT对比.md](iterations/P2P与XRT对比.md):P2P vs XRT 对比
