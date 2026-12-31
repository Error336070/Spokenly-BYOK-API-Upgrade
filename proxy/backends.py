"""Provider backends. Each keeps pooled keep-alive HTTP clients."""
import asyncio
import collections
import copy
import json
import math
import time

import httpx

from .connections import LIMITS, KnownAddressBackend, is_closing, is_worn, make_transport
from .translate import (ASSEMBLYAI_DEFAULT_MODEL, build_native_payload, build_openrouter_body, build_openrouter_options,
                        openrouter_form_fields, parse_assemblyai_response, parse_azure_response,
                        parse_openrouter_response, parse_generation_response)


class BackendError(Exception):
    """status is the HTTP status the proxy returns; detail is the full error kept for the local log."""

    def __init__(self, message: str, status: int = 502, detail: str = "", upstream_status: int | None = None,
                 new_connection: bool | None = None):
        super().__init__(message)
        self.status = status
        self.detail = detail or message
        self.upstream_status = upstream_status
        self.new_connection = new_connection


def build_backends(cfg: dict, env) -> dict:
    return {
        "openrouter": OpenRouterBackend(cfg, env("OPENROUTER_API_KEY")),
        "native": NativeBackend(cfg, {
            "assemblyai": env("ASSEMBLYAI_API_KEY"),
            "azure": env("AZURE_SPEECH_KEY"),
            "azure_region": env("AZURE_SPEECH_REGION"),
            "azure_endpoint": env("AZURE_SPEECH_ENDPOINT"),
        }),
    }


_MIME = {"wav": "audio/wav", "mp3": "audio/mpeg", "flac": "audio/flac", "ogg": "audio/ogg",
         "webm": "audio/webm", "m4a": "audio/mp4", "aac": "audio/aac"}


def _error_message(r: httpx.Response) -> str:
    try:
        j = r.json()
    except ValueError:
        return r.text[:300]
    err = j.get("error") if isinstance(j, dict) else None
    if isinstance(err, dict) and err.get("message"):
        return err["message"]
    for key in ("detail", "message", "title"):
        if isinstance(j, dict) and j.get(key):
            return str(j[key])
    return str(err or j)[:300]


def _parse(parser, data, label, connection_info):
    try:
        return parser(data)
    except (ValueError, TypeError, AttributeError, KeyError) as e:
        raise BackendError(f"{label} returned an unreadable response: {e}", 502, str(data),
                           new_connection=connection_info.get("new_connection")) from e


async def _within_deadline(awaitable, seconds):
    async with asyncio.timeout(seconds):
        return await awaitable


async def _request(client: httpx.AsyncClient, label: str, cfg: dict, hints: dict, method: str, url: str, audio_duration_s: float | None = None, connection_info: dict | None = None, **kw):
    """Send with the live timeout config; map every failure to a BackendError. Returns (json, latency_ms, headers)."""
    connection_info = connection_info if connection_info is not None else {}

    async def trace(event, info):
        if event == "connection.connect_tcp.started":
            connection_info["new_connection"] = True
        elif event.endswith("send_request_headers.started"):
            connection_info.setdefault("new_connection", False)

    kw["extensions"] = {"trace": trace}
    t = cfg["timeouts"]
    deadline = max(t["request_s"], t.get("base_s", 10) + t.get("per_audio_second_s", 0.15) * (audio_duration_s or 0))
    t0 = time.perf_counter()
    try:
        r = await _within_deadline(client.request(
            method, url, timeout=httpx.Timeout(deadline, connect=t["connect_s"]), **kw), deadline)
    except (httpx.TimeoutException, asyncio.TimeoutError) as e:
        raise BackendError(f"{label} timed out after {time.perf_counter() - t0:.1f}s", 504,
                           f"{type(e).__name__}: {e!r}", new_connection=connection_info.get("new_connection")) from e
    except httpx.HTTPError as e:
        raise BackendError(f"{label} connection error: {type(e).__name__}", 502, repr(e),
                           new_connection=connection_info.get("new_connection")) from e
    latency = (time.perf_counter() - t0) * 1000
    connection_info["worn"] = is_worn(r)
    detail = f"HTTP {r.status_code} headers={dict(r.headers)} body={r.text}"
    if r.status_code != 200:
        raise BackendError(f"{label} HTTP {r.status_code}: {_error_message(r)}{hints.get(r.status_code, '')}",
                           502, detail, upstream_status=r.status_code,
                           new_connection=connection_info.get("new_connection"))
    try:
        return r.json(), latency, r.headers
    except ValueError as e:
        raise BackendError(f"{label} returned an unreadable response", 502, detail,
                           new_connection=connection_info.get("new_connection")) from e


