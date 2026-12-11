# Operations

What differs from the upstream [cluster-template](../README.md).

## Nodes

| Node         | IP            | Role          | Talos                                       |
| ------------ | ------------- | ------------- | ------------------------------------------- |
| `dragon-q6a` | 192.168.1.206 | control-plane | v1.15.0-rc.0, **custom build**              |
| `orangepi-5` | 192.168.1.208 | worker        | v1.15.0-rc.0, factory schematic `b0c4e22f…` |

Addresses: Kubernetes API `192.168.1.210`, `envoy-internal` `.211`,
`envoy-external` `.212`, `k8s-gateway` `.213`. Cilium announces them with L2;
the OpenWrt router runs no BGP.

Both nodes install Talos to the NVMe disk and carve out a 60–80 GiB
`UserVolumeConfig` at `/var/mnt/data` for application data.

### Dragon Q6A

The board runs a custom Talos image built in `talos-radxa-dragon-q6a`
(Linux 7.3.x, `qcs6490-npu-dsp` extension). Its firmware has no EFI variable
services, so the stock installer aborts while writing boot variables:

- Apply configuration with `mise run //talos:apply-node dragon-q6a`. This
  only pushes the config.
- **Do not upgrade it with `topf upgrade` / `talosctl upgrade`.** Change the
  OS with an ESP-only update, which keeps etcd and the cluster.
- To install initially, flash the image from the porting repo and let the
  node boot into maintenance mode before `mise run //bootstrap:talos`.

### Kernel modules and BTF (why efi_pstore is blacklisted)

The Q6A runs our own kernel but Talos' initramfs, whose modules are Sidero's
build. Module BTF type IDs refer to Sidero's vmlinux, so Cilium's CO-RE
relocation fails on the first module that exposes BTF (`efi_pstore`:
"offset ... is not the beginning of a string") and the datapath never loads —
the node stays Ready-less and pods hang in ContainerCreating.

The fix is to not load that module: every boot entry carries
`module_blacklist=efi_pstore` (source: `config/esp/entries/*.conf` in the
porting repo; the installed ESP on the NVMe was patched in place, next to a
`talos.conf.bak`). Keep it if you rebuild the image.

## Public access: Towonel

```text
internet ──▶ edge-spb (tunnel.oort.eu.org)
              ├─ Caddy :443  SNI demux
              └─ towonel edge ──QUIC──▶ towonel-agent (network)
                                             │ PROXY v2
                                             ▼
                                        envoy-towonel ──▶ apps
```

- TLS terminates in the cluster; the VPS never sees plaintext.
- The agent is the `towonel` add-on. Its SNI list is `[addons.towonel]` in
  `cluster.toml`; the hub's invite must grant the same patterns
  (`ansible/inventory/group_vars/vps.yaml`).
- The invite token is the Bitwarden secret `TOWONEL_INVITE_TOKEN`.
- The hub is managed by Ansible: see [ansible/README.md](../ansible/README.md).
- Cloudflare is DNS-only. `external-dns` publishes grey-cloud CNAMEs to
  `tunnel.oort.eu.org` for routes on `envoy-towonel`.

Exposing a new public app: add an `HTTPRoute` on `envoy-towonel`. It needs
no tunnel change while its hostname is `*.oort.eu.org` or
`external.oort.eu.org`; a deeper name or another domain also needs the SNI
list, the hub invite, and (for a new zone) the Cloudflare token's scope.

Cloudflare's WAF is no longer in the path for these hostnames.

## Home DNS: split horizon

AdGuard Home (`192.168.1.170`) forwards `oort.eu.org` to k8s-gateway
(`192.168.1.213`), so LAN clients reach `envoy-internal` directly:

```
[/oort.eu.org/]192.168.1.213
```

Add it under AdGuard **Settings → DNS settings → Upstream DNS servers**.

## Secrets: Bitwarden Secrets Manager

External Secrets Operator syncs secrets from Bitwarden into the cluster.

- Store: `ClusterSecretStore/bitwarden`, tied to one organization and
  project (`[addons.external-secrets]` in `cluster.toml`).
- One secret stays in Git, sops-encrypted: the machine-account access token.
- Reference secrets by name with individual `data` entries. Do not use
  `dataFrom.find`: it returns every secret in the organization.
- Names must be unique in the project.
- To self-host Bitwarden later, change `api_url`, `identity_url` and the IDs
  in `cluster.toml`. Every `ExternalSecret` keeps its store name.

## Bootstrap order

1. `cluster.toml`: fill in the Bitwarden organization ID, project ID and
   access token.
2. Bitwarden Secrets Manager, project `home-ops`: create
   `CLOUDFLARE_API_TOKEN` and `TOWONEL_INVITE_TOKEN`.
3. Cloudflare DNS: grey-cloud records `tunnel`, `external`, `*` → the VPS IP.
4. VPS: `ansible-playbook ansible/playbooks/vps.yaml`, then create the
   invite and store its token (see ansible/README.md).
5. `mise run configure`, commit, push.
6. `mise run //bootstrap:talos`, then `mise run //bootstrap:apps`.
