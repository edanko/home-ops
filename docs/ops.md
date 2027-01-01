# Operations

Day-2 guide for this cluster. For how it was built, see
[bootstrap.md](bootstrap.md); for the upstream template, [../README.md](../README.md).

## Cluster at a glance

|                    |                                                                                 |
| ------------------ | ------------------------------------------------------------------------------- |
| Nodes              | `dragon-q6a` `192.168.1.101` control-plane, `orangepi-5` `192.168.1.102` worker |
| Talos / Kubernetes | Talos v1.15.0 / Kubernetes v1.37.1                                              |
| Kernel             | `7.3.10-talos` (Q6A: `qcs6490-npu-dsp`; Orange Pi 5: custom `rockchip-rknpu`)   |
| CNI                | Cilium 1.20.6, kube-proxy replacement, L2 announcements                         |
| Ingress            | Envoy Gateway 1.10.1: `envoy-internal`, `envoy-external`, `envoy-towonel`       |
| DNS                | Cloudflare (public, grey cloud) · AdGuard (LAN) · k8s-gateway                   |
| Secrets            | External Secrets Operator 3.0.0 + Bitwarden Secrets Manager                     |
| GitOps             | Flux (flux-operator 0.66.0) from `github.com/edanko/home-ops`                   |
| Git trigger        | GitHub push webhook → `flux-webhook.oort.eu.org` (no polling wait)              |
| Public path        | Towonel tunnel via `edge-spb` (100 Mbps) and `edge-nl` (1 Gbps)                 |

Addresses: API VIP `.110`, `envoy-internal` `.111`, `envoy-external` `.112`,
`k8s-gateway` `.113`. Cilium announces the VIPs with L2; the OpenWrt router
runs no BGP daemon, so do not switch `cilium.announce` to `bgp` without one.

> ICMP to a Cilium L2 VIP is not answered by design ("no ping"). Test with TCP
> (`curl`) instead, or you will chase a non-problem.

## Access

| File                                   | Holds                                     | In Git                         |
| -------------------------------------- | ----------------------------------------- | ------------------------------ |
| `kubeconfig`                           | cluster-admin kubeconfig                  | no (gitignored)                |
| `talos/talosconfig`                    | Talos admin certs                         | no                             |
| `talos/secrets.sops.yaml`              | **cluster PKI** bundle                    | yes, sops-encrypted            |
| `age.key`                              | the key every sops file needs             | no — **back it up**            |
| `cluster.toml`                         | the single source of truth for config     | no (holds the Bitwarden token) |
| `deploy.key`, `flux-webhook-token.txt` | not used (https:// repo, provider-driven) | no                             |

Regenerate credentials offline from the secrets bundle:

```sh
mise run //talos:talosconfig
mise run //talos:kubeconfig
```

## Storage

Talos is installed to the NVMe on both nodes; there is no SD card in the
boot path.

| Partition            | Mount           | Purpose                                              |
| -------------------- | --------------- | ---------------------------------------------------- |
| `p1` EFI             | —               | boot entries, kernel, DTB, initramfs                 |
| `p3` STATE           | `/system/state` | machine config                                       |
| `p4` EPHEMERAL       | `/var`          | etcd, containerd images, logs — capped at **40 GiB** |
| `p5` data (`u-data`) | `/var/mnt/data` | xfs, `noatime`, 60–80 GiB, application data          |

EPHEMERAL is capped in `template/config/talos/all/74-ephemeral-volume.yaml.j2`.
Without the cap Talos grows it to the whole disk at first boot and the data
volume fails with `1 have not enough space`.

### StorageClasses

Three, from the `storage` namespace (`template/config/kubernetes/apps/storage/`):

| Class                      | Backend                                                                    | Mode                          | Reclaim  | Use                                       |
| -------------------------- | -------------------------------------------------------------------------- | ----------------------------- | -------- | ----------------------------------------- |
| `local-path` **(default)** | `/var/mnt/data/local-path` on the NVMe of whichever node schedules the pod | `WaitForFirstConsumer`, `RWO` | `Delete` | fastest; node-local app data              |
| `nfs-fast`                 | Unraid SSD pool: `192.168.1.170:/mnt/fast/fast-share`                      | `Immediate`, `RWO`            | `Retain` | shared data where latency matters         |
| `nfs`                      | Unraid array: `192.168.1.170:/mnt/disk1/k8s`                               | `Immediate`, `RWO`            | `Retain` | capacity, data that should survive a node |

`local-path` uses a **per-node path map**: `dragon-q6a` serves volumes from
`/var/mnt/data/local-path` (NVMe), every other node falls back to
`/var/local-path` (EPHEMERAL, on whatever medium it booted). That fallback is
what keeps the SD-booted `orangepi-5` usable — it has no `u-data` volume, and a
single shared path would fail there with
`mkdir /var/mnt/data: read-only file system`. When a node moves to NVMe, add it
to the map so its volumes land on the data volume instead.

`local-path` deliberately does **not** use Talos' default
`/opt/local-path-provisioner`: that path is an overlay backed by RAM, so data
written there is lost on reboot. It uses the NVMe data volume instead.

`nfs` reuses the tower's existing `k8s` share (exported with
`all_squash,anonuid=99,anongid=100`); a PVC becomes
`/mnt/disk1/k8s/<namespace>-<pvc>-<pv>` on the NAS. `Retain` is intentional —
the NAS copy is the only one and nothing backs it up.

Both classes export the **real filesystem path** (`/mnt/disk1` and `/mnt/fast`),
not the Unraid user share (`/mnt/user/...`). `/mnt/user` is shfs (FUSE); its
file handles go stale over NFS when array disks spin down or the export is
changed, and the client then sees `Stale file handle` until it remounts.
`k8s` is pinned to `disk1` (`shareInclude="disk1"` in
`/boot/config/shares/k8s.cfg`) because the disk export is a single path.
`fast-share` is cache-only on pool `fast`, so `/mnt/fast/fast-share` holds all
of it.

Provisioners:

| App                  | Chart / image                                  | Notes                                                                                           |
| -------------------- | ---------------------------------------------- | ----------------------------------------------------------------------------------------------- |
| `storage/local-path` | `rancher/local-path-provisioner:v0.0.30`       | helper pods run in `storage`, which is labelled `pod-security.kubernetes.io/enforce=privileged` |
| `storage/nfs`        | chart `nfs-subdir-external-provisioner` 4.0.18 | mounts NFS inside its pod, so it runs privileged; `nfsvers=4.1`                                 |
| `storage/nfs-fast`   | same chart, `fullnameOverride: nfs-fast`       | identical, pointed at the SSD share                                                             |

### Adding another Unraid share as a class

A PVC becomes `<real-path>/<share>/<namespace>-<pvc>-<pv>` on the NAS. To expose
a share the cluster does not have yet, export the **real filesystem path**, not
`/mnt/user/<share>` (see the shfs note above):

1. On the tower, enable NFS on the disk (`/boot/config/disk.cfg`:
   `diskExportNFS.<n>="e"` + **unique** `diskExportNFSFsid.<n>`) or pool
   (`/boot/config/pools/<pool>.cfg`: `diskExportNFS="e"` +
   `diskExportNFSFsid`). Fsids in use: 100, 101, 104, 105, 106, 107, 108
   (`/mnt/fast`), 109 (`/mnt/disk1`).
2. Unraid rebuilds `/etc/exports` at array start, **not** on
   `/etc/rc.d/rc.nfsd restart`. For an immediate export, append the line and
   run `exportfs -ra`:

    ```
    "/mnt/<disk-or-pool>" -fsid=<id>,async,no_subtree_check *(rw,sec=sys,insecure,anongid=100,anonuid=99,all_squash)
    ```

3. Pin a share that must live on one disk (`shareInclude="disk1"` in
   `/boot/config/shares/<share>.cfg`) so the single direct path cannot miss
   files later allocated to another disk.
4. Copy `template/config/kubernetes/apps/storage/nfs-fast/`, point `nfs.path`
   and `storageClass.name` at the new share's real path.

The shares are exported `all_squash` to `nobody:users` and the directories are
`0777`; the provisioner needs no UID mapping.

Verify after changes:

