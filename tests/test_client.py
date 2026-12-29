from __future__ import annotations

import json
import warnings
from datetime import datetime, timezone

import httpx
import pytest

from clawifi import AsyncClawifi, Clawifi, ClawifiAPIError, ClawifiConfig, ClawifiDryRunIgnoredError, ClawifiDryRunUnsupportedError, ClawifiError, ClawifiIgnoredFieldsWarning, ClawifiTransportError
from clawifi.errors import parse_retry_after
from clawifi.testing import fixture_transport, load_fixture_manifest


def test_fixture_transport_drives_sync_resources():
    manifest = load_fixture_manifest()
    client = Clawifi(api_key="test-token", transport=fixture_transport())

    fetch = client.fetch("https://example.com")
    scrape = client.scrape("https://example.com", formats=["markdown"])
    schema = client.schema_assist(mode="infer", html="<title>Example</title>")
    account = client.account()
    credits = client.credits()

    assert fetch["success"] is True
    assert scrape["formats"]["markdown"] == "# Example Domain"
    assert schema["schema"]["properties"]["title"]["type"] == "string"
    assert account["monthly_credit_remaining"] == 975
    assert credits["total_units"] == 1
    assert "fetch" in manifest["operations"]


@pytest.mark.asyncio
async def test_async_client_is_contract_equivalent_to_sync_client():
    sync_client = Clawifi(api_key="test-token", transport=fixture_transport())
    async_client = AsyncClawifi(api_key="test-token", transport=fixture_transport())

    sync_payload = sync_client.search_free("agent memory")
    async_payload = await async_client.search_free("agent memory")
    await async_client.aclose()

    assert async_payload == sync_payload


def test_error_preserves_request_id_and_server_details():
    client = Clawifi(api_key="test-token", transport=fixture_transport(errors={"POST /fetch"}))

    with pytest.raises(ClawifiAPIError) as raised:
        client.fetch("https://example.com")

    assert raised.value.status_code == 422
    assert raised.value.request_id == "req_sdk_fixture"
    assert raised.value.details["suggested_action"].startswith("Fix the request")


def test_retries_only_idempotent_or_explicitly_retryable_operations():
    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(f"{request.method} {request.url.path}")
        if len(attempts) == 1:
            return httpx.Response(503, json={"error": {"code": "upstream_unavailable", "message": "try later", "details": {"request_id": "req_retry", "retryable": True}}})
        return httpx.Response(200, json={"ok": True})

    client = Clawifi(api_key="test-token", transport=httpx.MockTransport(handler), max_retries=1)

    assert client.get("/history") == {"ok": True}
    assert attempts == ["GET /history", "GET /history"]

    attempts.clear()
    with pytest.raises(ClawifiAPIError):
        client.post("/jobs", json={"operation": "fetch", "payload": {}})
    assert attempts == ["POST /jobs"]


def test_pollers_and_cursor_iterators_use_stable_json_contracts():
    client = Clawifi(api_key="test-token", transport=fixture_transport())

    assert client.poll_job("job_sdk_fixture", interval_seconds=0, timeout_seconds=1)["status"] == "succeeded"
    assert list(client.iter_history(limit=1))[0]["operation_id"] == "op_sdk_fixture"
    assert list(client.iter_monitors(limit=1))[0]["monitor_id"] == "mon_sdk_fixture"


def test_environment_config_reads_key_without_printing(monkeypatch):
    monkeypatch.setenv("CLAWIFI_API_KEY", "env-token")
    monkeypatch.setenv("CLAWIFI_API_BASE", "https://api.example.test")

    config = ClawifiConfig.from_env()

    assert config.api_key == "env-token"
    assert config.api_base == "https://api.example.test"
    assert "env-token" not in repr(config)


@pytest.mark.asyncio
async def test_async_context_manager_closes_client():
    async with AsyncClawifi(api_key="test-token", transport=fixture_transport()) as client:
        payload = await client.fetch("https://example.com")

    assert payload["success"] is True
    assert client.is_closed


