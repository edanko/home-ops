---
name: update-q6a-image
description: Use when changing the OS on dragon-q6a — a new kernel, Talos version or extension, or recovering a board that will not boot; the Q6A cannot be upgraded with talosctl
---

# Update the Dragon Q6A's OS

The Q6A runs a custom Talos build (`/home/egor/src/talos-radxa-dragon-q6a`).
`talosctl upgrade` / `topf upgrade` are **unsupported**: they pull a factory
installer that writes a UKI with Sidero's kernel and DTB, which this firmware
aborts on. Update by writing an image or, when the partition layout is
unchanged, replacing the ESP boot payload.

## Which path

| Goal                                   | Path                                                           |
| -------------------------------------- | -------------------------------------------------------------- |
| Same kernel/Talos, only machine config | normal `talosctl apply-config`                                 |
| Kernel / Talos / extension change      | rebuild the image, write it to the NVMe (or ESP-only)          |
| Board will not boot                    | write the image from another Talos host, or reflash the medium |

For a same-layout change, prefer the ESP-only path: it preserves `STATE` and
`EPHEMERAL`, so the control-plane retains etcd and its cluster identity. The
ESP is unmounted at runtime; the verified procedure backs it up, mounts
`/dev/nvme0n1p1` in a privileged `talosctl debug` container, replaces
`vmlinuz`, `initramfs.xz`, the DTB and loader files, verifies the hashes and
power-cycles. See "Path B.2" in
`/home/egor/src/talos-radxa-dragon-q6a/docs/UPDATE-UPGRADE.md`.

## 1. Build

```sh
cd /home/egor/src/talos-radxa-dragon-q6a
PROFILE=7x ./scripts/build.sh              # kernel + DTB + image
# or, with the NPU/DSP extension baked into the initramfs:
PROFILE=7x ./scripts/50-build-image-with-extension.sh
```

Outputs land in `dist/`, with `SHA256SUMS`. `PROFILE=7x` matches the
`v1.15.0` / Linux 7.3.10 pin; `6.18` pairs with older SPI firmware.

Before shipping, confirm the payload inside the ESP: the kernel hash must match
the rebuilt `vmlinuz.efi`, and the initramfs must be the extension build
(~102 MB rather than ~87 MB) when the NPU extension is wanted.

## 2. Write it to the NVMe

From a Talos node that can see the disk (the Q6A itself, or a temporary boot
from SD), serve the raw image and write it with a privileged container:

```sh
python3 -m http.server 8080 --bind 0.0.0.0        # in dist/
```

```sh
talosctl debug docker.io/library/alpine:3.21 --nodes 192.168.1.101 \
  --namespace system --args=/bin/sh --args=-c \
  --args="busybox wget -q -O - http://<workstation>:8080/<image>.raw \
         | dd of=/dev/nvme0n1 bs=4M conv=fsync; sync; \
         head -c <image-bytes> /dev/nvme0n1 | sha256sum"
```

The printed hash must equal the file's. **Check `talosctl mounts` first** and
make sure nothing is mounted on that disk — an unmount after the write
overwrites the image (this happened once and cost a boot).

Then make sure the boot entry carries the blacklist (new images do; a manually
written older image does not):

```sh
mount /dev/nvme0n1p1 /mnt
sed -i 's/^options /options module_blacklist=efi_pstore /' /mnt/loader/entries/talos.conf
sync && umount /mnt
```

## 3. Boot and hand over

Power off, remove any SD card, power on. The board boots the new image in
**maintenance mode** — it has no config until you apply one:

```sh
talosctl apply-config --insecure --nodes 192.168.1.101 --file talos/rendered/dragon-q6a.yaml
```

It rejoins with the same hostname. Note that a full image write replaces
STATE/EPHEMERAL, so a **controller** reflash means bootstrapping etcd again;
restore from snapshot if you have one.

## 4. Verify

```sh
talosctl get extensions --nodes 192.168.1.101     # qcs6490-npu-dsp present if built in
kubectl get nodes
kubectl -n kube-system logs ds/cilium --tail=50 | grep -i btf   # must be empty
```

## Mistakes to avoid

- `mise run //talos:upgrade` or `talosctl upgrade` on this node.
- Writing while a filesystem is mounted on the target disk.
- Forgetting `module_blacklist=efi_pstore` → Cilium's CO-RE fails and the node
  never becomes Ready.
- Building with `PROFILE=6.18` on 260916+ firmware (or the reverse): the board
  black-screens or boots the wrong DTB. Check the SPI firmware generation first.
- Assuming the Q6A's `schematic_id` is a factory schematic — it is a sentinel.
