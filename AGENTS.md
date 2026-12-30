# AGENTS.md

GitOps for a home Kubernetes cluster: Talos Linux on arm64 SBCs, Flux, and
configuration rendered from `cluster.toml`.

## Start here

1. `README.md` — the upstream cluster-template guide.
2. `docs/ops.md` — day-2 operations for **this** cluster: addresses, DNS,
   tunnel, secrets, storage, runbooks, troubleshooting.
3. `docs/bootstrap.md` — how it was built, with the traps that cost time.
4. `docs/external-hosts.md` — publishing a LAN service this repo does not
   manage (Home Assistant).
5. `cluster.toml` is the single source of truth. Never hand-edit rendered
   files under `bootstrap/`, `kubernetes/` or `talos/all|control-plane`.
6. Render and validate after any change:

    ```sh
    mise run configure
    uv run --locked pytest template/scripts/ -q
    ```

    Both must pass before you commit. The pre-commit hooks (ruff, oxfmt,
    shellcheck, sops, mise lock) run too; run them via `mise exec -- git commit`
    so their tools are on PATH.

## Skills

Step-by-step procedures live in `.agents/skills/` (harness-agnostic
`SKILL.md` files). Load the matching one before doing the work:

| Skill               | Use when                                                  |
| ------------------- | --------------------------------------------------------- |
| `add-app`           | deploying a new application                               |
| `create-addon`      | a feature that needs its own namespace/CRDs/global pieces |
| `add-secret`        | an app needs a credential from Bitwarden                  |
| `expose-public-app` | making an app reachable from the internet                 |
| `add-node`          | joining another board                                     |
| `update-q6a-image`  | any OS change on `dragon-q6a`                             |

## Adding an application

- Look up how other clusters deploy it first — `add-app` step 2, using the
  kubesearch.dev helper. Never invent an image tag, port or env var.
- Put the app under `kubernetes/apps/<namespace>/<app>/` **in the template**
  (`template/config/kubernetes/apps/...` or a new add-on under
  `template/addons/`), with `ks.yaml.j2`, `app/kustomization.yaml.j2`,
  `app/helmrelease.yaml.j2`.
- Public hostnames: `parentRefs` to **both** `envoy-towonel` (public tunnel)
  and `envoy-external` (LAN). New apps under `*.oort.eu.org` need no tunnel or
  DNS change. LAN-only: `envoy-internal`.
- Secrets come from Bitwarden Secrets Manager as an `ExternalSecret` using
  `ClusterSecretStore/bitwarden`, with individual `data:` entries. Never
  `dataFrom.find`, never commit a plain Secret.

## Hard rules

- **Never run `mise run //talos:upgrade` or `talosctl upgrade` on
  `dragon-q6a`.** It runs a custom kernel/DTB; a stock installer writes a UKI
  with someone else's device tree. Update it by writing a new image or
  replacing the ESP boot payload.
- The Q6A's `schematic_id` in `cluster.toml` is a sentinel, not a factory
  schematic. Do not "fix" it.
- The Q6A's boot entries must keep `module_blacklist=efi_pstore`. Without it
  the initramfs module BTF (built against Sidero's kernel) breaks Cilium's
  CO-RE relocation and the node never becomes Ready.
- `age.key`, `cluster.toml`, `deploy.key`, `kubeconfig` and
  `flux-webhook-token.txt` are gitignored and hold secrets. Keep `age.key`
  backed up: every sops-encrypted file depends on it.
- Cloudflare is DNS-only. Records for tunnelled hostnames must stay
  unproxied; Cloudflare proxying breaks Towonel's SNI passthrough.
- Nodes resolve DNS with public resolvers, **not** AdGuard: AdGuard forwards
  all of `oort.eu.org` to k8s-gateway, which NXDOMAINs names without routes
  (`tunnel.oort.eu.org`), breaking the tunnel agent.
- `EPHEMERAL` stays capped (`provisioning.maxSize: 40GiB`); without it the
  data `UserVolumeConfig` has no space on the same NVMe.
- Cross-namespace Flux `dependsOn` must name the namespace, or Flux reports
  `kustomizations ... not found` and the chain stalls.
- Storage: `local-path` is the default class and must stay pointed at
  `/var/mnt/data/local-path` (Talos' `/opt/local-path-provisioner` is RAM).
  `nfs-fast` (Unraid SSD share `/mnt/user/fast-share`) and `nfs` (array share
  `/mnt/user/k8s`) `Retain` data on delete because the NAS is the only copy;
  use them for volumes that must survive a node.
- Never `dd` to a disk that has mounted filesystems. Do not `talosctl reset` a
  disk-image boot medium; it wipes the boot region. See `docs/bootstrap.md`.