def test_mcp_fetch_and_scrape_forward_the_question(monkeypatch):
    from clawifi import mcp_server

    calls = []

    class _Fake:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def fetch(self, url, **kwargs):
            calls.append(("fetch", url, kwargs))
            return {}

        def scrape(self, url, **kwargs):
            calls.append(("scrape", url, kwargs))
            return {}

    monkeypatch.setattr(mcp_server, "_client", _Fake)
    mcp_server.fetch("https://example.com", query="when", top_k=2)
    mcp_server.fetch("https://example.com")
    mcp_server.scrape("https://example.com", query="when", formats=["markdown"])
    mcp_server.scrape("https://example.com", query="  ")
    assert calls == [
        ("fetch", "https://example.com", {"timeout_seconds": 15, "query": "when", "top_k": 2}),
        ("fetch", "https://example.com", {"timeout_seconds": 15}),
        ("scrape", "https://example.com", {"formats": ["markdown"], "query": "when", "top_k": 5}),
        ("scrape", "https://example.com", {}),
    ]


def _api(manifest_version: str | None, calls: list[tuple[str, str, dict]], *, body: dict | None = None):
    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content) if request.content else {}
        calls.append((request.method, request.url.path, payload))
        if request.url.path == "/product/manifest":
            if manifest_version is None:
                return httpx.Response(404, json={"error": {"code": "http_error", "message": "Not Found", "details": {}}})
            return httpx.Response(200, json={"success": True, "version": manifest_version})
        return httpx.Response(200, json=body if body is not None else {"success": True, "data": payload})

    return httpx.MockTransport(handler)


ESTIMATE_BODY = {"dry_run": True, "route": "POST /fetch", "estimate": {"minimum": 1, "maximum": 3, "raises": ["browser_render"]}, "balance": 975, "would_402": False, "would_429": False, "binding_limit": None, "charged": 0}


def test_estimate_sends_dry_run_once_the_api_supports_it(monkeypatch):
    monkeypatch.delenv("CLAWIFI_API_KEY", raising=False)
    calls: list = []
    client = Clawifi(api_key="test-token", transport=_api("1.7.0", calls, body=ESTIMATE_BODY))

    result = client.estimate("fetch", url="https://example.com", force_browser=True)
    again = client.scrape("https://example.com", dry_run=True)

    assert result == ESTIMATE_BODY and again == ESTIMATE_BODY
    assert calls == [
        ("GET", "/product/manifest", {}),
        ("POST", "/fetch", {"url": "https://example.com", "force_browser": True, "dry_run": True}),
        ("POST", "/scrape", {"url": "https://example.com", "dry_run": True}),
    ]


@pytest.mark.parametrize("version", ["1.6.3", None, ""])
def test_dry_run_never_reaches_a_billable_route_on_an_older_api(monkeypatch, version):
    monkeypatch.delenv("CLAWIFI_API_KEY", raising=False)
    calls: list = []
    client = Clawifi(api_key="test-token", transport=_api(version, calls))

    with pytest.raises(ClawifiDryRunUnsupportedError, match="1.7.0"):
        client.estimate("crawl", seed_url="https://example.com")
    with pytest.raises(ClawifiDryRunUnsupportedError):
        client.fetch("https://example.com", dry_run=True)

    assert {path for _, path, _ in calls} == {"/product/manifest"}


def test_estimate_rejects_unknown_operations():
    client = Clawifi(api_key="test-token", transport=_api("1.7.0", []))
    with pytest.raises(ValueError, match="unknown operation"):
        client.estimate("delete_everything")


@pytest.mark.asyncio
async def test_async_estimate_and_dry_run_match_sync(monkeypatch):
    monkeypatch.delenv("CLAWIFI_API_KEY", raising=False)
    calls: list = []
    async with AsyncClawifi(api_key="test-token", transport=_api("1.7.1", calls, body=ESTIMATE_BODY)) as client:
        assert await client.estimate("search_content", query="agent memory") == ESTIMATE_BODY
        assert await client.map("https://example.com", dry_run=True) == ESTIMATE_BODY
    assert [path for _, path, _ in calls] == ["/product/manifest", "/search/content", "/map"]

    old_calls: list = []
    async with AsyncClawifi(api_key="test-token", transport=_api("1.6.3", old_calls)) as client:
        with pytest.raises(ClawifiDryRunUnsupportedError):
            await client.extract("https://example.com", dry_run=True)
    assert [path for _, path, _ in old_calls] == ["/product/manifest"]


def test_search_content_passes_full_through_only_when_set():
    calls: list = []
    client = Clawifi(api_key="test-token", transport=_api("1.6.3", calls))

    client.search_content("agent memory")
    client.search_content("agent memory", full=True, max_results=3)
    client.search_content("agent memory", full=False)

    assert [body for _, _, body in calls] == [
        {"query": "agent memory"},
        {"query": "agent memory", "max_results": 3, "full": True},
        {"query": "agent memory", "full": False},
    ]


