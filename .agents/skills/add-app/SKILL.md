---
name: add-app
description: Use when deploying a new application into the cluster — a Flux Kustomization plus HelmRelease under an existing namespace, "add X to the cluster", or moving an app between namespaces
---

# Add an application

This repo renders everything from `cluster.toml`. You edit the **template**,
then render; you never hand-edit `kubernetes/`.

## Step 1 — gather details

Ask for anything not given:

1. **App name** and **namespace**. Existing namespaces: `ls template/config/kubernetes/apps/`.
   A new namespace needs a directory with `namespace.yaml.j2` +
   `kustomization.yaml.j2` (see `template/config/kubernetes/apps/o11y/`), and
   `template/config/kubernetes/apps/<ns>/` must then be listed where Flux
   syncs — new namespaces are picked up automatically from
   `kubernetes/apps/`, so nothing else to wire.
2. **Image** repository and **tag**. Never invent a tag: check the upstream
   release. Keep the `# renovate: datasource=docker depName=…` comment above it
   so Renovate tracks it.
3. **Port**, and whether it gets a **route**: public (`envoy-towonel` +
   `envoy-external`) or LAN-only (`envoy-internal`).
4. **Persistence**: does it store state? **There is no StorageClass in this
   cluster yet** (`kubectl get sc` is empty), so a PVC has no provisioner.
   `/var/mnt/data` exists on each node but nothing claims it. Adding a
   provisioner (e.g. `local-path-provisioner` with
   `paths: ["/var/mnt/data/local-path"]` and the namespace labelled
   `pod-security.kubernetes.io/enforce=privileged`) is its own change — do it
   first, then reference the class here.
5. **Secrets**: Bitwarden key names (see the `add-secret` skill).
6. **Dependencies**: other Flux Kustomizations it needs (cross-namespace
   `dependsOn` requires `namespace:`).

## Step 2 — files

Reference implementations in this repo:

| Look at                                         | Shows                                          |
| ----------------------------------------------- | ---------------------------------------------- |
| `template/config/kubernetes/apps/default/echo/` | minimal app + route on both gateways           |
| `template/addons/towonel/…/towonel-agent/`      | ExternalSecret, probes, replicas by node count |
| `template/addons/k8s-gateway/`                  | app rendered only when its add-on is on        |

Layout under `template/config/kubernetes/apps/<ns>/<app>/`:

```
ks.yaml.j2
app/
├── kustomization.yaml.j2
├── helmrelease.yaml.j2
└── externalsecret.yaml.j2     # only if secrets
```

### `ks.yaml.j2`

```yaml
---
apiVersion: kustomize.toolkit.fluxcd.io/v1
kind: Kustomization
metadata:
    name: <app>
spec:
    interval: 1h
    patches: []
    path: ./kubernetes/apps/<ns>/<app>/app
    postBuild:
        substituteFrom:
            - name: cluster-secrets
              kind: Secret
    prune: true
    sourceRef:
        kind: ExternalArtifact
        name: <app>
    targetNamespace: <ns>
```

Add `dependsOn` only when it is real, and always with the namespace:

```yaml
dependsOn:
    - name: bitwarden-store
      namespace: external-secrets
```

Add `healthChecks` only when another Kustomization depends on this one and you
want a real readiness gate (see `cert-manager/ks.yaml.j2`).

### `app/helmrelease.yaml.j2`

Use the app-template chart like the rest of the repo
(`oci://ghcr.io/bjw-s-labs/helm/app-template`). Include:

- `replicas: #{ 2 if nodes | length > 1 else 1 }#` for stateless apps;
- `annotations: reloader.stakater.com/auto: "true"` when it consumes a Secret;
- probes, `securityContext` (non-root, read-only root, drop ALL), and resources;
- `route:` with `parentRefs` for **both** gateways when it is public:

```yaml
route:
    app:
        hostnames:
            - "{{ .Release.Name }}.${SECRET_DOMAIN}"
        parentRefs:
            - name: envoy-towonel
              namespace: network
              sectionName: https
            - name: envoy-external
              namespace: network
              sectionName: https
```

LAN-only apps use `envoy-internal` alone.

### Register it

Add the app to the namespace's `kustomization.yaml.j2` `resources:` list, e.g.

```yaml
- ./<app>/ks.yaml
```

(Add-on-provided apps are listed automatically through `addon_apps` — do not
add those by hand.)

## Step 3 — verify and commit

```sh
mise run configure        # renders, kubeconform, talosctl validate
uv run --locked pytest template/scripts/ -q
git add -A && mise exec -- git commit -m "feat(<app>): add <app>"
git push
```

Then let Flux apply it:

```sh
kubectl get ks -A | grep <app>
kubectl -n <ns> get hr <app>
kubectl -n <ns> get pods
```

## Common mistakes

- **Editing `kubernetes/` instead of `template/`** — the next `configure` overwrites it.
- **A route only on `envoy-towonel`** — LAN clients resolve `*.oort.eu.org` to
  the LAN gateway and get 404. Attach both.
- **`dependsOn` without `namespace:`** — Flux reports
  `kustomizations.kustomize.toolkit.fluxcd.io "<name>" not found` and the chain stalls.
- **Inventing an image tag** — a hallucinated tag deploys nothing.
- **Plain Secret in Git** — use an `ExternalSecret` (`add-secret` skill).
- **A CRD-backed resource for an app Flux installs before the CRD exists** —
  add `dependsOn` on the Kustomization that owns the CRD.