_OPENROUTER_HINTS = {
    401: " (check OPENROUTER_API_KEY in .env)",
    402: " (OpenRouter credits exhausted or too many requests in flight)",
    429: " (rate limited; try again shortly)",
}


class OpenRouterBackend:
    name = "openrouter"

    def __init__(self, cfg: dict, api_key: str, transport: httpx.AsyncBaseTransport | None = None):
        orc = cfg["openrouter"]
        self.cfg = cfg  # live dict: hot reloads of vocabulary and timeouts apply to the next request
        self.has_key = bool(api_key)
        self.network = KnownAddressBackend()
        self.client = httpx.AsyncClient(
            base_url=orc["base_url"],
            headers={
                "Authorization": f"Bearer {api_key}",
                "HTTP-Referer": orc["app_referer"],
                "X-OpenRouter-Title": orc["app_title"],
                "X-Title": orc["app_title"],
            },
            limits=LIMITS,
            transport=transport or make_transport(self.network),
        )

    async def prepare(self) -> None:
        await self.network.prepare(self.client.base_url.host, self.client.base_url.port or 443)

    async def transcribe(self, audio: bytes, fmt: str, route: dict, language: str | None,
                         audio_duration_s: float | None = None, request_cfg: dict | None = None) -> dict:
        cfg = request_cfg if request_cfg is not None else copy.deepcopy(self.cfg)
        if not self.has_key:
            raise BackendError("OPENROUTER_API_KEY is not set in the proxy's .env file", 500)
        vocab = cfg.get("vocabulary") or []
        if cfg["openrouter"].get("multipart", True):
            # raw file upload: no base64 inflation (measured ~0.3-1 s faster on 10-55 s clips)
            body = build_openrouter_options(route["openrouter"], language, vocab)
            kw = {"data": openrouter_form_fields(body),
                  "files": {"file": (f"audio.{fmt}", audio, _MIME.get(fmt, "application/octet-stream"))}}
        else:
            body = build_openrouter_body(audio, fmt, route["openrouter"], language, vocab)
            kw = {"json": body}
        connection_info = {}
        data, latency, headers = await _request(self.client, f"OpenRouter ({body['model']})", cfg,
                                                _OPENROUTER_HINTS, "POST", "/audio/transcriptions",
                                                audio_duration_s=audio_duration_s, connection_info=connection_info, **kw)
        out = _parse(parse_openrouter_response, data, "OpenRouter", connection_info)
        out["language"] = out.get("language") or body.get("language") or None
        out["new_connection"] = connection_info.get("new_connection")
        out["provider_latency_ms"] = latency
        out["provider_model"] = self.provider_model(route)
        out["generation_id"] = headers.get("x-generation-id")
        return out

    def provider_model(self, route: dict) -> str:
        return route["openrouter"]["model"]

    def readiness(self, route: dict) -> tuple[bool, str | None]:
        """From the key this client started with; .env edits need a restart. Never includes the key."""
        if not self.has_key:
            return False, "OPENROUTER_API_KEY was not set when the proxy started"
        return True, None

    async def generation(self, gen_id: str) -> dict | None:
        """GET /generation stats; None until OpenRouter has them."""
        try:
            r = await self.client.get("/generation", params={"id": gen_id})
            return parse_generation_response(r.json()) if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            return None

    async def remaining_credit(self) -> float | None:
        if not self.has_key:
            return None
        data, _, _ = await _request(self.client, "OpenRouter key info", self.cfg, _OPENROUTER_HINTS,
                                    "GET", "/key")
        data = data.get("data") if isinstance(data, dict) else None
        if not isinstance(data, dict):
            raise BackendError("OpenRouter key info has no data object")
        remaining = data.get("limit_remaining")
        if remaining is None and all(type(data.get(k)) in (int, float) for k in ("limit", "usage")):
            remaining = data["limit"] - data["usage"]
        return remaining if type(remaining) in (int, float) and math.isfinite(remaining) else None

    async def warmup(self) -> None:
        await self.generation("warmup")

    async def aclose(self):
        await self.client.aclose()


