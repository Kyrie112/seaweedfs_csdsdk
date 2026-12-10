# Mixed-cluster topology and validation

## Contents

- Role selection
- SmartSSD preparation
- Destructive cleanup boundaries
- Verification contract
- Failure diagnosis

## Role selection

Use the first node for master and filer. Run a volume server on every node.

| Node class | Required hardware | CSD flags | Data location |
| --- | --- | --- | --- |
| SmartSSD compute node | Samsung `144d:a825` plus Xilinx `10ee:6988` | enabled, local agent endpoint | local NVMe mount |
| Storage-only node | any ordinary local filesystem | disabled | configured ordinary disk |

`auto` detection prevents an ordinary host from inheriting CSD flags merely because it is in the same cluster.

## SmartSSD preparation

The deployment script does not grant sudo and does not mount devices. Prepare stable data paths first.

For an unmounted SmartSSD:

```bash
sudo mkdir -p /mnt/smartssd
sudo mount /dev/nvme0n1 /mnt/smartssd
sudo install -d -o dess -g dess /mnt/smartssd/seaweed-csd
sudo install -d -o dess -g dess /mnt/smartssd/seaweed-csd/data
```

If the SmartSSD is already mounted by another user, preserve that mount and create a bind mount:

```bash
target=$(findmnt -n -o TARGET -S /dev/nvme0n1)
sudo mkdir -p /mnt/smartssd
sudo mount --bind "$target" /mnt/smartssd
sudo install -d -o dess -g dess /mnt/smartssd/seaweed-csd
sudo install -d -o dess -g dess /mnt/smartssd/seaweed-csd/data
```

Verify the result:

```bash
findmnt -no SOURCE,TARGET,FSTYPE,OPTIONS /mnt/smartssd
stat -c '%U:%G %a %n' /mnt/smartssd/seaweed-csd/data
```

## Destructive cleanup boundaries

`deploy_cluster.sh clean` requires `ALLOW_DESTRUCTIVE=1`. It:

1. selects only processes owned by the SSH user whose working directory is the cluster root or whose command line contains that root;
2. sends TERM, waits, then uses KILL only for survivors;
3. removes the exact cluster root;
4. removes an external volume data directory only when its path contains `seaweed`.

It rejects `/`, `/home`, `/mnt`, `/media`, trailing-slash broad directories, empty values, and paths outside the configured node file.

## FPGA top-k mode

The U.2 shell used here exposes one reconfigurable partition. A top-k xclbin and
a separate sum xclbin cannot be active at the same time. Set
`TOPK_XCLBIN_BIN` for image-search experiments; the agent then loads top-k as
the active program and reports `real_image_topk FPGA=ready`. Switch back to the
sum deployment without `TOPK_XCLBIN_BIN` when testing only `file_sum64`.

## Verification contract

`verify` must establish all of the following:

1. master `/dir/status` lists the expected number of volume servers;
2. every volume `/status` endpoint responds;
3. non-SmartSSD `/compute/status` has `csd_enabled=false`;
4. SmartSSD `/compute/status` has `csd_enabled=true` and a local endpoint;
5. every SmartSSD data directory resolves to a local `/dev/nvme*` device;
6. every configured CSD agent accepts TCP connections.

The image search experiment additionally checks top-k correctness against brute force and compares returned bytes with whole-gallery transfer.

## Failure diagnosis

| Symptom | Check |
| --- | --- |
| Volume missing from master | `logs/volume.log`, port `8080`, master IP reachability |
| `/compute/status` returns 400 | binary is old; redeploy current `weed` |
| CSD status false on a SmartSSD | hardware detection, node-file mode, `-volume.compute.csd.*` flags |
| Agent exits immediately | `logs/agent.log`, XRT `setup.sh`, xclbin, kernel argument compatibility |
| CSD data not local | `findmnt -T <data_dir>` and `/dev/nvme0n1` mount |
| SSH works but automated setup fails | use BatchMode key auth; do not depend on interactive password |
