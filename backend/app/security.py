"""SSRF protection and crawl-target policy (US-37 / US-38).

Pipeline before any Playwright navigation:
    URL validation -> hostname validation -> DNS/IP validation
    -> private/metadata IP protection -> project domain policy -> allowed
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket
import time
from urllib.parse import urlsplit

from .config import settings
from .urlnorm import InvalidURL, normalize_url

BLOCKED_HOSTNAMES = {
    "localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback",
    "metadata.google.internal", "metadata", "instance-data", "instance-data.ec2.internal",
}
METADATA_IPS = {
    ipaddress.ip_address("169.254.169.254"),   # AWS / GCP / Azure / OpenStack
    ipaddress.ip_address("169.254.170.2"),     # AWS ECS task metadata
    ipaddress.ip_address("100.100.100.200"),   # Alibaba Cloud
    ipaddress.ip_address("fd00:ec2::254"),     # AWS IMDS IPv6
}
_DNS_CACHE: dict[str, tuple[float, list[str]]] = {}
_DNS_TTL_S = 60.0


class TargetBlocked(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def ip_is_forbidden(ip: ipaddress._BaseAddress) -> str | None:
    if ip in METADATA_IPS:
        return "METADATA_ENDPOINT"
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        return ip_is_forbidden(ip.ipv4_mapped)
    if ip.is_loopback:
        return "LOOPBACK"
    if ip.is_private or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
        return "PRIVATE_NETWORK"
    if isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.ip_network("100.64.0.0/10"):
        return "PRIVATE_NETWORK"  # carrier-grade NAT
    return None


def _allowed_ports() -> set[int]:
    return {int(p) for p in settings.allowed_ports.split(",") if p.strip().isdigit()}


def domain_allowed(host: str, allowed_domains: list[str] | None) -> bool:
    if not allowed_domains:
        return True
    host = host.lower().rstrip(".")
    for d in allowed_domains:
        d = d.lower().strip().lstrip("*.").rstrip(".")
        if d and (host == d or host.endswith("." + d)):
            return True
    return False


async def resolve(host: str) -> list[str]:
    now = time.monotonic()
    hit = _DNS_CACHE.get(host)
    if hit and now - hit[0] < _DNS_TTL_S:
        return hit[1]
    loop = asyncio.get_running_loop()
    try:
        infos = await asyncio.wait_for(loop.getaddrinfo(host, None, type=socket.SOCK_STREAM), timeout=5)
    except (socket.gaierror, asyncio.TimeoutError) as exc:
        raise TargetBlocked("DNS_RESOLUTION_FAILED", f"Could not resolve {host}: {exc}") from None
    addrs = sorted({i[4][0] for i in infos})
    _DNS_CACHE[host] = (now, addrs)
    return addrs


def check_static(url: str, allowed_domains: list[str] | None = None, allow_private: bool | None = None) -> str:
    """Synchronous checks that need no DNS. Returns the normalized URL."""
    allow_private = settings.allow_private_targets if allow_private is None else allow_private
    try:
        norm = normalize_url(url)
    except InvalidURL as exc:
        raise TargetBlocked(f"INVALID_URL:{exc.reason}", str(exc)) from None
    parts = urlsplit(norm)
    host = (parts.hostname or "").lower()
    ports = _allowed_ports()
    if ports and (parts.port or (443 if parts.scheme == "https" else 80)) not in ports:
        raise TargetBlocked("PORT_NOT_ALLOWED", f"Port {parts.port} is not allowed")
    if not domain_allowed(host, allowed_domains):
        raise TargetBlocked("DOMAIN_NOT_ALLOWED", f"{host} is outside the project's allowed domains")
    if not allow_private:
        if host in BLOCKED_HOSTNAMES or host.endswith(".localhost") or host.endswith(".internal"):
            raise TargetBlocked("LOCALHOST", f"{host} is a local/internal hostname")
        try:
            ip = ipaddress.ip_address(host.strip("[]"))
        except ValueError:
            ip = None
        if ip is not None:
            reason = ip_is_forbidden(ip)
            if reason:
                raise TargetBlocked(reason, f"{host} is in a forbidden address range ({reason})")
    return norm


async def check_target(url: str, allowed_domains: list[str] | None = None, allow_private: bool | None = None) -> str:
    """Full SSRF check including DNS resolution of every A/AAAA record."""
    allow_private = settings.allow_private_targets if allow_private is None else allow_private
    norm = check_static(url, allowed_domains, allow_private)
    if allow_private:
        return norm
    host = (urlsplit(norm).hostname or "").strip("[]")
    try:
        ipaddress.ip_address(host)
        return norm  # literal IP already validated
    except ValueError:
        pass
    for addr in await resolve(host):
        reason = ip_is_forbidden(ipaddress.ip_address(addr.split("%")[0]))
        if reason:
            raise TargetBlocked(reason, f"{host} resolves to forbidden address {addr} ({reason})")
    return norm