# Padded warm-up requests that widen a new connection's send window from about 15 KB to about 100 KB, enough for
# a 12 s clip. Each fits in the initial window, so the widening itself does not lose packets.
WIDEN_REQUESTS = 12
WIDEN_BYTES = 7500
# AssemblyAI closes a connection after 130 s without a request. Pinging no more often than needed matters here: a
# dictation that arrives during a ping finds the connection busy and has to open another one.
PING_AFTER_IDLE_S = 45
REPLACE_PAUSE_S = 30  # between replacements after dictations, so a lossy network does not cause one each time


class NativeBackend:
    """Direct provider APIs. The route's `native:` block names the provider and its options."""
    name = "native"

    def __init__(self, cfg: dict, keys: dict, transport: httpx.AsyncBaseTransport | None = None):
        self.cfg, self.keys, self.transport = cfg, keys, transport
        self.clients: dict[str, httpx.AsyncClient] = {}
        self.network = KnownAddressBackend()
        self._in_flight = collections.Counter()
        self._retired: list[httpx.AsyncClient] = []
        self._replacement: asyncio.Task | None = None
        self._replaced_at = self._used_at = -math.inf

    async def prepare(self) -> None:
        """Build the client and look up the address before the first dictation needs them."""
        if self._assemblyai_model():
            url = httpx.URL(self._assemblyai_url())
            self._client("assemblyai")
            await self.network.prepare(url.host, url.port or 443)

    def _assemblyai_url(self, cfg: dict | None = None) -> str:
        return self._settings("assemblyai", cfg).get("base_url", "https://sync.eu.assemblyai.com").rstrip("/")

    def _assemblyai_model(self) -> str | None:
        """The model of the first active native AssemblyAI route; None if there is none or no key."""
        for r in self.cfg["routes"].values():
            if r["backend"] == "native" and r.get("native", {}).get("provider") == "assemblyai":
                return r["native"].get("model", ASSEMBLYAI_DEFAULT_MODEL) if self.keys.get("assemblyai") else None
        return None

    def _client(self, provider: str) -> httpx.AsyncClient:
        if provider not in self.clients:
            self.clients[provider] = self._new_client()
        return self.clients[provider]

    def _new_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(limits=LIMITS, transport=self.transport or make_transport(self.network))

    def _azure_endpoint(self) -> str:
        return self.keys.get("azure_endpoint") or (
            f"https://{self.keys['azure_region']}.api.cognitive.microsoft.com" if self.keys.get("azure_region") else "")

    def provider_model(self, route: dict) -> str | None:
        """The model a native route calls, as "provider/model"; None for an unknown provider."""
        native = route.get("native") or {}
        if native.get("provider") == "assemblyai":
            return "assemblyai/" + native.get("model", ASSEMBLYAI_DEFAULT_MODEL)
        if native.get("provider") == "azure":
            return "azure/" + ((native.get("body") or {}).get("enhancedMode") or {}).get("model", "azure-speech")
        return None

    def readiness(self, route: dict) -> tuple[bool, str | None]:
        """From the keys this backend started with; .env edits need a restart. Never includes key values."""
        provider = (route.get("native") or {}).get("provider")
        if not route.get("native"):
            return False, "the route has no native: block"
        if provider == "assemblyai":
            if not self.keys.get("assemblyai"):
                return False, "ASSEMBLYAI_API_KEY was not set when the proxy started"
        elif provider == "azure":
            missing = ([] if self.keys.get("azure") else ["AZURE_SPEECH_KEY"]) + (
                [] if self._azure_endpoint() else ["AZURE_SPEECH_REGION or AZURE_SPEECH_ENDPOINT"])
            if missing:
                return False, f"{' and '.join(missing)} was not set when the proxy started"
        else:
            return False, f"native provider '{provider}' is not implemented"
        return True, None

    def _settings(self, provider: str, cfg: dict | None = None) -> dict:
        return ((cfg if cfg is not None else self.cfg).get("native") or {}).get(provider) or {}

    async def transcribe(self, audio: bytes, fmt: str, route: dict, language: str | None,
                         audio_duration_s: float | None = None, request_cfg: dict | None = None) -> dict:
        cfg = request_cfg if request_cfg is not None else copy.deepcopy(self.cfg)
        n = route.get("native")
        if not n:
            raise BackendError("this route has no native: block in config.yaml", 501)
        handler = {"assemblyai": self._assemblyai, "azure": self._azure}.get(n.get("provider"))
        if handler is None:
            raise BackendError(f"native provider '{n.get('provider')}' is not implemented", 501)
        payload = build_native_payload(n, cfg.get("vocabulary") or [])
        out = await handler(audio, fmt, n, payload, language, audio_duration_s, cfg)
        # The handler applies request defaults without replacing native route overrides.
        selected = payload.get("language_codes" if n["provider"] == "assemblyai" else "locales")
        if isinstance(selected, str):
            selected = selected.split(",")
        fallback = (selected[0].strip() or None
                    if isinstance(selected, list) and len(selected) == 1 and isinstance(selected[0], str) else None)
        out["language"] = out.get("language") or fallback
        out.setdefault("cost", None)
        return out

    async def _assemblyai(self, audio, fmt, n, config, language, audio_duration_s, cfg):
        key = self.keys.get("assemblyai")
        if not key:
            raise BackendError("ASSEMBLYAI_API_KEY is not set in the proxy's .env file", 500)
        model = n.get("model", ASSEMBLYAI_DEFAULT_MODEL)
        if language:
            config.setdefault("language_codes", language)
        # "worn" stays True if the request fails, because that closes the connection.
        client, connection_info = self._client("assemblyai"), {"worn": True}
        self._in_flight[client] += 1
        try:
            data, latency, _ = await _request(
                client, f"AssemblyAI ({model})", cfg,
                {401: " (check ASSEMBLYAI_API_KEY in .env)", 429: " (rate limited; try again shortly)"},
                "POST", self._assemblyai_url(cfg) + "/v1/transcribe",
                audio_duration_s=audio_duration_s, connection_info=connection_info,
                headers={"Authorization": key, "X-AAI-Model": model},
                files={"audio": (f"audio.{fmt}", audio, _MIME.get(fmt, "application/octet-stream")),
                       "config": (None, json.dumps(config), "application/json")})
        finally:
            self._in_flight[client] -= 1
            self._used_at = time.monotonic()
            if connection_info["worn"]:
                self._replace_soon()
        out = _parse(parse_assemblyai_response, data, "AssemblyAI", connection_info)
        out.update(new_connection=connection_info.get("new_connection"), provider_latency_ms=latency, provider_model=f"assemblyai/{model}")
        return out

    async def _azure(self, audio, fmt, n, definition, language, audio_duration_s, cfg):
        key = self.keys.get("azure")
        endpoint = self._azure_endpoint()
        if not key or not endpoint:
            raise BackendError("AZURE_SPEECH_KEY and AZURE_SPEECH_REGION (or AZURE_SPEECH_ENDPOINT) "
                               "must be set in the proxy's .env file", 500)
        s = self._settings("azure", cfg)
        if language:
            definition.setdefault("locales", [language])
        model = (definition.get("enhancedMode") or {}).get("model", "azure-speech")
        connection_info = {}
        data, latency, _ = await _request(
            self._client("azure"), f"Azure Speech ({model})", cfg,
            {401: " (check AZURE_SPEECH_KEY and the region in .env)", 429: " (rate limited; try again shortly)"},
            "POST", endpoint.rstrip("/") + "/speechtotext/transcriptions:transcribe",
            audio_duration_s=audio_duration_s, connection_info=connection_info,
            params={"api-version": s.get("api_version", "2025-10-15")},
            headers={"Ocp-Apim-Subscription-Key": key},
            files={"audio": (f"audio.{fmt}", audio, _MIME.get(fmt, "application/octet-stream")),
                   "definition": (None, json.dumps(definition), "application/json")})
        out = _parse(parse_azure_response, data, "Azure Speech", connection_info)
        out.update(new_connection=connection_info.get("new_connection"), provider_latency_ms=latency, provider_model=f"azure/{model}")
        return out

    async def _warm_request(self, client: httpx.AsyncClient, model: str, padding: int = 0, trace=None) -> httpx.Response:
        """AssemblyAI's own endpoint for opening a connection early. Not billed."""
        headers = {"Authorization": self.keys["assemblyai"], "X-AAI-Model": model}
        if padding:
            headers["X-Padding"] = "0" * padding
        return await client.get(self._assemblyai_url() + "/v1/warm", headers=headers, timeout=5,
                                extensions={"trace": trace} if trace else {})

    async def warmup(self) -> None:
        """Keep the AssemblyAI connection open, and replace it if it was lost, is closing or has become slow."""
        await self._close_retired()
        model = self._assemblyai_model()
        if not model or time.monotonic() - self._used_at < PING_AFTER_IDLE_S:
            return
        opened = False

        async def trace(event, info):
            nonlocal opened
            opened = opened or event == "connection.connect_tcp.started"

        try:
            response = await self._warm_request(self._client("assemblyai"), model, trace=trace)
            self._used_at = time.monotonic()
            replace = opened or is_worn(response)
        except httpx.HTTPError:
            replace = True
        if replace:
            await self._replace_connection()

    def _replace_soon(self) -> None:
        """Replace the connection in the background, so the dictation that noticed it does not wait."""
        if not (self.cfg.get("keep_warm") or {}).get("enabled", True) or not self._assemblyai_model():
            return
        if (self._replacement is None or self._replacement.done()) and (
                time.monotonic() - self._replaced_at >= REPLACE_PAUSE_S):
            self._replacement = asyncio.create_task(self._replace_connection())

    async def _replace_connection(self) -> None:
        """Open a second connection, widen its send window, then make it the one dictations use."""
        model, fresh = self._assemblyai_model(), self._new_client()
        self._replaced_at = time.monotonic()
        try:
            for _ in range(WIDEN_REQUESTS):
                response = await self._warm_request(fresh, model, WIDEN_BYTES)
                if response.status_code != 200 or is_closing(response):
                    return
            if "assemblyai" in self.clients:
                self._retired.append(self.clients["assemblyai"])
            self.clients["assemblyai"] = fresh
            fresh = None
        except httpx.HTTPError:
            pass  # unreachable: keep the current client, which reconnects when it is needed
        finally:
            if fresh is not None:
                await fresh.aclose()
        await self._close_retired()

    async def _close_retired(self) -> None:
        """Close replaced clients once their last dictation has finished."""
        idle = [c for c in self._retired if not self._in_flight[c]]
        self._retired = [c for c in self._retired if self._in_flight[c]]
        for c in idle:
            self._in_flight.pop(c, None)
            await c.aclose()

    async def aclose(self):
        if self._replacement is not None:
            self._replacement.cancel()
            await asyncio.gather(self._replacement, return_exceptions=True)
        for c in [*self.clients.values(), *self._retired]:
            await c.aclose()
