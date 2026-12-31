"""Provider connections: a remembered address for new ones, and a check that finds slow or closing ones."""
import asyncio
import ctypes
import functools
import ssl
import struct
import sys
from urllib.request import getproxies

import httpcore
import httpx

# A remembered address answers within one round trip or not at all. After this, look the name up again.
KNOWN_ADDRESS_TIMEOUT_S = 1.0
LIMITS = httpx.Limits(max_keepalive_connections=10, keepalive_expiry=300)

# A new connection can send about 15 KB before it has to wait for a round trip. That limit (the congestion window)
# grows as data is acknowledged, and a lost packet shrinks it for the rest of the connection's life.
MIN_SEND_WINDOW = 64_000
_SIO_TCP_INFO = 0xD8000027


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


def send_window(response: httpx.Response) -> int | None:
    """Bytes Windows would send on this connection before waiting for an acknowledgement; None if unknown."""
    stream = response.extensions.get("network_stream")
    if stream is None or sys.platform != "win32":
        return None
    version, info, size = ctypes.c_ulong(0), ctypes.create_string_buffer(256), ctypes.c_ulong()
    try:
        sock = stream.get_extra_info("socket")
        if sock is None:
            return None
        failed = ctypes.WinDLL("ws2_32").WSAIoctl(
            ctypes.c_size_t(sock.fileno()), ctypes.c_ulong(_SIO_TCP_INFO), ctypes.byref(version),
            ctypes.sizeof(version), info, ctypes.sizeof(info), ctypes.byref(size), None, None)
    except Exception:  # only a hint: a closed or unusual socket must not fail a finished dictation
        return None
    # TCP_INFO_v0: State, Mss, ConnectionTimeMs, TimestampsEnabled, RttUs, MinRttUs, BytesInFlight, Cwnd
    return None if failed or size.value < 40 else struct.unpack_from("<IIQB3xIIII", info)[7]


def is_closing(response: httpx.Response) -> bool:
    return response.headers.get("connection", "").lower() == "close"


def is_worn(response: httpx.Response) -> bool:
    """True if the next dictation should not use this connection."""
    window = send_window(response)
    return is_closing(response) or (window is not None and window < MIN_SEND_WINDOW)
