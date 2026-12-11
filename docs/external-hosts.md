# Exposing hosts that are not in the cluster

Some services live on the LAN and are managed elsewhere — Home Assistant on its
own box is the motivating case. They can still be published through Towonel,
next to the Talos apps, with **no change to the VPS, the invite, DNS or the
certificate**.

## Why it is cheap here

Three things already cover any `*.oort.eu.org` name:

| Piece       | Why it already works                                                                                  |
| ----------- | ----------------------------------------------------------------------------------------------------- |
| Tunnel SNI  | the invite grants `*.oort.eu.org` (one label), so `ha.oort.eu.org` is served without touching the hub |
| Certificate | the Let's Encrypt cert has SAN `*.oort.eu.org` + `oort.eu.org`                                        |
| DNS         | the wildcard `A *.oort.eu.org` already points at the VPS                                              |

The tunnel is only a byte pipe: the agent forwards raw TCP into
`envoy-towonel`, so **whatever Envoy can reach is publishable** — including an
IP outside the cluster.

## Two ways to point Envoy at a LAN host

### Service + EndpointSlice (works today — use this)

A selectorless Service plus a hand-written EndpointSlice gives Envoy a backend
whose address is any LAN IP. No gateway setting to change.

```yaml
---
apiVersion: v1
kind: Service
metadata:
    name: homeassistant
    namespace: public
spec:
    ports:
        - name: http
          port: 8123
          targetPort: 8123
---
apiVersion: discovery.k8s.io/v1
kind: EndpointSlice
metadata:
    name: homeassistant
    namespace: public
    labels:
        kubernetes.io/service-name: homeassistant
addressType: IPv4
ports:
    - name: http
      port: 8123
      protocol: TCP
endpoints:
    - addresses: ["192.168.1.238"]
      conditions:
          ready: true
---
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
    name: homeassistant
    namespace: public
spec:
    parentRefs:
        - name: envoy-towonel
          namespace: network
          sectionName: https
        - name: envoy-external # LAN clients keep a direct path
          namespace: network
          sectionName: https
    hostnames: ["ha.oort.eu.org"]
    rules:
        - backendRefs:
              - name: homeassistant
                port: 8123
```

### `Backend` CRD (needs a gateway flag) — do not rely on it

`gateway.envoyproxy.io/v1alpha1 Backend` expresses the same thing in one
object, but this install ships it **disabled**:

```
ResolvedRefs: False  Reason: UnsupportedValue
Message: Failed to process route rule 0 backendRef 0:
         Backend is disabled in Envoy Gateway configuration.
```

Enabling it means setting `extensionAPIs.enableBackend: true` on the
`EnvoyGateway` resource (the add-on does not set it today), which changes the
control plane for one backend. The EndpointSlice route above avoids that.

## Verified

Proved against a throwaway HTTP server on a LAN host, using exactly the
manifests above:

| Check                                         | Result               |
| --------------------------------------------- | -------------------- |
| LAN gateway (`envoy-external`)                | `200`, expected body |
| Public tunnel (VPS → agent → `envoy-towonel`) | `200`, expected body |
| WebSocket upgrade (Home Assistant needs it)   | `200`                |

## Home Assistant specifics

- **Its web UI answers on port 80** on this host (`8123` is closed) and the API
  returns `401`, so authentication is on. Point `targetPort` at the real port.
- Home Assistant needs **WebSockets** (`/api/websocket`) — verified working
  through the tunnel.
- Give the host a **static DHCP lease**. The EndpointSlice holds a literal IP;
  if the lease changes, the route breaks with `503`.
- Home Assistant sees the connection from the Envoy pod, not the real client.
  To log real IPs, set in `configuration.yaml`:

    ```yaml
    http:
        use_x_forwarded_for: true
        trusted_proxies:
            - 10.42.0.0/16 # pod network, where Envoy connects from
    ```

    and set `external_url: https://ha.oort.eu.org`.

- Envoy does **not** send PROXY protocol to the backend (that is only the
  agent → `envoy-towonel` hop), so Home Assistant needs no proxy-protocol
  support.

## Security

A LAN service is usually trusting its network. Publishing it means the whole
internet can reach it, so treat this as a decision, not a checkbox:

- Keep Home Assistant's own auth, add **MFA**, and set
  `ip_ban_enabled: true` with a login attempt threshold.
- Never publish the SSH add-on (port 22 is open on that host).
- Optionally gate the route in Envoy with a `SecurityPolicy`
  (`gateway.envoyproxy.io/v1alpha1`, available here) using basic auth or OIDC,
  so a second credential is required before Home Assistant is even reached.
- Prefer publishing a specific app rather than the admin UI when possible.

## Alternatives worth knowing

- **Nabu Casa / Home Assistant Cloud**: no open port, no exposure, paid.
- **A second Towonel agent on the host**: only if that host runs containers;
  Home Assistant OS does not, and it would duplicate what one HTTPRoute does.

## Related

- [ops.md](ops.md) — tunnel architecture, DNS layers, gateways.
- `add-app` skill — conventions for anything actually deployed from this repo.
