from __future__ import annotations

import json

import httpx
import pytest
from mcp.server.fastmcp.exceptions import ToolError

from clawifi import mcp_server
from clawifi.client import Clawifi
from clawifi.errors import ClawifiAPIError, ClawifiDryRunUnsupportedError, ClawifiTransportError

HINTS = ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint")
EXPECTED = {
    "fetch": (True, False, True, True),
    "scrape": (True, False, True, True),
    "search_free": (True, False, True, True),
    "extract": (True, False, True, True),
    "map_site": (True, False, True, True),
    "crawl": (False, False, False, True),
    "start_crawl": (False, False, False, True),
    "search_content": (True, False, True, True),
    "estimate": (True, False, True, True),
    "create_job": (False, False, False, True),
    "get_crawl": (True, False, True, False),
    "get_job": (True, False, True, False),
    "account": (True, False, True, False),
    "credits": (True, False, True, False),
    "list_history": (True, False, True, False),
    "list_monitors": (True, False, True, False),
}


@pytest.mark.asyncio
async def test_every_tool_has_a_title_and_all_four_hints():
    tools = await mcp_server.mcp.list_tools()

    assert {tool.name for tool in tools} == set(EXPECTED)
    for tool in tools:
        assert tool.title and tool.title.strip(), tool.name
        assert tool.annotations is not None, tool.name
        hints = tuple(getattr(tool.annotations, hint) for hint in HINTS)
        assert None not in hints, tool.name
        assert hints == EXPECTED[tool.name], tool.name


@pytest.mark.asyncio
async def test_no_tool_is_destructive_and_titles_are_unique():
    tools = await mcp_server.mcp.list_tools()
    assert not any(tool.annotations.destructiveHint for tool in tools)
    assert len({tool.title for tool in tools}) == len(tools)


def test_version_is_the_same_everywhere():
    import json
    import re
    import tomllib
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
    server = json.loads((root / "server.json").read_text())
    assert server["version"] == version
    assert [package["version"] for package in server["packages"]] == [version]
    assert f'"clawifi/{version}"' in (root / "src/clawifi/client.py").read_text()
    assert f"clawifi-cli/{version} " in (root / "src/clawifi/cli.py").read_text()
    assert f'CLI_VERSION = "{version}"' in (root / "src/clawifi/cli.py").read_text()
    assert re.search(rf"^## {re.escape(version)} ", (root / "CHANGELOG.md").read_text(), re.M)


def test_the_registry_entry_starts_the_mcp_server():
    """A client joins runtimeHint and runtimeArguments into the command line. The package has two commands, and the one
    named like the package is the CLI, so the entry has to name the server, in the version of this release."""
    import json
    import tomllib
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    package = json.loads((root / "server.json").read_text())["packages"][0]
    line = [package["runtimeHint"]]
    for argument in package["runtimeArguments"]:
        line += [argument["name"], argument["value"]] if argument["type"] == "named" else [argument["value"]]
    assert line == ["uvx", "--from", f"clawifi=={project['version']}", "clawifi-mcp"]
    assert project["scripts"]["clawifi-mcp"] == "clawifi.mcp_server:run"


class _FakeEstimator:
    calls: list = []
    error: Exception | None = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def estimate(self, operation, **args):
        type(self).calls.append((operation, args))
        if type(self).error is not None:
            raise type(self).error
        return {"dry_run": True, "route": "POST /fetch", "estimate": {"minimum": 1, "maximum": 3, "raises": []}, "charged": 0}


@pytest.fixture
def estimator(monkeypatch):
    _FakeEstimator.calls = []
    _FakeEstimator.error = None
    monkeypatch.setattr(mcp_server, "_client", _FakeEstimator)
    return _FakeEstimator


@pytest.mark.asyncio
async def test_estimate_tool_has_its_title_and_hints():
    tool = next(tool for tool in await mcp_server.mcp.list_tools() if tool.name == "estimate")
    assert tool.title == "Estimate credits"
    assert tool.annotations.readOnlyHint is True
    assert tool.annotations.idempotentHint is True
    assert tool.annotations.destructiveHint is False
    assert tool.annotations.openWorldHint is True
    assert tool.inputSchema["required"] == ["operation"]


def test_estimate_tool_forwards_operation_and_args(estimator):
    result = mcp_server.estimate("fetch", {"url": "https://example.com", "force_browser": True})
    mcp_server.estimate("search_free", None)
    assert result["charged"] == 0
    assert estimator.calls == [("fetch", {"url": "https://example.com", "force_browser": True}), ("search_free", {})]