```sh
kubectl get sc
kubectl get pods -n storage
# a PVC on either class, then read the file back from the backend:
#   local-path: on the node under /var/mnt/data/local-path/
#   nfs:   on the NAS under /mnt/disk1/k8s/
```

A `local-path` PVC only provisions on a node that has the data volume mounted.
If a node boots from SD (no `u-data`), provisioning there fails with
`mkdir /var/mnt/data: read-only file system` and the pod stays Pending.

## DNS, three layers

1. **Public** — Cloudflare, grey cloud only. Tunnelled names must stay
   unproxied: Cloudflare's proxy terminates TLS and rewrites SNI, which breaks
   Towonel's passthrough.
2. **LAN** — AdGuard Home at `192.168.1.170` (web UI `:3000`), admin
   credentials are in your password manager.
    - conditional forward `[/oort.eu.org/]192.168.1.113` → cluster names resolve
      to the LAN gateway via `k8s-gateway`;
    - rewrites `tunnel.oort.eu.org` and `external.oort.eu.org` → `31.77.169.193`
      (the VPS). Without them the forward swallows the hub names and they
      NXDOMAIN on the LAN.
    - a rewrite `*.oort.eu.org → 192.168.1.112` wins over the forward, so LAN
      clients always get the LAN gateway. Without it `k8s_gateway` answers a
      route with **every** parent's status address, and `envoy-towonel`'s is a
      ClusterIP (`10.43.x.x`) — unroutable from the LAN. Trade-off: a future
      LAN-only hostname that should point at `envoy-internal` (`.111`) needs its
      own rewrite.
    - rewrites `tunnel.oort.eu.org` / `external.oort.eu.org → 31.77.169.193`.
