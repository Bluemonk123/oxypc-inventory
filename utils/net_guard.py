"""Outbound-request guard (Data Security Checklist A5 — SSRF, 2026-11-29).

Before the server calls a URL that an admin typed in (webhook targets,
competitor websites), check that the host is not an internal address:
localhost, 10.x, 172.16-31.x, 192.168.x, 169.254.x (cloud metadata), or any
other private / loopback / link-local / reserved range — for IPv4 and IPv6.
Every address the host name resolves to is checked, so a public-looking name
pointing inside is refused too.

A deliberate internal target (e.g. another OxyPC app on the LAN) can be
allowed by host name or IP in env OXYPC_OUTBOUND_ALLOW (comma-separated).
"""
import asyncio
import ipaddress
import os
import socket
from urllib.parse import urlsplit


class BlockedURL(ValueError):
    """The URL points at an internal / disallowed address."""


def _allow_list() -> set:
    return {h.strip().lower() for h in os.environ.get("OXYPC_OUTBOUND_ALLOW", "").split(",") if h.strip()}


def _is_internal(ip: str) -> bool:
    a = ipaddress.ip_address(ip)
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
    return (a.is_private or a.is_loopback or a.is_link_local or a.is_reserved
            or a.is_multicast or a.is_unspecified)


def _resolve(host: str) -> list:
    try:
        ipaddress.ip_address(host)
        return [host]
    except ValueError:
        pass
    return sorted({info[4][0] for info in socket.getaddrinfo(host, None)})


async def check_url(url: str) -> None:
    """Raise BlockedURL unless `url` is http(s) to a public host (or allowed)."""
    parts = urlsplit(url or "")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise BlockedURL(f"Only http(s) URLs are allowed: {url!r}")
    host = parts.hostname.lower()
    allow = _allow_list()
    if host in allow:
        return
    try:
        ips = await asyncio.get_running_loop().run_in_executor(None, _resolve, host)
    except socket.gaierror:
        raise BlockedURL(f"Host not found: {host}")
    for ip in ips:
        if ip in allow:
            continue
        if _is_internal(ip):
            raise BlockedURL(f"Internal address not allowed: {host} → {ip} "
                             f"(add it to OXYPC_OUTBOUND_ALLOW if this is intended)")


async def httpx_request_hook(request) -> None:
    """httpx event hook: checks every request, redirects included."""
    await check_url(str(request.url))
