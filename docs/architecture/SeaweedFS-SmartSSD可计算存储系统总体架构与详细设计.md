# SeaweedFS + SmartSSD 可计算存储系统总体架构与详细设计

## 0. 文档说明

本文档用于毕业论文的系统设计章节,说明当前 SeaweedFS + SmartSSD
可计算存储原型的总体架构、模块划分、关键数据流、核心算法和实现状态。

当前代码基线:

- 分支:`feat/csd-native-compute`
- 最近提交:`2503adf2b`
- 工作区存在真实图片 Top-K、混合集群部署、一致性实验等未提交改动,
  论文引用前应先固定代码版本和实验数据版本。

文中状态含义:

- **已完成并验证**:已有实现 + 可复现实验/测试;
- **已完成,待最终固化**:代码或实验结果已存在,但尚未提交/tag;
- **部分完成**:主路径可用,仍有明确边界;
- **规划中**:尚未实现。

## 1. 研究目标与设计原则

### 1.1 目标

构建一个面向分布式文件存储的近存计算原型,使计算请求能够在数据所在
volume/SmartSSD 附近执行,减少“数据从盘读到主机内存、再复制到计算模块”
的重复搬运,同时保持 SeaweedFS 原有数据接口的读写语义。

### 1.2 设计原则

1. **数据面与控制面分离**:普通文件/对象/块读写不变,计算作为独立控制面;
2. **计算尽量靠近数据**:volume 只下发数据区间描述符,不传完整 payload;
3. **正确性优先**:对不可安全合并、未对齐、压缩或过期数据显式处理,
   不以错误结果换取性能;
4. **可回退**:CSD 不可用或数据格式不支持时回退 CPU 脚本路径;
5. **可观测**:记录通道、读取、内核和聚合耗时,支撑论文实验;
6. **面向异构节点**:同时支持 SmartSSD 节点与普通存储节点。

## 2. 总体架构

```text
                     ┌──────────────────────────────┐
用户请求              │ 多模态计算入口               │
文件 / 对象 / 块 ───▶│ HTTP / S3 x-compute / 统一API│
                     └──────────────┬───────────────┘
                                    ▼
                     ┌──────────────────────────────┐
                     │ Filer                        │
                     │ · chunk 清单解析             │
                     │ · 连续性校验                 │
                     │ · 副本能力/负载调度          │
                     │ · 并发扇出                   │
                     │ · 结果聚合 / Top-K 合并      │
                     │ · snapshot token 下发        │
                     └──────────────┬───────────────┘
                                    ▼
                     ┌──────────────────────────────┐
                     │ Volume Server                │
                     │ · /compute/status 能力上报   │
                     │ · 只读 needle 元数据         │
                     │ · 生成物理区间描述符         │
                     │ · CSD 分派 / CPU 回退        │
                     └──────────────┬───────────────┘
                                    ▼
                     ┌──────────────────────────────┐
                     │ CSD Agent(SmartSSD 节点)     │
                     │ · 常驻进程 / xclbin 常驻     │
                     │ · P2P / O_DIRECT / buffered  │
                     │ · 冷热自适应路径             │
                     │ · 设备指标与一致性自检       │
                     └──────────────┬───────────────┘
                                    ▼
                     ┌──────────────────────────────┐
                     │ SmartSSD FPGA                │
                     │ · file_sum64                 │
                     │ · real_image_topk            │
                     │ · 其他近存算子               │
                     └──────────────────────────────┘
```

系统由五类组件构成:

| 组件 | 主要职责 |
| --- | --- |
| 多模态入口 | 接收文件、对象、块三种语义的计算请求 |
| Filer | 全局编排、副本调度、扇出、结果聚合、快照下发 |
| Volume Server | 数据定位、区间描述符生成、设备分派与 CPU 回退 |
| CSD Agent | 设备侧常驻执行、数据通路选择、算子调度与观测 |
| FPGA Kernel | 实际近存计算,只返回小结果 |

## 3. 总体工作流