@pytest.mark.parametrize(
    "error,expected",
    [
        (ClawifiDryRunUnsupportedError("dry_run needs Clawifi API 1.7.0 or later"), "dry_run needs Clawifi API 1.7.0"),
        (ClawifiAPIError("Insufficient credits", status_code=402, code="insufficient_credits", request_id="req_1"), "status 402; code insufficient_credits; request_id req_1"),
        (ClawifiTransportError("connection refused"), "unreachable: connection refused"),
    ],
)
def test_estimate_tool_turns_errors_into_tool_errors(estimator, error, expected):
    estimator.error = error
    with pytest.raises(ToolError, match=expected):
        mcp_server.estimate("fetch", {"url": "https://example.com"})


@pytest.mark.asyncio
async def test_estimate_tool_error_reaches_the_client_as_an_error_result(estimator):
    estimator.error = ClawifiDryRunUnsupportedError("dry_run needs Clawifi API 1.7.0 or later; reports 1.6.3")
    with pytest.raises(ToolError, match="1.6.3"):
        await mcp_server.mcp.call_tool("estimate", {"operation": "fetch", "args": {"url": "https://example.com"}})


def test_estimate_tool_checks_operation_and_args_before_any_client_is_made(estimator):
    with pytest.raises(ToolError) as raised:
        mcp_server.estimate("nope")
    assert str(raised.value) == "unknown operation 'nope'; expected one of crawl, extract, fetch, map, scrape, search_content, search_free"
    with pytest.raises(ToolError, match="args.operation is not allowed"):
        mcp_server.estimate("fetch", {"url": "u", "operation": "crawl"})
    with pytest.raises(ToolError, match="args.dry_run is not allowed"):
        mcp_server.estimate("fetch", {"url": "u", "dry_run": "yes"})
    assert estimator.calls == []


def test_estimate_tool_does_not_dress_config_errors_up_as_operation_errors(monkeypatch):
    monkeypatch.setenv("CLAWIFI_API_KEY", "clawifi_live_SECRET\r\nX: y")
    monkeypatch.setattr(mcp_server, "_client", mcp_server.Clawifi)
    with pytest.raises(ValueError) as raised:
        mcp_server.estimate("fetch", {"url": "https://example.com"})
    assert "operation" not in str(raised.value) and "SECRET" not in str(raised.value)


# --- the tools through the MCP protocol layer, against a mock API ---------------------------------------------