def test_freshness_fields_pass_through_untouched():
    envelope = {"success": True, "data": {"text": "x", "published_at": "2026-10-01T00:00:00Z", "modified_at": None, "fetched_at": "2026-10-21T12:00:00Z"}}
    client = Clawifi(api_key="test-token", transport=_api("1.7.0", [], body=envelope))
    assert client.fetch("https://example.com") == envelope


RATE_LIMITED = {"error": {"code": "rate_limited", "message": "Slow down", "details": {"request_id": "req_429", "limit_scope": "address", "retryable": True}}}


def test_429_exposes_retry_after_and_limit_scope():
    client = Clawifi(
        api_key="test-token",
        max_retries=2,
        transport=httpx.MockTransport(lambda request: httpx.Response(429, json=RATE_LIMITED, headers={"Retry-After": "30"})),
    )

    with pytest.raises(ClawifiAPIError) as raised:
        client.get("/history")

    assert raised.value.status_code == 429
    assert raised.value.retry_after == 30.0
    assert raised.value.limit_scope == "address"
    assert raised.value.request_id == "req_429"


def test_short_retry_after_is_honoured_before_retrying(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr("clawifi.client.time.sleep", slept.append)
    responses = iter([httpx.Response(429, json=RATE_LIMITED, headers={"Retry-After": "2"}), httpx.Response(200, json={"ok": True})])
    client = Clawifi(api_key="test-token", max_retries=1, transport=httpx.MockTransport(lambda request: next(responses)))

    assert client.get("/history") == {"ok": True}
    assert slept == [2.0]


def test_long_retry_after_is_not_waited_out(monkeypatch):
    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request.url.path)
        return httpx.Response(429, json=RATE_LIMITED, headers={"Retry-After": "3600"})

    monkeypatch.setattr("clawifi.client.time.sleep", lambda seconds: pytest.fail("should not sleep"))
    client = Clawifi(api_key="test-token", max_retries=2, transport=httpx.MockTransport(handler))
    with pytest.raises(ClawifiAPIError) as raised:
        client.get("/history")
    assert attempts == ["/history"]
    assert raised.value.retry_after == 3600.0


def test_parse_retry_after_handles_seconds_dates_and_junk():
    now = datetime(2026, 10, 21, 12, 0, 0, tzinfo=timezone.utc)
    assert parse_retry_after("7", now=now) == 7.0
    assert parse_retry_after("Wed, 21 Oct 2026 12:00:45 GMT", now=now) == 45.0
    assert parse_retry_after("Wed, 21 Oct 2026 11:00:00 GMT", now=now) == 0.0
    assert parse_retry_after("soon", now=now) is None
    assert parse_retry_after(None) is None
    assert ClawifiAPIError("x").limit_scope is None


def test_billing_plans_returns_credit_costs_without_a_key(monkeypatch):
    monkeypatch.delenv("CLAWIFI_API_KEY", raising=False)
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"credit_costs": [{"operation": "search", "credits": 1, "unit": "call"}]})

    client = Clawifi(transport=httpx.MockTransport(handler))
    assert client.billing_plans()["credit_costs"][0]["operation"] == "search"
    assert seen[0].url.path == "/billing/plans"
    assert "authorization" not in seen[0].headers


BILLABLE_CALLS = [
    ("fetch", "https://example.com", "/fetch"),
    ("scrape", "https://example.com", "/scrape"),
    ("extract", "https://example.com", "/extract"),
    ("map", "https://example.com", "/map"),
    ("crawl", "https://example.com", "/crawl"),
    ("search_free", "agent memory", "/search/free"),
    ("search_content", "agent memory", "/search/content"),
]


@pytest.mark.parametrize("method,first,path", BILLABLE_CALLS)
def test_a_normal_call_sends_no_dry_run_key(method, first, path):
    calls: list = []
    client = Clawifi(api_key="test-token", transport=_api("1.7.0", calls))

    getattr(client, method)(first)
    getattr(client, method)(first, dry_run=False)

    assert [p for _, p, _ in calls] == [path, path]
    assert all("dry_run" not in body for _, _, body in calls)