### 3.1 多模态请求进入

文件接口:

```text
GET /<path>?compute=<operation>
GET /api/compute/file/<path>?compute=<operation>
```

对象接口:

```text
GET /<bucket>/<object>?x-compute=<operation>
GET /api/compute/object/<bucket>/<object>?compute=<operation>
```

块接口:

```text
GET /api/compute/block/<volume>?compute=<operation>
```

三种接口最终都转换为 filer 能理解的统一计算请求,不改变普通数据读取语义。

### 3.2 Filer 跨 chunk 编排

1. 从 entry 读取 chunk 清单;
2. 展开 chunk manifest;
3. 校验 chunk 从 offset 0 连续覆盖整个文件,无空洞、无重叠;
4. 对每个 chunk 查询副本集合;
5. 对副本进行 CSD 能力、负载、延迟排序;
6. 并发向 volume 下发计算请求;
7. 收集部分结果:
   - 数值结果做可结合聚合;
   - Top-K 结果做局部 Top-K 合并;
   - 不可安全合并的结果显式拒绝。

### 3.3 Volume 区间定位

Volume 不再读取完整 needle payload,只读取元数据:

```text
needle map → physical offset / record size
needle header/meta → DataSize、压缩标志、Cookie
payload offset = actualOffset + NeedleHeaderSize + DataSizeSize
```

输出给 CSD agent:

```json
{
  "operation": "rawsum64",
  "data_file": "/var/lib/seaweedfs/2.dat",
  "offset": 255348,
  "size": 8388608,
  "read_offset": 254976,
  "read_size": 8389120,
  "payload_shift": 372
}
```

### 3.4 CSD Agent 执行

agent 常驻运行,xclbin/context/queue 只初始化一次。对每个请求:

1. 选择数据通路:`auto` / `direct` / `buffered`;
2. 将数据区间读入 P2P 映射缓冲或页缓存缓冲;
3. 调用对应 FPGA kernel;
4. 返回小结果以及 `read_ms`、`kernel_ms`、`path` 等观测字段。

### 3.5 Filer 聚合返回

数值算子:

```text
result = aggregate(partial_1, partial_2, ..., partial_n)
```

Top-K 算子:

```text
global_topk = merge(local_topk_1, ..., local_topk_n)
```

## 4. 模块详细设计

### 4.1 多模态计算入口模块

**目标**:让用户在保持原存储接口语义的前提下触发计算。

**实现**:

- 文件 HTTP 与统一计算 API;
- S3 `?x-compute=` / `X-SeaweedFS-Compute`;
- 块逻辑卷入口;
- 所有入口复用 filer 的 chunk 编排与聚合。

**关键文件**:

- `weed/server/filer_compute_api.go`
- `weed/s3api/s3api_compute.go`
- `sop/`

**设计理由**:

- POSIX/S3 数据读仍代表“读数据”;
- 计算通过独立控制面触发,避免文件路径语义被“魔法文件”污染;
- 三种接口共享后端,避免三套计算实现。

### 4.2 Filer 计算编排模块

**职责**:

- chunk 解析与连续性校验;
- 单 chunk 快路径;
- 多 chunk 并发扇出;
- 结果聚合;
- 快照 token 下发;
- 响应头汇总。

**关键文件**:

- `weed/server/filer_server_handlers_proxy.go`
- `weed/server/filer_compute_aggregation.go`
- `weed/server/filer_server_handlers_proxy.go`

**核心并发参数**:

```text
computeChunkFanoutConcurrency = 8
computeChunkMaxResultBytes    = 64 MiB
```

**正确性约束**:

- chunk 必须连续覆盖整个文件;
- 数值聚合要求算子可结合;
- Top-K 要求局部 Top-K 的并集包含全局 Top-K;
- 非数值、非可合并结果禁止静默聚合。

### 4.3 CSD-aware 副本调度模块

**背景**:原始实现随机选择副本,可能把任务派给没有 CSD 的节点。

**调度目标**:

