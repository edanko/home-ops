# AGENTS.md

GitOps for a home Kubernetes cluster: Talos Linux on arm64 SBCs, Flux, and
configuration rendered from `cluster.toml`.

## Start here

1. Read `README.md` (the upstream cluster-template guide) and `docs/ops.md`
   (what is specific to this cluster).
2. `cluster.toml` is the single source of truth. Never hand-edit rendered
   files under `bootstrap/`, `kubernetes/` or `talos/all|control-plane`.
3. Render and validate after any change:

    ```sh
    mise run configure
    uv run --locked pytest template/scripts/ -q
    ```

    Both must pass before you commit.

## Adding an application

- Look up how other clusters deploy it before writing manifests:
  <https://kubesearch.dev> (Flux HelmReleases across public home-ops repos).
- Put the app under `kubernetes/apps/<namespace>/<app>/` **in the template**
  (`template/config/kubernetes/apps/...` or a new add-on under
  `template/addons/`), with `ks.yaml.j2`, `app/kustomization.yaml.j2`,
  `app/helmrelease.yaml.j2`.
- Public hostnames: `parentRefs` to `envoy-towonel` in `network`. New apps
  under `*.oort.eu.org` need no tunnel change. LAN-only: `envoy-internal`.
- Secrets come from Bitwarden Secrets Manager as an `ExternalSecret` using
  `ClusterSecretStore/bitwarden`. Never commit a plain Secret.

## Hard rules

- **Never run `mise run //talos:upgrade` or `talosctl upgrade` on
  `dragon-q6a`.** It runs a custom Talos build; a stock installer writes the
  wrong DTB and aborts on its firmware. Update it with an ESP-only update as
  described in its porting repo.
- The Q6A's `schematic_id` in `cluster.toml` is a sentinel, not a factory
  schematic. Do not "fix" it.
- `age.key`, `cluster.toml`, `deploy.key`, `kubeconfig` and
  `flux-webhook-token.txt` are gitignored and hold secrets. Keep `age.key`
  backed up: every sops-encrypted file depends on it.
- Cloudflare is DNS-only. Records for tunnelled hostnames must stay
  unproxied; Cloudflare proxying breaks Towonel's SNI passthrough.
