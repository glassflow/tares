"""The rule for an address the cell is asked to call (TR-842).

One rule for every caller that sends a request to an address someone typed in: a webhook a project
key subscribes, and the connection test of an integration. The address may not point inside the
cell's network (loopback, private ranges, link-local such as cloud metadata). Setting
TARES_WEBHOOK_ALLOW_PRIVATE=1 allows it, for a cell whose services live on its own network.
"""
from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from urllib.parse import urlsplit

import httpx


class AddressRefused(ValueError):
    """`reason` is "unresolved" (the name did not resolve) or "internal" (it points inside)."""

    def __init__(self, host: str, reason: str):
        super().__init__(f"cannot resolve {host!r}" if reason == "unresolved"
                         else f"{host} is an internal address; use a public URL")
        self.host = host
        self.reason = reason


def allow_private() -> bool:
    return os.environ.get("TARES_WEBHOOK_ALLOW_PRIVATE", "").lower() in ("1", "true", "yes")


def valid_url(url: str) -> str:
    """The url trimmed. Raises ValueError unless it is an http or https address with a host."""
    url = (url or "").strip()
    u = urlsplit(url)
    if u.scheme not in ("http", "https") or not u.netloc:
        raise ValueError("the address must be an http or https URL")
    return url


async def refuse_internal(url: str) -> None:
    """Raise AddressRefused when `url`'s host does not resolve or any address it resolves to is
    internal. Returns at once when TARES_WEBHOOK_ALLOW_PRIVATE allows internal addresses."""
    if allow_private():
        return
    host = urlsplit(url).hostname or ""
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, host, None)
    except OSError:
        raise AddressRefused(host, "unresolved") from None
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
                or ip.is_multicast or ip.is_unspecified):
            raise AddressRefused(host, "internal")


# ── model providers ──────────────────────────────────────────────────────────
# A self-hosted cell may run its model on localhost or its own network (Ollama, vLLM), so a provider
# address is free by default. A deployment that hosts cells for other people sets
# TARES_PROVIDER_PUBLIC_ONLY=1: an address typed into the console must then be a public one. What the
# deployment itself sets in the environment is never checked.
def providers_public_only() -> bool:
    return os.environ.get("TARES_PROVIDER_PUBLIC_ONLY", "").lower() in ("1", "true", "yes")


def _public(ip) -> bool:
    ip = getattr(ip, "ipv4_mapped", None) or ip      # ::ffff:10.0.0.1 is 10.0.0.1
    # is_global is also false for the shared range 100.64.0.0/10, which is_private leaves out
    return ip.is_global and not (ip.is_multicast or ip.is_reserved)


def public_addresses(host: str) -> list[str]:
    """Every address `host` resolves to. Raises AddressRefused when it does not resolve, or when
    any of them is not public. Blocking (a name lookup): call it off the event loop."""
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise AddressRefused(host, "unresolved") from None
    found = list(dict.fromkeys(i[4][0].split("%")[0] for i in infos))
    if not found:
        raise AddressRefused(host, "unresolved")
    if not all(_public(ipaddress.ip_address(a)) for a in found):
        raise AddressRefused(host, "internal")
    return found


def check_provider_url(url: str) -> None:
    """Refuse an internal provider address while it is being saved. A name that does not resolve
    is let through: the entry is saved and says so, and every call checks again."""
    host = urlsplit(url or "").hostname
    if not host or not providers_public_only():    # no host: the caller's own URL check says so
        return
    try:
        public_addresses(host)
    except AddressRefused as e:
        if e.reason == "internal":
            raise


class PublicTransport(httpx.AsyncBaseTransport):
    """Sends a request only to a public address, and to the very address that was checked: the name
    is looked up once, so it cannot answer differently for the check and for the connection. Every
    request goes through here, a followed redirect included."""

    def __init__(self, inner: httpx.AsyncBaseTransport | None = None):
        self._inner = inner or httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        addresses = await asyncio.to_thread(public_addresses, host)
        # the Host header already names the host; TLS must ask for it and check it too
        extensions = {**request.extensions, "sni_hostname": host}
        for i, address in enumerate(addresses):
            try:
                return await self._inner.handle_async_request(httpx.Request(
                    request.method, request.url.copy_with(host=address), headers=request.headers,
                    stream=request.stream, extensions=extensions))
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if i == len(addresses) - 1:
                    raise
        raise AssertionError("unreachable")

    async def aclose(self) -> None:
        await self._inner.aclose()


def client_options(public_only: bool) -> dict:
    """The extra arguments for an httpx.AsyncClient that calls a model provider."""
    return {"transport": PublicTransport()} if public_only else {}
