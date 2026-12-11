---
name: add-secret
description: Use when an application needs a credential — adding a Bitwarden Secrets Manager key, an ExternalSecret, or debugging a secret that does not sync
---

# Add a secret

The cluster reads secrets from **Bitwarden Secrets Manager** through External
Secrets Operator. Only one secret stays in Git (the machine-account token,
sops-encrypted).

## Step 1 — create the key in Bitwarden

- Project: the one named in `cluster.toml` under `[addons.external-secrets]`.
- Key name: SCREAMING_SNAKE_CASE, **unique in the project**, e.g.
  `GRAFANA_ADMIN_PASSWORD`.
- Use the real value the upstream app expects; if an API needs several fields,
  use several keys (`FOO_API_TOKEN`, `FOO_ORG_ID`) — do not invent a JSON blob.

Existing keys: `CLOUDFLARE_API_TOKEN`, `TOWONEL_INVITE_TOKEN`, and the
`IMMICH_*` set under `docs/ops.md#immich`.

From a shell, with a machine-account token. `bws` (the Bitwarden Secrets
Manager CLI) is a mise tool, so run it through `mise exec` — a bare `bws` is
not on `PATH`:

```sh
export BWS_ACCESS_TOKEN=<token>
mise exec -- bws secret create <KEY> '<value>' <project-id>
mise exec -- bws secret list <project-id>          # verify
```

The token in `cluster.toml` (`[addons.external-secrets].access_token`) is the
same machine account the cluster uses, so it can create and read keys.

## Step 2 — reference it from the app

`app/externalsecret.yaml.j2`, next to the HelmRelease:

```yaml
---
apiVersion: external-secrets.io/v1
kind: ExternalSecret
metadata:
    name: <app>
spec:
    refreshInterval: 1h
    secretStoreRef:
        kind: ClusterSecretStore
        name: bitwarden
    target:
        name: <app>-secret
    data:
        - secretKey: <ENV_VAR>
          remoteRef:
              key: <BITWARDEN_KEY>
```

Add the file to `app/kustomization.yaml.j2` (`resources:`).

Consume it as an env var:

```yaml
env:
    <ENV_VAR>:
        valueFrom:
            secretKeyRef:
                name: <app>-secret
                key: <ENV_VAR>
```

and add `annotations: reloader.stakater.com/auto: "true"` on the controller so
the workload restarts when the value changes.

## Step 3 — verify

```sh
mise run configure && uv run --locked pytest template/scripts/ -q
git add -A && mise exec -- git commit -m "feat(<app>): add <app> secret"
git push
kubectl -n <ns> get externalsecret <app>
kubectl -n <ns> describe externalsecret <app>     # shows the sync error if any
```

Force an immediate sync instead of waiting for `refreshInterval`:

```sh
kubectl -n <ns> annotate externalsecret <app> force-sync=$(date +%s) --overwrite
```

## Rules and mistakes

- **Never `dataFrom.find`** — it returns every secret in the organization.
- **Never commit a plain Secret.** The only sops-encrypted secret in the repo
  is `kubernetes/apps/external-secrets/bitwarden-store/app/access-token.sops.yaml`.
- **Key names must be unique in the project**; a duplicate fails the sync.
- **Guessing field names** is the usual cause of an empty env var — ask, or
  read the key list.
- A new key is picked up on the next `refreshInterval` (1h) or the annotation
  above; restarting the pod alone does not refresh it.
- If every ExternalSecret fails, check the store first:
  `kubectl get clustersecretstore bitwarden -o yaml` — `Ready=True` with
  `store validated` means Bitwarden and the SDK server are healthy.
