# SmartSSD 混合集群重建与混部验证

> 日期:2026-10-19  
> 节点:tan09 / tan10 / tan11  
> 分支:`feat/csd-native-compute`  
> 状态:**通过**

## 1. 目标

清除原有实验集群,使用当前仓库代码重新部署一个混合 SeaweedFS 集群:

- tan09:master + filer + SmartSSD volume + CSD agent;
- tan10:普通存储 volume,不启用 CSD 计算;
- tan11:SmartSSD volume + CSD agent。

三个 volume server 属于同一个 master,由 filer 根据副本能力和数据位置进行统一分派。

## 2. 旧集群清理

清理前确认的旧进程与目录如下:

| 节点 | 旧角色 | 旧数据目录 |
| --- | --- | --- |
| tan09 | master、filer、volume | `/home/dess/seaweed` |
| tan10 | 无 volume 进程 | `/home/dess/seaweed` |
| tan11 | volume | `/home/dess/seaweed` |

清理动作只匹配 `dess` 用户、SeaweedFS/CSD 可执行文件以及配置中的集群目录。删除范围包括:

- `/home/dess/seaweed`;
- `/mnt/smartssd/seaweed-csd/data`。

其他用户数据与 SmartSSD 原有挂载未被删除。

## 3. 混合部署设计

节点清单位于:

```text
csd-experiments/deploy/mixed-cluster.nodes
```

部署器逐节点检查:

- Samsung NVMe 控制器 `144d:a825`;
- Xilinx 用户计算设备 `10ee:6988`.

两项同时满足才启用以下参数:

```text
-volume.compute.enabled=true
-volume.compute.csd.enabled=true
-volume.compute.csd.endpoint=http://127.0.0.1:18090
```

普通节点仅启动 volume server,`/compute/status` 明确返回 `csd_enabled=false`。

## 4. SmartSSD 数据路径

| 节点 | 数据目录 | 实际设备 | 可用空间 |
| --- | --- | --- | --- |
| tan09 | `/mnt/smartssd/seaweed-csd/data` | `/dev/nvme0n1` | 约 3.3 TiB |
| tan10 | `/home/dess/seaweed/data` | `/dev/sdf2` | 约 312 GiB |
| tan11 | `/mnt/smartssd/seaweed-csd/data` | `/dev/nvme0n1` | 约 928 GiB |

tan09 的设备直接挂载到 `/mnt/smartssd`。tan11 保留原用户挂载,通过 bind mount
提供稳定的 `/mnt/smartssd` 路径。

## 5. 构建与兼容性修复

第一次部署发现容器构建的 `weed` 依赖 GLIBC 2.32/2.34,而远端 Ubuntu 20.04
只有 GLIBC 2.31,master 无法启动。最终改为静态构建:

```bash
CGO_ENABLED=0 go build -trimpath -ldflags='-s -w' -o weed_static ./weed
```

最终二进制为 144,560,290 B,远端启动正常。

SmartSSD agent 在 tan09 的 XRT 环境中使用当前仓库源码重新编译,大小为 102,880 B。
两端使用现有 19,550,715 B `file_sum64.xclbin`。

## 6. 集群验证结果

master 拓扑:

```text
192.168.0.9:8080   SmartSSD + CSD
192.168.0.10:8080  普通存储
192.168.0.11:8080  SmartSSD + CSD
```

能力端点:

```json
tan09: {"csd_enabled":true,"csd_endpoint":"http://127.0.0.1:18090"}
tan10: {"csd_enabled":false}
tan11: {"csd_enabled":true,"csd_endpoint":"http://127.0.0.1:18090"}
```

数据落盘检查:

```text
tan09 /mnt/smartssd/seaweed-csd/data -> /dev/nvme0n1
tan11 /mnt/smartssd/seaweed-csd/data -> /dev/nvme0n1
```

最终 `verify` 通过,证明同一集群内 SmartSSD 节点与普通节点可以混部。

