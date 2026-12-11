---
name: expose-public-app
description: Use when making an application reachable from the internet — a new public hostname through the Towonel tunnel, a deeper subdomain, or another domain
---

# Expose an application publicly

Public traffic arrives through the **Towonel** tunnel; there is no cloudflared
and no port forward. Architecture and DNS layers:
[`docs/ops.md`](../../../docs/ops.md).

## The short path: an app under `*.oort.eu.org`

Nothing outside the app changes. The wildcard is already:

- granted on the hub invite,
- advertised by the agent (`oort.eu.org`, `*.oort.eu.org`, `external.oort.eu.org`),
- published in DNS as a grey-cloud CNAME,
- covered by the `oort-eu.org-production` certificate.

So only step 1 is needed.

### 1. Route the app on both gateways

In the app's HelmRelease `route.parentRefs`:

```yaml
parentRefs:
    - name: envoy-towonel # public, PROXY protocol v2
      namespace: network
      sectionName: https
    - name: envoy-external # LAN clients
      namespace: network
      sectionName: https
```

`envoy-towonel` is ClusterIP-only and accepts PROXY v2 (the agent sends real
client IPs). `envoy-external` is the LAN-facing LoadBalancer. A route on only
one of them half-works: 404 on the other path.

### 2. Verify both paths

```sh
# LAN (AdGuard resolves *.oort.eu.org to the LAN gateway)
curl -s -o /dev/null -w '%{http_code}\n' https://<app>.oort.eu.org/

# public, bypassing LAN split DNS
curl -s -o /dev/null -w '%{http_code}\n' \
  --resolve <app>.oort.eu.org:443:31.77.169.193 https://<app>.oort.eu.org/
```

Expect `200`. A TLS error means the edge did not match the SNI; `404` means
the route is missing on the gateway you hit.

## Deeper names or another domain

`*.oort.eu.org` covers exactly one label. `a.b.oort.eu.org` or `app.example.dev`
also needs:

1. `cluster.toml` → `[addons.towonel].hostnames` (extra patterns only; the
   apex, `*.` and `external.` are implicit), then `mise run configure`, commit,
   push.
2. The hub invite must grant the same pattern — the edge only serves what the
   invite allows, and a missing grant logs `hostname_not_owned` while the
   deployment looks healthy:

    ```sh
    ssh edge-spb sudo docker exec \
      -e TOWONEL_HUB_OPERATOR_API_KEY_PATH=/data/operator.key towonel \
      towonel invite add-hostnames --id <invite-id> --hostnames 'a.b.oort.eu.org'
    ```

    Keep `ansible/inventory/group_vars/vps.yaml` in sync with `cluster.toml`.

3. Restart the agent — it publishes its SNI list only at session start:

    ```sh
    kubectl -n network rollout restart deploy/towonel-agent
    ```

4. DNS: add the name to `[addons.towonel].hostnames` (the agent publishes a
   grey-cloud CNAME) or create it in Cloudflare yourself, **unproxied**.
5. For a new zone, the Cloudflare token also needs `Zone.DNS:Edit` on it.

## Hard rule: grey cloud only

Never enable Cloudflare proxying for a tunnelled hostname. The proxy
terminates TLS and connects to the origin with its own SNI, so Towonel's edge
never sees the tenant name. The tunnel breaks, and Cloudflare's WAF is not in
the path anyway.
