"""Destination policy. Addresses are checked again, and pinned, when a socket opens."""

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Sequence

import httpcore

from papyrus.core.interfaces import EngineFailure

Resolver = Callable[[str, int], Awaitable[Sequence[str]]]

# IPv6 ranges that can carry an embedded (possibly private) IPv4 destination.
_TUNNELS = tuple(ipaddress.ip_network(n) for n in ("64:ff9b::/96", "2002::/16", "2001::/32"))


async def system_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    try:
        found = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise EngineFailure("not_found") from None
    return [entry[4][0] for entry in found]


def _public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    if ip.version == 6:
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif any(ip in network for network in _TUNNELS):
            return False
    return ip.is_global and not ip.is_multicast


async def allowed_address(
    host: str, port: int, resolver: Resolver, private_origins: frozenset[str]
) -> str:
    """Return one vetted address. Any non-public answer rejects the whole host."""
    addresses = await resolver(host, port)
    if not addresses:
        raise EngineFailure("not_found")
    if f"{host}:{port}" not in private_origins and not all(map(_public, addresses)):
        raise EngineFailure("blocked")
    return addresses[0]


class PinnedBackend(httpcore.AsyncNetworkBackend):
    """Connect to the checked IP, so a second DNS answer cannot redirect the socket.

    TLS still verifies the original hostname.
    """

    def __init__(self, inner, resolver: Resolver, private_origins: frozenset[str]) -> None:
        self._inner = inner
        self._resolver = resolver
        self._private = private_origins

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):  # noqa: ASYNC109
        address = await allowed_address(host, port, self._resolver, self._private)
        return await self._inner.connect_tcp(address, port, timeout, local_address, socket_options)

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):  # noqa: ASYNC109
        raise EngineFailure("blocked")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)
