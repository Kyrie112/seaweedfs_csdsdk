---
name: deploy-mixed-smartssd-cluster
description: Deploy, clean, inspect, and validate a mixed SeaweedFS cluster containing SmartSSD compute nodes and ordinary storage-only nodes. Use when working with tan09/tan10/tan11, rebuilding this graduation-project cluster, enabling host-aware replica fan-out, mounting local SmartSSD storage, running the image top-k experiment, or diagnosing why one node has no CSD capability.
---

# Deploy Mixed SmartSSD Cluster

Build one SeaweedFS cluster whose volume servers have different capabilities:

- SmartSSD nodes expose local CSD compute through `/compute/status`.
- Storage-only nodes serve normal volume traffic and report CSD disabled.
- The filer sees both kinds as replicas and can choose a capable replica.

## Non-negotiable topology

Use one master/filer and one volume server per host. Keep SmartSSD volume data on the host's local NVMe mount. Do not label a node as CSD-enabled unless both the NVMe controller and Xilinx user accelerator are present.

The repository's default node file is:

```text
csd-experiments/deploy/mixed-cluster.nodes
```

The first line defines the master/filer node. Each line is:

```text
name ip auto|true|false volume_data_dir
```

Use `auto` for heterogeneous deployment. It enables compute only when both `144d:a825` and `10ee:6988` appear in `lspci`.

## Workflow

1. Confirm SSH key authentication and inspect hardware.

   ```bash
   ssh -o BatchMode=yes dess@192.168.0.9 hostname
   ssh -o BatchMode=yes dess@192.168.0.9 \
     'lspci -Dnn | grep -E "144d:a825|10ee:6988"'
   ```

2. Read [references/topology-and-validation.md](references/topology-and-validation.md) before mounting a device or deleting data.

3. Build the current binaries.

   ```bash
   CGO_ENABLED=0 GOCACHE=/home/tan/new_workspace/.gocache \
   GOTMPDIR=/home/tan/new_workspace/.gotmp \
   go build -trimpath -ldflags='-s -w' \
     -o /home/tan/new_workspace/tmpbuild/weed_static ./weed
   ```

   Build `smartssd/build/csd_agent` on a host with XRT. The deployment script uploads the agent only to detected CSD nodes.

4. Export the deployment inputs without putting secrets in the node file.

   ```bash
   export SSH_KEY=/absolute/path/to/deploy-key
   export WEED_BIN=/home/tan/new_workspace/tmpbuild/weed_static
   export AGENT_BIN=/home/tan/new_workspace/tmpbuild/csd_agent_hw
   export XCLBIN_BIN=/home/tan/new_workspace/tmpbuild/file_sum64.xclbin
   export TOPK_XCLBIN_BIN=/home/tan/new_workspace/tmpbuild/real_image_topk_fixed.xclbin
   export AGENT_KIND=hardware
   ```

5. Stop and delete only this cluster. Require both an explicit node file and the destructive guard.

   ```bash
   ALLOW_DESTRUCTIVE=1 \
     scripts/deploy_cluster.sh clean
   ```

6. Upload binaries and start services.

   ```bash
   scripts/deploy_cluster.sh install
   scripts/deploy_cluster.sh start
   ```

7. Verify the mixed capability and data locality.

   ```bash
   scripts/deploy_cluster.sh status
   scripts/deploy_cluster.sh verify
   ```

   For a hardware top-k deployment, confirm each SmartSSD agent log contains
   `real_image_topk FPGA=ready`. The shell has one reconfigurable partition, so
   the agent loads the top-k xclbin as the active hardware program.

   A correct default deployment reports:

   - the master sees three volume servers;
   - tan09 and tan11 report `csd_enabled=true`;
   - tan10 reports `csd_enabled=false`;
   - each CSD node's data directory resolves to `/dev/nvme0n1`.

8. Run the end-to-end image search experiment.

   ```bash
   IMAGES=4096 TOPK=5 REPS=5 \
     scripts/deploy_cluster.sh experiment
   ```

## Operational rules

- Use the bundled wrapper `scripts/deploy_cluster.sh`; it delegates to the repository implementation.
- Use `status`, `verify`, and `experiment` for read-only validation.
- Use `stop` before changing binaries.
- Treat `clean` as destructive. It removes the configured cluster root and volume data directory.
- Never place a password in `mixed-cluster.nodes`, shell history, a skill file, or a command argument.
- Remove temporary SSH keys from each remote `authorized_keys` after one-off deployment.
- If a volume starts but `/compute/status` returns 400, the remote binary predates the CSD endpoint.
- If a SmartSSD node starts as storage-only, first check `lspci`, `xbutil examine`, `/mnt/smartssd`, and `logs/agent.log`.
