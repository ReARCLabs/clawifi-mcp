from __future__ import annotations

import asyncio
import os
import random
import re
import sys
import time
import uuid
import warnings
from dataclasses import dataclass
from typing import Any, AsyncIterator, Iterator

import httpx

from clawifi.errors import (
    ClawifiAPIError,
    ClawifiConfigError,
    ClawifiDryRunIgnoredError,
    ClawifiDryRunUnsupportedError,
    ClawifiIgnoredFieldsWarning,
    ClawifiTransportError,
    parse_retry_after,
)

DEFAULT_API_BASE = "https://api.clawifi.dev"
RETRYABLE_STATUS_CODES = {408, 425, 429, 500, 502, 503, 504}
TERMINAL_JOB_STATUSES = {"succeeded", "failed", "cancelled", "interrupted"}
TERMINAL_CRAWL_STATUSES = {"succeeded", "partial", "failed", "stopped", "interrupted", "credits_exhausted"}
MAX_RETRY_AFTER_SECONDS = 10.0
# A retry can reach the API while the first attempt still runs there (409 idempotency_key_in_progress): how long to wait
# for that answer. After it the error is raised with its idempotency_key, to ask again with.
IN_PROGRESS_MAX_SECONDS = 120.0
IN_PROGRESS_WAIT_SECONDS = 2.0
# Waits between attempts when the server names none: half to all of 0.5 s, 1 s, 2 s ...
BACKOFF_BASE_SECONDS = 0.5
BACKOFF_MAX_SECONDS = 8.0
# The connection was refused or dropped, so there is no answer to wait for. A timeout is not here: the call still runs.
RECONNECT_ERRORS = (httpx.NetworkError, httpx.RemoteProtocolError)
DEFAULT_TIMEOUT_SECONDS = 30.0
# How long to wait for an answer when the caller set no timeout. A page can take the API's 120 s, a call that reads
# many pages 200 s; giving up sooner loses an answer that is billed. Connecting still gets DEFAULT_TIMEOUT_SECONDS.
ANSWER_TIMEOUT_SECONDS = {
    "/fetch": 130.0,
    "/scrape": 130.0,
    "/extract": 130.0,
    "/map": 130.0,
    "/fetch/batch": 240.0,
    "/crawl": 240.0,
    "/search/content": 240.0,
}
ANSWER_MARGIN_SECONDS = 10.0  # on top of the timeout_seconds or deadline_seconds a call gives the API
IGNORED_FIELDS_HEADER = "X-Clawifi-Ignored-Fields"
DRY_RUN_MIN_API_VERSION = (1, 7, 0)
# Billable operations that accept dry_run, and the field their first argument fills. The API (1.7.0) also takes
# dry_run on POST /jobs; any other POST route answers 422 to a dry_run key, even false, so the client sends the key
# only here and only as the JSON boolean true.
ESTIMATE_ROUTES = {
    "fetch": ("/fetch", "url"),
    "scrape": ("/scrape", "url"),
    "extract": ("/extract", "url"),
    "map": ("/map", "url"),
    "crawl": ("/crawl", "seed_url"),
    "search_free": ("/search/free", "query"),
    "search_content": ("/search/content", "query"),
}


@dataclass(frozen=True)
class ClawifiConfig:
    api_key: str | None = None
    api_base: str = DEFAULT_API_BASE
    timeout: float = DEFAULT_TIMEOUT_SECONDS
    max_retries: int = 2

    @classmethod
    def from_env(cls) -> "ClawifiConfig":
        timeout = float(os.getenv("CLAWIFI_TIMEOUT", "30"))
        max_retries = int(os.getenv("CLAWIFI_MAX_RETRIES", "2"))
        return cls(
            api_key=_clean_key(os.getenv("CLAWIFI_API_KEY")),
            api_base=os.getenv("CLAWIFI_API_BASE", DEFAULT_API_BASE).rstrip("/"),
            timeout=timeout,
            max_retries=max_retries,
        )

    def __repr__(self) -> str:
        masked = "***" if self.api_key else None
        return f"ClawifiConfig(api_key={masked!r}, api_base={self.api_base!r}, timeout={self.timeout!r}, max_retries={self.max_retries!r})"