@pytest.fixture
def api(monkeypatch):
    sent: list[tuple[str, str, dict | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        sent.append((request.method, request.url.path, body if request.method == "POST" else dict(request.url.params) or None))
        if request.url.path == "/product/manifest":
            return httpx.Response(200, json={"version": "1.7.0"})
        if body and body.get("dry_run") is True:
            return httpx.Response(200, json={"dry_run": True, "route": f"POST {request.url.path}", "estimate": {"minimum": 1, "maximum": 1, "raises": []}, "charged": 0})
        return httpx.Response(200, json={"ok": True, "params": dict(request.url.params)})

    monkeypatch.setattr(mcp_server, "_client", lambda: Clawifi(api_key="test-token", api_base="http://api.test", transport=httpx.MockTransport(handler)))
    return sent


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name,arguments",
    [
        ("scrape", {"url": "u", "dry_run": True}),
        ("scrape", {"url": "u", "dry_run": False}),
        ("scrape", {"url": "u", "options": {"dry_run": True}}),
        ("crawl", {"seed_url": "u", "dry_run": True}),
        ("crawl", {"seed_url": "u", "options": {"dry_run": "yes"}}),
        ("fetch", {"url": "u", "dry_run": "true"}),
        ("extract", {"url": "u", "options": {"dry_run": True}}),
        ("map_site", {"url": "u", "dry_run": 1}),
        ("search_free", {"query": "q", "dry_run": True}),
        ("create_job", {"operation": "fetch", "payload": {"url": "u", "dry_run": True}}),
        ("create_job", {"operation": "fetch", "payload": {"url": "u"}, "dry_run": True}),
    ],
)
async def test_dry_run_is_refused_on_every_billable_tool_and_nothing_is_sent(api, name, arguments):
    with pytest.raises(ToolError, match="use the estimate tool"):
        await mcp_server.mcp.call_tool(name, arguments)
    assert api == []


@pytest.mark.asyncio
async def test_extract_map_and_crawl_need_no_options_and_options_merge_at_the_top_level(api):
    await mcp_server.mcp.call_tool("extract", {"url": "https://example.com"})
    await mcp_server.mcp.call_tool("map_site", {"url": "https://example.com"})
    await mcp_server.mcp.call_tool("crawl", {"seed_url": "https://example.com"})
    await mcp_server.mcp.call_tool("crawl", {"seed_url": "https://example.com", "max_pages": 5, "options": {"robots_policy": "respect"}})
    await mcp_server.mcp.call_tool("extract", {"url": "https://example.com", "extraction_schema": {"title": {"type": "string"}}})
    await mcp_server.mcp.call_tool("scrape", {"url": "https://example.com", "formats": ["html"], "options": {"artifact_policy": "metadata_only"}})
    assert api == [
        ("POST", "/extract", {"url": "https://example.com"}),
        ("POST", "/map", {"url": "https://example.com"}),
        ("POST", "/crawl", {"seed_url": "https://example.com"}),
        ("POST", "/crawl", {"seed_url": "https://example.com", "max_pages": 5, "robots_policy": "respect"}),
        ("POST", "/extract", {"url": "https://example.com", "schema": {"title": {"type": "string"}}}),
        ("POST", "/scrape", {"url": "https://example.com", "formats": ["html"], "artifact_policy": "metadata_only"}),
    ]
    assert not any("kwargs" in (body or {}) or "options" in (body or {}) for _, _, body in api)


@pytest.mark.asyncio
async def test_no_tool_schema_has_a_kwargs_or_params_argument():
    for tool in await mcp_server.mcp.list_tools():
        properties = tool.inputSchema.get("properties", {})
        assert "kwargs" not in properties and "params" not in properties, tool.name
        assert not set(tool.inputSchema.get("required", [])) & {"kwargs", "params", "options"}, tool.name


@pytest.mark.asyncio
async def test_an_option_may_not_repeat_a_parameter(api):
    with pytest.raises(ToolError, match="options.url repeats"):
        await mcp_server.mcp.call_tool("fetch", {"url": "u", "options": {"url": "other"}})
    with pytest.raises(ToolError, match="options.max_pages repeats"):
        await mcp_server.mcp.call_tool("crawl", {"seed_url": "u", "max_pages": 2, "options": {"max_pages": 500}})
    assert api == []


@pytest.mark.asyncio
async def test_fetch_sends_content_scope_and_render_only_when_they_are_not_the_default(api):
    await mcp_server.mcp.call_tool("fetch", {"url": "https://example.com"})
    await mcp_server.mcp.call_tool("fetch", {"url": "https://example.com", "content_scope": "main", "render": "never"})
    await mcp_server.mcp.call_tool("fetch", {"url": "https://example.com", "content_scope": "full"})
    await mcp_server.mcp.call_tool("fetch", {"url": "https://example.com", "render": "auto", "query": "price", "top_k": 2})
    await mcp_server.mcp.call_tool("fetch", {"url": "https://example.com", "content_scope": "full", "render": "always", "options": {"force_browser": True}})
    assert api == [
        ("POST", "/fetch", {"url": "https://example.com", "timeout_seconds": 15}),
        ("POST", "/fetch", {"url": "https://example.com", "timeout_seconds": 15}),
        ("POST", "/fetch", {"url": "https://example.com", "timeout_seconds": 15, "content_scope": "full"}),
        ("POST", "/fetch", {"url": "https://example.com", "timeout_seconds": 15, "render": "auto", "query": "price", "top_k": 2}),
        ("POST", "/fetch", {"url": "https://example.com", "timeout_seconds": 15, "content_scope": "full", "render": "always", "force_browser": True}),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments,expected",
    [
        ({"url": "u", "content_scope": "whole"}, 'content_scope must be "main" or "full"'),
        ({"url": "u", "content_scope": ""}, 'content_scope must be "main" or "full"'),
        ({"url": "u", "render": "browser"}, 'render must be "never", "auto" or "always"'),
        ({"url": "u", "render": "Auto"}, 'render must be "never", "auto" or "always"'),
    ],
)
async def test_fetch_refuses_unknown_content_scope_and_render_values_before_anything_is_sent(api, arguments, expected):
    with pytest.raises(ToolError) as raised:
        await mcp_server.mcp.call_tool("fetch", arguments)
    assert str(raised.value).endswith(expected)  # FastMCP prefixes "Error executing tool fetch: "
    assert api == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "arguments,key",
    [
        ({"url": "u", "content_scope": "full", "options": {"content_scope": "main"}}, "content_scope"),
        ({"url": "u", "render": "auto", "options": {"render": "always"}}, "render"),
        # At the default too: the parameter is the only way to set them, so options cannot smuggle a second value in.
        ({"url": "u", "options": {"content_scope": "full"}}, "content_scope"),
        ({"url": "u", "render": "never", "options": {"render": "always"}}, "render"),
    ],
)
async def test_fetch_refuses_content_scope_and_render_repeated_in_options(api, arguments, key):
    with pytest.raises(ToolError, match=f"options.{key} repeats a parameter of this tool"):
        await mcp_server.mcp.call_tool("fetch", arguments)
    assert api == []