```text
minimize (
  -CSDEnabled,
  InflightBytes,
  InflightRequests,
  ProbeLatency,
  Host
)
```

**分层含义**:

| 优先级 | 指标 | 类型 |
| --- | --- | --- |
| L1 | CSD 能力 | 硬约束 |
| L2 | 在途字节数 | 软约束,带宽近似 |
| L3 | 在途请求数 | 软约束,队列近似 |
| L4 | 状态探测延迟 | 软约束 |
| L5 | host 字典序 | 确定性平局规则 |

**并发控制**:

- `rankAndReserve` 将“选副本 + 增加预留”做成原子操作;
- 失败后释放预留并排除失败副本;
- 保证并发扇出不会全部落到同一副本。

**关键文件**:

- `weed/server/filer_csd_scheduler.go`
- `weed/server/filer_csd_scheduler_test.go`

### 4.4 Volume 数据定位与设备分派模块

**输入**:`?compute=<operation>` 与 fileId。

**处理**:

1. 从 needle map 查找 offset/size;
2. 只读取 header/tail 元数据;
3. 检查压缩、manifest、旧版本;
4. 生成对齐窗口与 payload 偏移;
5. 调用 CSD agent;
6. CSD 不可用或不支持时回退脚本。

**关键文件**:

- `weed/storage/volume_read.go`
- `weed/server/csd_compute.go`
- `weed/server/volume_server_handlers_read.go`

### 4.5 CSD Agent 模块

**接口**:

```text
POST /v1/compute
GET  /v1/stats
POST /v1/fault
```

**数据通路**:

```text
buffered:盘 → page cache → 主机缓冲 → kernel
direct  :盘 → O_DIRECT → P2P/FPGA 映射缓冲 → kernel
auto    :preadv2(RWF_NOWAIT) 命中 → buffered
         未命中/短读 → direct
```

**关键机制**:

- P2P buffer:`XCL_MEM_EXT_P2P_BUFFER`;
- O_DIRECT 对齐读;
- 内核版本自动探测(v1/v2);
- 短读检测;
- 直读/缓存/内核耗时统计;
- self-check 与故障注入接口。

**关键文件**:

- `smartssd/src/csd_agent.cpp`
- `smartssd/src/aligned_range.h`
- `smartssd/src/real_image_topk.h`

### 4.6 FPGA Kernel 模块

#### 4.6.1 file_sum64

功能:按字节流将每 8 字节打包为 little-endian `uint64` 并求和。

版本:

- v1:假设输入从 payload 首字节开始;
- v2:增加 `payload_shift` / `payload_size`,支持从对齐窗口内部开始打包。

正确性条件:

```text
payload_shift = 0, payload_size = byte_count 时,v2 与 v1 逐位等价。
```

#### 4.6.2 real_image_topk

输入:CIFAR-10 32×32 RGB 固定 4096 B 记录。

FPGA 内完成:

1. 4×4 RGB 空间均值:48 维;
2. 水平/垂直边缘:32 维;
3. 4×4×4 RGB 直方图:64 维;
4. 合计 144 维整数描述子;
5. L1 距离;
6. 片内 Top-K。

只向主机返回 Top-K 的 `(index, distance)`。

### 4.7 图片存储与检索模型

存储格式为固定长度记录顺序文件:

```text
[record 0][record 1]...[record n-1]

record:
  3072 B  RGB 原始像素
     1 B  标签
  1023 B  填充
```

因此当前不是“向量数据库”,而是:

> 原始图片固定记录存储 + 查询时在线向量化 + FPGA 内暴力精确检索。

优点:

- 可更换描述子而无需重建图库;
- 无 ANN 索引一致性问题;
- 适合验证近存计算。

缺点:

- 每次查询重复计算描述子;
- 无 ANN 索引;
- 图库增大后计算量线性增加。

### 4.8 一致性模块

#### 问题

长计算任务读取期间,文件可能被覆盖、压缩、删除或回收,导致:

