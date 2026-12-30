"""Provider connections: remembers the last working address, so a new connection does not wait for DNS."""
import asyncio
import functools
import ssl
from urllib.request import getproxies

import httpcore
import httpx

# A remembered address answers within one round trip or not at all. After this, look the name up again.
KNOWN_ADDRESS_TIMEOUT_S = 1.0
LIMITS = httpx.Limits(max_keepalive_connections=10, keepalive_expiry=300)


@functools.lru_cache(maxsize=1)
def ssl_context() -> ssl.SSLContext:
    """Shared by every client: loading the CA bundle takes about 40 ms."""
    return httpx.create_ssl_context()


async def resolve(host: str, port: int) -> str:
    return (await asyncio.get_running_loop().getaddrinfo(host, port, type=1))[0][4][0]


class KnownAddressBackend(httpcore.AsyncNetworkBackend):
    """Connects to the address that worked last time and falls back to a normal lookup when it does not.

    TLS still verifies the certificate against the host name, so an address that moved to another
    owner is rejected. Transport then repeats the connection with a fresh lookup.
    """

    def __init__(self, inner: httpcore.AsyncNetworkBackend | None = None):
        self.inner = inner or httpcore.AnyIOBackend()
        self.known: dict[str, str] = {}
        self._reused: set[str] = set()  # hosts whose latest connection used a remembered address

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        address = self.known.get(host)
        if address:
            quick = KNOWN_ADDRESS_TIMEOUT_S if timeout is None else min(timeout, KNOWN_ADDRESS_TIMEOUT_S)
            try:
                stream = await self.inner.connect_tcp(address, port, quick, local_address, socket_options)
                self._reused.add(host)
                return stream
            except (httpcore.ConnectError, httpcore.ConnectTimeout):
                self.known.pop(host, None)
        self._reused.discard(host)
        stream = await self.inner.connect_tcp(host, port, timeout, local_address, socket_options)
        peer = stream.get_extra_info("server_addr")
        if peer:
            self.known[host] = peer[0]
        return stream

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        return await self.inner.connect_unix_socket(path, timeout, socket_options)

    async def sleep(self, seconds):
        await self.inner.sleep(seconds)

    async def prepare(self, host: str, port: int) -> None:
        """Look the address up ahead of the first connection. Sends nothing to the provider."""
        if host not in self.known:
            try:
                self.known[host] = await resolve(host, port)
            except OSError:
                pass  # no network yet: the first connection looks it up

    def forget_reused(self, host: str) -> bool:
        """Drop the address if the latest connection to host reused it. True if a retry would look it up again."""
        if host not in self._reused:
            return False
        self._reused.discard(host)
        self.known.pop(host, None)
        return True


class Transport(httpx.AsyncHTTPTransport):
    def __init__(self, network: KnownAddressBackend):
        super().__init__(verify=ssl_context(), limits=LIMITS)
        self.network = network
        self._pool._network_backend = network  # httpx has no public option for this

    async def handle_async_request(self, request):
        try:
            return await super().handle_async_request(request)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            # Raised only before any part of the request is sent, so repeating it cannot bill twice.
            if not self.network.forget_reused(request.url.host):
                raise
            return await super().handle_async_request(request)


def make_transport(network: KnownAddressBackend) -> httpx.AsyncBaseTransport | None:
    """None behind a system proxy: httpx then applies the proxy settings, and the proxy does the lookup."""
    return None if {"http", "https", "all"} & getproxies().keys() else Transport(network)