@pytest.mark.asyncio
async def test_fetch_and_search_free_descriptions_name_the_fields_and_the_docs():
    tools = {tool.name: tool for tool in await mcp_server.mcp.list_tools()}
    fetch = tools["fetch"]
    assert fetch.inputSchema["properties"]["content_scope"]["default"] == "main"
    assert fetch.inputSchema["properties"]["render"]["default"] == "never"
    assert fetch.inputSchema["required"] == ["url"]
    for field in ("data.title", "content_markdown", "content_text", "page_text_chars", "content_chars", "scope_used", "language", "content_status", "https://clawifi.dev/docs/fetch"):
        assert field in fetch.description, field
    for field in ("url, title, snippet, rank, provider", "published_at/modified_at", "cache_hit: true", "https://clawifi.dev/docs/search"):
        assert field in tools["search_free"].description, field
    assert "\n" not in fetch.description and "\n" not in tools["search_free"].description


@pytest.mark.asyncio
async def test_estimate_and_list_tools_through_call_tool(api):
    await mcp_server.mcp.call_tool("estimate", {"operation": "crawl", "args": {"seed_url": "https://example.com", "max_pages": 3}})
    await mcp_server.mcp.call_tool("list_history", {"limit": 5, "operation": "search_free"})
    await mcp_server.mcp.call_tool("list_monitors", {})
    assert api == [
        ("GET", "/product/manifest", None),
        ("POST", "/crawl", {"seed_url": "https://example.com", "max_pages": 3, "dry_run": True}),
        ("GET", "/history", {"limit": "5", "operation": "search_free"}),
        ("GET", "/monitors", None),
    ]


@pytest.mark.asyncio
async def test_api_error_text_in_a_tool_error_never_carries_a_key(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"code": "unauthorized", "message": "bad key clawifi_live_ABC123 (Bearer clawifi_live_ABC123)", "details": {}}})

    monkeypatch.setattr(mcp_server, "_client", lambda: Clawifi(api_key="clawifi_live_ABC123", api_base="http://api.test", transport=httpx.MockTransport(handler)))
    with pytest.raises(ToolError) as raised:
        await mcp_server.mcp.call_tool("account", {})
    assert "ABC123" not in str(raised.value)
    assert "clawifi_live_***" in str(raised.value) and "status 401" in str(raised.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name,arguments",
    [
        ("crawl", {"seed_url": "u", "kwargs": {"dry_run": True}}),
        ("scrape", {"url": "u", "kwargs": {"dry_run": "yes"}}),
        ("fetch", {"url": "u", "force_browsr": True}),
        ("list_history", {"params": {"limit": 1}}),
    ],
)
async def test_undeclared_arguments_are_refused_not_dropped(api, name, arguments):
    with pytest.raises(ToolError, match="does not take"):
        await mcp_server.mcp.call_tool(name, arguments)
    assert api == []


# --- answers that come late, fail or carry a warning --------------------------------------------------------------


