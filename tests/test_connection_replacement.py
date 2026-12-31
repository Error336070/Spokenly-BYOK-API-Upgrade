"""A slow, closing or lost AssemblyAI connection is replaced in the background, not during a dictation."""
import asyncio

import httpx
import pytest

from proxy import backends
from proxy.backends import WIDEN_REQUESTS, BackendError, NativeBackend


class Provider:
    """One mock transport per client, so a test can tell which connection a request used."""

    def __init__(self, warm=lambda r: httpx.Response(200), transcribe=lambda r: httpx.Response(200, json={"text": "Zyntrabox"})):
        self.warm, self.transcribe, self.requests = warm, transcribe, []

    async def __call__(self, request):
        self.requests.append(request)
        reply = (self.warm if request.url.path == "/v1/warm" else self.transcribe)(request)
        return await reply if asyncio.iscoroutine(reply) else reply

    def warmups(self, padded):
        return [r for r in self.requests if r.url.path == "/v1/warm" and ("x-padding" in r.headers) is padded]


def run(cfg, provider, scenario):
    cfg["routes"]["assembly"]["backend"] = "native"

    async def main():
        backend = NativeBackend(cfg, {"assemblyai": "k"}, httpx.MockTransport(provider))
        try:
            await scenario(backend)
        finally:
            await backend.aclose()
    asyncio.run(main())


async def dictate(backend, cfg):
    return await backend.transcribe(b"x", "ogg", cfg["routes"]["assembly"], "en")


def test_healthy_connection_is_kept(cfg, monkeypatch):
    monkeypatch.setattr(backends, "PING_AFTER_IDLE_S", 0)
    provider = Provider()

    async def scenario(backend):
        before = backend._client("assemblyai")
        await dictate(backend, cfg)
        await backend.warmup()
        assert backend._replacement is None and backend.clients["assemblyai"] is before
    run(cfg, provider, scenario)
    assert not provider.warmups(padded=True)


def test_recently_used_connection_is_not_pinged(cfg):
    provider = Provider()

    async def scenario(backend):
        await backend.warmup()
        await backend.warmup()
        backend._used_at -= backends.PING_AFTER_IDLE_S
        await dictate(backend, cfg)
        await backend.warmup()
    run(cfg, provider, scenario)
    assert len(provider.warmups(padded=False)) == 1


@pytest.mark.parametrize("window", [20_000, None])
def test_worn_connection_is_replaced_after_the_dictation(cfg, monkeypatch, window):
    """Worn means a small send window, or a response that announces the connection is closing."""
    monkeypatch.setattr("proxy.connections.send_window", lambda r: window)
    headers = {} if window else {"Connection": "close"}
    provider = Provider(transcribe=lambda r: httpx.Response(200, json={"text": "Zyntrabox"}, headers=headers))

    async def scenario(backend):
        before = backend._client("assemblyai")
        assert (await dictate(backend, cfg))["text"] == "Zyntrabox"
        assert backend.clients["assemblyai"] is before  # the dictation did not wait for the replacement
        await backend._replacement
        assert backend.clients["assemblyai"] is not before and before.is_closed
        first = backend._replacement
        await dictate(backend, cfg)
        assert backend._replacement is first  # not again within REPLACE_PAUSE_S
    run(cfg, provider, scenario)
    assert len(provider.warmups(padded=True)) == WIDEN_REQUESTS
    assert sum(r.url.path == "/v1/transcribe" for r in provider.requests) == 2


def test_failed_dictation_is_not_repeated_but_its_connection_is_replaced(cfg):
    def fail(request):
        raise httpx.ReadError("Zyntrabox")

    provider = Provider(transcribe=fail)

    async def scenario(backend):
        with pytest.raises(BackendError):
            await dictate(backend, cfg)
        await backend._replacement
    run(cfg, provider, scenario)
    assert sum(r.url.path == "/v1/transcribe" for r in provider.requests) == 1
    assert len(provider.warmups(padded=True)) == WIDEN_REQUESTS


def test_keep_warm_off_never_replaces(cfg):
    cfg["keep_warm"] = {"enabled": False}
    provider = Provider(transcribe=lambda r: httpx.Response(200, json={"text": "Zyntrabox"}, headers={"Connection": "close"}))

    async def scenario(backend):
        await dictate(backend, cfg)
        assert backend._replacement is None
    run(cfg, provider, scenario)


def test_warmup_replaces_a_lost_connection(cfg):
    async def reopened(request):
        if "trace" in request.extensions:
            await request.extensions["trace"]("connection.connect_tcp.started", {})
        return httpx.Response(200)

    provider = Provider(warm=reopened)

    async def scenario(backend):
        before = backend._client("assemblyai")
        await backend.warmup()
        assert backend.clients["assemblyai"] is not before
    run(cfg, provider, scenario)


@pytest.mark.parametrize("problem", ["offline", "refused"])
def test_failed_replacement_keeps_the_current_client(cfg, problem):
    def warm(request):
        if problem == "offline":
            raise httpx.ConnectError("Zyntrabox")
        return httpx.Response(431 if "x-padding" in request.headers else 200, headers={"Connection": "close"})

    async def scenario(backend):
        before = backend._client("assemblyai")
        await backend.warmup()
        assert backend.clients["assemblyai"] is before and not before.is_closed
        assert (await dictate(backend, cfg))["text"] == "Zyntrabox"
    run(cfg, Provider(warm=warm), scenario)


def test_replaced_client_stays_open_until_its_dictation_finishes(cfg):
    async def scenario(backend):
        before = backend._client("assemblyai")
        running = asyncio.create_task(dictate(backend, cfg))
        await started.wait()
        await backend._replace_connection()
        assert backend.clients["assemblyai"] is not before and not before.is_closed
        release.set()
        assert (await running)["text"] == "Zyntrabox"
        await backend.warmup()
        assert before.is_closed

    async def slow(request):
        started.set()
        await release.wait()
        return httpx.Response(200, json={"text": "Zyntrabox"})

    started, release = asyncio.Event(), asyncio.Event()
    run(cfg, Provider(transcribe=slow), scenario)


def test_shutdown_cancels_a_running_replacement(cfg, monkeypatch):
    async def hang(request):
        await asyncio.sleep(60)

    async def scenario(backend):
        backend._replace_soon()
        await asyncio.sleep(0)
        await backend.aclose()
        assert backend._replacement.cancelled()
    monkeypatch.setattr(backends, "REPLACE_PAUSE_S", 0)
    run(cfg, Provider(warm=hang), scenario)