3. **Nodes** — public resolvers (`1.1.1.1`, `1.0.0.1`), configured as
   `network.dns_servers` in `cluster.toml`. Nodes must not use AdGuard: see the
   explanation in [bootstrap.md](bootstrap.md#why-the-node-dns-servers-are-public-resolvers).

`external-dns` runs with **`sources: [crd]`** in tunnel mode: public DNS is
exactly what the towonel `DNSEndpoint` declares (grey-cloud CNAMEs to
`tunnel.oort.eu.org`). Do not re-enable the `gateway-httproute` source — it
published gateway status addresses, which are a private LAN IP for
`envoy-external` and a ClusterIP for `envoy-towonel`, straight into public DNS.

## Public access: Towonel

One hub, two edges. The agent dials every edge, and each edge forwards the raw
TLS stream to whichever agent session it holds.

```text
internet ──▶ edge-spb / 31.77.169.193  (100 Mbps)
              ├─ Caddy :443   SNI demux, PROXY v2
              └─ towonel hub+edge :4443
                     │ QUIC :51820/udp
internet ──▶ edge-nl / 45.144.154.121  (1 Gbps)
              └─ towonel edge :443
                     │ QUIC :51820/udp
                     │ TCP :51444 over wg0 (10.99.0.0/24)
                     ▼
              towonel-agent (network, 2 replicas)
                     │ PROXY v2
                     ▼
              envoy-towonel (ClusterIP, PROXY protocol)
                     ▼
                  app HTTPRoute
```

- The hub answers **:80** with a permanent redirect to HTTPS. Browsers and
  mobile clients try `http://` first when the scheme is omitted, and a refused
  connection reads as "site can't be reached" even though `:443` is fine. Do
  not close that port again.
- TLS terminates in the cluster with a Let's Encrypt certificate issued by
  `cert-manager` (Cloudflare DNS-01). The VPS never sees plaintext.
- **Not everything is HTTP.** The agent also declares raw TCP and UDP services
  (`[addons.towonel].tcp_services` / `.udp_services`): the edge listens on the
  declared port and forwards bytes unchanged, which is how RustDesk reaches
  the cluster without a port forward. The containers therefore run with
  `--network host` (see [RustDesk](#rustdesk)). That also means every listener
  inside the container is now a host listener, so the two metrics endpoints are
  bound to loopback explicitly (`TOWONEL_EDGE_HEALTH_LISTEN_ADDR=127.0.0.1:9090`
  and `TOWONEL_HUB_HEALTH_LISTEN_ADDR=127.0.0.1:9091`); port 9091 defaults to
  `0.0.0.0` and would otherwise be public.
- **Metrics.** The in-cluster agent serves `/metrics` on its ClusterIP
  Service (`towonel-agent:9090`). Prometheus in `o11y` scrapes every agent
  replica through the `ServiceMonitor/towonel-agent` in `network`, and the
  `Towonel Agent` Grafana dashboard is provisioned from the add-on's
  ConfigMap (label `grafana_dashboard: "1"`). No HTTPRoute points at the
  endpoint. The hub and the two edges on the VPSes keep their `/metrics` on
  loopback only and are not scraped.
- The agent's SNI list comes from `[addons.towonel].hostnames` in
  `cluster.toml` plus `oort.eu.org`, `*.oort.eu.org` and `external.oort.eu.org`.
- The hub only serves patterns granted to the invite. A pattern missing there
  makes the agent log `hostname_not_owned` and the hostname fail while the
  deployment still looks healthy.
- The invite token is the Bitwarden secret `TOWONEL_INVITE_TOKEN`.
- The hub name's certificate comes from **ZeroSSL**, not Let's Encrypt, and
  Caddy's store is pinned to the data volume (`storage file_system /data/caddy`).
  Two separate faults made this necessary: the store defaulted to `HOME`,
  which is ephemeral in the container, so every restart re-obtained the
  certificate; and LE's duplicate limit is **5 certificates per exact set of
  identifiers per week**, so a handful of restarts spent it. Once spent, the
  hub name serves no certificate (`HTTP 429 ... retry after <date>`), and
  because agents bootstrap against that name the whole tunnel goes down —
  `/v1/health` fails, every agent logs
  `failed to POST https://tunnel.<domain>/v1/bootstrap ... InternalError`, and
  every app is unreachable even though the edge itself is healthy.
    - The ZeroSSL account is bound to `towonel_hub_acme_email`; its EAB
      credentials live in `.private/towonel-hub-eab.json` (gitignored, 0600,
      installed as `/etc/towonel/hub-acme.env`) and are generated once with
      `curl -X POST https://api.zerossl.com/acme/eab-credentials-email -d email=...`.
      **Back that file up** — losing it means a new ACME account.
    - ZeroSSL only offers HTTP-01/DNS-01, so Caddy's HTTP challenge is enabled;
      it is registered on `:80` ahead of the redirect site.
    - Reverting to Let's Encrypt is just deleting `dir`/`eab` from the Caddyfile
      and the `ca` var, then `mise ... ansible-playbook playbooks/vps.yaml`.
- Wildcards match **one** label: `*.oort.eu.org` does not cover
  `a.b.oort.eu.org`.

### Federation: the second edge

`edge-nl` is an **edge-only** node: no hub, no invite database, just `:443` and
its QUIC listener. It authenticates to the hub with the link PSK, receives the
route table, and registers its iroh endpoint, so `POST /v1/bootstrap` hands
agents the union of both edges.

- Managed by `ansible/playbooks/edge.yaml`; the hub side is
  `ansible/playbooks/vps.yaml`. See [ansible/README.md](../ansible/README.md).
- The link is plain TCP with a PSK, so it rides a **WireGuard overlay**
  (`wg0`, `10.99.0.0/24`). The hub publishes `:51444` on `10.99.0.1` only, so
  the port is closed on the public interface; both ends were verified with
  `wg show`. Managed by `ansible/roles/wireguard_link`.
- `edge-nl` used to front an old 3x-ui install with nginx on :443, which the
  edge needs. That nginx is stopped and the 3x-ui install (its own
  `x-ui.sh uninstall`, the `/opt` data, the nginx site and the `3x-ipl` jail)
  was removed; the live service there is AmneziaWG on UDP :39743, untouched.
- **Steering is external.** `*.oort.eu.org` still resolves to `edge-spb`, so
  clients land there. Publish a separate name (for example `nl.oort.eu.org` →
  `45.144.154.121`) to use the 1 Gbps box; the wildcard invite and certificate
  already cover it.

Verify both paths:

```sh
sudo docker exec -e TOWONEL_HUB_OPERATOR_API_KEY_PATH=/data/operator.key \
  towonel towonel edge list          # on edge-spb: one line per edge
curl -s -o /dev/null -w '%{http_code}\n' \
  --resolve echo.oort.eu.org:443:45.144.154.121 https://echo.oort.eu.org/
```

### Expose a new public app

1. Add the app under `template/config/kubernetes/apps/<ns>/<app>/` (or an
   add-on) and render.
2. Point its `HTTPRoute` at **both** gateways:
   `envoy-towonel` (public) and `envoy-external` (LAN).
3. Under `*.oort.eu.org` nothing else is needed — DNS, certificate and the
   tunnel wildcard already cover it.
4. A deeper name or another domain also needs:
   `[addons.towonel].hostnames` + `mise run configure`, the same pattern on the
   hub invite (`ansible/inventory/group_vars/vps.yaml`, then
   `towonel invite add-hostnames --id <id> --hostnames '<pattern>'`), and an
   agent restart — the agent publishes its SNI list only at session start.

- A service on **another LAN host** (Home Assistant and friends) can be
  published the same way — see [external-hosts.md](external-hosts.md).

> Cloudflare's WAF/bot protection is **not** in the path for tunnelled
> hostnames any more. Add Coraza or similar in Envoy if that is needed.

### Status page: Anubis

`status.oort.eu.org` goes through [Anubis](https://anubis.techaro.lol/), an
HTTP proof-of-work anti-scraper proxy. It runs as `gatus-anubis` in `o11y`,
between the `gatus-anubis` HTTPRoute and the Gatus Service (`gatus:8080`); the
route no longer targets Gatus directly.

- The route overwrites `X-Real-IP` from Envoy's downstream address, so it is
  the LAN client behind `envoy-external` and the real public client from the
  PROXY v2 header through `envoy-towonel`. Anubis requires this header under
  Envoy Gateway.
- The policy (`ConfigMap/gatus-anubis-policy`) allows loopback and RFC1918
  clients straight through, so LAN users never see a challenge. Public
  browser-like traffic gets the proof-of-work challenge; non-browser clients
  (including Gatus's own `/health` check) pass unless an AI-scraper rule denies
  them.
- Challenge state is a `bbolt` file on a 1Gi `local-path` PVC, single replica
  with `Recreate`. The signing key is Bitwarden secret
  `GATUS_ANUBIS_ED25519_KEY`, synced to `Secret/gatus-anubis-secret`.
- Prometheus scrapes the `metrics` Service port through
  `ServiceMonitor/gatus-anubis`; the `Anubis (status)` Grafana dashboard is
  provisioned from `ConfigMap/gatus-anubis-dashboard`.
- `REDIRECT_DOMAINS` is pinned to `status.${SECRET_DOMAIN}` and `PUBLIC_URL`
  stays unset (upstream sidecar-mode requirement).

Check it with `kubectl -n o11y get hr,deploy,svc,httproute gatus-anubis` and
`kubectl -n o11y logs deploy/gatus-anubis`. From the LAN a browser loads the
page directly; from outside (for example a phone on mobile data) it should show
the Anubis challenge first.

### Edge hardening

`ansible/playbooks/edge-hardening.yaml` hardens both public VPSes (see
[ansible/README.md](../ansible/README.md)): security-only unattended upgrades
with no automatic reboot, a 1 GB swap file on a small host (so the OOM killer
cannot pick `dockerd`, or apt on the first run), journald caps, a handful of
sysctl knobs, an sshd drop-in, fail2ban with a recidive jail, and CrowdSec with
its nftables bouncer.

Two limits are deliberate:

- **CrowdSec CAPI is off.** A community blocklist can flag a residential range,
  and the tunnel agent dials in from one, so CAPI is left unregistered. The
  engine still covers SSH; HTTP scenarios have nothing to read, because TLS is
  passthrough and the edge never sees an HTTP request.
- **The edge only protects SSH and the shared blocklists.** HTTP-layer
  protection (the Immich login, a WAF) belongs in Envoy, not on the VPS.

## Image distribution: Spegel

Enabled via `[addons.spegel]` (`kube-system/spegel`, chart 0.8.2). Both nodes
serve their containerd content to each other over libp2p, so an image one node
already pulled is not downloaded again.

- Peers find each other through the headless Service
  `spegel-bootstrap.kube-system.svc.cluster.local`; the first few bootstrap
  attempts log `failed to run bootstrap` until a peer appears, which is normal.
- Talos owns containerd's registry drop-in (`/etc/cri/conf.d/hosts`):
  `all/55-registry-mirror.yaml.tpl` configures the wildcard mirror to each
  node's Spegel endpoint (`http://<node-ip>:30020`), and the Orange Pi node
  patch adds the HTTP LAN registry `192.168.1.217:5005`. Spegel's own
  configuration writer is disabled (`spegel.containerdMirrorAdd: false`);
  with it enabled, Spegel moved anything it did not create into
  `/etc/cri/conf.d/hosts/_backup/` on every pod start, which silently killed
  the LAN mirror.
- Check it is working:

    ```sh
    kubectl -n kube-system get pods -l app.kubernetes.io/name=spegel
    kubectl -n kube-system port-forward svc/spegel 9090:9090 &
    curl -s localhost:9090/metrics | grep spegel_advertised_keys
    ```

    A growing `spegel_advertised_keys` means content is being shared.

## Secrets

- `ClusterSecretStore/bitwarden` is bound to one organization and project
  (`[addons.external-secrets]` in `cluster.toml`).
- Apps consume secrets as `ExternalSecret`s with individual `data:` entries.
  Never `dataFrom.find` (it returns the whole organization) and never commit a
  plain Secret.
- Only one secret stays in Git: the machine-account access token
  (`kubernetes/apps/external-secrets/bitwarden-store/app/access-token.sops.yaml`).
- Bitwarden key names are project-wide unique. Current keys:
  `CLOUDFLARE_API_TOKEN`, `TOWONEL_INVITE_TOKEN`, the two `RUSTDESK_SERVER_*`
  keys listed under [RustDesk](#rustdesk), the seven `IMMICH_*` keys listed under
  [Immich](#immich), the four `OMNIROUTE_*` keys, the two `GRAFANA_*` keys, and
  the ten `PAPERLESS_*` keys listed under [Paperless](#paperless).
- Self-hosting Bitwarden later only changes `api_url`, `identity_url` and the
  IDs; every `ExternalSecret` keeps the store name.

Add a secret:

```sh
# 1. in Bitwarden: create <KEY> in the project (bws is a mise tool)
export BWS_ACCESS_TOKEN=<machine-account token, see cluster.toml>
mise exec -- bws secret create <KEY> '<value>' <project-id>
mise exec -- bws secret list <project-id>                 # verify
# 2. in the app:
#    spec.data: [{secretKey: <ENV>, remoteRef: {key: <KEY>}}]
# 3. render, commit, push; ESO syncs within refreshInterval (1h) or on demand:
kubectl -n <ns> annotate externalsecret <name> force-sync=$(date +%s) --overwrite
```

## Immich

Photos and videos, at `photos.oort.eu.org`. Seven apps in the `immich`
namespace, each its own Flux Kustomization under
`template/config/kubernetes/apps/immich/`:

| App                | Image                                                    | Role                                                                  |
| ------------------ | -------------------------------------------------------- | --------------------------------------------------------------------- |
| `postgres`         | `ghcr.io/immich-app/postgres:19-vectorchord…`            | the database (asset index, users, CLIP vectors)                       |
| `valkey`           | `docker.io/valkey/valkey:9`                              | job queue and cache; emptyDir, nothing to keep                        |
| `immich`           | `ghcr.io/immich-app/immich-server:v4.0.1`                | `api` (HTTP) and `microservices` (jobs) controllers                   |
| `machine-learning` | `ghcr.io/immich-app/immich-machine-learning:v4.0.1-rknn` | faces, smart search, OCR — **RKNN on the orangepi-5 NPU** (see below) |
| `power-tools`      | `ghcr.io/immich-power-tools/immich-power-tools`          | bulk people/album tools; reads Postgres directly                      |
| `pet-tagger`       | `ghcr.io/tedornitier/immich-pet-tagger`                  | tags pets as people; **UI has no login**                              |
| `immich-exporter`  | `ghcr.io/moond4rk/immich-exporter:1.6.0`                 | library metrics for Grafana; polls the API, read-only                 |

### Storage: where the data lives

| Volume                              | Class        | Why                                                             |
| ----------------------------------- | ------------ | --------------------------------------------------------------- |
| Immich `/data` (media)              | `nfs`        | originals **and** thumbnails/encoded video; grows without bound |
| Postgres `/var/lib/postgresql/data` | `local-path` | node NVMe — the image **refuses** NFS, see below                |
| ML `/cache`, tool data              | `nfs-fast`   | model caches; re-downloadable, but slow to                      |

Immich keeps originals, thumbnails, encoded video, profile pictures and face
crops under **one** root (`StorageCore.getBaseFolder` = `join(mediaLocation,
folder)`), and checks paths with `startsWith(mediaLocation)`. So media cannot
be split into "originals here, thumbs there": `/data` is one volume.

**The database cannot live on NFS**, even though that is where data that must
survive a node belongs. Immich's postgres image checks the filesystem type of
`PGDATA` at startup and refuses to run off a network share:

```text
PGDATA is on 'nfs', which is not safe for a PostgreSQL database.
Network shares (NFS/SMB), Windows drives, and VM shared folders will corrupt your data.
```

(An override exists — `IGNORE_DATABASE_FSTYPE=true` — and the warning above is
the risk it trades.) PostgreSQL needs local POSIX locking. So `postgres` is on
`local-path`, which has two consequences to accept knowingly:

- the volume exists on exactly one node, so the HelmRelease pins the pod to
  `orangepi-5` with a `nodeSelector`. It cannot be rescheduled elsewhere;
- if that node's disk dies, the photos on `nfs` are safe but the **index,
  users, albums and face data are gone**. That node's NVMe also thermally
  shuts down (see
  [the drive-health note](#how-the-opi-was-moved-to-nvme-and-a-drive-health-warning)),
  which already took it `NotReady` once. Immich's own backup
  (Administration → Backup) or a `pg_dump` job is not optional here.

Both `api` and `microservices` mount the same media volume; NFS serves both
pods across nodes, which the RWO claim permits here because the client is the
kernel NFS mount, not a block device.

### Machine learning and the NPU

`orangepi-5` is an RK3588 with a 6 TOPS NPU. It now boots the custom
`orangepi-5-rknn-installer:v1.15.0` image (built by
`/home/egor/src/talos-orangepi-5-rknn`): the 7.3.10 Talos kernel runs a DTB
with the vendor `rockchip,rk3588-rknpu` node (three cores, four-bank IOMMU),
and the `rockchip-rknpu` extension provides `rknpu.ko` 0.9.8 and
`librknnrt.so` 2.3.2. Verified on the node:

```text
# talosctl get extensions
panfrost        20261124-v1.15.0
rockchip-rknpu  0.9.8-2.3.2
# cat /proc/modules | grep rknpu
rknpu 81920 0 - Live 0x0000000000000000 (OE)
# ls -l /dev/rknpu
crw-rw-rw- 1 root root ... /dev/rknpu
# cat /sys/kernel/debug/rknpu/version
RKNPU driver: v0.9.8
```

The kernel cmdline has no `module.sig_enforce=1` (the module is unsigned and
the kernel taints on load). `rocket` is gone: the custom DTB no longer has
`rockchip,rk3588-rknn-core` nodes, so the old `siderolabs/rockchip-rknn`
extension is not used. `rknpu` auto-loads from the extension.

Immich's machine-learning deployment uses the RKNN image,
`ghcr.io/immich-app/immich-machine-learning:v4.0.1-rknn`, pinned to
`orangepi-5`. The pod is running as UID 1000 (the udev rules make
`/dev/rknpu` and `/dev/dma_heap/*` 0666), is privileged (the device cgroup
otherwise denies `/dev/rknpu`, and it needs readable
`/proc/device-tree/compatible`), and mounts:

- `/dev/rknpu` (hostPath CharDevice) — the rknpu misc device
- `/dev/dma_heap` (hostPath Directory) — supplies `/dev/dma_heap/system` for
  librknnrt's dma-buf allocations
- `/sys/firmware/devicetree/base` (readOnly) — backs `/proc/device-tree`
- `/usr/local/lib` at `/opt/rknn` (readOnly) — the extension's
  `librknnrt.so` 2.3.2

The `-rknn` image bundles librknnrt 2.3.0, which reads empty task descriptors
against this driver; the pod sets `LD_LIBRARY_PATH=/opt/rknn` to load the
2.3.2 runtime from the extension instead. A single-file hostPath for
`/usr/local/lib/librknnrt.so` was not visible to kubelet on Talos, so the
directory is mounted. The app-template chart defaults to
`allowPrivilegeEscalation: false` and `capabilities.drop: [ALL]`, which
Kubernetes rejects together with `privileged: true`; the HelmRelease overrides
both (`allowPrivilegeEscalation: true`, `drop: []`). The previous
`rocket`/`-rknn` incompatibility no longer applies.

The custom `rknpu.ko` pins the NPU to a valid OPP (800 MHz @ 900 mV) at probe;
the firmware default (750 MHz @ 800 mV) is not in the NPU OPP table and the
NPU rejects jobs. This is the `initial OPP` patch in
`scripts/20-build-rknpu.sh` in the build repo. Validation: a CLIP embedding
request through the ML service returns HTTP 200 and `dmesg` shows
`rknpu_job: core=0 ...` lines with task counters advancing.

### Secrets

Seven Bitwarden keys: `IMMICH_DB_PASSWORD`, `IMMICH_DB_USERNAME`,
`IMMICH_DB_DATABASE_NAME`, `IMMICH_REDIS_PASSWORD`,
`IMMICH_POWER_TOOLS_API_KEY`, `IMMICH_PET_TAGGER_API_KEY`,
`IMMICH_EXPORTER_API_KEY`. The three API keys are created **in Immich**
(Account Settings → API Keys) after the first login, so the stack comes up in
two steps: deploy, log in, create the keys in Bitwarden, and the
`power-tools`, `pet-tagger` and `immich-exporter` pods pick them up on the
next sync (or `force-sync`). The exporter key needs an admin account's `all`
permission; the exporter is read-only and never touches the database.

### Monitoring

`immich-exporter` polls the Immich API and exposes library statistics on port
8000 (ClusterIP Service, no HTTPRoute: `/metrics` contains user, people and
album names). Prometheus scrapes it through `ServiceMonitor/immich-exporter`,
and the `Immich Library` Grafana dashboard (id 26030) is provisioned from
`ConfigMap/immich-library-dashboard` in the `immich` namespace, labelled
`grafana_dashboard=1` like the other provisioned dashboards.

### Exposing it to the internet

`photos.oort.eu.org` is on both `envoy-towonel` (public) and `envoy-external`
(LAN), so the mobile apps work from anywhere with no VPN. There is no Cloudflare
proxy in front of it — by design, since proxying breaks Towonel's SNI
passthrough — which also means no Cloudflare WAF or body-size limit. What that
implies, and what was done about it:

- **Transport is TLS with a public Let's Encrypt certificate**, terminated in
  the cluster; the VPS never sees plaintext. Never expose port 2283 plain.
- **Client IPs are real.** The tunnel sends PROXY v2 and `IMMICH_TRUSTED_PROXIES`
  is set to the pod CIDR, so Immich trusts `X-Forwarded-For` from the gateways
  only and logs the caller's address rather than the gateway's.
- **Large uploads work.** The gateway sets `requestTimeout: 0s` and no
  `requestBuffer`, so video uploads stream instead of being cut at 60 s or
  capped at a proxy's body limit (the usual 413 with a CDN in front).
- **The attack surface is Immich itself.** It is under active development and
  its recent advisories are a fair sample of the risk an internet-exposed photo
  library carries: a pre-auth RCE through image processing
  ([CVE-2026-105764](https://nvd.nist.gov/vuln/detail/CVE-2026-105764)), an
  [authentication bypass](https://github.com/advisories/ghsa-824j-mqpc-h7v9)
  and a [one-click account takeover via
  XSS](https://github.com/immich-app/immich/security/advisories/GHSA-8244-8vpr-vp9c).
  Keep it updated: Renovate tracks the image tags.
- **The first-admin window is closed.** `POST /api/auth/admin-sign-up` is
  public while no admin exists (`isSetupAvailable` = `IMMICH_ALLOW_SETUP` and
  no admin). Since the app is reachable from the internet in its first minute,
  anyone could otherwise register the owner's account. The HelmRelease sets
  `IMMICH_ALLOW_SETUP: "false"`. To create the admin: set it to `"true"`,
  render, push, register at `https://photos.oort.eu.org`, then set it back.
  There is no general public sign-up: every later user is created by an admin
  (`AdminUserCreate` permission).
- **No proxy-level login wall.** The mobile app authenticates against the API
  itself, so Cloudflare Access or basic auth in front of the whole site breaks
  it. The protections have to be Immich's own: 2FA on the account, long API
  keys, and rate limiting. Still worth adding, **not done**: an Envoy
  `SecurityPolicy` rate-limiting `/api/auth/login`. The edge now runs
  CrowdSec/fail2ban ([Edge hardening](#edge-hardening)), but TLS is passthrough
  there, so they only cover SSH. Geo/IP allowlisting on `envoy-towonel` for
  this one route is another option if the phone's address ranges are stable
  enough.
- **`power-tools` and `pet-tagger` are LAN-only.** Both hold an API key,
  `power-tools` also reaches Postgres directly, and `pet-tagger`'s UI has no
  authentication at all. They are on `envoy-external` only and must stay off
  the public tunnel.

## Paperless

A document archive at `paperless.oort.eu.org`, with two AI helpers next to it
in the `paperless` namespace, each its own Flux Kustomization under
`template/config/kubernetes/apps/paperless/`:

| App             | Image                                       | Role                                                      |
| --------------- | ------------------------------------------- | --------------------------------------------------------- |
| `postgres`      | `docker.io/library/postgres:18`             | documents, tags, correspondents, classifier state         |
| `valkey`        | `docker.io/valkey/valkey:9-alpine`          | task queue; emptyDir, a lost queue only delays a task     |
| `paperless-ngx` | `ghcr.io/paperless-ngx/paperless-ngx:3.6.0` | ingestion, OCR, search, web UI, + Tika/Gotenberg sidecars |
| `paperless-ai`  | `ghcr.io/clusterzx/paperless-ai:4.9.4`      | suggests title/tags/correspondent/type via the LLM        |
| `paperless-gpt` | `docker.io/icereed/paperless-gpt:v0.31.0`   | LLM titles/tags, optional LLM OCR, document linking       |

All three UIs are **LAN only** — `envoy-external` and no `envoy-towonel`
parent. The documents are the most private data in the cluster, and
`paperless-gpt` has **no authentication at all**: anyone who can reach its
port can rewrite every document and spend the LLM budget. Do not put it on the
tunnel. `paperless-ai` does have its own login (v4) but holds the same LLM key.

### Storage: where the data lives

| Volume                                           | Class        | Why                                             |
| ------------------------------------------------ | ------------ | ----------------------------------------------- |
| Paperless `media` (originals + archive)          | `nfs`        | grows without bound; must survive a node        |
| Paperless `consume` / `export`                   | `nfs`        | a drop folder on the NAS; exporter output       |
| Paperless `data` (index + classifier)            | `nfs-fast`   | small, latency-sensitive, rebuildable if lost   |
| Postgres `/var/lib/postgresql`                   | `local-path` | PostgreSQL needs local POSIX locking, never NFS |
| `paperless-ai` `/app/data`, `paperless-gpt` data | `nfs-fast`   | UI settings, prompts, OCR log                   |

The database repeats the Immich trade-off: `local-path` on the NVMe of one
node, pinned there with a `nodeSelector` (the first worker), so it cannot be
rescheduled and its disk failure loses the index and metadata while the media
stays safe. A `pg_dump` job is the answer and is **not** set up.

`consume` is on NFS, which has no inotify, so
`PAPERLESS_CONSUMER_POLLING_INTERVAL=30` is set — without it files dropped on
the share are never picked up.

### The AI helpers

Both talk to the in-cluster OmniRoute router (the `omniroute` app in
`ai`, `http://omniroute.ai.svc.cluster.local:20128/v1`), so no
provider credential is copied into a third app:

| App             | Provider env                             | Model env      |
| --------------- | ---------------------------------------- | -------------- |
| `paperless-ai`  | `AI_PROVIDER=custom`, `CUSTOM_BASE_URL`  | `CUSTOM_MODEL` |
| `paperless-gpt` | `LLM_PROVIDER=openai`, `OPENAI_BASE_URL` | `LLM_MODEL`    |

The model is `strata/qwen4-35b-a3b-gsq-rco-iq3_xxs`, hardcoded in both
HelmReleases. Change it in both if OmniRoute's catalogue changes.
`paperless-gpt` also has `OCR_PROVIDER=llm` with the same model as its vision
model; if that model cannot see images, set `OCR_PROVIDER` in its UI to
something else rather than letting OCR jobs fail.

Both are configured mostly in their own web UI, which stores settings in
`/app/data` (paperless-ai) and `/app/config` + `/app/db` (paperless-gpt), not in
Git. What is in Git is the endpoint, the model and the two secrets below.

### Secrets

Ten Bitwarden keys, all in the project:

| Key                           | Used by                     | Notes                                    |
| ----------------------------- | --------------------------- | ---------------------------------------- |
| `PAPERLESS_SECRET_KEY`        | paperless-ngx               | Django secret                            |
| `PAPERLESS_ADMIN_PASSWORD`    | paperless-ngx               | superuser `admin`, created at start      |
| `PAPERLESS_DB_USERNAME`       | postgres                    | `paperless`                              |
| `PAPERLESS_DB_PASSWORD`       | postgres                    |                                          |
| `PAPERLESS_DB_DATABASE_NAME`  | postgres                    | `paperless`                              |
| `PAPERLESS_REDIS_PASSWORD`    | valkey                      | `requirepass`                            |
| `PAPERLESS_REDIS_URL`         | paperless-ngx               | `redis://:<same password>@valkey:6379`   |
| `PAPERLESS_AI_ADMIN_PASSWORD` | paperless-ai                | login `admin`, created at start          |
| `PAPERLESS_API_TOKEN`         | paperless-ai, paperless-gpt | **created in paperless-ngx** — see below |
| `PAPERLESS_LLM_API_KEY`       | paperless-ai, paperless-gpt | **created in OmniRoute** — see below     |

`PAPERLESS_REDIS_URL` repeats the password on purpose: the app-template chart
sorts env vars by name, and Kubernetes only expands `$(VAR)` from vars declared
_earlier_ in the list, so `PAPERLESS_REDIS` cannot be built from a separate
password variable.

**The stack comes up in three steps**, like Immich's API keys:

1. render, push, and log in at `https://paperless.oort.eu.org` as `admin` with
   `PAPERLESS_ADMIN_PASSWORD`; create an API token under
   _Settings → API tokens_;
2. create an API key in the OmniRoute UI for these two apps;
3. put both values into Bitwarden:

    ```sh
    export BWS_ACCESS_TOKEN=<machine-account token, see cluster.toml>
    mise exec -- bws secret create PAPERLESS_API_TOKEN '<token>' <project-id>
    mise exec -- bws secret create PAPERLESS_LLM_API_KEY '<key>' <project-id>
    kubectl -n paperless annotate externalsecret paperless-ai force-sync=$(date +%s) --overwrite
    kubectl -n paperless annotate externalsecret paperless-gpt force-sync=$(date +%s) --overwrite
    ```

Until step 3 the two keys hold a `REPLACE_ME_*` placeholder, so the wrappers
start but return 401 from paperless and from the LLM; they do not crash.
`PAPERLESS_API_TOKEN` is the token from paperless-ngx; `PAPERLESS_LLM_API_KEY`
is a key minted **in OmniRoute** and they are two different credentials.

**paperless-ai also needs its own one-time setup completed.** Its
`config.json` carries `setupCompleted`, and that flag has no environment
override: `/health` answers `{"status":"not_configured"}` until the wizard has
been clicked through once at `https://paperless-ai.oort.eu.org`. The paperless
URL/token and the AI provider are already supplied by the HelmRelease, so the
wizard shows them locked and only needs confirming. `PAPERLESS_AI_ADMIN_PASSWORD`
is the login.

### Why paperless-ngx runs as root

It boots as root, s6 rewrites the `paperless` account to `USERMAP_UID/GID` and
`s6-setuidgid` drops to it, so the pod needs `CHOWN`/`FOWNER`/`DAC_OVERRIDE`/
`SETUID`/`SETGID` and a writable root filesystem. Upstream cannot run it rootless
_at all_ once `PAPERLESS_OCR_LANGUAGES` is set: `init-tesseract-langs` runs
`apt-get install tesseract-ocr-rus` at start. Russian documents need that pack
(the image ships eng/deu/fra/ita/spa), so the trade is deliberate. Remove
`PAPERLESS_OCR_LANGUAGES` (and `PAPERLESS_OCR_LANGUAGE: rus+eng`) to run it
rootless with a read-only root.

### Office documents

DOCX/ODT/XLSX/PPTX cannot be parsed by paperless itself: it sends them to Apache
Tika, which hands anything it cannot read to Gotenberg (LibreOffice). Both run as
sidecars in the `paperless-ngx` pod and are addressed over loopback
(`localhost:9998`, `localhost:3000`). PDFs, TIFF and images do not use them.

## RustDesk

Remote desktop. It ran as a Docker container on the NAS; the server now runs in
the cluster as an app under `template/config/kubernetes/apps/rustdesk/`, with
the same Ed25519 keypair, so clients already configured keep working.

| App        | Image                             | Role                                                           |
| ---------- | --------------------------------- | -------------------------------------------------------------- |
| `rustdesk` | `rustdesk/rustdesk-server:1.1.16` | `hbbs` (ID/rendezvous) and `hbbr` (relay), one Deployment each |

### Clients reach it through the tunnel, not a port forward

The home uplink is behind CGNAT, so there is no port to forward. RustDesk is
not HTTP: hbbs/hbbr speak their own protocol on 21115–21117 TCP and 21116 UDP.
The web client's websocket ports (21118/21119) are not exposed: RustDesk
Server OSS ships no web client, so nothing would consume them.
Towonel carries it as **raw TCP/UDP services** (`[addons.towonel].tcp_services`
and `.udp_services` in `cluster.toml`). The edge owns the listener on the VPS
and forwards bytes unchanged to the in-cluster
`rustdesk-hbbs.rustdesk.svc.cluster.local` / `rustdesk-hbbr...` Services.
Nothing per service is configured on the VPS.

Point every client at the hub hostname, with the stock ports:

| Setting | Value                                    |
| ------- | ---------------------------------------- |
| ID      | `tunnel.oort.eu.org`                     |
| Relay   | `tunnel.oort.eu.org`                     |
| Key     | `RUSTDESK_SERVER_PUBLIC_KEY` (Bitwarden) |

LAN clients resolve `tunnel.oort.eu.org` to the VPS (the AdGuard rewrite) and
take the same path, so there is one configuration to remember everywhere.

The tunnel containers (`ansible/roles/towonel_hub` and `.../towonel_edge`) run
with `--network host`. The edge opens the declared listen port itself, and
Docker publishing would DNAT to the container address, which a listener inside
that netns does not have to bind — so a `-p` mapping per raw service is both
impossible to write in advance and the wrong shape. Host networking also means
the hub↔edge control link would sit on the public address if it still bound
`0.0.0.0`, so it is bound to the WireGuard overlay IP explicitly.

Verify from outside the LAN:

```sh
nc -zv tunnel.oort.eu.org 21115    # NAT test
nc -zv tunnel.oort.eu.org 21116    # ID (TCP)
nc -zv tunnel.oort.eu.org 21117    # relay
# and the UDP ID socket, which is what NAT traversal needs:
nmap -sU -p 21116 tunnel.oort.eu.org
```

### Secrets

Two Bitwarden keys:

| Key                          | Value                    | Notes                                                      |
| ---------------------------- | ------------------------ | ---------------------------------------------------------- |
| `RUSTDESK_SERVER_KEY`        | the NAS `id_ed25519`     | **private**; a new one invalidates every configured client |
| `RUSTDESK_SERVER_PUBLIC_KEY` | the NAS `id_ed25519.pub` | baked into clients                                         |

The NAS's peer database (`db_v2.sqlite3` plus its `-wal`/`-shm` siblings) was
carried over once, so the peer list and notes survive. The server image is
`FROM scratch` and has no shell, so the copy goes through a helper pod that
mounts the same claim: scale `rustdesk-hbbs` and `rustdesk-hbbr` to zero, run a
`busybox` pod with the `rustdesk` PVC at `/data`, `kubectl cp` the three files
in, delete the pod and scale both back. Skipping it is also safe: clients
re-register with their existing IDs and only peer notes are lost.

### Storage

`local-path`, pinned to the worker: hbbs keeps its SQLite peer database next to
the key, and SQLite needs local POSIX locking — the same reason the Postgres
instances are not on `nfs`. Losing the volume loses the peer table only; the key
is re-seeded from Bitwarden and clients keep their IDs.

## Puppet-free node management

```sh
mise run //talos:apply-node dragon-q6a      # config only (diff + confirm)
mise run //talos:diff                       # what would change
mise run //talos:nodes                      # status
mise run //talos:etcd-snapshot              # snapshot to .private/etcd/
mise run //talos:kubeconfig                 # regenerate admin kubeconfig
```

### Dragon Q6A rules

- **Never** `mise run //talos:upgrade` or `talosctl upgrade` on this node. It
  runs a custom kernel/DTB; the stock installer writes a UKI with someone
  else's device tree. Update the OS by flashing a new image (or an ESP-only
  update), never through the installer path.
- `schematic_id` in `cluster.toml` is a **sentinel**, not a factory schematic.
- The boot entries carry `module_blacklist=efi_pstore`. Keep it: the initramfs
  ships Sidero-built modules whose BTF refers to Sidero's kernel, and Cilium's
  CO-RE relocation fails on the first module exposing BTF
  (`efi_pstore`), leaving the node Ready-less. Source of truth:
  `config/esp/entries/*.conf` in the porting repo.
- Do not use `talosctl reset` casually: it wiped the SD's boot region once and
  left the board unbootable. Prefer reflashing, or `--system-labels-to-wipe`.

### Orange Pi 5

Boots the custom `192.168.1.217:5005/siderolabs/orangepi-5-rknn-installer:v1.15.0`
image (Talos v1.15.0 / kernel 7.3.10, vendor `rknpu` DTB and extension; see
`template/config/talos/node/orangepi-5/`). The image tag is the Talos version
so `topf upgrade` recognises it. It is still a normal UKI boot and upgrades
with `talosctl upgrade` / `topf upgrade`; only `dragon-q6a` is special.

- `template/config/talos/node/orangepi-5/00-installer-image.yaml` — custom
  installer image.
- `template/config/talos/node/orangepi-5/10-lan-registry.yaml` — HTTP LAN
  registry mirror used to pull the installer.
- `kernel_modules = ["rknpu"]` in `cluster.toml` — loads the vendor NPU
  driver; the extension is baked into the installer initramfs.
- A failed upgrade before 2026-12-31 was caused by an x86_64 overlay installer
  embedded in the installer image; build with an arm64 imager (the
  `talos-orangepi-5-rknn` build now does).

`talosctl get systemdisk` tells you which medium it boots from — it must say
`nvme0n1`; if it says `mmcblk0`, follow the copy procedure in
[bootstrap.md](bootstrap.md#orange-pi-5--factory-image).

Do not apply the hoisted kubelet image bump ahead of the control plane: a
`topf apply` with the repo's Kubernetes v1.38.0 setting would change the
worker kubelet while the cluster still runs v1.37.1. Upgrade Kubernetes first
(`mise run //talos:upgrade-k8s`) as usual.

## Adds and changes

### Add a node

1. Flash/boot Talos v1.15.0 in maintenance mode.
2. Add `[[nodes]]` to `cluster.toml` (name, address, controller flag, disk,
   MAC, `schematic_id`).
3. `mise run configure`, commit, push.
4. `talosctl apply-config --insecure --nodes <ip> --file talos/rendered/<name>.yaml`.
   For controllers, `talosctl bootstrap` only on the first one.

### Add an application

Follow [AGENTS.md](../AGENTS.md): look it up on <https://kubesearch.dev>, put
it in the template (not in the rendered tree), use `ExternalSecret` for
secrets, attach public routes to both gateways.

### Git → cluster: the push webhook

Flux does not wait for its poll interval: GitHub posts every push to the
`flux-webhook` Receiver, so a `git push` reconciles within seconds.

```sh
kubectl -n flux-system get receiver flux-webhook -o jsonpath='{.status.webhookPath}'
```

- URL: `https://flux-webhook.${domain}` + that path.
- Secret: `flux-webhook-token.txt` (gitignored) — the same value is stored in
  the GitHub hook; rotating it means updating both.
- Reachability: the route is on **both** gateways, and DNS is the
  `*.oort.eu.org` record, so it works from GitHub and from the LAN.
- Re-create it on a new repository or fork:

    ```sh
    gh api repos/<owner>/<repo>/hooks -X POST \
      -f name=web -F active=true -f events[]=push \
      -f "config[url]=https://flux-webhook.<domain><path>" \
      -f "config[content_type]=json" \
      -f "config[secret]=$(cat flux-webhook-token.txt)" \
      -f "config[insecure_ssl]=0"
    ```

- Verify: `gh api repos/<owner>/<repo>/hooks` then ping it, or check the
  receiver's deliveries (`200 OK`). A `400` from GitHub's redelivery means the
  signature is wrong — the secret does not match.

### Change the cluster config

`cluster.toml` → `mise run configure` → run the tests → commit → push. Flux
applies Kubernetes changes; **Talos** changes additionally need
`mise run //talos:apply-node <node>`.

## Verification

```sh
kubectl get nodes
kubectl get ks -A --no-headers | awk '$4!="True"'
kubectl get hr -A --no-headers | awk '$4!="True"'
kubectl get certificates -A
flux get sources git -A

# public path (bypassing LAN split DNS)
curl -s -o /dev/null -w '%{http_code}\n' \
  --resolve echo.oort.eu.org:443:31.77.169.193 https://echo.oort.eu.org/
# LAN path
curl -s -o /dev/null -w '%{http_code}\n' https://echo.oort.eu.org/
```

Both should return `200` (`echo` is the canary app). A route-less host returns
Envoy's `404`; an unadvertised SNI gets a TLS error instead.

## Current state and open items

As built (2026-12-11):

- `dragon-q6a` boots from its NVMe and runs the control plane.
- `orangepi-5` is joined and Ready and **boots from its NVMe**
  (`SystemDisk: nvme0n1`), with EPHEMERAL 42.9 GiB at `/var` and an 82 GiB data
  volume at `/var/mnt/data`. Its SSD has logged media errors — see the warning
  below before trusting it with data.

### After reflashing a node: expect a wedged containerd

A freshly flashed node has an empty EPHEMERAL, so every image is pulled again.
On `orangepi-5` this repeatedly stalled: pods sat in `Init:0/5` for 10+ minutes,
`talosctl image ls` showed no images, stale replicas hung in `Terminating` and
`Error`, and deleting pods did not help. A **reboot fixed it immediately** —
Cilium pulled and started within ~90 s. If a node is NotReady with pods stuck
before their init containers run, reboot it instead of debugging the pull.

Do not add a proxy to the machine config for this: it was tried and the pull
only completed after the reboot, so it was the wedge, not the network.

### How the OPi was moved to NVMe (and a drive-health warning)

The board's factory image boots as rockchip **U-Boot → GRUB**, with
`A/vmlinuz` on the BOOT partition, not a UKI.

The first attempt copied the SD's boot region onto the NVMe and hash-verified
it, but the board then came up in **U-Boot's network stack only** (DHCP lease,
no TCP ports, black HDMI) and never reached Talos. The copy had carried the
SD's _expanded_ GPT — six partitions sized for the 63 GB card, with the backup
header in a place the board would not use.

The fix was to write the **true factory image** (`metal-arm64.raw.xz` from the
image factory, 2.2 GB, GPT of EFI 100 MiB / BIOS 1 MiB / BOOT 2000 MiB /
META 1 MiB) whole to `/dev/nvme0n1` from a privileged container, with the
sha256 verified afterwards. On the next boot Talos came up in maintenance with
`SystemDisk: nvme0n1`, and applying the worker config created EPHEMERAL
(40 GiB cap) and the 82 GiB data volume.

**Hardware note (updated after the second flash).** The drive's first install
logged `frozen state error detected` and `I/O Error (sct 0x3 / sc 0x71)`, and one
warm reboot lost it entirely (`error -ENODEV: probe failed`). After the user
cleaned the SSD's contacts, a full reflash wrote at **310 MB/s** (previously
22 MB/s), the 2.2 GB read-back matched, and **zero** NVMe errors were logged.
That looked like a contact problem.

**Resolved: the drive overheats.** The owner identified overheating as the
cause, not bad contacts and not failing NAND; powering the board off for a
couple of minutes clears it. Treat the EPHEMERAL disk as a thermally
constrained part: under sustained I/O it can drop out and take the node down
with it, which is what happened after the Immich stack went in (containerd's
`/var` started returning `input/output error`, the node went `NotReady` with
`container runtime is down`). A few minutes powered off is the recovery; a
heatsink or airflow would be the actual fix.

**Warning, for the record:** Under the install it logged
`nvme nvme0: frozen state error detected, reset controller` and
`nvme0n1: I/O Cmd(0x2) ... I/O Error (sct 0x3 / sc 0x71)` — media/data
integrity errors, unrecovered reads — and XFS shut EPHEMERAL down until the
next boot. After one warm reboot the drive did not probe at all
(`error -ENODEV: probe failed`) and the board fell back to maintenance with no
system disk; a **cold** power cycle brought it back. It is usable today, but
treat it as suspect: it is the system disk, and `sct 0x3` means bad media.
Replace the SSD (any M.2 2230/2242) or run the board from SD again if it
recurs.

If the SD route is ever needed again: keep the card in as the system disk and
add `/var/local-path` as the node's `local-path` path in the `nodePathMap`
(`/var/mnt/data` does not exist there).

## Tidy up, and resetting the cluster

### Should you run `mise run //template:tidy`?

**Not yet.** The task archives `template/` and **removes `cluster.toml`**:
after it runs nothing is rendered again and the repo becomes hand-maintained
YAML. That is the right end state for a cluster you no longer regenerate — but
this repo still adds apps and add-ons through `cluster.toml`.

Before running it:

- enable every add-on you will ever want (`template/addons/*`), because the
  template renders nothing afterwards;
- accept that `mise run configure` and the render tests stop being meaningful;
- accept that a later add-on has to be copied into `kubernetes/` by hand.

What it buys: less clutter, and no duplicate-registry warnings from Renovate.
It is recoverable from Git history, but only by restoring `template/` and
`cluster.toml` and re-rendering.

### Reset a single node

```sh
mise run //talos:reset-node orangepi-5      # graceful: cordon, drain, leave etcd
```

`topf reset --system-labels-to-wipe STATE,EPHEMERAL --reboot=true` wipes
**STATE and EPHEMERAL** from the install disk and reboots into maintenance
mode; the image, kernel and `/var/mnt/data` (user volumes) survive. Then
re-apply the node's config:

```sh
talosctl apply-config --insecure --nodes 192.168.1.102 --file talos/rendered/orangepi-5.yaml
```

To wipe application data as well, add `u-data`:
`talosctl reset --system-labels-to-wipe STATE,EPHEMERAL,u-data`.

### Reset the whole cluster

```sh
mise run //talos:reset      # graceful=false: every node to maintenance mode
```

Then rebuild:

```sh
talosctl apply-config --insecure --nodes 192.168.1.101 --file talos/rendered/dragon-q6a.yaml
talosctl bootstrap --nodes 192.168.1.101
talosctl kubeconfig ./kubeconfig --force --nodes 192.168.1.101
mise run //bootstrap:apps   # Cilium, CoreDNS, cert-manager, Flux
```

Flux then reconciles everything from Git. Note:

- **`age.key` must still exist**, or no sops-encrypted file (including
  `talos/secrets.sops.yaml`, i.e. the cluster PKI and etcd identity) can be read.
- Reusing the same PKI keeps certificates and node identities valid; a fresh
  PKI needs `mise run //bootstrap:talos-secret` and new certificates.
- **Do not run `mise run //bootstrap:talos` for the Q6A** — it drives the
  installer, which that board cannot use (see [bootstrap.md](bootstrap.md)).
  Apply its config directly and bootstrap etcd by hand.
- Resetting the only control-plane node destroys cluster state; what is in Git
  comes back, pod-local data and `local-path` volumes do not.
- `nfs` / `nfs-fast` volumes live on the NAS and survive any node reset.

## Keeping secrets out of Git

The repository is **public**, so anything committed is published immediately.

What is protected and how:

| Layer                | Covers                                                                                                                                                                                                                 |
| -------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `.gitignore`         | `cluster.toml`, `kubeconfig*`, `talos/rendered/`, `.private/`, `flux-webhook-token.txt`                                                                                                                                |
| sops + `age.key`     | every `*.sops.yaml`; `check-sops` rejects one that has metadata but no encrypted values                                                                                                                                |
| `check-secrets` hook | any staged file outside sops: age/PEM private keys, `tt_inv_2_*` invites, Bitwarden machine tokens, long values assigned to `password`/`token`/`secret`/`api_key`, and the sensitive paths above even when force-added |
| GitHub               | secret scanning and push protection are enabled on the repository                                                                                                                                                      |
| Bitwarden            | application secrets never exist as files; pods get them through `ExternalSecret`                                                                                                                                       |

Rules that follow from this:

- A new secret goes to Bitwarden, not into a value in Git (`add-secret` skill).
- Only the machine-account access token, the PKI bundle and the Flux instance
  secret are sops-encrypted in Git — and `age.key` is **never** in Git.
- If `check-secrets` fires on a false positive, make the value look like a
  placeholder (`${VAR}`, `<value>`) rather than weakening the pattern.

What the public repo _does_ disclose: internal addresses, MAC addresses, the
VPS address, the domain and the tunnel design. That is normal for a public
home-ops repo and none of it is a credential — but do not add anything that
would let a reader authenticate.

## Backups

| What                        | Where                                             | Why                                                          |
| --------------------------- | ------------------------------------------------- | ------------------------------------------------------------ |
| `age.key`                   | your password manager / offline copy              | without it no sops file can be decrypted                     |
| `talos/secrets.sops.yaml`   | in Git (encrypted)                                | cluster PKI; a reflash is recoverable with it                |
| `cluster.toml`              | not in Git — keep a copy                          | the whole cluster definition                                 |
| VPS `towonel-data`          | `/var/lib/docker/volumes/towonel-data/_data`      | hub keys; losing `invite_hash.key` invalidates invites       |
| edge-nl `towonel-edge-data` | `/var/lib/docker/volumes/towonel-edge-data/_data` | that edge's iroh identity; regenerated on first boot if lost |
| etcd                        | `mise run //talos:etcd-snapshot`                  | cluster state                                                |

`/var/mnt/data` (PersistentVolumes) is **not** backed up.

## Troubleshooting

| Symptom                                                                         | Likely cause                                                                                                                   | Check / fix                                                                                                                                                               |
| ------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Pods stuck `ContainerCreating`, node Ready-less                                 | Cilium datapath not loaded                                                                                                     | `kubectl -n kube-system logs ds/cilium --tail=200 \| grep -i btf`; check `/sys/kernel/btf` for module entries (Q6A: `efi_pstore`)                                         |
| Node `NotReady` after boot, no network                                          | bonding missing from kernel                                                                                                    | `talosctl get links`; kernel must have `CONFIG_BONDING=y`                                                                                                                 |
| After changing `kubernetes.api.addr`: every controller `401 Unauthorized`       | the API VIP is the service-account issuer, so all projected SA tokens became invalid                                           | restart kubelet on each node (`talosctl service kubelet restart`), which re-requests tokens; Cilium's stale routing clears with it                                        |
| `ExternalSecret` not synced                                                     | store/token/key name wrong                                                                                                     | `kubectl get clustersecretstore bitwarden -o yaml`; `kubectl describe externalsecret <n>`                                                                                 |
| TLS error through the tunnel                                                    | edge/route/policy problem                                                                                                      | `curl` the VPS IP with `--resolve`; check agent log for `hostname_not_owned`; `ClientTrafficPolicy` must be attached                                                      |
| `404` through the tunnel but `200` on LAN                                       | route missing on `envoy-towonel`                                                                                               | add the parentRef                                                                                                                                                         |
| Agent can't bootstrap (`dns error`)                                             | node resolver is AdGuard                                                                                                       | node DNS must be public resolvers                                                                                                                                         |
| `https://tunnel.…` NXDOMAIN on LAN                                              | rewrite missing in AdGuard                                                                                                     | add rewrite to the VPS IP                                                                                                                                                 |
| Cert not issuing                                                                | Cloudflare token scope / DNS-01, or throttled egress (see below)                                                               | `kubectl -n network describe certificate oort-eu.org-production`                                                                                                          |
| `u-data` not provisioned                                                        | EPHEMERAL took the disk                                                                                                        | `74-ephemeral-volume.yaml.j2` cap; wipe STATE/EPHEMERAL and re-apply                                                                                                      |
| Flux: `kustomizations … not found`                                              | cross-namespace `dependsOn`                                                                                                    | add `namespace:`                                                                                                                                                          |
| Pod errors with `Stale file handle` on an NFS PVC (e.g. ML `/cache` model load) | the node's NFS mount went stale. Exports now use real paths, not shfs; the trigger was disk spin-down / NFS restart on the NAS | delete the pod (a container restart keeps the stale mount; a recreated pod gets a fresh one); reboot the node only if that fails. Disable array disk spin-down on the NAS |

### Throttled uplink and the LAN proxy

Direct internet egress from this network is throttled to a few hundred B/s.
Cloudflare API reads then stall: cert-manager's DNS-01 renewal timed out for
days until the 160h wildcard (`oort-eu.org-production`) expired on 2026-12-31
(taking `photos.oort.eu.org` down), and `external-dns` crash-looped on the same
read timeout. Both HelmReleases therefore route outbound HTTPS through
`http://192.168.1.234:7897` (cert-manager `https_proxy`/`http_proxy`, external-dns
`HTTPS_PROXY`), with `NO_PROXY` keeping `10.42.0.0/16`, `10.43.0.0/16`, `.svc`
and `.cluster.local` direct. If their Cloudflare calls time out again, first
check the pod's proxy env and whether the proxy itself is up.

A failed issuance backs off for an hour. To force a fresh order after fixing
egress, delete the Certificate and reconcile the kustomization:

```sh
kubectl -n network delete certificate oort-eu.org-production
flux reconcile kustomization envoy-gateway -n network
```

Useful one-liners:

```sh
# what is the agent doing?
kubectl -n network logs -l app.kubernetes.io/name=towonel-agent --tail=20

# hub side
ssh edge-spb 'sudo journalctl -u towonel-hub -n 50 -o cat'

# which disk did the node boot?
talosctl get systemdisk --nodes 192.168.1.102

# is the module BTF trap back?
talosctl get extensions --nodes 192.168.1.101
```

## Known limitations

- Single control-plane node: etcd has no quorum redundancy. The Q6A is a
  single point of failure until two more controllers join.
- Two nodes only; the plan is two more Q6A-class boards.
- The Q6A cannot be upgraded through Talos; every kernel/Talos change means a
  new image and a reflash of its NVMe.
- No backup for application data, no WAF in front of tunnelled hostnames.
- Application data is not backed up: `local-path` volumes live on one node's
  NVMe and the NFS share is a single NAS with no snapshot/backup job.
- `orangepi-5`'s NVMe has logged media/data-integrity errors
  (`sct 0x3 / sc 0x71`) and once failed to probe until a cold power cycle. It is
  the node's system disk, so treat it as a hardware risk.
- `local-path` is node-local: a pod that needs its volume must stay on the
  node that provisioned it (no rescheduling guarantee). Use `nfs` for anything
  that must follow a pod or be shared.
- `cluster.toml` is not in Git (template default); the repo alone cannot
  reproduce the cluster without it.
