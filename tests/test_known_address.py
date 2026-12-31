"""Remembered addresses: used first, dropped when they stop working, and never a cause of a repeated send."""
import asyncio
import ssl

import httpcore
import httpx
import pytest

from proxy import connections
from proxy.backends import NativeBackend
from proxy.connections import KnownAddressBackend, Transport, make_transport

_HANDLE = httpx.AsyncHTTPTransport.handle_async_request


@pytest.fixture(autouse=True)
def real_transport_on_a_fake_network(monkeypatch, isolated_defaults):
    """conftest blocks this method to keep tests offline. Here every connection goes to Network below."""
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", _HANDLE)


class Stream(httpcore.AsyncNetworkStream):
    def __init__(self, address, bad_tls=False):
        self.address, self.bad_tls, self.written = address, bad_tls, b""

    async def read(self, max_bytes, timeout=None):
        return b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"

    async def write(self, buffer, timeout=None):
        self.written += buffer

    async def aclose(self):
        pass

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        assert server_hostname == "stt.example"  # verified by name even when connecting by address
        if self.bad_tls:
            raise httpcore.ConnectError(ssl.SSLCertVerificationError("wrong host"))
        return self

    def get_extra_info(self, info):
        return (self.address, 443) if info == "server_addr" else None


class Network(httpcore.AsyncNetworkBackend):
    """Resolves stt.example to `current`. Addresses in `dead` time out; those in `foreign` fail TLS."""

    def __init__(self, current="192.0.2.1", dead=(), foreign=()):
        self.current, self.dead, self.foreign, self.calls, self.streams = current, dead, foreign, [], []

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        self.calls.append(host)
        address = self.current if host == "stt.example" else host
        if address in self.dead:
            raise httpcore.ConnectTimeout()
        self.streams.append(Stream(address, address in self.foreign))
        return self.streams[-1]


def post(network, known=None, times=1):
    async def run():
        backend = KnownAddressBackend(network)
        if known:
            backend.known["stt.example"] = known
        for _ in range(times):
            async with httpx.AsyncClient(transport=Transport(backend)) as client:
                assert (await client.post("https://stt.example/", files={"a": b"Zyntrabox"})).status_code == 200
        return backend
    return asyncio.run(run())


def test_second_connection_skips_the_lookup():
    network = Network()
    post(network, times=2)
    assert network.calls == ["stt.example", "192.0.2.1"]


@pytest.mark.parametrize("problem", ["dead", "foreign"])
def test_moved_address_is_looked_up_again_and_sent_once(problem):
    network = Network(**{problem: ("192.0.2.9",)})
    backend = post(network, known="192.0.2.9")
    assert network.calls == ["192.0.2.9", "stt.example"]
    assert backend.known["stt.example"] == "192.0.2.1"
    assert sum(b"Zyntrabox" in s.written for s in network.streams) == 1


def test_failure_after_a_fresh_lookup_is_not_repeated():
    network = Network(foreign=("192.0.2.1",))
    with pytest.raises(httpx.ConnectError):
        post(network)
    assert network.calls == ["stt.example"]


def test_failure_after_sending_is_not_repeated(monkeypatch):
    async def broken_read(self, max_bytes, timeout=None):
        raise httpcore.ReadError("Zyntrabox")

    monkeypatch.setattr(Stream, "read", broken_read)
    network = Network()
    with pytest.raises(httpx.ReadError):
        post(network, known="192.0.2.1")
    assert network.calls == ["192.0.2.1"]


def test_system_proxy_keeps_the_httpx_default(monkeypatch):
    monkeypatch.setattr(connections, "getproxies", lambda: {"https": "http://192.0.2.5:3128"})
    assert make_transport(KnownAddressBackend()) is None


def test_prepare_looks_up_the_active_native_host(cfg, monkeypatch):
    async def lookup(host, port):
        return "192.0.2.7"

    monkeypatch.setattr(connections, "resolve", lookup)

    async def run(backend):
        await backend.prepare()
        await backend.aclose()
        return backend.network.known

    cfg["routes"]["assembly"]["backend"] = "native"
    assert asyncio.run(run(NativeBackend(cfg, {"assemblyai": "k"}))) == {"sync.eu.assemblyai.com": "192.0.2.7"}
    assert asyncio.run(run(NativeBackend(cfg, {}))) == {}


def test_send_window_check_never_raises():
    class ClosedStream:
        def get_extra_info(self, name):
            raise RuntimeError("Zyntrabox")

    assert connections.send_window(httpx.Response(200, extensions={"network_stream": ClosedStream()})) is None