def _answers(monkeypatch, *answers):
    """The tools against an API that gives these answers in turn; returns the requests it got."""
    sent: list[httpx.Request] = []
    monkeypatch.setattr("clawifi.client.time.sleep", lambda _seconds: None)

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        answer = answers[min(len(sent), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(mcp_server, "_client", lambda: Clawifi(api_key="k", api_base="http://api.test", transport=httpx.MockTransport(handler)))
    return sent


@pytest.mark.parametrize("call", [
    lambda: mcp_server.fetch("https://example.com"),
    lambda: mcp_server.scrape("https://example.com"),
    lambda: mcp_server.search_free("q"),
    lambda: mcp_server.search_content("q"),
    lambda: mcp_server.extract("https://example.com"),
    lambda: mcp_server.map_site("https://example.com"),
    lambda: mcp_server.crawl("https://example.com"),
    lambda: mcp_server.start_crawl("https://example.com"),
    lambda: mcp_server.create_job("fetch", {"url": "https://example.com"}),
])
def test_a_timed_out_call_is_asked_once_more_with_the_same_key(monkeypatch, call):
    sent = _answers(monkeypatch, httpx.ReadTimeout("timed out"), httpx.Response(200, json={"success": True}))
    assert call() == {"success": True}
    keys = [request.headers["Idempotency-Key"] for request in sent]
    assert len(keys) == 2 and keys[0] == keys[1]
    assert sent[0].content == sent[1].content


def test_a_call_that_times_out_twice_says_it_may_have_been_charged_and_gives_the_key(monkeypatch):
    sent = _answers(monkeypatch, httpx.ReadTimeout("timed out"))
    with pytest.raises(ToolError) as raised:
        mcp_server.crawl("https://example.com")
    assert len(sent) == 2
    assert "may have run and been charged" in str(raised.value)
    assert sent[0].headers["Idempotency-Key"] in str(raised.value)
    # the key works where the text says it goes
    sent = _answers(monkeypatch, httpx.Response(200, json={"success": True}))
    mcp_server.crawl("https://example.com", options={"idempotency_key": "key-1"})
    assert sent[0].headers["Idempotency-Key"] == "key-1" and b"idempotency_key" not in sent[0].content


def test_a_refused_connection_is_unreachable_and_not_called_charged(monkeypatch):
    _answers(monkeypatch, httpx.ConnectError("refused"))
    with pytest.raises(ToolError, match="unreachable: refused") as raised:
        mcp_server.fetch("https://example.com")
    assert "charged" not in str(raised.value)


def test_a_gateway_page_keeps_its_status_and_the_key(monkeypatch):
    sent = _answers(monkeypatch, httpx.Response(504, text="<html>504 Gateway Time-out</html>"))
    with pytest.raises(ToolError, match="status 504") as raised:
        mcp_server.fetch("https://example.com")
    assert sent[0].headers["Idempotency-Key"] in str(raised.value)


@pytest.mark.filterwarnings("ignore::clawifi.ClawifiIgnoredFieldsWarning")
def test_an_option_the_api_does_not_know_is_named_in_the_answer(monkeypatch):
    _answers(monkeypatch, httpx.Response(200, json={"success": True}, headers={"X-Clawifi-Ignored-Fields": "contentscope, querry"}))
    assert mcp_server.scrape("https://example.com", options={"contentscope": "full", "querry": "x"})["ignored_fields"] == ["contentscope", "querry"]


def test_fetch_gives_the_text_once_and_says_when_it_is_cut(monkeypatch):
    page = {"success": True, "data": {"title": "T", "content_markdown": "m" * 60, "content_text": "t" * 60, "content_chars": 60}}
    _answers(monkeypatch, httpx.Response(200, json=page))
    whole = mcp_server.fetch("https://example.com")["data"]
    assert whole == {"title": "T", "content_markdown": "m" * 60, "content_chars": 60}
    cut = mcp_server.fetch("https://example.com", max_chars=10)["data"]
    assert cut["content_markdown"] == "m" * 10 and cut["truncated"] is True and "10 of 60" in cut["truncated_note"]
    _answers(monkeypatch, httpx.Response(200, json={"success": True, "data": {"content_text": "only text"}}))
    assert mcp_server.fetch("https://example.com")["data"] == {"content_text": "only text"}
    with pytest.raises(ToolError, match="max_chars"):
        mcp_server.fetch("https://example.com", max_chars=0)


@pytest.mark.asyncio
async def test_start_crawl_gives_an_id_and_crawl_says_it_gives_none(api):
    tools = {tool.name: tool for tool in await mcp_server.mcp.list_tools()}
    assert "there is no crawl_id" in tools["crawl"].description and "crawl_id" in tools["start_crawl"].description
    await mcp_server.mcp.call_tool("start_crawl", {"seed_url": "https://example.com", "max_pages": 30})
    await mcp_server.mcp.call_tool("search_content", {"query": "q", "max_results": 3})
    await mcp_server.mcp.call_tool("search_free", {"query": "q", "max_results": 3, "time_range": "week"})
    assert api == [
        ("POST", "/crawls", {"seed_url": "https://example.com", "max_pages": 30}),
        ("POST", "/search/content", {"query": "q", "max_results": 3}),
        ("POST", "/search/free", {"query": "q", "max_results": 3, "time_range": "week"}),
    ]


def test_the_server_names_its_own_version():
    from clawifi import __version__

    assert mcp_server.mcp._mcp_server.create_initialization_options().server_version == __version__
