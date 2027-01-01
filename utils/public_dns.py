# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Shared public DNS checks for clients that pin the validated answers."""
from __future__ import annotations

import asyncio
import ipaddress
import os
import re
import socket
import threading
from concurrent.futures import Future, ThreadPoolExecutor

Address = ipaddress.IPv4Address | ipaddress.IPv6Address
_LOCAL_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")
# Proxy TUN Fake-IP ranges (Clash / Mihomo / Surge / sing-box): RFC 2544
# benchmarking space (198.18.0.0/15) for IPv4, and fc00::/18 for dual-stack
# IPv6 Fake-IP when paired with a 198.18.0.0/15 IPv4 answer. Literal URLs in
# these ranges are still refused by both callers; only DNS answers for
# a non-local domain name may connect through a Fake-IPv4 address.
_FAKE_IP_V4 = ipaddress.IPv4Network("198.18.0.0/15")
_FAKE_IP_V6_NETWORKS = (
    ipaddress.IPv6Network("fc00::/18"),
    ipaddress.IPv6Network("fdfe:dcba:9876::/64"),
)
# Independent IANA-reserved domains probed only when a target hostname resolves
# into 198.18.0.0/15: a transparent proxy's Fake-IP DNS synthesizes 198.18.x.x
# for these too, whereas an attacker's DNS record on a non-Fake-IP network cannot.
_FAKE_IP_PROBE_HOSTS = ("example.com.", "example.org.")
_FAKE_IP_PROBE_TIMEOUT_SECONDS = 2.0
_PROBE_LIMIT = 2
_PROBE_POOL = ThreadPoolExecutor(max_workers=_PROBE_LIMIT, thread_name_prefix="fake-ip-dns")
_PROBE_LOCK = threading.Lock()
_PROBES: dict[str, tuple[Future, set[tuple[asyncio.AbstractEventLoop, asyncio.Event]]]] = {}


def is_public_address(address: Address) -> bool:
    """Return whether ``address`` is routable on the public internet."""
    if isinstance(address, ipaddress.IPv6Address):
        mapped = address.ipv4_mapped
        if mapped is not None:
            return is_public_address(mapped)
        if address.sixtofour is not None:
            return is_public_address(address.sixtofour)
        if address.teredo is not None:
            return False
    return bool(
        address.is_global
        and not address.is_multicast
        and not address.is_reserved
        and not address.is_loopback
        and not address.is_link_local
        and not address.is_private
        and not address.is_unspecified
    )


def is_fake_ip_v4(address: Address) -> bool:
    """Return whether ``address`` lies in the RFC 2544 range used by transparent proxy Fake-IP DNS."""
    if isinstance(address, ipaddress.IPv6Address):
        mapped = address.ipv4_mapped
        return mapped is not None and mapped in _FAKE_IP_V4
    return address in _FAKE_IP_V4


def _is_fake_ip_v6(address: Address) -> bool:
    return (
        isinstance(address, ipaddress.IPv6Address)
        and address.ipv4_mapped is None
        and any(address in network for network in _FAKE_IP_V6_NETWORKS)
    )


def _finish_probe(host: str) -> None:
    # Only native completion releases capacity. Never cache completed DNS answers.
    with _PROBE_LOCK:
        _, waiters = _PROBES.pop(host)
        pending = tuple(waiters)
    for loop, ready in pending:
        try:
            loop.call_soon_threadsafe(ready.set)
        except RuntimeError:  # A caller's loop has already closed.
            continue


async def _probe_dns(host: str) -> list:
    """Share a native lookup across loops, but give each caller its own deadline."""
    ready = asyncio.Event()
    waiter = (asyncio.get_running_loop(), ready)
    with _PROBE_LOCK:
        current = _PROBES.get(host)
        if current is None:
            if len(_PROBES) >= _PROBE_LIMIT:
                return []
            try:
                lookup = _PROBE_POOL.submit(socket.getaddrinfo, host, 443, type=socket.SOCK_STREAM)
            except RuntimeError:  # Executor shutdown.
                return []
            waiters = set()
            _PROBES[host] = (lookup, waiters)
        else:
            lookup, waiters = current
        waiters.add(waiter)
    if current is None:
        # add_done_callback can run synchronously; register outside the lock.
        lookup.add_done_callback(lambda _: _finish_probe(host))
    try:
        async with asyncio.timeout(_FAKE_IP_PROBE_TIMEOUT_SECONDS):
            await ready.wait()
        return lookup.result()  # Signalled only after completion.
    finally:
        # A stalled native call must not retain cancelled or timed-out callers.
        with _PROBE_LOCK:
            waiters.discard(waiter)


async def _is_fake_ip_dns_active(target_host: str, *, allow_web_override: bool) -> bool:
    """Confirm that the host's DNS resolver is actively synthesizing proxy Fake-IPs.

    Without this check, an attacker-controlled domain on a network that routes
    198.18.0.0/15 directly (RFC 2544 benchmarking/internal services) could point
    ``web_fetch`` at internal services. When a transparent TUN Fake-IP resolver
    is active, independent public reference domains also resolve into 198.18.0.0/15.
    """
    override = os.environ.get("NEKO_WEB_FETCH_ALLOW_FAKE_IP", "").strip().lower()
    if allow_web_override and override in ("1", "true", "yes"):
        return True
    if override in ("0", "false", "no"):
        return False
    lowered = target_host.lower().rstrip(".")
    for probe in _FAKE_IP_PROBE_HOSTS:
        if probe.rstrip(".") == lowered:
            continue
        try:
            infos = await _probe_dns(probe)
        except (OSError, asyncio.TimeoutError):
            continue
        saw_fake_v4 = False
        saw_private = False
        for info in infos:
            try:
                parsed = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
            except ValueError:
                continue
            if is_fake_ip_v4(parsed):
                saw_fake_v4 = True
            elif not is_public_address(parsed) and not _is_fake_ip_v6(parsed):
                saw_private = True
        if saw_fake_v4 and not saw_private:
            return True
    return False


def is_public_hostname(host: str) -> bool:
    """Exclude local names and numeric forms accepted by legacy IPv4 resolvers."""
    lowered = host.lower().rstrip(".")
    return ("." in lowered and not lowered.endswith(_LOCAL_SUFFIXES) and ":" not in lowered
            and not re.fullmatch(r"(?:0x[0-9a-f]+|[0-9]+)(?:[.](?:0x[0-9a-f]+|[0-9]+))*", lowered))


async def public_dns_addresses(host: str, addresses: list[Address], *, allow_web_override: bool = False) -> list[Address]:
    """Check the whole answer set; return public addresses or verified proxy IPv4s only."""
    fake = [ip for ip in addresses if is_fake_ip_v4(ip)]
    public = []
    for ip in addresses:
        if is_public_address(ip):
            public.append(ip)
        elif is_fake_ip_v4(ip):
            continue
        elif fake and _is_fake_ip_v6(ip):
            # Dual-stack proxy answers may include a ULA; never connect to it.
            continue
        else:
            raise ValueError(str(ip))
    if fake:
        if not is_public_hostname(host) or not await _is_fake_ip_dns_active(host, allow_web_override=allow_web_override):
            raise ValueError(str(fake[0]))
    if public:
        return public
    return [ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped else ip
            for ip in fake]
