# Bootstrap from scratch

How this cluster was built, in order, including the parts that are not
obvious. Everything here was executed once and verified; the traps are
documented next to the step that hits them.

For day-2 work see [ops.md](ops.md). For the upstream template see
[../README.md](../README.md).

## 0. What you need

| Thing            | Value in this build                                                  |
| ---------------- | -------------------------------------------------------------------- |
| Domain           | `oort.eu.org`, DNS at Cloudflare, **grey cloud**                     |
| ACME email       | `qwertyone@gmail.com`                                                |
| VPS (hub + edge) | `edge-spb`, public IP `31.77.169.193`, Debian 13                     |
| LAN              | `192.168.1.0/24`, gateway `.1`, AdGuard `.170`                       |
| Workstation      | Linux with Docker; used as an HTTPS/TFTP/registry host during setup  |
| Tooling          | `mise` (installs kubectl, flux, sops, age, talof, helmfile, topf, …) |

`mise` is not shipped by the template: install it from <https://mise.run>, then
`mise trust && mise install` in the repo.

## 1. Create the repository

```sh
export REPONAME=home-ops
gh repo create "$REPONAME" --template onedr0p/cluster-template --public --clone
cd "$REPONAME"
```

Then:

```sh
mise run init          # cluster.toml, age.key, deploy.key, flux-webhook-token.txt
$EDITOR cluster.toml   # values below
```

`mise run init` creates `age.key`; **back it up now**. Every sops file in the
repo (including the cluster PKI bundle) is encrypted to it and it is not in
Git.

### cluster.toml values that matter here

| Field                        | This build           | Why                                |
| ---------------------------- | -------------------- | ---------------------------------- |
| `network.node_cidr`          | `192.168.1.0/24`     | LAN                                |
| `network.dns_servers`        | `1.1.1.1`, `1.0.0.1` | **not** AdGuard, see §7            |
| `kubernetes.api.addr`        | `192.168.1.110`      | API VIP                            |
| `gateways.internal`          | `192.168.1.111`      | LAN ingress                        |
| `gateways.external`          | `192.168.1.112`      | LAN VIP for public routes          |
| `cilium.announce`            | `l2`                 | the router runs no BGP daemon      |
| `addons.k8s-gateway.gateway` | `192.168.1.113`      | answers `*.oort.eu.org` on the LAN |
| `addons.cloudflare.token`    | `""`                 | the token lives in Bitwarden (§4)  |
| `addons.cloudflare.tunnel`   | `false`              | Towonel replaces cloudflared       |
| `addons.towonel.hub_host`    | `tunnel.oort.eu.org` | hub on the VPS                     |
| `nodes[].schematic_id` (Q6A) | sentinel `c5016b2c…` | not a factory schematic, see §6    |

Node facts used in this build:

| Node         | IP     | Role          | Disk           | MAC                 |
| ------------ | ------ | ------------- | -------------- | ------------------- |
| `dragon-q6a` | `.101` | control-plane | `/dev/nvme0n1` | `00:48:54:21:1c:22` |
| `orangepi-5` | `.102` | worker        | `/dev/nvme0n1` | `42:54:0b:cd:de:77` |

## 2. VPS: Towonel hub

```sh
mise exec -- ansible-galaxy collection install -r ansible/requirements.yml
mise exec -- ansible-playbook ansible/playbooks/vps.yaml --check --diff
mise exec -- ansible-playbook ansible/playbooks/vps.yaml
```

What it does:

1. Leaves an existing Docker engine alone (`/usr/bin/dockerd` present → skip).
   Debian's `docker.io` must never replace Docker CE: it removes it and then
   fails on a plugin conflict. This bit us once; the role now checks first.
2. Removes any previous Towonel container/volume/images
   (`towonel_hub_stale_state`, off by default, `-e …=true` to enable).
3. Runs `towonel-hub-caddy:<version>` as a systemd unit, publishing only
   `443/tcp` and `51820/udp`.
4. Caddy does L4 SNI demux on `:443`: `tunnel.<domain>` goes to its own TLS
   listener (publicly trusted cert, needed because the agent validates it);
   everything else goes to the edge on `127.0.0.1:4443` **with PROXY v2**.

Then create the invite (prints the token **once**):

```sh
ssh edge-spb sudo docker exec \
  -e TOWONEL_HUB_OPERATOR_API_KEY_PATH=/data/operator.key towonel \
  towonel invite create --name home-ops \
  --hostnames 'oort.eu.org,*.oort.eu.org,external.oort.eu.org'
```

The token is `tt_inv_2_<hub>.<invite>.<secret>.<seed>` — 155 characters with
**three dots**. Copy it whole; a truncated token creates a healthy-looking
agent that never registers.

### Hub keys