def test_a_normal_fetch_body_has_no_dry_run_key_and_dry_run_false_sends_nothing():
    calls: list = []
    client = Clawifi(api_key="test-token", transport=_api("1.7.0", calls))

    client.fetch("https://example.com", timeout_seconds=15)
    client.fetch("https://example.com", dry_run=False)

    assert calls == [
        ("POST", "/fetch", {"url": "https://example.com", "timeout_seconds": 15}),
        ("POST", "/fetch", {"url": "https://example.com"}),
    ]


@pytest.mark.parametrize("value", [1, 0, "true", "false", "yes", [], {}])
def test_a_non_boolean_dry_run_is_refused_before_anything_is_sent(value):
    calls: list = []
    client = Clawifi(api_key="test-token", transport=_api("1.7.0", calls))
    with pytest.raises(TypeError, match="dry_run must be True or False"):
        client.fetch("https://example.com", dry_run=value)
    assert calls == []


def test_dry_run_is_sent_as_the_json_boolean_true():
    calls: list = []
    client = Clawifi(api_key="test-token", transport=_api("1.7.0", calls, body=ESTIMATE_BODY))
    client.fetch("https://example.com", dry_run=True)
    client.estimate("search_free", query="q", dry_run=False)
    raw = [body for _, path, body in calls if path != "/product/manifest"]
    assert raw == [{"url": "https://example.com", "dry_run": True}, {"query": "q", "dry_run": True}]
    assert all(body["dry_run"] is True for body in raw)


def test_schema_assist_never_sends_dry_run():
    calls: list = []
    client = Clawifi(api_key="test-token", transport=_api("1.7.0", calls))
    client.schema_assist(mode="infer", html="<p>x</p>", dry_run=False)
    assert calls == [("POST", "/schema/assist", {"mode": "infer", "html": "<p>x</p>"})]
    with pytest.raises(ClawifiDryRunUnsupportedError):
        client.schema_assist(mode="infer", html="<p>x</p>", dry_run=True)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_async_normal_calls_send_no_dry_run_key():
    calls: list = []
    async with AsyncClawifi(api_key="test-token", transport=_api("1.7.0", calls)) as client:
        await client.fetch("https://example.com")
        await client.crawl("https://example.com", dry_run=False)
        await client.schema_assist(mode="infer", dry_run=False)
        with pytest.raises(TypeError):
            await client.scrape("https://example.com", dry_run="true")
    assert [path for _, path, _ in calls] == ["/fetch", "/crawl", "/schema/assist"]
    assert all("dry_run" not in body for _, _, body in calls)


@pytest.mark.parametrize("version", ["1.7.0rc1", "1.7.0a1", "1.7.0b2", "1.7.0.dev3", "1.7.0-rc.1", "1.6.9", "1.6.99", "0.9.0", "1.7.0weird"])
def test_pre_releases_and_older_versions_sort_below_1_7_0(version):
    from clawifi.client import DRY_RUN_MIN_API_VERSION, _version_tuple

    assert _version_tuple(version) < (*DRY_RUN_MIN_API_VERSION, 0)
    calls: list = []
    client = Clawifi(api_key="test-token", transport=_api(version, calls))
    with pytest.raises(ClawifiDryRunUnsupportedError):
        client.estimate("fetch", url="https://example.com")
    assert [path for _, path, _ in calls] == ["/product/manifest"]


@pytest.mark.parametrize("version", ["1.7.0", "v1.7.0", "1.7.0.post1", "1.7.0-post2", "1.7.0+build.5", "1.7.1", "1.10.0", "2.0.0", "1.8"])
def test_final_and_post_releases_from_1_7_0_pass(version):
    from clawifi.client import DRY_RUN_MIN_API_VERSION, _version_tuple

    assert _version_tuple(version) >= (*DRY_RUN_MIN_API_VERSION, 0)
    calls: list = []
    client = Clawifi(api_key="test-token", transport=_api(version, calls, body=ESTIMATE_BODY))
    assert client.estimate("fetch", url="https://example.com") == ESTIMATE_BODY


def test_version_ordering_is_numeric_not_lexical():
    from clawifi.client import _version_tuple

    assert _version_tuple("1.10.0") > _version_tuple("1.9.0")
    assert _version_tuple("1.7.0rc1") < _version_tuple("1.7.0") == _version_tuple("1.7.0.post1")
    assert _version_tuple("") == (0, 0, 0, 0)