- 读到新旧混合数据;
- 读到底层已被覆盖的数据;
- 计算返回静默错误。

#### 机制

1. **快照令牌**:filer 为请求生成稳定 snapshot token;
2. **版本化**:新写入产生新版本,不立即覆盖旧版本;
3. **延迟回收**:引用计数归零后进入待回收窗口;
4. **lease + 低水位**:只有低于安全低水位的旧版本才可 GC;
5. **stale 检测**:设备读取期间检测数据是否被移动/覆盖;
6. **stale retry**:检测到过期后重试其他副本或新快照;
7. **持久化代次**:重启后仍能识别新老版本。

#### 设计目标

保证“已经开始的计算请求”在整个读取期间有稳定、可验证的数据版本。

### 4.9 混合集群与部署模块

**节点类型**:

- SmartSSD + CSD:具备 NVMe + Xilinx FPGA;
- 普通存储节点:无 CSD,只提供副本和普通读写。

**能力探测**:

```text
GET /compute/status

{"csd_enabled":true,"csd_endpoint":"http://127.0.0.1:18090"}
```

**部署要求**:

- SmartSSD 数据目录位于本地 NVMe;
- 普通节点不虚报 CSD 能力;
- 一个可重配置分区不能同时加载两个不同 xclbin;
- 求和内核与 Top-K 内核按实验切换。

### 4.10 可观测性与实验模块

**分阶段指标**:

```text
dispatch_ms
device_read_ms
kernel_ms
aggregation_ms
end_to_end_ms
```

**路径指标**:

```text
direct_hits / direct_misses
cache_hits / cache_partial / cache_misses
short_reads
stale_ranges
```

**实验资产**:

- 脚本:`csd-experiments/scripts/`
- 原始数据:`csd-experiments/results/`
- 迭代记录:`csd-experiments/iterations/`
- 报告:`csd-experiments/reports/`

## 5. 关键算法

### 5.1 对齐窗口算法

给定 payload 区间 `[offset, offset+size)`:

```text
read_offset    = floor(offset / 512) * 512
read_end       = ceil((offset + size) / 512) * 512
read_size      = read_end - read_offset
payload_shift  = offset - read_offset
```

设备读取 `[read_offset, read_end)`,内核从 `payload_shift` 开始解释 payload。

该算法解决的问题:

- O_DIRECT 要求 512B 对齐;
- SeaweedFS payload 起点通常为 `needleOffset + 20`;
- 直接移动起点会改变 uint64 打包位权;
- 因此必须把偏移交给设备内核,不能在主机侧简单裁剪。

### 5.2 Top-K 合并算法

对每个 chunk 得到局部 Top-K:

```text
L_j = topk(D_j)
```

全局结果:

```text
global_topk = topk(L_1 ∪ L_2 ∪ ... ∪ L_n)
```

正确性依据:

> 全局 Top-K 必然包含于各分区局部 Top-K 的并集中。

### 5.3 下沉成本模型

```text
T_host(S) = L0_host + S / B_link + S / P_host
T_csd(S)  = L0_csd  + S / B_dev  + S / P_dev
```

下沉条件:

```text
T_csd(S) < T_host(S)
```

当边际成本存在交叉时:

```text
S* = (L0_csd - L0_host) / (a_host - a_csd)
```

该模型用于回答“大文件是否值得下沉”以及“主机计算多快时不应下沉”。

## 6. 错误处理与回退策略

| 场景 | 处理 |
| --- | --- |
| CSD 未开启 | 使用 CPU 脚本路径 |
| 数据压缩 | 当前回退 CPU 解压路径 |
| chunk manifest | 由 filer 展开或回退 |
| 旧内核 v1 | 使用 v1 参数语义 |
| v2 内核 | 支持对齐窗口与 payload_shift |
| 短读 | 明确失败,不返回部分结果 |
| 对齐窗口越过 EOF | 截断到实际可用长度,但 payload 不完整时报错 |
| 首选副本失败 | 排除失败副本并切换下一候选 |
| stale range | 丢弃结果并重试安全版本/副本 |

