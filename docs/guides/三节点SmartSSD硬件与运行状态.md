# tan09/tan10/tan11 SmartSSD 硬件与运行状态探测记录

## 1. 探测说明

- 探测日期：2026-12-10
- 探测方式：SSH 只读检查，未挂载设备、未启动/停止服务、未修改数据
- 探测内容：PCIe 设备、NVMe 型号与容量、挂载点、XRT 设备、CSD agent、`/compute/status`
- 集群节点：tan09(192.168.0.9)、tan10(192.168.0.10)、tan11(192.168.0.11)

## 2. 硬件探测结果

三台机器均检测到 Samsung SmartSSD 所需的两个关键 PCIe 设备：

```text
144d:a825  Samsung Non-Volatile memory controller
10ee:6988  Xilinx Processing accelerator
```

| 节点 | Samsung NVMe | Xilinx FPGA | XRT shell | 设备 Ready | NVMe 型号/容量 |
| --- | --- | --- | --- | --- | --- |
| tan09 | 检测到 | 检测到 | `xilinx_u2_gen3x4_xdma_gc_base_2` | Yes | SAMSUNG MZSLR3T8HBLS-00A07 / 3.5T |
| tan10 | 检测到 | 检测到 | `xilinx_u2_gen3x4_xdma_gc_base_2` | Yes | SAMSUNG MZSLR3T8HBLS-00A07 / 3.84TB |
| tan11 | 检测到 | 检测到 | `xilinx_u2_gen3x4_xdma_gc_base_2` | Yes | SAMSUNG MZSLR3T8HBLS-00A07 / 3.84TB |

结论：

> tan09、tan10、tan11 三台机器在物理硬件层面均具备 SmartSSD 能力，
> 均可作为 CSD 计算节点；不能再用“tan10 没有 SmartSSD”描述当前硬件状态。

## 3. NVMe 挂载状态

| 节点 | NVMe 设备 | 当前挂载点 | `/mnt/smartssd` 状态 | SeaweedFS CSD 数据目录 |
| --- | --- | --- | --- | --- |
| tan09 | `/dev/nvme0n1` | 未挂载 | 空目录，未挂载 NVMe | `/mnt/smartssd/seaweed-csd/data` 不存在 |
| tan10 | `/dev/nvme0n1` | `/dev/nvme0n1p1 → /mnt/smartssd` | 已挂载，约 3.3T 可用 | `/mnt/smartssd/seaweed-csd/data` 不存在 |
| tan11 | `/dev/nvme0n1` | `/media/wjwang/69c549b4-5136-4618-a715-880e010aefbc` | `/mnt/smartssd` 为普通目录，未 bind mount | `/mnt/smartssd/seaweed-csd/data` 不存在 |

当前挂载状态意味着：

- tan10 已具备可直接使用的 SmartSSD 文件系统挂载；
- tan09 需要先挂载 NVMe，才能把 volume 数据放到本地 SmartSSD；
- tan11 的 NVMe 已由其他用户挂载，若要使用稳定路径 `/mnt/smartssd`，需要按部署规范进行 bind mount；
- 三台机器目前都没有完整的 `/mnt/smartssd/seaweed-csd/data` 数据目录。

## 4. 服务运行状态

| 节点 | `weed volume` | `csd_agent` | `127.0.0.1:8080/compute/status` |
| --- | --- | --- | --- |
| tan09 | 未运行 | 未运行 | 连接拒绝 |
| tan10 | 未运行 | 未运行 | 连接拒绝 |
| tan11 | 未运行 | 未运行 | 连接拒绝 |

结论：

> 当前 SmartSSD 硬件和 XRT 驱动可用，但三节点的 SeaweedFS / CSD 服务没有运行。
> 正式实验前必须重新执行混合集群部署。

### 4.1 计算任务占用复核（2026-12-10）

本轮进一步检查三台机器是否存在正在执行的 SmartSSD 计算任务：

