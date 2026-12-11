---
name: add-node
description: Use when joining another board to the cluster — a new [[nodes]] entry, a Talos config apply, or replacing a node's disk
---

# Add a node

Cluster layout, disk conventions and board-specific caveats:
[`docs/ops.md`](../../../docs/ops.md). Install details:
[`docs/bootstrap.md`](../../../docs/bootstrap.md).

## Step 1 — know the board

Gather, for the new node:

- hostname (lowercase, it becomes the Talos hostname and the Kubernetes node name);
- LAN address inside `network.node_cidr`;
- role: `controller = true` for a control plane, `false` for a worker;
- install disk (`/dev/nvme0n1`) and the **permanent** MAC of its NIC;
- `schematic_id` — factory schematic for stock boards; for the Q6A family it is
  a sentinel because the image is custom.

Boot the board into Talos **maintenance mode**, reachable at that address, and
confirm the version matches the cluster's Talos pin (`mise run //talos:nodes`).

## Step 2 — add it to `cluster.toml`

```toml
[[nodes]]
name = "board-2"
address = "192.168.1.209"
controller = false
schematic_id = "<64 hex>"
disk = "/dev/nvme0n1"
mac_addr = "aa:bb:cc:dd:ee:ff"
```

Notes that matter:

- `mac_addr` must be the permanent address, lowercase, colon-separated; Talos
  matches it with a CEL expression and enslaves the link into `bond0`.
- `disk` is the **system disk** the image is installed to. The config does not
  move Talos onto another disk — see the install traps below.
- Adding a controller has a bootstrap caveat: `talosctl bootstrap` runs on the
  **first** controller only; later ones join as control planes.

## Step 3 — render, test, apply

```sh
mise run configure
uv run --locked pytest template/scripts/ -q
git add -A && mise exec -- git commit -m "feat: add node board-2"
git push
talosctl apply-config --insecure --nodes 192.168.1.209 --file talos/rendered/board-2.yaml
```

`mise run //talos:apply-node board-2` does the same with a diff and confirm.

For a **controller**, bootstrap only if it is the first one:

```sh
talosctl bootstrap --nodes <first-controller>
```

## Step 4 — verify

```sh
kubectl get nodes -o wide                       # new node Ready
kubectl get kustomizations -A | grep -v True    # nothing stuck
kubectl get hr -A | grep -v True
talosctl get systemdisk --nodes 192.168.1.209   # must be the NVMe, not mmcblk0
```

`Cilium` sizes `cilium-operator` replicas from the node count in
`cluster.toml`; a second node lets the second replica schedule. After adding
the node, its agent can also pick up L2 leases for the gateway VIPs.

## Install traps (they cost a day)

- **`UnattendedInstallConfig.diskSelector` does not choose the system disk.**
  It provisions _physical volumes_. Talos always installs onto the disk it
  booted from. To move a board onto another disk you must flash/write the image
  onto that disk, then boot it.
- **`talosctl upgrade` targets the boot disk** and requires a UKI layout. It is
  not an install path and is unsupported on the Q6A.
- **Never write an image to a disk with mounted filesystems.** On the Q6A the
  old data volume's unmount overwrote a freshly verified write. Check
  `talosctl mounts` first.
- **`talosctl reset` wipes the boot region** of a disk-image medium, leaving the
  board unbootable. Prefer reflashing.
- The Q6A needs `module_blacklist=efi_pstore` in its boot entries and a kernel
  with `CONFIG_BONDING=y` and `CONFIG_TLS=y`; both are baked into the current
  image. Its `schematic_id` is a sentinel, not a factory id.
- EPHEMERAL is capped at 40 GiB; without it the data volume cannot allocate on
  the same disk.
