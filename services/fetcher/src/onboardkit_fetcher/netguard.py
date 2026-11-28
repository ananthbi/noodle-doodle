"""SSRF guard: URL validation, address classification, resolve-then-pin.

Every hop (initial URL and each redirect) is validated, resolved once, and connected to by IP, so a
DNS answer cannot change between the check and the connection (DNS rebinding). If *any* resolved
address is non-public the hop is blocked.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

Resolver = Callable[[str, int], Awaitable[list[str]]]
IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address

MAX_URL_LENGTH = 2048
_METADATA = frozenset(
    ipaddress.ip_address(a)
    for a in (
        "169.254.169.254",  # AWS/GCP/Azure/OCI IMDS
        "169.254.170.2",  # AWS ECS task metadata
        "100.100.100.200",  # Alibaba Cloud
        "fd00:ec2::254",  # AWS IMDS IPv6
    )
)
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa", ".lan")
_BLOCKED_HOSTS = frozenset({"localhost", "metadata", "metadata.google.internal"})
# Non-dotted-quad numeric hosts (2130706433, 0x7f000001, 0177.0.0.1) that resolvers treat as IPs.
_NUMERIC_HOST = re.compile(r"^(0x[0-9a-f]+|[0-9]+)(\.(0x[0-9a-f]+|[0-9]+)){0,3}$")


class BlockedError(Exception):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class Target:
    scheme: str
    host: str
    port: int
    path: str  # path + query, never empty

    def url(self) -> str:
        default = (self.scheme == "http" and self.port == 80) or (
            self.scheme == "https" and self.port == 443
        )
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{self.scheme}://{host}{'' if default else f':{self.port}'}{self.path}"

    def host_header(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        default = self.port == (443 if self.scheme == "https" else 80)
        return host if default else f"{host}:{self.port}"


def blocked_ip_reason(ip: IPAddress) -> str | None:
    """Why `ip` must not be fetched, or None if it is a public unicast address."""
    if isinstance(ip, ipaddress.IPv6Address):
        # Embedded IPv4 forms: report the embedded address's reason when it is bad. Mapped, 6to4 and
        # Teredo addresses are blocked outright (no legitimate merchant site needs them); NAT64 is
        # allowed for public IPv4 so DNS64 networks keep working.
        if ip.ipv4_mapped is not None:
            return blocked_ip_reason(ip.ipv4_mapped) or "ipv4_mapped_address"
        if ip in _NAT64:
            return blocked_ip_reason(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
        if ip.sixtofour is not None:
            return blocked_ip_reason(ip.sixtofour) or "tunnel_address"
        if ip.teredo is not None:
            return "tunnel_address"
    if ip in _METADATA:
        return "metadata_address"
    if ip.is_loopback:
        return "loopback_address"
    if ip.is_link_local:
        return "link_local_address"
    if ip.is_unspecified:
        return "unspecified_address"
    if ip.is_multicast:
        return "multicast_address"
    if ip.is_private:
        return "private_address"
    if ip.is_reserved or not ip.is_global:
        return "reserved_address"
    return None


def parse_target(url: str, allowed_ports: frozenset[int]) -> Target:
    """Validate the URL syntactically and statically (no DNS). Raises `BlockedError`."""
    if len(url) > MAX_URL_LENGTH or any(c in url for c in "\r\n\t\x00 "):
        raise BlockedError("invalid_url")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise BlockedError("invalid_url") from exc
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise BlockedError("scheme_not_allowed")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise BlockedError("userinfo_not_allowed")
    host = (parts.hostname or "").rstrip(".")
    if not host:
        raise BlockedError("invalid_url")
    try:
        host = host.encode("idna").decode("ascii").lower()
    except UnicodeError as exc:
        raise BlockedError("invalid_url") from exc
    port = port if port is not None else (443 if scheme == "https" else 80)
    if port not in allowed_ports:
        raise BlockedError("port_not_allowed")
    try:
        literal: IPAddress | None = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        reason = blocked_ip_reason(literal)
        if reason:
            raise BlockedError(reason)
    elif _NUMERIC_HOST.match(host):
        raise BlockedError("ambiguous_ip_literal")
    elif host in _BLOCKED_HOSTS or host.endswith(_BLOCKED_SUFFIXES) or "." not in host:
        raise BlockedError("blocked_host")
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    return Target(scheme=scheme, host=host, port=port, path=path)


async def system_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


async def resolve_and_pin(target: Target, resolver: Resolver) -> str:
    """Resolve once; block if any answer is non-public; return the IP to connect to."""
    try:
        literal: IPAddress | None = ipaddress.ip_address(target.host)
    except ValueError:
        literal = None
    if literal is not None:
        return str(literal)
    try:
        answers = await resolver(target.host, target.port)
    except (OSError, UnicodeError) as exc:
        raise BlockedError("dns_failure") from exc
    if not answers:
        raise BlockedError("dns_failure")
    ips: list[IPAddress] = []
    for answer in answers:
        try:
            ip = ipaddress.ip_address(answer.split("%", 1)[0])
        except ValueError as exc:
            raise BlockedError("dns_failure") from exc
        reason = blocked_ip_reason(ip)
        if reason:
            raise BlockedError(reason)
        ips.append(ip)
    return str(ips[0])