| 检查项 | tan09 | tan10 | tan11 |
| --- | --- | --- | --- |
| `csd_agent` 进程 | 无 | 无 | 无 |
| `weed`/volume 进程 | 无 | 无 | 无 |
| `host_file_sum64`/FPGA 任务进程 | 无 | 无 | 无 |
| 8080/8888/9333 监听端口 | 无 | 无 | 无 |
| 18090/28090/38090 agent 端口 | 无 | 无 | 无 |
| `/v1/stats` | 连接拒绝 | 连接拒绝 | 连接拒绝 |
| `fuser /dev/dri/renderD*` | 无占用进程 | 无占用进程 | 无占用进程 |
| XRT 设备 | Ready | Ready | Ready |

结论：

> 当前三台 SmartSSD 均处于空闲状态，没有发现正在运行的 CSD agent、
> SeaweedFS volume 计算任务或占用 render device 的 FPGA 任务。
> XRT 设备本身仍然 Ready，说明是“服务未启动”，不是硬件掉线。

tan11 历史 agent 日志中的 `direct_hits=50`、`kernel_ms=67` 等记录属于此前实验，
不代表当前仍有任务在运行。

## 5. 历史运行证据

tan11 的旧 agent 日志显示，此前曾实际执行过 FPGA Top-K：

```text
path=direct+fpga-real-image-topk
kernel=v2
direct=yes
direct_hits=50
direct_misses=0
short_reads=0
kernel_ms=59~67
```

这表明：

1. tan11 的 SmartSSD 硬件、XRT 和 top-k xclbin 曾经正常工作；
2. P2P/O_DIRECT 路径曾经命中；
3. 当前服务停止不等于设备不可用。

## 6. 对“混合集群”设计的影响

历史文档将 tan10 描述为“普通存储节点”。根据本次探测，这一表述应修正为：

> tan10 在物理硬件上同样具备 SmartSSD 能力，但在实验拓扑中可以**逻辑上配置为 storage-only 节点**，用于构造异构副本调度场景。

因此部署时必须显式区分：

- **物理能力**：tan10 是否装有 SmartSSD；
- **逻辑角色**：tan10 是否启用 `-volume.compute.csd.enabled=true`。

默认混部实验建议仍保持：

| 节点 | 物理硬件 | 建议逻辑角色 |
| --- | --- | --- |
| tan09 | SmartSSD | master + filer + CSD volume |
| tan10 | SmartSSD | storage-only volume（用于异构对照） |
| tan11 | SmartSSD | CSD volume |

注意：当前 `csd-experiments/deploy/mixed-cluster.nodes` 使用 `auto` 检测。
如果直接使用该配置，tan10 因硬件完整会被识别为 CSD 节点。
因此若要复现“2 个 CSD + 1 个普通节点”的混部实验，应把 tan10 的 `csd_mode` 明确设为 `false`。

## 7. 正式实验前检查清单

1. 确认 tan09 的 NVMe 已挂载；
2. 为 tan11 建立稳定的 `/mnt/smartssd` 路径；
3. 创建 `/mnt/smartssd/seaweed-csd/data` 并设置 `dess` 所有权；
4. 明确 tan10 是 CSD 还是 storage-only；
5. 构建并分发当前 `weed` 与 `csd_agent`；
6. 加载与实验匹配的 xclbin；
7. 启动 master/filer/volume/agent；
8. 检查三节点 `/compute/status`；
9. 检查 `/compute/status` 的 CSD 状态是否与逻辑角色一致；
10. 检查每个 CSD 数据目录是否实际位于 `/dev/nvme0n1`；
11. 检查 agent 日志中的 `kernel=v1/v2`、`FPGA=ready`、`direct_hits`；
12. 开始任何性能实验前先跑一轮正确性 smoke test。

## 8. 结论

- **硬件层面**：三台机器均为 SmartSSD 节点；
- **驱动层面**：三台机器的 XRT 2.14.354 均识别到 Ready FPGA；
- **存储挂载层面**：三台机器状态不一致，tan09/tan11 尚未使用统一 SmartSSD 路径；
- **服务层面**：当前三节点 CSD 服务均未运行；
- **实验层面**：正式实验前必须重新挂载、部署并验证混合逻辑拓扑。
