"""Fetch pipeline: validate -> resolve -> pin -> GET by IP -> manual redirects -> caps -> text."""

from __future__ import annotations

import asyncio
import codecs
import hashlib
import json
import re
from dataclasses import replace
from pathlib import Path
from urllib.parse import urljoin

import httpx
from pydantic import BaseModel, ConfigDict, Field

from onboardkit_fetcher.html_text import html_to_text, plain_to_text
from onboardkit_fetcher.netguard import (
    BlockedError,
    Resolver,
    Target,
    parse_target,
    resolve_and_pin,
    system_resolver,
)
from onboardkit_fetcher.settings import FetcherSettings

ALLOWED_TYPES = frozenset({"text/html", "text/plain"})
REDIRECTS = frozenset({301, 302, 303, 307, 308})
USER_AGENT = "OnboardKitFetcher/0.1 (+merchant onboarding; no JS)"


class FetchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=2048)


class FetchResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requested_url: str
    final_url: str
    status: int | None
    text: str
    content_sha256: str | None
    truncated: bool
    blocked_reason: str | None


def _blocked(requested: str, final: str, reason: str, status: int | None = None) -> FetchResult:
    return FetchResult(
        requested_url=requested,
        final_url=final,
        status=status,
        text="",
        content_sha256=None,
        truncated=False,
        blocked_reason=reason,
    )


def _charset(content_type: str) -> str:
    match = re.search(r"charset=\"?([A-Za-z0-9_\-:.]+)", content_type)
    if match:
        try:
            return codecs.lookup(match.group(1)).name
        except LookupError:
            pass
    return "utf-8"


def fixture_key(url: str) -> str:
    """Prototype normalisation: drop scheme and `www.`, trailing slash, lowercase."""
    return re.sub(r"^https?://(www\.)?", "", url, flags=re.IGNORECASE).rstrip("/").lower()


class Fetcher:
    def __init__(
        self,
        settings: FetcherSettings,
        *,
        resolver: Resolver = system_resolver,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._s = settings
        self._resolver = resolver
        self._transport = transport
        self._fixtures: dict[str, str] | None = None
        if settings.fetcher_fixtures:
            raw = json.loads(Path(settings.fetcher_fixtures).read_text(encoding="utf-8"))
            self._fixtures = {fixture_key(str(k)): str(v) for k, v in raw.items()}

    @property
    def offline(self) -> bool:
        return self._fixtures is not None

    async def fetch(self, url: str) -> FetchResult:
        try:
            target = parse_target(url, self._s.allowed_ports)
        except BlockedError as exc:
            return _blocked(url, url, exc.reason)
        if self._fixtures is not None:
            return self._from_fixture(url)
        try:
            async with asyncio.timeout(self._s.total_timeout_s):
                return await self._fetch_live(url, target)
        except TimeoutError:
            return _blocked(url, url, "timeout")

    def _from_fixture(self, url: str) -> FetchResult:
        page = (self._fixtures or {}).get(fixture_key(url))
        if page is None:
            return FetchResult(
                requested_url=url,
                final_url=url,
                status=404,
                text="",
                content_sha256=None,
                truncated=False,
                blocked_reason=None,
            )
        raw = page.encode()
        text, truncated = html_to_text(page, self._s.max_text_chars)
        return FetchResult(
            requested_url=url,
            final_url=url,
            status=200,
            text=text,
            content_sha256=hashlib.sha256(raw).hexdigest(),
            truncated=truncated,
            blocked_reason=None,
        )

    async def _fetch_live(self, requested: str, target: Target) -> FetchResult:
        current = target
        timeout = httpx.Timeout(self._s.total_timeout_s, connect=self._s.connect_timeout_s)
        async with httpx.AsyncClient(
            transport=self._transport,
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,  # never use proxy env vars
            verify=True,
        ) as client:
            for hop in range(self._s.max_redirects + 1):
                final = current.url()
                try:
                    ip = await resolve_and_pin(current, self._resolver)
                except BlockedError as exc:
                    return _blocked(requested, final, exc.reason)
                pinned = replace(current, host=ip).url()
                client.cookies.clear()
                request = client.build_request(
                    "GET",
                    pinned,
                    headers={
                        "Host": current.host_header(),
                        "User-Agent": USER_AGENT,
                        "Accept": "text/html, text/plain;q=0.9",
                        "Accept-Encoding": "identity",
                    },
                    extensions={"sni_hostname": current.host} if current.scheme == "https" else {},
                )
                try:
                    resp = await client.send(request, stream=True)
                except httpx.TimeoutException:
                    return _blocked(requested, final, "timeout")
                except httpx.HTTPError:
                    return _blocked(requested, final, "connect_error")
                try:
                    if resp.status_code in REDIRECTS:
                        location = resp.headers.get("location")
                        if not location:
                            return _blocked(
                                requested, final, "redirect_without_location", resp.status_code
                            )
                        if hop == self._s.max_redirects:
                            return _blocked(
                                requested, final, "too_many_redirects", resp.status_code
                            )
                        next_url = urljoin(final, location)
                        try:
                            current = parse_target(next_url, self._s.allowed_ports)
                        except BlockedError as exc:
                            return _blocked(requested, next_url, exc.reason)
                        continue
                    return await self._read(requested, final, resp)
                finally:
                    await resp.aclose()
        return _blocked(requested, current.url(), "too_many_redirects")  # pragma: no cover

    async def _read(self, requested: str, final: str, resp: httpx.Response) -> FetchResult:
        content_type = resp.headers.get("content-type", "")
        media = content_type.split(";", 1)[0].strip().lower()
        if media not in ALLOWED_TYPES:
            return _blocked(requested, final, "content_type_not_allowed", resp.status_code)
        encoding = resp.headers.get("content-encoding", "identity").strip().lower()
        if encoding not in ("", "identity"):
            return _blocked(requested, final, "content_encoding_not_allowed", resp.status_code)
        declared = resp.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > self._s.max_bytes * 8:
            return _blocked(requested, final, "too_large", resp.status_code)
        buf = bytearray()
        truncated = False
        async for chunk in resp.aiter_bytes():  # identity only (checked above)
            room = self._s.max_bytes - len(buf)
            if len(chunk) > room:
                buf.extend(chunk[:room])
                truncated = True
                break
            buf.extend(chunk)
        body = bytes(buf).decode(_charset(content_type), errors="replace")
        convert = html_to_text if media == "text/html" else plain_to_text
        text, text_truncated = convert(body, self._s.max_text_chars)
        return FetchResult(
            requested_url=requested,
            final_url=final,
            status=resp.status_code,
            text=text,
            content_sha256=hashlib.sha256(buf).hexdigest(),
            truncated=truncated or text_truncated,
            blocked_reason=None,
        )
