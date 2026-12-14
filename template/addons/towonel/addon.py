import json
from ipaddress import IPv4Address
from typing import Annotated, Self

from addons import Addon
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

# Towonel agent service entries and hub invite patterns: a hostname, or a
# wildcard for exactly one label. Deeper names need their own entry.
HOSTNAME_PATTERN = r"^(\*\.)?([a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"

# Raw TCP/UDP services carry no hostname: the edge listens on the port the
# agent declares and forwards the bytes unchanged. The name is the hub's
# idempotency key for the claim, so it must be stable and unique per protocol.
SERVICE_NAME_PATTERN = r"^[a-z0-9]+(-[a-z0-9]+)*$"

# host:port of the origin the agent dials. A DNS name or an address, so that
# an in-cluster Service and a LAN host are both expressible.
ORIGIN_PATTERN = r"^[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?:[0-9]{1,5}$"


def towonel_hostnames(extra: list[str], domain: str) -> list[str]:
    """Every SNI pattern the agent advertises: the domain, its first-level
    wildcard, the external gateway name, and any extra hostnames."""
    base = [domain, f"*.{domain}", f"external.{domain}"]
    return list(dict.fromkeys([*base, *extra]))


def towonel_services(hostnames: list[str]) -> str:
    """TOWONEL_AGENT_SERVICES as one JSON array. The edge matches the SNI of
    each hostname; the agent proxies to envoy-towonel with PROXY protocol v2
    so Envoy sees real client IPs."""
    return json.dumps(
        [
            {
                "hostname": hostname,
                "origin": "envoy-towonel.network.svc.cluster.local:443",
                "proxy_protocol": "v2",
            }
            for hostname in hostnames
        ],
        separators=(",", ":"),
    )


class RawService(BaseModel):
    """One raw TCP or UDP service: forward ``origin`` to ``listen_port`` on
    every edge. Unlike an HTTP service there is no hostname, so clients reach
    it at the edge's address and the port, not at a name in the certificate."""

    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(pattern=SERVICE_NAME_PATTERN)]
    origin: Annotated[str, StringConstraints(pattern=ORIGIN_PATTERN)]
    # The hub refuses privileged ports unless the operator opts in; keep the
    # template on the same side of that line instead of documenting a trap.
    listen_port: int = Field(ge=1024, le=65535)
    # The edge reaps a UDP session after 60 s idle by default. RustDesk's
    # heartbeat is shorter than that, but a quiet session is cheap to keep.
    idle_timeout_secs: int | None = Field(default=None, ge=1, le=3600)


def _raw(services: list[RawService], *, udp: bool) -> str:
    # Templates see the config after model_dump(), so a service may arrive as a
    # dict rather than a RawService.
    entries = []
    for service in services:
        values = service if isinstance(service, dict) else service.model_dump()
        entry = {key: values[key] for key in ("name", "origin", "listen_port")}
        if udp and values.get("idle_timeout_secs") is not None:
            entry["idle_timeout_secs"] = values["idle_timeout_secs"]
        entries.append(entry)
    return json.dumps(entries, separators=(",", ":"))


def towonel_tcp_services(services: list[RawService]) -> str:
    """TOWONEL_AGENT_TCP_SERVICES as one JSON array."""
    return _raw(services, udp=False)


def towonel_udp_services(services: list[RawService]) -> str:
    """TOWONEL_AGENT_UDP_SERVICES as one JSON array."""
    return _raw(services, udp=True)


class Towonel(Addon):
    requires = ("cloudflare", "external-secrets")
    functions = (towonel_hostnames, towonel_services, towonel_tcp_services, towonel_udp_services)

    # DNS name of the hub on the VPS; public records CNAME to it.
    hub_host: Annotated[str, StringConstraints(pattern=HOSTNAME_PATTERN)] = ""
    # Hub address. The apex carries MX/TXT (mail), so it gets an A record
    # instead of a CNAME, which RFC 1034 forbids next to those types. The rest
    # of the names stay CNAMEs to hub_host.
    hub_ip: IPv4Address | None = None
    # Hostname patterns the agent advertises and the hub must grant. Keep the
    # hub's invite allowlist (ansible/roles/towonel-hub) a superset of this.
    hostnames: list[Annotated[str, StringConstraints(pattern=HOSTNAME_PATTERN)]] = Field(default_factory=list)
    # Raw TCP/UDP services, forwarded to `origin` on the port the edge picks
    # up. Each port must also be published by the hub/edge container: see
    # towonel_tcp_ports / towonel_udp_ports in ansible/inventory/group_vars.
    tcp_services: list[RawService] = Field(default_factory=list)
    udp_services: list[RawService] = Field(default_factory=list)
    # renovate: datasource=docker depName=codeberg.org/towonel/towonel-agent
    agent_tag: str = "1.16.0"

    @field_validator("hostnames")
    @classmethod
    def no_duplicates(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("hostnames must be unique")
        return value

    @field_validator("tcp_services", "udp_services")
    @classmethod
    def unique_services(cls, value: list[RawService], info) -> list[RawService]:
        names = [service.name for service in value]
        ports = [service.listen_port for service in value]
        if len(set(names)) != len(names):
            raise ValueError(f"{info.field_name} names must be unique")
        if len(set(ports)) != len(ports):
            raise ValueError(f"{info.field_name} listen_port values must be unique")
        return value

    @model_validator(mode="after")
    def check(self) -> Self:
        if self.enabled and not self.hub_host:
            raise ValueError("hub_host is required when the add-on is enabled")
        # The apex and first-level wildcard are always advertised and granted,
        # so an app under *.<domain> needs no tunnel change.
        if self.idle_timeout_secs_on_tcp():
            raise ValueError("idle_timeout_secs applies to udp_services only")
        return self

    def idle_timeout_secs_on_tcp(self) -> bool:
        return any(service.idle_timeout_secs is not None for service in self.tcp_services)

    def check_config(self, config) -> None:
        if config.gateways.external is None:
            raise ValueError("towonel requires gateways.external")