class _BaseClient:
    def __init__(
        self,
        *,
        api_key: str | None = None,
        api_base: str | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        config: ClawifiConfig | None = None,
    ) -> None:
        env_config = config or ClawifiConfig.from_env()
        self.config = ClawifiConfig(
            api_key=_clean_key(api_key if api_key is not None else env_config.api_key),
            api_base=(api_base or env_config.api_base).rstrip("/"),
            timeout=timeout if timeout is not None else env_config.timeout,
            max_retries=max_retries if max_retries is not None else env_config.max_retries,
        )
        self._timeout_chosen = timeout is not None or self.config.timeout != DEFAULT_TIMEOUT_SECONDS
        self._dry_run_checked = False
        self._ignored_fields: list[str] = []  # of the last answer; read by the MCP server, which makes one call a client

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/json", "User-Agent": "clawifi/0.4.10"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"
        return headers

    def _url(self, path: str) -> str:
        return f"{self.config.api_base}/{path.lstrip('/')}"

    @staticmethod
    def _idempotency_key(method: str, idempotent: bool, key: str | None) -> str | None:
        """One Idempotency-Key for every attempt of a repeatable write: the API runs and bills it once, and answers a
        repeat with the first answer. A read needs none."""
        if method.upper() in {"GET", "HEAD"}:
            return None
        return key or (str(uuid.uuid4()) if idempotent else None)

    @staticmethod
    def _should_retry(method: str, idempotent: bool, status_code: int, retry_after: float | None = None) -> bool:
        if retry_after is not None and retry_after > MAX_RETRY_AFTER_SECONDS:
            return False
        return (method.upper() in {"GET", "HEAD"} or idempotent) and status_code in RETRYABLE_STATUS_CODES

    def _timeout(self, path: str, body: dict[str, Any] | None) -> httpx.Timeout:
        """The answer may take as long as the call allows the API: its own timeout_seconds or deadline_seconds plus a
        margin, else the time the route needs, unless the caller chose a timeout."""
        answer = self.config.timeout
        allowed = [value for name in ("timeout_seconds", "deadline_seconds") if _is_number(value := (body or {}).get(name))]
        route = "/" + path.strip("/")
        if allowed:
            answer = max(answer, max(allowed) + ANSWER_MARGIN_SECONDS)
        # in /crawl and the like timeout_seconds is the time of one page, not of the call
        if not self._timeout_chosen and (not allowed or ANSWER_TIMEOUT_SECONDS.get(route, 0) > ANSWER_TIMEOUT_SECONDS["/fetch"]):
            answer = max(answer, ANSWER_TIMEOUT_SECONDS.get(route, 0))
        return httpx.Timeout(self.config.timeout, read=answer)

    def _answer(self, response: httpx.Response, method: str, path: str, key: str | None) -> dict[str, Any]:
        payload = _decode_response(response, key)
        self._ignored_fields = [name.strip() for name in response.headers.get(IGNORED_FIELDS_HEADER, "").split(",") if name.strip()]
        if self._ignored_fields:
            _warn_ignored_fields(method, path, self._ignored_fields)
        return payload

    def _check_dry_run_manifest(self, manifest: dict[str, Any] | None) -> None:
        version = str((manifest or {}).get("version") or "")
        if _version_tuple(version) < (*DRY_RUN_MIN_API_VERSION, 0):
            shown = version or "unknown"
            raise ClawifiDryRunUnsupportedError(
                f"dry_run needs Clawifi API 1.7.0 or later; {self.config.api_base} reports {shown}. "
                "An older API ignores dry_run and runs (and bills) the call, so nothing was sent."
            )
        self._dry_run_checked = True