`/var/lib/docker/volumes/towonel-data/_data` on the VPS holds `node.key`,
`hub_kek.key`, `invite_hash.key`, `operator.key` and `hub.db`. Losing
`invite_hash.key` invalidates every invite; back the directory up.

## 3. Cloudflare DNS

| Name            | Type                             | Content         | Proxy        |
| --------------- | -------------------------------- | --------------- | ------------ |
| `tunnel`        | A                                | `31.77.169.193` | **DNS only** |
| `external`, `*` | CNAME `tunnel` (or A to the VPS) |                 | **DNS only** |

Cloudflare proxying terminates TLS at Cloudflare and connects to the origin
with its own SNI, so Towonel's edge never sees the tenant name — the orange
cloud breaks the tunnel. `external-dns` publishes the per-app CNAMEs as
grey-cloud via `cloudflare/proxied=false`.

## 4. Bitwarden Secrets Manager

Create an organization, a project and a machine account with read access to
that project. Put the access token, organization ID and project ID into
`cluster.toml` under `[addons.external-secrets]`, with
`api_url = https://vault.bitwarden.com/api` and
`identity_url = https://vault.bitwarden.com/identity`
(the `api.bitwarden.com` host does **not** serve this deployment).

Secrets the cluster expects in that project:

| Key                    | Used by                                                           |
| ---------------------- | ----------------------------------------------------------------- |
| `CLOUDFLARE_API_TOKEN` | external-dns + the ACME DNS-01 solver (Zone.DNS:Edit on the zone) |
| `TOWONEL_INVITE_TOKEN` | `towonel-agent`                                                   |

Key names must be unique in the project, and `ExternalSecret`s select them by
key with individual `data:` entries. Do not use `dataFrom.find` — it syncs
every secret in the organization.

Create a secret from the CLI:

```sh
BWS_ACCESS_TOKEN=<machine token> bws secret create TOWONEL_INVITE_TOKEN "<token>" <project-id>
```

## 5. Render, commit, push

```sh
mise run configure                    # render + kubeconform + talosctl validate
uv run --locked pytest template/scripts/ -q
git add -A && git commit -m "…" && git push
```

`cluster.toml`, `age.key`, `deploy.key`, `kubeconfig` and
`flux-webhook-token.txt` are gitignored by the template.

## 6. Nodes

Both boards must be **in maintenance mode** with Talos v1.15.0 booted
and reachable at their LAN address before any of this.

### Dragon Q6A — custom image, no installer

The board runs a custom Talos build from `talos-radxa-dragon-q6a` (Linux
7.3.x + `qcs6490-npu-dsp`). Its firmware has no EFI variable services, so:

- `talosctl upgrade` is **unsupported**: it needs a UKI layout and writes EFI
  variables. It aborts (non-destructively) and is not the update path.
- `UnattendedInstallConfig` does **not** choose the system disk in v1.15. Its
  `diskSelector` provisions _physical volumes_; the system disk is always the
  disk Talos booted from. Applying a config whose selector points at the NVMe
  silently installs to the boot medium instead.
- `topf`/`mise run //talos:upgrade` would pull a factory installer carrying
  Sidero's kernel and DTB. Never run it on this node.

So the NVMe is written with the built raw image. From any running Talos on
the same network that can see the target disk:

1. Serve the image:

    ```sh
    cd /path/to/talos-radxa-dragon-q6a/dist
    python3 -m http.server 8080 --bind 0.0.0.0
    ```

2. Write it from a privileged container on the node:

    ```sh
    talosctl debug docker.io/library/alpine:3.21 --nodes <node> \
      --namespace system --args=/bin/sh --args=-c \
      --args="busybox wget -q -O - http://<workstation>:8080/q6a.raw \
             | dd of=/dev/nvme0n1 bs=4M conv=fsync; sync; \
             head -c <image-bytes> /dev/nvme0n1 | sha256sum"
    ```

    The printed hash must equal `sha256sum q6a.raw`.

**Do not write to a disk that has mounted filesystems.** On the first attempt
the old `u-data` XFS was still mounted on that NVMe; its unmount overwrote the
freshly verified image and the board would not boot. Check
`talosctl mounts` first; unmount or use a different boot like the SD.

3. Patch the ESP boot entry so `efi_pstore` never loads (§8):

    ```sh
    mount /dev/nvme0n1p1 /mnt && \
    sed -i 's/^options /options module_blacklist=efi_pstore /' \
      /mnt/loader/entries/talos.conf
    ```

    The image build in the porting repo now ships this in
    `config/esp/entries/*.conf`, so a fresh flash already has it.

4. Power off, remove any SD card, boot. The board comes up in maintenance
   mode from the NVMe.

### Orange Pi 5 — factory image