## 7. 以图搜图功能实验

参数:

```text
图库:4096 张
记录大小:4096 B
图库大小:16 MiB
top-k:5
重复:5
复制策略:001
```

5 次查询全部与暴力检索参考结果一致:

```text
(1234,2953), (1506,3149), (2386,3191), (2930,3233), (3666,3236)
```

| 指标 | 近存路径 | 下载后主机检索 |
| --- | ---: | ---: |
| 中位延迟 | 22,923.74 ms | 2,170.68 ms |
| 返回/传输字节 | 49 B | 16,777,216 B |
| 结果正确 | 5/5 | 是 |

返回数据量降低约 99.999708%,响应缩小约 342,392 倍。

本次 16 MiB 图库只有一个 chunk。主副本位于 tan11,因此 5 次计算都
分派到 tan11 的 CSD agent;tan09 收到 0 次计算请求。tan10 保存了普通副本,
但没有 CSD agent,也没有执行计算。

## 8. 必须诚实说明的结论

1. 当前硬件 agent 已加载 XRT 与 xclbin,但现有 `file_sum64` 为 3 参数 v1 内核;
2. `img_topk` 的日志路径是 `cache+hosttopk`,top-k 仍由 agent 所在主机的 CPU 执行;
3. 因数据已在页缓存,本次路径为 `cache`,没有进入 direct/O_DIRECT 路径;
4. 22.9 秒中包含约 19.8 秒 top-k 计算和约 3 秒缓存探测,比 2.17 秒的下载后
   Python 检索慢约 10.56 倍;
5. 本次实验证明的是**混合部署、能力识别、副本分派、数据局部性和功能正确性**,
   不能据此声称 FPGA top-k 已经获得性能收益。

## 9. 可复用交付物

- `csd-experiments/scripts/deploy_mixed_cluster.sh`:清理、安装、启动、检查和实验入口;
- `csd-experiments/deploy/mixed-cluster.nodes`:节点能力与数据目录配置;
- `skills/deploy-mixed-smartssd-cluster/`:已安装并通过 `quick_validate` 的 Codex Skill;
- `csd-experiments/results/mixed_cluster_image_search.csv`:本次实验原始数据。

Skill 已使用实际集群执行 `verify`,验证了其可复用性。

## 10. 当前限制

- `/mnt/smartssd` 挂载与服务未注册到 systemd/fstab,主机重启后需要重新准备;
- 当前实验使用临时 SSH key 进行自动化,一次性任务结束后应移除;
- 要获得真正的 FPGA top-k 性能结论,仍需合成多参数 `imgtopk` 硬件内核,
  并对冷数据、热数据和并发请求重新计时;
- 当前集群没有永久化部署配置,适用于实验环境。

## 11. 2026-12-10 硬件复核

后续只读探测发现硬件状态与本节历史部署描述需要区分：

| 节点 | Samsung NVMe | Xilinx FPGA | XRT Ready | 当前挂载 |
| --- | --- | --- | --- | --- |
| tan09 | 有 | 有 | Yes | NVMe 未挂载 |
| tan10 | 有 | 有 | Yes | `/dev/nvme0n1p1 → /mnt/smartssd` |
| tan11 | 有 | 有 | Yes | `/dev/nvme0n1 → /media/wjwang/...` |

因此，本文档中的“tan10 为普通存储节点”应理解为**逻辑部署角色**，
而不是“tan10 没有 SmartSSD 硬件”。如果继续使用 `auto` 能力检测，
tan10 当前会被判定为 CSD-capable；若要保持历史混部拓扑，需要显式设置为
storage-only。

2026-12-10 复测时，三台机器上的 `weed volume` 与 `csd_agent` 均未运行，
`8080/compute/status` 均无响应；实验前需要重新部署。详细记录见
`docs/guides/三节点SmartSSD硬件与运行状态.md`。