## 7. 当前实现状态

| 模块 | 状态 | 说明 |
| --- | --- | --- |
| 多模态入口 | 已完成并验证 | 22 chunk 五入口一致 |
| 跨 chunk 聚合 | 已完成并验证 | sum 与 Top-K 两类语义 |
| 区间描述符 | 已完成并验证 | 不读完整 payload |
| 对齐窗口 + payload_shift | 已完成并验证 | 本地真实 needle 布局实验 |
| CSD agent | 已完成并验证 | 真机求和、Top-K |
| P2P/O_DIRECT | 已完成,需最终真机复测 | v2 求和 xclbin 待最终固化 |
| 自适应缓存策略 | 已完成原型 | 热数据 6.2×,冷数据代价小 |
| CSD-aware 调度 | 已完成并单元验证 | 字节负载、失败排除 |
| 版本化一致性 | M1–M4 已完成 | 部分故障场景受环境限制 |
| 真实图片 Top-K | 已完成真机验证 | 5000 张 8/8 一致 |
| 混合集群 | 已完成 | tan09/tan11 CSD,tan10 普通节点 |
| 成本模型 | 初版完成 | 样本点仍较少 |

## 8. 相对上游 SeaweedFS 的创新点

1. **多模态计算控制面**:不改变原数据接口语义,统一触发计算;
2. **跨 chunk Map/Reduce 编排**:大文件可并行计算并安全聚合;
3. **物理区间描述符协议**:数据不上主机,只下发位置与长度;
4. **对齐窗口与 payload_shift**:解决真实存储布局与设备对齐约束冲突;
5. **自适应近存数据通路**:根据冷热状态在 buffered/direct 之间选择;
6. **异构副本调度**:CSD 能力硬约束 + 字节负载 + 原子预留 + failover;
7. **长计算任务一致性**:版本化快照、lease/低水位回收、stale retry;
8. **真实应用级近存 Top-K**:描述子、距离和 Top-K 在 FPGA 内完成;
9. **下沉决策成本模型**:用边际成本和 break-even 解释适用边界。

## 9. 当前限制与后续工作

### 9.1 限制

- 压缩 needle 的 CSD 就地计算尚未完成,当前回退 CPU;
- EC 分片上的直接计算尚未实现;
- 单 filer 的负载视图尚未扩展为多 filer 全局视图;
- 真实图片当前采用暴力精确扫描,没有 ANN 向量索引;
- v2 `file_sum64` xclbin 的最终真机复测仍需固化;
- 一致性故障矩阵中删除、compaction、副本滞后等场景部分受环境限制;
- 工作区仍有未提交实验代码和数据。

### 9.2 后续优先级

1. 固定最终代码版本和实验数据版本;
2. 完成 v2 xclbin 真机复测与全链路实验;
3. 补齐随机/能力感知/负载感知调度对比;
4. 补齐一致性故障场景;
5. 完成消融、规模、尾延迟和成本模型实验;
6. 统一文档中的数据、基线和结论口径。

## 10. 论文使用建议

建议章节映射:

| 论文章节 | 对应内容 |
| --- | --- |
| 研究背景 | 数据搬运瓶颈、可计算存储动机 |
| 总体设计 | 第 2–3 节 |
| 关键机制 | 区间描述符、对齐窗口、P2P/自适应、调度、一致性 |
| 系统实现 | 第 4 节模块设计 |
| 应用验证 | 真实图片 Top-K |
| 实验评估 | 正确性、性能、消融、规模、一致性和成本模型 |
| 结论与展望 | 第 9 节限制与后续工作 |

论文表述应严格区分:

- `real_image_topk` FPGA 版本与 `img_topk` 主机软件原型;
- 冷数据直读优势与热数据缓存优势;
- Python 主机基线、优化 C++ 主机基线与 FPGA 近存路径;
- 已完成实验与受环境限制尚未完成的故障场景。