> The node runs the custom `orangepi-5-rknn-installer:v1.15.0` image from the
> LAN registry (vendor `rknpu` DTB/extension + panfrost); see
> `template/config/talos/node/orangepi-5/`. The factory-image procedure below
> remains the recovery baseline.

Boot the factory image, confirm `talosctl get systemdisk` reports the medium
you want. If it reports the SD card (`mmcblk0`), copy the boot region to the
NVMe from a privileged container, before the SD is removed:

```sh
S=$(cat /sys/block/mmcblk0/mmcblk0p4/start)   # last image partition, META
Z=$(cat /sys/block/mmcblk0/mmcblk0p4/size)
B=$(( ((S+Z)*512 + 4194303) / 4194304 ))
dd if=/dev/mmcblk0 of=/dev/nvme0n1 bs=4M count=$B conv=fsync; sync
head -c $((B*4194304)) /dev/mmcblk0 | sha256sum
head -c $((B*4194304)) /dev/nvme0n1 | sha256sum   # must match
```

Copying only through META avoids capturing the live STATE/EPHEMERAL
filesystems. On the next boot from the NVMe, Talos is in maintenance mode
with no config.

## 7. Apply configuration and bootstrap

Configs are rendered per node under `talos/rendered/<name>.yaml`. Apply the
controller first, **without** any install document (the system is already
installed by the image):

```sh
talosctl apply-config --insecure --nodes 192.168.1.101 --file <controller>.yaml
talosctl bootstrap --nodes 192.168.1.101
talosctl kubeconfig ./kubeconfig --force --nodes 192.168.1.101
```

Then the worker:

```sh
talosctl apply-config --insecure --nodes 192.168.1.102 --file <worker>.yaml
```

Finally the apps:

```sh
mise run //bootstrap:apps     # cilium, coredns, cert-manager, flux-operator, flux-instance
```

and Flux takes over from the pushed Git revision. `mise run //bootstrap:talos`
does the same apply+bootstrap through topf; it works for the Orange Pi but
see §6 about the Q6A.

### Why the node DNS servers are public resolvers

`network.dns_servers` in `cluster.toml` is `1.1.1.1`/`1.0.0.1`, not AdGuard.
AdGuard forwards **all** of `oort.eu.org` to k8s-gateway, and k8s-gateway only
answers names that have a route in the cluster. With AdGuard as the node
resolver, `tunnel.oort.eu.org` NXDOMAINs inside pods and the Towonel agent can
never bootstrap. LAN clients keep using AdGuard (§ ops.md).

## 8. First-run checks

```sh
kubectl get nodes                       # both Ready
kubectl get ks -A --no-headers | awk '$4!="True"'
kubectl get hr -A --no-headers | awk '$4!="True"'
kubectl get certificates -A             # oort-eu.org-production True
curl -s -o /dev/null -w '%{http_code}\n' https://echo.oort.eu.org/
```

## Traps, in one list

| Symptom                                               | Cause                                                                          | Fix                                                       |
| ----------------------------------------------------- | ------------------------------------------------------------------------------ | --------------------------------------------------------- |
| Install lands on the boot medium                      | `UnattendedInstallConfig.diskSelector` provisions volumes, not the system disk | write the image, or install from the intended boot medium |
| `talosctl upgrade` fails with "no UKI files found"    | upgrade targets the boot disk and needs a UKI                                  | don't; write the image instead                            |
| Node boots, no network after apply                    | machine config uses `bond0`, kernel lacked `CONFIG_BONDING`                    | build bonding **and** `CONFIG_TLS` into the kernel (`=y`) |
| `u-data` volume: "not enough space"                   | EPHEMERAL grew to the whole disk                                               | `VolumeConfig/EPHEMERAL` `provisioning.maxSize: 40GiB`    |
| Cilium agent: `apply CO-RE relocations … ef i_pstore` | Talos initramfs modules carry BTF from Sidero's kernel                         | `module_blacklist=efi_pstore` on the kernel cmdline       |
| Flux: `dependency 'x/y' not found`                    | `dependsOn` across namespaces                                                  | add `namespace:` to the `dependsOn` entry                 |
| `ClientTrafficPolicy` "another … already attached"    | cluster-wide policy also selects the tunnel gateway                            | exclude it with a `network` label selector                |
| TLS alert through the tunnel                          | Envoy doesn't expect PROXY protocol because the policy didn't attach           | fix the policy; the agent also needs `proxy_protocol: v2` |
| 404 through the tunnel                                | route only references `envoy-external`                                         | attach public routes to `envoy-towonel` too               |
| Agent: `failed to POST …/v1/bootstrap` DNS error      | node resolver is AdGuard (see §7)                                              | public resolvers for nodes                                |
| SD card stops booting after a reset                   | `talosctl reset` wiped the ESP/BOOT region                                     | reflash the SD, or never reset a disk-image boot medium   |