class Clawifi(_BaseClient):
    def __init__(
        self,
        *,
        api_key: str | None = None,
        api_base: str | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        config: ClawifiConfig | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(api_key=api_key, api_base=api_base, timeout=timeout, max_retries=max_retries, config=config)
        self._client = httpx.Client(timeout=self.config.timeout, transport=transport, headers=self._headers())

    @property
    def is_closed(self) -> bool:
        return self._client.is_closed

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "Clawifi":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def request(self, method: str, path: str, *, json: dict[str, Any] | None = None, params: dict[str, Any] | None = None, idempotent: bool = False, idempotency_key: str | None = None) -> dict[str, Any]:
        key = self._idempotency_key(method, idempotent, idempotency_key)
        headers = {"Idempotency-Key": key} if key else None
        timeout = self._timeout(path, json)
        retries_left = self.config.max_retries
        running_until: float | None = None
        while True:
            try:
                response = self._client.request(method, self._url(path), json=json, params=params, headers=headers, timeout=timeout)
            except httpx.HTTPError as exc:
                if retries_left > 0 and isinstance(exc, RECONNECT_ERRORS) and (key is not None or method.upper() in {"GET", "HEAD"}):
                    time.sleep(_backoff(self.config.max_retries - retries_left))
                    retries_left -= 1
                    continue
                raise ClawifiTransportError(str(exc) or type(exc).__name__, idempotency_key=key) from exc
            if response.status_code < 400:
                return self._answer(response, method, path, key)
            failure = _api_error(response)
            retry_after = failure.retry_after
            failure.idempotency_key = key
            if failure.code == "idempotency_key_in_progress" and self.config.max_retries > 0:
                now = time.monotonic()
                running_until = running_until or now + IN_PROGRESS_MAX_SECONDS
                if now >= running_until:
                    raise failure
                time.sleep(min(running_until - now, max(retry_after or 0.0, IN_PROGRESS_WAIT_SECONDS)))
                continue
            if retries_left <= 0 or not self._should_retry(method, idempotent or key is not None, response.status_code, retry_after):
                raise failure
            time.sleep(_backoff(self.config.max_retries - retries_left) if retry_after is None else retry_after)
            retries_left -= 1

    def get(self, path: str, *, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.request("GET", path, params=params)

    def post(self, path: str, *, json: dict[str, Any] | None = None, idempotent: bool = False, idempotency_key: str | None = None) -> dict[str, Any]:
        return self.request("POST", path, json=json, idempotent=idempotent, idempotency_key=idempotency_key)

    def _billable(self, operation: str, first: Any, kwargs: dict[str, Any], dry_run: bool) -> dict[str, Any]:
        path, field = ESTIMATE_ROUTES[operation]
        key = kwargs.pop("idempotency_key", None)
        body = {field: first, **kwargs}
        if not _dry_run_flag(dry_run):
            return self.post(path, json=body, idempotent=True, idempotency_key=key)
        self._require_dry_run()
        body["dry_run"] = True
        return _checked_dry_run(path, self.post(path, json=body, idempotent=True))

    def _require_dry_run(self) -> None:
        if self._dry_run_checked:
            return
        try:
            manifest = self.get("/product/manifest")
        except (ClawifiAPIError, ClawifiTransportError):
            manifest = None
        self._check_dry_run_manifest(manifest)

    def estimate(self, operation: str, **args: Any) -> dict[str, Any]:
        """Price a billable call without running it (Clawifi API 1.7.0+).

        operation is one of fetch, scrape, extract, map, crawl, search_free or search_content; args are that
        operation's fields (url=, seed_url= or query=, plus options). Returns estimate{minimum,maximum,raises},
        balance and would_402. Raises ClawifiDryRunUnsupportedError, without sending the call, on an older API.
        """
        if operation not in ESTIMATE_ROUTES:
            raise ValueError(f"unknown operation {operation!r}; expected one of {', '.join(sorted(ESTIMATE_ROUTES))}")
        path, _ = ESTIMATE_ROUTES[operation]
        self._require_dry_run()
        body = {key: value for key, value in args.items() if key != "dry_run"}
        return _checked_dry_run(path, self.post(path, json={**body, "dry_run": True}, idempotent=True))

    def fetch(self, url: str, *, dry_run: bool = False, **kwargs: Any) -> dict[str, Any]:
        return self._billable("fetch", url, kwargs, dry_run)

    def fetch_batch(self, urls: list[str], *, idempotency_key: str | None = None, **kwargs: Any) -> dict[str, Any]:
        """Read up to 10 URLs in one call. questions= takes one question for each URL, in the same order."""
        _refuse_dry_run("fetch_batch", kwargs, "price each URL with estimate('fetch', ...)")
        return self.post("/fetch/batch", json={"urls": list(urls), **kwargs}, idempotent=True, idempotency_key=idempotency_key)

    def scrape(self, url: str, *, dry_run: bool = False, **kwargs: Any) -> dict[str, Any]:
        return self._billable("scrape", url, kwargs, dry_run)

    def schema_assist(self, **kwargs: Any) -> dict[str, Any]:
        _refuse_dry_run("schema_assist", kwargs)
        key = kwargs.pop("idempotency_key", None)
        return self.post("/schema/assist", json=kwargs, idempotent=True, idempotency_key=key)

    def search_free(self, query: str, *, dry_run: bool = False, **kwargs: Any) -> dict[str, Any]:
        return self._billable("search_free", query, kwargs, dry_run)

    def search_content(self, query: str, *, full: bool | None = None, dry_run: bool = False, **kwargs: Any) -> dict[str, Any]:
        """Search and read the top results. Compact by default; full=True returns the full output."""
        if full is not None:
            kwargs["full"] = full
        return self._billable("search_content", query, kwargs, dry_run)

    def search_papers(self, query: str, *, source: str = "openalex", idempotency_key: str | None = None, **kwargs: Any) -> dict[str, Any]:
        """Search academic papers: {success, results, errors, ...}. An engine that failed is named in errors."""
        _refuse_dry_run("search_papers", kwargs, "see https://clawifi.dev/pricing")
        return self.post("/academic/search", json={"query": query, "source": source, "envelope": True, **kwargs}, idempotent=True, idempotency_key=idempotency_key)

    def extract(self, url: str, *, dry_run: bool = False, **kwargs: Any) -> dict[str, Any]:
        return self._billable("extract", url, kwargs, dry_run)

    def map(self, url: str, *, dry_run: bool = False, **kwargs: Any) -> dict[str, Any]:
        return self._billable("map", url, kwargs, dry_run)

    def crawl(self, seed_url: str, *, dry_run: bool = False, **kwargs: Any) -> dict[str, Any]:
        """Crawl and wait for the pages in one call. There is no crawl_id: use start_crawl for more than a few pages."""
        return self._billable("crawl", seed_url, kwargs, dry_run)

    def start_crawl(self, seed_url: str, *, idempotency_key: str | None = None, **kwargs: Any) -> dict[str, Any]:
        """Start a crawl in the background; follow it with poll_crawl(run["crawl_id"])."""
        _refuse_dry_run("start_crawl", kwargs, "price it with estimate('crawl', ...)")
        return self.post("/crawls", json={"seed_url": seed_url, **kwargs}, idempotent=True, idempotency_key=idempotency_key)

    def stop_crawl(self, crawl_id: str) -> dict[str, Any]:
        """Stop a background crawl; the pages read so far stay."""
        return self.post(f"/crawls/{crawl_id}/stop")

    def resume_crawl(self, crawl_id: str, *, idempotency_key: str | None = None) -> dict[str, Any]:
        """Go on with a stopped, interrupted or credits_exhausted crawl."""
        return self.post(f"/crawls/{crawl_id}/resume", idempotent=True, idempotency_key=idempotency_key)

    def delete_crawl(self, crawl_id: str) -> None:
        """Delete a background crawl and its record."""
        self.request("DELETE", f"/crawls/{crawl_id}")

    def create_job(self, operation: str, payload: dict[str, Any], *, idempotency_key: str | None = None) -> dict[str, Any]:
        return self.post("/jobs", json={"operation": operation, "payload": payload}, idempotent=True, idempotency_key=idempotency_key)

    def get_job(self, job_id: str) -> dict[str, Any]:
        return self.get(f"/jobs/{job_id}")

    def poll_job(self, job_id: str, *, interval_seconds: float = 0.5, timeout_seconds: float = 60.0) -> dict[str, Any]:
        return _poll(lambda: self.get_job(job_id), status_key="status", terminal=TERMINAL_JOB_STATUSES, interval_seconds=interval_seconds, timeout_seconds=timeout_seconds)

    def get_crawl(self, crawl_id: str) -> dict[str, Any]:
        return self.get(f"/crawls/{crawl_id}")

    def poll_crawl(self, crawl_id: str, *, interval_seconds: float = 0.5, timeout_seconds: float = 60.0) -> dict[str, Any]:
        return _poll(lambda: self.get_crawl(crawl_id), status_key="status", terminal=TERMINAL_CRAWL_STATUSES, interval_seconds=interval_seconds, timeout_seconds=timeout_seconds)

    def list_history(self, **params: Any) -> dict[str, Any]:
        return self.get("/history", params=params)

    def iter_history(self, **params: Any) -> Iterator[dict[str, Any]]:
        yield from _iter_cursor(lambda cursor: self.list_history(**({**params, "cursor": cursor} if cursor else params)), "items")

    def list_monitors(self, **params: Any) -> dict[str, Any]:
        return self.get("/monitors", params=params)

    def iter_monitors(self, **params: Any) -> Iterator[dict[str, Any]]:
        yield from _iter_cursor(lambda cursor: self.list_monitors(**({**params, "cursor": cursor} if cursor else params)), "monitors")

    def account(self) -> dict[str, Any]:
        return self.get("/account/me")

    def credits(self) -> dict[str, Any]:
        """balance is what can be spent now and monthly_credit_used what was spent this month. total_events and
        total_units count recorded calls (a free one too), not credits."""
        usage = self.get("/usage")
        return _credits(usage, self.account())

    def billing_plans(self) -> dict[str, Any]:
        """Plans, credit packs and credit_costs (credits per operation). Needs no API key."""
        return self.get("/billing/plans")


class AsyncClawifi(_BaseClient):
    def __init__(
        self,
        *,
        api_key: str | None = None,
        api_base: str | None = None,
        timeout: float | None = None,
        max_retries: int | None = None,
        config: ClawifiConfig | None = None,
        transport: httpx.AsyncBaseTransport | httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(api_key=api_key, api_base=api_base, timeout=timeout, max_retries=max_retries, config=config)
        self._client = httpx.AsyncClient(timeout=self.config.timeout, transport=transport, headers=self._headers())

    @property
    def is_closed(self) -> bool:
        return self._client.is_closed

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "AsyncClawifi":
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.aclose()

    async def request(self, method: str, path: str, *, json: dict[str, Any] | None = None, params: dict[str, Any] | None = None, idempotent: bool = False, idempotency_key: str | None = None) -> dict[str, Any]:
        key = self._idempotency_key(method, idempotent, idempotency_key)
        headers = {"Idempotency-Key": key} if key else None
        timeout = self._timeout(path, json)
        retries_left = self.config.max_retries
        running_until: float | None = None
        while True:
            try:
                response = await self._client.request(method, self._url(path), json=json, params=params, headers=headers, timeout=timeout)
            except httpx.HTTPError as exc:
                if retries_left > 0 and isinstance(exc, RECONNECT_ERRORS) and (key is not None or method.upper() in {"GET", "HEAD"}):
                    await asyncio.sleep(_backoff(self.config.max_retries - retries_left))
                    retries_left -= 1
                    continue
                raise ClawifiTransportError(str(exc) or type(exc).__name__, idempotency_key=key) from exc
            if response.status_code < 400:
                return self._answer(response, method, path, key)
            failure = _api_error(response)
            retry_after = failure.retry_after
            failure.idempotency_key = key
            if failure.code == "idempotency_key_in_progress" and self.config.max_retries > 0:
                now = time.monotonic()
                running_until = running_until or now + IN_PROGRESS_MAX_SECONDS
                if now >= running_until:
                    raise failure
                await asyncio.sleep(min(running_until - now, max(retry_after or 0.0, IN_PROGRESS_WAIT_SECONDS)))
                continue
            if retries_left <= 0 or not self._should_retry(method, idempotent or key is not None, response.status_code, retry_after):
                raise failure
            await asyncio.sleep(_backoff(self.config.max_retries - retries_left) if retry_after is None else retry_after)
            retries_left -= 1

    async def get(self, path: str, *, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return await self.request("GET", path, params=params)

    async def post(self, path: str, *, json: dict[str, Any] | None = None, idempotent: bool = False, idempotency_key: str | None = None) -> dict[str, Any]:
        return await self.request("POST", path, json=json, idempotent=idempotent, idempotency_key=idempotency_key)

    async def _billable(self, operation: str, first: Any, kwargs: dict[str, Any], dry_run: bool) -> dict[str, Any]:
        path, field = ESTIMATE_ROUTES[operation]
        key = kwargs.pop("idempotency_key", None)
        body = {field: first, **kwargs}
        if not _dry_run_flag(dry_run):
            return await self.post(path, json=body, idempotent=True, idempotency_key=key)
        await self._require_dry_run()
        body["dry_run"] = True
        return _checked_dry_run(path, await self.post(path, json=body, idempotent=True))

    async def _require_dry_run(self) -> None:
        if self._dry_run_checked:
            return
        try:
            manifest = await self.get("/product/manifest")
        except (ClawifiAPIError, ClawifiTransportError):
            manifest = None
        self._check_dry_run_manifest(manifest)

    async def estimate(self, operation: str, **args: Any) -> dict[str, Any]:
        """Price a billable call without running it (Clawifi API 1.7.0+).

        operation is one of fetch, scrape, extract, map, crawl, search_free or search_content; args are that
        operation's fields (url=, seed_url= or query=, plus options). Returns estimate{minimum,maximum,raises},
        balance and would_402. Raises ClawifiDryRunUnsupportedError, without sending the call, on an older API.
        """
        if operation not in ESTIMATE_ROUTES:
            raise ValueError(f"unknown operation {operation!r}; expected one of {', '.join(sorted(ESTIMATE_ROUTES))}")
        path, _ = ESTIMATE_ROUTES[operation]
        await self._require_dry_run()
        body = {key: value for key, value in args.items() if key != "dry_run"}
        return _checked_dry_run(path, await self.post(path, json={**body, "dry_run": True}, idempotent=True))

    async def fetch(self, url: str, *, dry_run: bool = False, **kwargs: Any) -> dict[str, Any]:
        return await self._billable("fetch", url, kwargs, dry_run)

    async def fetch_batch(self, urls: list[str], *, idempotency_key: str | None = None, **kwargs: Any) -> dict[str, Any]:
        """Read up to 10 URLs in one call. questions= takes one question for each URL, in the same order."""
        _refuse_dry_run("fetch_batch", kwargs, "price each URL with estimate('fetch', ...)")
        return await self.post("/fetch/batch", json={"urls": list(urls), **kwargs}, idempotent=True, idempotency_key=idempotency_key)

    async def scrape(self, url: str, *, dry_run: bool = False, **kwargs: Any) -> dict[str, Any]:
        return await self._billable("scrape", url, kwargs, dry_run)

    async def schema_assist(self, **kwargs: Any) -> dict[str, Any]:
        _refuse_dry_run("schema_assist", kwargs)
        key = kwargs.pop("idempotency_key", None)
        return await self.post("/schema/assist", json=kwargs, idempotent=True, idempotency_key=key)

    async def search_free(self, query: str, *, dry_run: bool = False, **kwargs: Any) -> dict[str, Any]:
        return await self._billable("search_free", query, kwargs, dry_run)

    async def search_content(self, query: str, *, full: bool | None = None, dry_run: bool = False, **kwargs: Any) -> dict[str, Any]:
        """Search and read the top results. Compact by default; full=True returns the full output."""
        if full is not None:
            kwargs["full"] = full
        return await self._billable("search_content", query, kwargs, dry_run)

    async def search_papers(self, query: str, *, source: str = "openalex", idempotency_key: str | None = None, **kwargs: Any) -> dict[str, Any]:
        """Search academic papers: {success, results, errors, ...}. An engine that failed is named in errors."""
        _refuse_dry_run("search_papers", kwargs, "see https://clawifi.dev/pricing")
        return await self.post("/academic/search", json={"query": query, "source": source, "envelope": True, **kwargs}, idempotent=True, idempotency_key=idempotency_key)

    async def extract(self, url: str, *, dry_run: bool = False, **kwargs: Any) -> dict[str, Any]:
        return await self._billable("extract", url, kwargs, dry_run)

    async def map(self, url: str, *, dry_run: bool = False, **kwargs: Any) -> dict[str, Any]:
        return await self._billable("map", url, kwargs, dry_run)

    async def crawl(self, seed_url: str, *, dry_run: bool = False, **kwargs: Any) -> dict[str, Any]:
        """Crawl and wait for the pages in one call. There is no crawl_id: use start_crawl for more than a few pages."""
        return await self._billable("crawl", seed_url, kwargs, dry_run)

    async def start_crawl(self, seed_url: str, *, idempotency_key: str | None = None, **kwargs: Any) -> dict[str, Any]:
        """Start a crawl in the background; follow it with poll_crawl(run["crawl_id"])."""
        _refuse_dry_run("start_crawl", kwargs, "price it with estimate('crawl', ...)")
        return await self.post("/crawls", json={"seed_url": seed_url, **kwargs}, idempotent=True, idempotency_key=idempotency_key)

    async def stop_crawl(self, crawl_id: str) -> dict[str, Any]:
        """Stop a background crawl; the pages read so far stay."""
        return await self.post(f"/crawls/{crawl_id}/stop")

    async def resume_crawl(self, crawl_id: str, *, idempotency_key: str | None = None) -> dict[str, Any]:
        """Go on with a stopped, interrupted or credits_exhausted crawl."""
        return await self.post(f"/crawls/{crawl_id}/resume", idempotent=True, idempotency_key=idempotency_key)

    async def delete_crawl(self, crawl_id: str) -> None:
        """Delete a background crawl and its record."""
        await self.request("DELETE", f"/crawls/{crawl_id}")

    async def create_job(self, operation: str, payload: dict[str, Any], *, idempotency_key: str | None = None) -> dict[str, Any]:
        return await self.post("/jobs", json={"operation": operation, "payload": payload}, idempotent=True, idempotency_key=idempotency_key)

    async def get_job(self, job_id: str) -> dict[str, Any]:
        return await self.get(f"/jobs/{job_id}")

    async def poll_job(self, job_id: str, *, interval_seconds: float = 0.5, timeout_seconds: float = 60.0) -> dict[str, Any]:
        return await _apoll(lambda: self.get_job(job_id), status_key="status", terminal=TERMINAL_JOB_STATUSES, interval_seconds=interval_seconds, timeout_seconds=timeout_seconds)

    async def get_crawl(self, crawl_id: str) -> dict[str, Any]:
        return await self.get(f"/crawls/{crawl_id}")

    async def poll_crawl(self, crawl_id: str, *, interval_seconds: float = 0.5, timeout_seconds: float = 60.0) -> dict[str, Any]:
        return await _apoll(lambda: self.get_crawl(crawl_id), status_key="status", terminal=TERMINAL_CRAWL_STATUSES, interval_seconds=interval_seconds, timeout_seconds=timeout_seconds)

    async def list_history(self, **params: Any) -> dict[str, Any]:
        return await self.get("/history", params=params)

    async def iter_history(self, **params: Any) -> AsyncIterator[dict[str, Any]]:
        async for item in _aiter_cursor(lambda cursor: self.list_history(**({**params, "cursor": cursor} if cursor else params)), "items"):
            yield item

    async def list_monitors(self, **params: Any) -> dict[str, Any]:
        return await self.get("/monitors", params=params)

    async def iter_monitors(self, **params: Any) -> AsyncIterator[dict[str, Any]]:
        async for item in _aiter_cursor(lambda cursor: self.list_monitors(**({**params, "cursor": cursor} if cursor else params)), "monitors"):
            yield item

    async def account(self) -> dict[str, Any]:
        return await self.get("/account/me")

    async def credits(self) -> dict[str, Any]:
        """balance is what can be spent now and monthly_credit_used what was spent this month. total_events and
        total_units count recorded calls (a free one too), not credits."""
        usage = await self.get("/usage")
        return _credits(usage, await self.account())

    async def billing_plans(self) -> dict[str, Any]:
        """Plans, credit packs and credit_costs (credits per operation). Needs no API key."""
        return await self.get("/billing/plans")


_VERSION = re.compile(r"^\s*v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(.*?)\s*$", re.I)
# What may follow X.Y.Z on a final release: a post-release (1.7.0.post1, 1.7.0-post2) and/or a local label (+abc).
_FINAL_SUFFIX = re.compile(r"^(?:[-_.]?post[-_.]?\d*)?(?:\+[a-z0-9.]+)?$", re.I)


def _version_tuple(version: str) -> tuple[int, int, int, int]:
    """(major, minor, patch, release) where release is 0 for a final or post release and -1 for anything else
    (1.7.0rc1, 1.7.0a1, 1.7.0b2, 1.7.0.dev3, an unknown suffix), so a pre-release sorts below its final release."""
    match = _VERSION.match(version or "")
    if not match:
        return (0, 0, 0, 0)
    major, minor, patch, suffix = match.groups()
    release = 0 if _FINAL_SUFFIX.match(suffix) else -1
    return (int(major), int(minor or 0), int(patch or 0), release)


_KEY_CHARS = re.compile(r"[\x21-\x7e]+")


def _clean_key(api_key: str | None) -> str | None:
    """The key without surrounding whitespace (a pasted newline), None when empty. A key with inner whitespace, a
    control character or a non-ASCII character is refused: it cannot be sent as a header, and the HTTP error it
    would cause quotes the header back. The message never contains the key."""
    if api_key is None:
        return None
    key = str(api_key).strip()
    if not key:
        return None
    if not _KEY_CHARS.fullmatch(key):
        raise ClawifiConfigError(
            "Clawifi API key contains whitespace, control or non-ASCII characters; check CLAWIFI_API_KEY "
            "(copy the key again without line breaks or spaces)"
        )
    return key


def _dry_run_flag(dry_run: Any) -> bool:
    """True only for the boolean True. False and None mean no dry_run key in the body; any other value is refused,
    because the API answers a non-boolean dry_run with 422 and treating "yes" as false would run and bill the call."""
    if dry_run is True:
        return True
    if dry_run is False or dry_run is None:
        return False
    raise TypeError(f"dry_run must be True or False, not {dry_run!r}")


def _checked_dry_run(path: str, result: dict[str, Any]) -> dict[str, Any]:
    """The dry-run answer, once it says dry_run: true and charged: 0. Anything else means the API ran the call."""
    if result.get("dry_run") is True and result.get("charged") == 0 and not isinstance(result.get("charged"), bool):
        return result
    raise ClawifiDryRunIgnoredError(
        f"POST {path} was sent as a dry run but the API ran the call instead (no dry_run: true and charged: 0 in "
        "the response); it may have been billed. Check credits and history before retrying.",
        response=result,
    )


def _refuse_dry_run(operation: str, body: dict[str, Any], reason: str = "it is not billed per call") -> None:
    """Drop a dry_run key on a route that cannot dry-run (the API would answer 422 even to false); refuse True."""
    if "dry_run" in body and _dry_run_flag(body.pop("dry_run")):
        raise ClawifiDryRunUnsupportedError(f"{operation} cannot be dry-run; {reason}")


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _backoff(attempt: int) -> float:
    ceiling = min(BACKOFF_MAX_SECONDS, BACKOFF_BASE_SECONDS * 2 ** min(attempt, 16))
    return random.uniform(ceiling / 2, ceiling)


def _warn_ignored_fields(method: str, path: str, names: list[str]) -> None:
    """Warn at the caller's line: the first frame outside this module."""
    level, frame = 1, sys._getframe()
    while frame.f_back is not None and frame.f_code.co_filename == __file__:
        level, frame = level + 1, frame.f_back
    warnings.warn(
        f"{method.upper()} /{path.strip('/')} does not know {', '.join(names)}: the API ignored it. Check the spelling.",
        ClawifiIgnoredFieldsWarning,
        stacklevel=level,
    )


def _credits(usage: dict[str, Any], account: dict[str, Any]) -> dict[str, Any]:
    balance = account.get("balance")  # None on a self-run API, which counts down from its monthly limit
    fields = ("plan", "monthly_credit_limit", "monthly_credit_used", "monthly_credit_remaining", "credit_renews_at")
    return {
        **usage,
        **{name: account[name] for name in fields if name in account},
        "balance": account.get("monthly_credit_remaining") if balance is None else balance,
    }


def _api_error(response: httpx.Response) -> ClawifiAPIError:
    """The error of a status of 400 or more. A gateway's HTML page has no JSON body, but its status counts as much."""
    try:
        payload = response.json()
    except ValueError:
        payload = None
    return ClawifiAPIError.from_response(
        response.status_code,
        payload if isinstance(payload, dict) else {},
        request_id=response.headers.get("X-Clawifi-Request-ID"),
        retry_after=parse_retry_after(response.headers.get("Retry-After")),
    )


def _decode_response(response: httpx.Response, key: str | None = None) -> dict[str, Any]:
    if not response.content.strip():  # 204: a DELETE that worked
        return {}
    try:
        payload = response.json()
    except ValueError as exc:
        kind = response.headers.get("Content-Type", "").split(";")[0]
        raise ClawifiTransportError(f"Clawifi response was not JSON{f' ({kind})' if kind else ''}", idempotency_key=key) from exc
    if not isinstance(payload, dict):
        raise ClawifiTransportError("Clawifi response JSON must be an object", idempotency_key=key)
    return payload


def _poll(fetch_status, *, status_key: str, terminal: set[str], interval_seconds: float, timeout_seconds: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    while True:
        payload = fetch_status()
        if str(payload.get(status_key)) in terminal:
            return payload
        if time.monotonic() >= deadline:
            raise TimeoutError("poll timed out")
        time.sleep(interval_seconds)


async def _apoll(fetch_status, *, status_key: str, terminal: set[str], interval_seconds: float, timeout_seconds: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    while True:
        payload = await fetch_status()
        if str(payload.get(status_key)) in terminal:
            return payload
        if time.monotonic() >= deadline:
            raise TimeoutError("poll timed out")
        await asyncio.sleep(interval_seconds)


def _iter_cursor(fetch_page, item_key: str) -> Iterator[dict[str, Any]]:
    cursor: str | None = None
    seen_cursors: set[str] = set()
    while True:
        page = fetch_page(cursor)
        yield from page.get(item_key, [])
        cursor = page.get("next_cursor")
        if not cursor or cursor in seen_cursors:
            break
        seen_cursors.add(cursor)


async def _aiter_cursor(fetch_page, item_key: str) -> AsyncIterator[dict[str, Any]]:
    cursor: str | None = None
    seen_cursors: set[str] = set()
    while True:
        page = await fetch_page(cursor)
        for item in page.get(item_key, []):
            yield item
        cursor = page.get("next_cursor")
        if not cursor or cursor in seen_cursors:
            break
        seen_cursors.add(cursor)
