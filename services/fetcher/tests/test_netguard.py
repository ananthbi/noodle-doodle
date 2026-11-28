"""SSRF guard: one test per blocked class (brief V-2)."""

from __future__ import annotations

import ipaddress

import pytest
from hypothesis import given
from hypothesis import strategies as st

from onboardkit_fetcher.netguard import (
    BlockedError,
    blocked_ip_reason,
    parse_target,
    resolve_and_pin,
)

PORTS = frozenset({80, 443})


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("ftp://example.com/", "scheme_not_allowed"),
        ("file:///etc/passwd", "scheme_not_allowed"),
        ("gopher://example.com/", "scheme_not_allowed"),
        ("javascript:alert(1)", "scheme_not_allowed"),
        ("http://user:pw@example.com/", "userinfo_not_allowed"),
        ("http://example.com@127.0.0.1/", "userinfo_not_allowed"),
        ("http://example.com:22/", "port_not_allowed"),
        ("http://example.com:8080/", "port_not_allowed"),
        ("http://example.com:99999/", "invalid_url"),
        ("http:///nohost", "invalid_url"),
        ("http://exa mple.com/", "invalid_url"),
        ("http://example.com/\r\nHost: evil", "invalid_url"),
        ("http://" + "a" * 2050 + ".com/", "invalid_url"),
        # loopback
        ("http://127.0.0.1/", "loopback_address"),
        ("http://127.1.2.3/", "loopback_address"),
        ("http://[::1]/", "loopback_address"),
        ("http://[::ffff:127.0.0.1]/", "loopback_address"),  # IPv4-mapped IPv6
        ("http://[64:ff9b::7f00:1]/", "loopback_address"),  # NAT64-embedded
        ("http://[2002:7f00:1::]/", "loopback_address"),  # 6to4-embedded
        # private
        ("http://10.0.0.5/", "private_address"),
        ("http://172.16.0.1/", "private_address"),
        ("http://192.168.1.1/", "private_address"),
        ("http://[fd00::1]/", "private_address"),  # IPv6 ULA
        ("http://[fc00::1]/", "private_address"),
        # link-local and cloud metadata
        ("http://169.254.1.1/", "link_local_address"),
        ("http://[fe80::1]/", "link_local_address"),
        ("http://169.254.169.254/latest/meta-data/", "metadata_address"),
        ("http://169.254.170.2/v2/credentials", "metadata_address"),
        ("http://[fd00:ec2::254]/", "metadata_address"),
        ("http://100.100.100.200/", "metadata_address"),
        ("http://[::ffff:169.254.169.254]/", "metadata_address"),
        # other non-public
        ("http://0.0.0.0/", "unspecified_address"),
        ("http://[::]/", "unspecified_address"),
        ("http://224.0.0.1/", "multicast_address"),
        ("http://100.64.0.1/", "reserved_address"),  # CGNAT
        ("http://240.0.0.1/", "private_address"),  # 240/4 is in the IANA "private" table
        ("http://[2001:0::1]/", "tunnel_address"),  # Teredo
        ("http://[2002:808:808::]/", "tunnel_address"),  # 6to4 even when embedding a public IP
        ("http://[::ffff:8.8.8.8]/", "ipv4_mapped_address"),
        # numeric tricks that resolvers may interpret as IPs
        ("http://2130706433/", "ambiguous_ip_literal"),
        ("http://0x7f000001/", "ambiguous_ip_literal"),
        ("http://0177.0.0.1/", "ambiguous_ip_literal"),
        ("http://127.1/", "ambiguous_ip_literal"),
        # internal names
        ("http://localhost/", "blocked_host"),
        ("http://LOCALHOST./", "blocked_host"),
        ("http://api.localhost/", "blocked_host"),
        ("http://metadata.google.internal/", "blocked_host"),
        ("http://vault/", "blocked_host"),  # single-label compose service name
        ("http://printer.local/", "blocked_host"),
    ],
)
def test_parse_target_blocks(url: str, reason: str) -> None:
    with pytest.raises(BlockedError) as exc:
        parse_target(url, PORTS)
    assert exc.value.reason == reason


def test_parse_target_accepts_public() -> None:
    t = parse_target("HTTPS://Example.COM./a/b?q=1#frag", PORTS)
    assert (t.scheme, t.host, t.port, t.path) == ("https", "example.com", 443, "/a/b?q=1")
    assert t.url() == "https://example.com/a/b?q=1"
    assert parse_target("http://8.8.8.8", PORTS).path == "/"
    assert parse_target("http://[64:ff9b::808:808]/", PORTS).host == "64:ff9b::808:808"  # NAT64
    idn = parse_target("http://bücher.example/", PORTS)
    assert idn.host == "xn--bcher-kva.example"


def test_target_ipv6_url_and_host_header() -> None:
    t = parse_target("http://[2606:4700::1111]/x", PORTS)
    assert t.url() == "http://[2606:4700::1111]/x"
    assert t.host_header() == "[2606:4700::1111]"


async def _resolver_for(*answers: str):  # type: ignore[no-untyped-def]
    async def resolve(host: str, port: int) -> list[str]:
        return list(answers)

    return resolve


@pytest.mark.parametrize(
    ("answers", "reason"),
    [
        (["10.1.2.3"], "private_address"),
        (["93.184.215.14", "127.0.0.1"], "loopback_address"),  # any bad answer blocks
        (["169.254.169.254"], "metadata_address"),
        (["fd12::1"], "private_address"),
        ([], "dns_failure"),
        (["not-an-ip"], "dns_failure"),
    ],
)
async def test_resolve_blocks_non_public_answers(answers: list[str], reason: str) -> None:
    target = parse_target("https://rebind.example/", PORTS)
    with pytest.raises(BlockedError) as exc:
        await resolve_and_pin(target, await _resolver_for(*answers))
    assert exc.value.reason == reason


async def test_resolve_failure_and_pin() -> None:
    async def failing(host: str, port: int) -> list[str]:
        raise OSError("nxdomain")

    target = parse_target("https://shop.example/", PORTS)
    with pytest.raises(BlockedError, match="dns_failure"):
        await resolve_and_pin(target, failing)
    assert await resolve_and_pin(target, await _resolver_for("93.184.215.14")) == "93.184.215.14"
    literal = parse_target("http://93.184.215.14/", PORTS)
    assert await resolve_and_pin(literal, failing) == "93.184.215.14"  # no DNS for literals


@given(st.ip_addresses())
def test_blocked_ip_reason_never_allows_non_global(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> None:
    reason = blocked_ip_reason(ip)
    if reason is None:
        assert ip.is_global
        assert not ip.is_private
        assert not ip.is_loopback
        assert not ip.is_link_local
