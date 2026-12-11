import json
from ipaddress import IPv4Address
from typing import Annotated, Self

from addons import Addon
from pydantic import Field, StringConstraints, field_validator, model_validator

# Towonel agent service entries and hub invite patterns: a hostname, or a
# wildcard for exactly one label. Deeper names need their own entry.
HOSTNAME_PATTERN = r"^(\*\.)?([a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"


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


class Towonel(Addon):
    requires = ("cloudflare", "external-secrets")
    functions = (towonel_hostnames, towonel_services)

    # DNS name of the hub on the VPS; public records CNAME to it.
    hub_host: Annotated[str, StringConstraints(pattern=HOSTNAME_PATTERN)] = ""
    # Hub address. The apex carries MX/TXT (mail), so it gets an A record
    # instead of a CNAME, which RFC 1034 forbids next to those types. The rest
    # of the names stay CNAMEs to hub_host.
    hub_ip: IPv4Address | None = None
    # Hostname patterns the agent advertises and the hub must grant. Keep the
    # hub's invite allowlist (ansible/roles/towonel-hub) a superset of this.
    hostnames: list[Annotated[str, StringConstraints(pattern=HOSTNAME_PATTERN)]] = Field(default_factory=list)
    # renovate: datasource=docker depName=codeberg.org/towonel/towonel-agent
    agent_tag: str = "1.16.0"

    @field_validator("hostnames")
    @classmethod
    def no_duplicates(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("hostnames must be unique")
        return value

    @model_validator(mode="after")
    def check(self) -> Self:
        if self.enabled and not self.hub_host:
            raise ValueError("hub_host is required when the add-on is enabled")
        # The apex and first-level wildcard are always advertised and granted,
        # so an app under *.<domain> needs no tunnel change.
        return self

    def check_config(self, config) -> None:
        if config.gateways.external is None:
            raise ValueError("towonel requires gateways.external")