@pytest.mark.parametrize("raw,expected", [("clawifi_live_SECRET123\n", "clawifi_live_SECRET123"), ("  clawifi_live_SECRET123 ", "clawifi_live_SECRET123"), ("\t\n", None), ("", None)])
def test_api_key_is_stripped(monkeypatch, raw, expected):
    assert Clawifi(api_key=raw, transport=_api("1.7.0", [])).config.api_key == expected
    monkeypatch.setenv("CLAWIFI_API_KEY", raw)
    assert ClawifiConfig.from_env().api_key == expected
    assert Clawifi(transport=_api("1.7.0", [])).config.api_key == expected


@pytest.mark.parametrize("raw", ["clawifi_live_SECRETé", "clawifi_live_SECRET\r\nX: y", "clawifi_live_SEC RET", "clawifi_live_SECRET\x00"])
def test_a_key_with_inner_whitespace_or_control_characters_is_refused_without_echoing_it(monkeypatch, raw):
    with pytest.raises(ValueError) as raised:
        Clawifi(api_key=raw, transport=_api("1.7.0", []))
    assert "SECRET" not in str(raised.value)
    if "\x00" in raw:
        return  # the environment cannot hold a NUL
    monkeypatch.setenv("CLAWIFI_API_KEY", raw)
    with pytest.raises(ValueError) as raised:
        ClawifiConfig.from_env()
    assert "SECRET" not in str(raised.value)


def test_transport_and_api_error_text_is_redacted():
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.LocalProtocolError(f"Illegal header value b'{request.headers['authorization']}'")

    client = Clawifi(api_key="clawifi_live_SECRET123", transport=httpx.MockTransport(broken), max_retries=0)
    with pytest.raises(ClawifiError) as raised:
        client.fetch("https://example.com")
    assert "SECRET123" not in str(raised.value) and "Bearer ***" in str(raised.value)

    echo = {"error": {"code": "unauthorized", "message": "key clawifi_test_SECRET456 rejected", "details": {}}}
    client = Clawifi(api_key="k", transport=httpx.MockTransport(lambda request: httpx.Response(401, json=echo)), max_retries=0)
    with pytest.raises(ClawifiAPIError) as raised:
        client.account()
    assert str(raised.value) == "key clawifi_test_*** rejected"


@pytest.mark.parametrize(
    "body",
    [
        {"success": True, "data": {"text": "the page"}},  # an old node ran the call
        {"dry_run": True, "charged": 3},
        {"dry_run": True},
        {"dry_run": "true", "charged": 0},
        {"dry_run": True, "charged": False},
    ],
)
def test_a_dry_run_the_api_did_not_honour_is_reported_as_possibly_billed(body):
    client = Clawifi(api_key="test-token", transport=_api("1.7.0", [], body=body))
    with pytest.raises(ClawifiDryRunIgnoredError, match="may have been billed") as raised:
        client.estimate("fetch", url="https://example.com")
    assert raised.value.response == body
    with pytest.raises(ClawifiDryRunIgnoredError):
        client.crawl("https://example.com", dry_run=True)


@pytest.mark.asyncio
async def test_async_dry_run_is_verified_too():
    async with AsyncClawifi(api_key="test-token", transport=_api("1.7.0", [], body={"success": True})) as client:
        with pytest.raises(ClawifiDryRunIgnoredError):
            await client.scrape("https://example.com", dry_run=True)
        assert await client.scrape("https://example.com") == {"success": True}


def test_default_api_base_is_clawifi_dev_and_the_old_host_is_used_unchanged(monkeypatch):
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json={"credit_costs": []})

    monkeypatch.delenv("CLAWIFI_API_BASE", raising=False)
    Clawifi(transport=httpx.MockTransport(handler)).billing_plans()
    monkeypatch.setenv("CLAWIFI_API_BASE", "https://api.clawifi.qzz.io/")
    Clawifi(transport=httpx.MockTransport(handler)).billing_plans()
    Clawifi(api_base="https://api.clawifi.qzz.io", transport=httpx.MockTransport(handler)).billing_plans()
    assert seen == ["https://api.clawifi.dev/billing/plans", "https://api.clawifi.qzz.io/billing/plans", "https://api.clawifi.qzz.io/billing/plans"]


def test_no_source_file_points_at_the_old_hosts():
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "src" / "clawifi"
    assert [path.name for path in src.glob("*.py") if "qzz" in path.read_text()] == []


def _keys(monkeypatch, answers):
    """A client whose API gives the answers in turn, and the Idempotency-Key and body of each request it got."""
    monkeypatch.setattr("clawifi.client.time.sleep", lambda _seconds: None)
    sent: list[tuple[str | None, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append((request.headers.get("Idempotency-Key"), json.loads(request.content or b"{}")))
        answer = answers[min(len(sent), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    return Clawifi(api_key="k", transport=httpx.MockTransport(handler)), sent


def _in_progress():
    return httpx.Response(409, headers={"Retry-After": "2"}, json={"error": {"code": "idempotency_key_in_progress", "message": "running"}})


def test_every_attempt_of_a_call_carries_the_same_key_and_the_next_call_a_new_one(monkeypatch):
    client, sent = _keys(monkeypatch, [httpx.Response(503, json={}), httpx.Response(200, json={"job_id": "j1"})])
    assert client.create_job("fetch", {"url": "https://example.com"}) == {"job_id": "j1"}
    client.fetch("https://example.com")
    keys = [key for key, _ in sent]
    assert keys[0] and keys[0] == keys[1] != keys[2]


def test_a_read_sends_no_key(monkeypatch):
    client, sent = _keys(monkeypatch, [httpx.Response(200, json={})])
    client.get_job("j1")
    assert sent[0][0] is None


def test_a_retry_waits_for_the_attempt_that_still_runs(monkeypatch):
    client, sent = _keys(monkeypatch, [httpx.Response(504, json={}), *[_in_progress()] * 5, httpx.Response(200, json={"success": True})])
    assert client.fetch("https://example.com") == {"success": True}
    assert len(sent) == 7 and len({key for key, _ in sent}) == 1


def test_the_wait_for_a_running_attempt_ends_and_gives_the_key(monkeypatch):
    client, sent = _keys(monkeypatch, [_in_progress()])
    clock = iter(range(0, 1000, 50))
    monkeypatch.setattr("clawifi.client.time.monotonic", lambda: float(next(clock)))
    with pytest.raises(ClawifiAPIError) as raised:
        client.fetch("https://example.com")
    assert raised.value.code == "idempotency_key_in_progress" and raised.value.idempotency_key == sent[0][0]


def test_a_timed_out_call_can_be_asked_again_with_its_key(monkeypatch):
    client, sent = _keys(monkeypatch, [httpx.ReadTimeout("timed out"), httpx.Response(200, json={"success": True})])
    with pytest.raises(ClawifiError) as raised:
        client.fetch("https://example.com")
    assert client.fetch("https://example.com", idempotency_key=raised.value.idempotency_key) == {"success": True}
    assert sent[0][0] == sent[1][0] and sent[1][1] == {"url": "https://example.com"}


@pytest.mark.asyncio
async def test_the_async_client_keeps_one_key_and_waits_too(monkeypatch):
    async def no_wait(_seconds):
        return None

    monkeypatch.setattr("clawifi.client.asyncio.sleep", no_wait)
    answers = [httpx.Response(503, json={}), _in_progress(), httpx.Response(200, json={"job_id": "j1"})]
    keys: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        keys.append(request.headers.get("Idempotency-Key"))
        return answers[len(keys) - 1]

    async with AsyncClawifi(api_key="k", transport=httpx.MockTransport(handler)) as client:
        assert await client.create_job("fetch", {}) == {"job_id": "j1"}
    assert len(keys) == 3 and keys[0] and len(set(keys)) == 1


def test_polling_ends_on_an_interrupted_job_and_a_crawl_out_of_credits(monkeypatch):
    client, _ = _keys(monkeypatch, [httpx.Response(200, json={"status": "interrupted"}), httpx.Response(200, json={"status": "credits_exhausted"})])
    assert client.poll_job("j1", timeout_seconds=0)["status"] == "interrupted"
    assert client.poll_crawl("c1", timeout_seconds=0)["status"] == "credits_exhausted"


@pytest.mark.parametrize("call", [
    lambda c, k: c.fetch("https://example.com", idempotency_key=k),
    lambda c, k: c.scrape("https://example.com", idempotency_key=k),
    lambda c, k: c.extract("https://example.com", idempotency_key=k),
    lambda c, k: c.map("https://example.com", idempotency_key=k),
    lambda c, k: c.crawl("https://example.com", idempotency_key=k),
    lambda c, k: c.search_free("q", idempotency_key=k),
    lambda c, k: c.search_content("q", idempotency_key=k),
    lambda c, k: c.schema_assist(url="https://example.com", idempotency_key=k),
    lambda c, k: c.create_job("fetch", {}, idempotency_key=k),
])
def test_every_method_sends_the_callers_key_as_the_header_and_not_in_the_body(monkeypatch, call):
    client, sent = _keys(monkeypatch, [httpx.Response(200, json={})])
    call(client, "key-1")
    assert sent[0][0] == "key-1" and "idempotency_key" not in sent[0][1]


# --- gateway errors, dropped connections, waits, time limits ------------------------------------------------------


@pytest.mark.parametrize("status", [502, 503, 504])
@pytest.mark.parametrize("body", ["<html>Bad gateway</html>", ""])
def test_a_gateway_error_that_is_not_json_is_retried_after_a_pause_and_keeps_its_status(monkeypatch, status, body):
    client, sent = _keys(monkeypatch, [httpx.Response(status, text=body), httpx.Response(200, json={"success": True})])
    slept: list[float] = []
    monkeypatch.setattr("clawifi.client.time.sleep", slept.append)
    assert client.fetch("https://example.com") == {"success": True}
    assert len(sent) == 2 and sent[0][0] == sent[1][0]
    assert len(slept) == 1 and 0.25 <= slept[0] <= 0.5

    client, sent = _keys(monkeypatch, [httpx.Response(status, text=body)])
    monkeypatch.setattr("clawifi.client.time.sleep", slept.append)
    slept.clear()
    with pytest.raises(ClawifiAPIError, match=f"HTTP {status}") as raised:
        client.fetch("https://example.com")
    assert raised.value.status_code == status and raised.value.idempotency_key == sent[0][0]
    assert len(sent) == 3 and slept[0] <= 0.5 <= slept[1] <= 1.0


def test_a_404_that_is_not_json_is_an_api_error_and_not_retried(monkeypatch):
    client, sent = _keys(monkeypatch, [httpx.Response(404, text="nope")])
    with pytest.raises(ClawifiAPIError) as raised:
        client.account()
    assert raised.value.status_code == 404 and len(sent) == 1


@pytest.mark.parametrize("error", [httpx.ConnectError("refused"), httpx.RemoteProtocolError("Server disconnected"), httpx.ReadError("reset")])
def test_a_lost_connection_is_tried_again_only_when_a_repeat_is_safe(monkeypatch, error):
    client, sent = _keys(monkeypatch, [error, httpx.Response(200, json={"success": True})])
    assert client.fetch("https://example.com") == {"success": True}
    assert len(sent) == 2 and sent[0][0] == sent[1][0]
    client, sent = _keys(monkeypatch, [error])
    with pytest.raises(ClawifiTransportError):
        client.post("/webhooks", json={})
    assert len(sent) == 1


@pytest.mark.asyncio
async def test_the_async_client_retries_a_gateway_page_and_a_lost_connection(monkeypatch):
    slept: list[float] = []

    async def note(seconds):
        slept.append(seconds)

    monkeypatch.setattr("clawifi.client.asyncio.sleep", note)
    answers = [httpx.Response(502, text="<html>"), httpx.ConnectError("refused"), httpx.Response(200, json={"success": True})]

    def handler(request: httpx.Request) -> httpx.Response:
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    async with AsyncClawifi(api_key="k", transport=httpx.MockTransport(handler)) as client:
        assert await client.fetch("https://example.com") == {"success": True}
    assert len(slept) == 2 and all(seconds > 0 for seconds in slept)


def test_an_empty_success_is_an_empty_answer_and_a_stream_is_named(monkeypatch):
    client, _ = _keys(monkeypatch, [httpx.Response(204)])
    assert client.request("DELETE", "/webhooks/w1") == {}
    assert client.delete_crawl("c1") is None
    client, _ = _keys(monkeypatch, [httpx.Response(200, text="event: done", headers={"Content-Type": "text/event-stream; charset=utf-8"})])
    with pytest.raises(ClawifiTransportError, match="text/event-stream"):
        client.get("/jobs/j1/events")


def _read_limits(monkeypatch, **settings):
    """What each call lets the API take, as httpx was told; {(path): seconds}."""
    monkeypatch.delenv("CLAWIFI_TIMEOUT", raising=False)
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.extensions["timeout"])
        return httpx.Response(200, json={})

    return Clawifi(api_key="k", transport=httpx.MockTransport(handler), **settings), seen


def test_the_client_waits_longer_than_the_call_lets_the_api_take(monkeypatch):
    client, seen = _read_limits(monkeypatch)
    client.fetch("https://example.com", timeout_seconds=60)
    client.fetch("https://example.com", timeout_seconds=5)
    client.fetch("https://example.com", render="always")
    client.crawl("https://example.com", timeout_seconds=60)
    client.crawl("https://example.com", deadline_seconds=200)
    client.search_content("q")
    client.search_free("q")
    assert [limit["read"] for limit in seen] == [70, 30, 130, 240, 240, 240, 30]
    assert {limit["connect"] for limit in seen} == {30}  # a server that is down is still noticed at once


def test_a_timeout_the_caller_chose_is_kept_unless_the_call_allows_the_api_more(monkeypatch):
    client, seen = _read_limits(monkeypatch, timeout=5)
    client.crawl("https://example.com")
    client.fetch("https://example.com", timeout_seconds=60)
    monkeypatch.setenv("CLAWIFI_TIMEOUT", "300")
    Clawifi(api_key="k", transport=client._client._transport).crawl("https://example.com")
    assert [limit["read"] for limit in seen] == [5, 70, 300]


def test_fields_the_api_ignored_are_warned_about_at_the_callers_line(monkeypatch):
    client, _ = _keys(monkeypatch, [httpx.Response(200, json={"success": True}, headers={"X-Clawifi-Ignored-Fields": "contentscope"}), httpx.Response(200, json={})])
    with pytest.warns(ClawifiIgnoredFieldsWarning, match="POST /fetch does not know contentscope") as caught:
        assert client.fetch("https://example.com", contentscope="full") == {"success": True}
    assert caught[0].filename == __file__
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        client.fetch("https://example.com")


def test_credits_has_the_balance_beside_the_usage_totals():
    credits = Clawifi(api_key="k", transport=fixture_transport()).credits()
    assert credits["balance"] == 975 and credits["monthly_credit_used"] == 25 and credits["total_events"] == 1


@pytest.mark.asyncio
async def test_background_crawls_batches_and_papers(monkeypatch):
    seen: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, json.loads(request.content or b"{}")))
        return httpx.Response(204) if request.method == "DELETE" else httpx.Response(202, json={"crawl_id": "c1", "status": "succeeded"})

    expected = [
        ("POST", "/crawls", {"seed_url": "https://example.com", "max_pages": 30}),
        ("POST", "/crawls/c1/stop", {}),
        ("POST", "/crawls/c1/resume", {}),
        ("DELETE", "/crawls/c1", {}),
        ("POST", "/fetch/batch", {"urls": ["https://a.example", "https://b.example"], "questions": ["x", "y"]}),
        ("POST", "/academic/search", {"query": "memory", "source": "openalex", "envelope": True, "max_results": 3}),
    ]
    client = Clawifi(api_key="k", transport=httpx.MockTransport(handler))
    assert client.start_crawl("https://example.com", max_pages=30)["crawl_id"] == "c1"
    client.stop_crawl("c1"), client.resume_crawl("c1"), client.delete_crawl("c1")
    client.fetch_batch(["https://a.example", "https://b.example"], questions=["x", "y"])
    client.search_papers("memory", max_results=3)
    assert seen == expected
    with pytest.raises(ClawifiDryRunUnsupportedError):
        client.start_crawl("https://example.com", dry_run=True)
    seen.clear()
    async with AsyncClawifi(api_key="k", transport=httpx.MockTransport(handler)) as client:
        await client.start_crawl("https://example.com", max_pages=30)
        await client.stop_crawl("c1")
        await client.resume_crawl("c1")
        await client.delete_crawl("c1")
        await client.fetch_batch(["https://a.example", "https://b.example"], questions=["x", "y"])
        await client.search_papers("memory", max_results=3)
    assert seen == expected


def test_a_key_that_cannot_be_sent_is_a_clawifi_error():
    with pytest.raises(ClawifiError):
        Clawifi(api_key="clawifi_live_SEC RET")


def test_the_fixtures_ship_with_the_package():
    import clawifi
    from clawifi.testing import fixture_root

    assert fixture_root().is_relative_to(next(iter(clawifi.__path__)))
    client = Clawifi(api_key="k", transport=fixture_transport())
    assert client.poll_crawl(client.start_crawl("https://example.com")["crawl_id"], timeout_seconds=1)["status"] == "succeeded"
