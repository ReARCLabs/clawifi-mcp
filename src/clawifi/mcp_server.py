from __future__ import annotations

import os
from typing import Annotated, Any, Callable

import httpx
from mcp.types import ToolAnnotations
from pydantic import Field

from clawifi import __version__
from clawifi.client import ESTIMATE_ROUTES, RECONNECT_ERRORS, Clawifi
from clawifi.errors import ClawifiAPIError, ClawifiConfigError, ClawifiError, ClawifiTransportError, redact

try:  # mcp 2 renamed FastMCP to MCPServer
    from mcp.server.mcpserver import MCPServer as _Server
    from mcp.server.mcpserver.exceptions import ToolError

    _NAMED: dict[str, Any] = {"version": __version__}  # else initialize names no version
except ModuleNotFoundError:
    from mcp.server.fastmcp import FastMCP as _Server
    from mcp.server.fastmcp.exceptions import ToolError

    _NAMED = {}


class _StrictServer(_Server):
    """The library's server, but it refuses arguments a tool does not declare. The library drops them, so
    {"kwargs": {"dry_run": true}} (the 0.3.0 pre-release schema) or a misspelt option would run the call as if it had
    not been given."""

    async def call_tool(self, name: str, arguments: dict[str, Any], *context: Any) -> Any:
        # by_alias: the attribute is inputSchema in mcp 1 and input_schema in mcp 2, the protocol's name is the same
        tools = [tool.model_dump(by_alias=True) for tool in await self.list_tools()]
        declared = {tool["name"]: set(tool["inputSchema"].get("properties", {})) for tool in tools}
        if name in declared:
            unknown = sorted(set(arguments or {}) - declared[name])
            if unknown:
                hint = " (put other API fields in options)" if "options" in declared[name] else ""
                raise ToolError(f"{name} does not take {', '.join(unknown)}{hint}; nothing was sent")
        try:
            return await super().call_tool(name, arguments, *context)
        except ToolError as exc:
            # mcp 2.4 keeps the text of any other exception from the client, and this one says what is wrong with the key
            if isinstance(exc.__cause__, ClawifiConfigError):
                raise ToolError(f"Error executing tool {name}: {exc.__cause__}") from exc.__cause__
            raise


mcp = _StrictServer("clawifi", **_NAMED)
if not _NAMED:  # mcp 1 has no parameter for it, and initialize would name the version of the mcp library
    mcp._mcp_server.version = __version__

# Reads of the open web: they change nothing, and repeating one gives the same answer (they are still billed,
# like the hosted server's fetch_url, scrape_url, search_free and map_site, which carry the same hints).
WEB_READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
# Starts server-side work on the open web: each call creates a new crawl or job, nothing is overwritten.
WEB_START = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)
# Prices a call on the open web without running it: no fetch, no charge, the same answer for the same input.
ESTIMATE = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
# Reads of the caller's own Clawifi account state; they touch only Clawifi's API.
ACCOUNT_READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)


def _client() -> Clawifi:
    return Clawifi()


NO_DRY_RUN = "dry_run is not supported on this tool; use the estimate tool to price a call"
# Shown in every billable tool's schema so an agent sees it is refused rather than silently ignored (the library drops
# unknown arguments, which would turn an intended dry run into a real, billed call).
DryRun = Annotated[Any, Field(description="Not supported here: leave it out and use the estimate tool to price a call.")]
Options = Annotated[
    dict[str, Any] | None,
    Field(description="Other API fields for this operation, merged into the request body as they are (see the Clawifi API docs)."),
]


def _call(fn: Callable[[Clawifi], dict[str, Any]]) -> dict[str, Any]:
    """Run fn with a fresh client; Clawifi errors become tool errors whose text never carries a key."""
    try:
        with _client() as client:
            result = fn(client)
            ignored = getattr(client, "_ignored_fields", None)
            return {**result, "ignored_fields": ignored} if ignored else result
    except ClawifiConfigError:
        raise
    except ClawifiAPIError as exc:
        raise ToolError(_api_error_text(exc)) from exc
    except ClawifiTransportError as exc:
        raise ToolError(_transport_error_text(exc)) from exc
    except (ClawifiError, ValueError, TypeError, httpx.InvalidURL) as exc:
        # the plain ones are a setting or an argument that cannot be used, such as CLAWIFI_TIMEOUT=30s: mcp 2.4 would
        # tell the client only that the tool failed
        raise ToolError(redact(exc)) from exc


def _never_sent(exc: ClawifiTransportError) -> bool:
    return isinstance(exc.__cause__, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.ProxyError))


def _paid(run: Callable[..., dict[str, Any]], body: dict[str, Any]) -> dict[str, Any]:
    """_call for a billable call, run(client, **body). When no answer came in time it is asked once more with the same
    Idempotency-Key: the API then gives the first call's answer, or waits for it, and does not bill again."""

    def ask(client: Clawifi) -> dict[str, Any]:
        try:
            return run(client, **body)
        except ClawifiTransportError as exc:
            if exc.idempotency_key is None or _never_sent(exc) or isinstance(exc.__cause__, RECONNECT_ERRORS):
                raise  # a lost connection was already tried again by the client
            return run(client, **{**body, "idempotency_key": exc.idempotency_key})

    return _call(ask)


def _body(first: tuple[str, Any], dry_run: Any, options: dict[str, Any] | None, **fields: Any) -> dict[str, Any]:
    """The request fields: the explicit ones that are set, then options. dry_run is refused wherever it appears,
    and an option may not repeat a field already given."""
    if dry_run is not None or (options and "dry_run" in options):
        raise ToolError(NO_DRY_RUN)
    body = {key: value for key, value in fields.items() if value is not None}
    for key, value in (options or {}).items():
        if key == first[0] or key in body:
            raise ToolError(f"options.{key} repeats a parameter of this tool; pass it once, as the parameter")
        body[key] = value
    return body


def _question(query: str | None, top_k: int) -> dict[str, Any]:
    return {"query": query, "top_k": top_k} if query and query.strip() else {}


CONTENT_SCOPES = ("main", "full")
RENDER_MODES = ("never", "auto", "always")
FETCH_MAX_CHARS = 50_000


def _one_text(result: dict[str, Any], max_chars: int) -> dict[str, Any]:
    """The answer with the page text once (Markdown and plain text say the same) and at most max_chars long."""
    data = result.get("data")
    if not isinstance(data, dict):
        return result
    data = dict(data)
    if data.get("content_markdown") and data.get("content_text"):
        del data["content_text"]
    for name in ("content_markdown", "content_text"):
        text = data.get(name)
        if isinstance(text, str) and len(text) > max_chars:
            data[name] = text[:max_chars]
            data["truncated"] = True
            data["truncated_note"] = f"{name} is cut to {max_chars} of {len(text)} characters: raise max_chars, or pass query for the passages that answer it"
    return {**result, "data": data}


@mcp.tool(title="Fetch a URL", annotations=WEB_READ)
def fetch(
    url: str,
    query: str | None = None,
    top_k: int = 5,
    timeout_seconds: int = 15,
    content_scope: str = "main",
    render: str = "never",
    max_chars: int = FETCH_MAX_CHARS,
    options: Options = None,
    dry_run: DryRun = None,
) -> dict[str, Any]:
    """Fetch one URL (page or PDF) as Markdown. query returns only the top_k passages that answer it. content_scope="full" returns the whole page text. render="auto" opens the browser only for a JavaScript shell (up to 3 credits). Returns data.title, content_markdown (content_text only when there is no Markdown), page_text_chars, content_chars, scope_used, language and content_status. Text over max_chars is cut, with truncated: true; fields: https://clawifi.dev/docs/fetch"""
    if content_scope not in CONTENT_SCOPES:
        raise ToolError('content_scope must be "main" or "full"')
    if render not in RENDER_MODES:
        raise ToolError('render must be "never", "auto" or "always"')
    if max_chars < 1:
        raise ToolError("max_chars must be 1 or more")
    # Both have a default that is not sent, so _body alone would let options smuggle a second value in (and
    # options.render="always" would turn a 1-credit fetch into a 3-credit one): refuse them in options outright.
    for key in ("content_scope", "render"):
        if options and key in options:
            raise ToolError(f"options.{key} repeats a parameter of this tool; pass it once, as the parameter")
    body = _body(
        ("url", url), dry_run, options, timeout_seconds=timeout_seconds,
        # Sent only when they are not the default, so an older API server is not handed unknown fields.
        content_scope=content_scope if content_scope != "main" else None,
        render=render if render != "never" else None,
        **_question(query, top_k),
    )
    return _one_text(_paid(lambda client, **fields: client.fetch(url, **fields), body), max_chars)


@mcp.tool(title="Scrape a URL", annotations=WEB_READ)
def scrape(
    url: str,
    query: str | None = None,
    top_k: int = 5,
    formats: list[str] | None = None,
    mode: str | None = None,
    timeout_seconds: int | None = None,
    wait_for_selector: str | None = None,
    target_selector: str | None = None,
    options: Options = None,
    dry_run: DryRun = None,
) -> dict[str, Any]:
    """Scrape a URL with source-aware routing and return structured content. formats defaults to ["markdown"].
    With query, markdown and text are only the top_k passages that answer it."""
    body = _body(
        ("url", url), dry_run, options, formats=formats, mode=mode, timeout_seconds=timeout_seconds,
        wait_for_selector=wait_for_selector, target_selector=target_selector, **_question(query, top_k),
    )
    return _paid(lambda client, **fields: client.scrape(url, **fields), body)


@mcp.tool(title="Free web search", annotations=WEB_READ)
def search_free(
    query: str,
    max_results: int | None = None,
    time_range: str | None = None,
    options: Options = None,
    dry_run: DryRun = None,
) -> dict[str, Any]:
    """Search the web and return ranked results: url, title, snippet, rank, provider, and published_at/modified_at when the engine gives a date. No page text; read a result with fetch. time_range is day, week, month or year. An identical search within 60 s returns cache_hit: true for 0 credits. Fields: https://clawifi.dev/docs/search"""
    body = _body(("query", query), dry_run, options, max_results=max_results, time_range=time_range)
    return _paid(lambda client, **fields: client.search_free(query, **fields), body)


@mcp.tool(title="Search and read the results", annotations=WEB_READ)
def search_content(query: str, max_results: int = 5, options: Options = None, dry_run: DryRun = None) -> dict[str, Any]:
    """Search the web and read the pages found, in one call. Costs 1 credit plus 1 for each page read (3 when the page needed a browser): use the estimate tool first to price it. Fields: https://clawifi.dev/docs/api/post-search-content"""
    body = _body(("query", query), dry_run, options, max_results=max_results)
    return _paid(lambda client, **fields: client.search_content(query, **fields), body)


@mcp.tool(title="Extract structured data", annotations=WEB_READ)
def extract(
    url: str,
    extraction_schema: Annotated[dict[str, Any] | None, Field(description="Fields to extract: {name: {type, selector, ...}}; sent as the API's schema.")] = None,
    preset: str | None = None,
    timeout_seconds: int | None = None,
    options: Options = None,
    dry_run: DryRun = None,
) -> dict[str, Any]:
    """Extract structured data from a URL, with an extraction schema or a preset (or neither, for the defaults)."""
    body = _body(("url", url), dry_run, options, schema=extraction_schema, preset=preset, timeout_seconds=timeout_seconds)
    return _paid(lambda client, **fields: client.extract(url, **fields), body)


@mcp.tool(title="Map a site's URLs", annotations=WEB_READ)
def map_site(
    url: str,
    search: str | None = None,
    max_urls: int | None = None,
    same_domain_only: bool | None = None,
    timeout_seconds: int | None = None,
    options: Options = None,
    dry_run: DryRun = None,
) -> dict[str, Any]:
    """Map a site's discoverable URLs starting from a seed URL. search ranks them by relevance to a phrase."""
    body = _body(("url", url), dry_run, options, search=search, max_urls=max_urls, same_domain_only=same_domain_only, timeout_seconds=timeout_seconds)
    return _paid(lambda client, **fields: client.map(url, **fields), body)


@mcp.tool(title="Crawl a site", annotations=WEB_START)
def crawl(
    seed_url: str,
    max_pages: int | None = None,
    max_depth: int | None = None,
    same_domain_only: bool | None = None,
    include_patterns: list[str] | None = None,
    exclude_patterns: list[str] | None = None,
    options: Options = None,
    dry_run: DryRun = None,
) -> dict[str, Any]:
    """Crawl from a seed URL and answer with the pages, in the same call: there is no crawl_id. Use it for a few pages
    and start_crawl for more. Each page is billed; use the estimate tool first to price it."""
    body = _body(
        ("seed_url", seed_url), dry_run, options, max_pages=max_pages, max_depth=max_depth, same_domain_only=same_domain_only,
        include_patterns=include_patterns, exclude_patterns=exclude_patterns,
    )
    return _paid(lambda client, **fields: client.crawl(seed_url, **fields), body)


@mcp.tool(title="Start a background crawl", annotations=WEB_START)
def start_crawl(
    seed_url: str,
    max_pages: int | None = None,
    max_depth: int | None = None,
    same_domain_only: bool | None = None,
    include_patterns: list[str] | None = None,
    exclude_patterns: list[str] | None = None,
    options: Options = None,
    dry_run: DryRun = None,
) -> dict[str, Any]:
    """Start a crawl in the background and return its crawl_id at once; get_crawl reads its status and pages. Each page
    is billed; use the estimate tool first (operation crawl) to price it."""
    body = _body(
        ("seed_url", seed_url), dry_run, options, max_pages=max_pages, max_depth=max_depth, same_domain_only=same_domain_only,
        include_patterns=include_patterns, exclude_patterns=exclude_patterns,
    )
    return _paid(lambda client, **fields: client.start_crawl(seed_url, **fields), body)


@mcp.tool(title="Estimate credits", annotations=ESTIMATE)
def estimate(operation: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    """Price a billable call without running it or charging for it (Clawifi API 1.7.0+). operation is one of
    fetch, scrape, extract, map, crawl, search_free or search_content; args are that operation's fields, for
    example {"url": "https://example.com"}, {"seed_url": ...} for crawl or {"query": ...} for the searches. Returns
    estimate {minimum, maximum, raises}, balance, would_402, would_429 and binding_limit; charged is 0."""
    if operation not in ESTIMATE_ROUTES:
        raise ToolError(f"unknown operation {operation!r}; expected one of {', '.join(sorted(ESTIMATE_ROUTES))}")
    fields = dict(args or {})
    if "operation" in fields:
        raise ToolError("args.operation is not allowed; name the operation once, in operation")
    if "dry_run" in fields:
        raise ToolError("args.dry_run is not allowed; estimate always prices the call without running it")
    return _call(lambda client: client.estimate(operation, **fields))


def _transport_error_text(exc: ClawifiTransportError) -> str:
    if _never_sent(exc) or exc.idempotency_key is None:
        return redact(f"Clawifi API unreachable: {exc}")
    return redact(f"No usable answer from the Clawifi API: {exc}. {_may_have_run(exc.idempotency_key)}")


def _may_have_run(key: str) -> str:
    return (
        "The call may have run and been charged. Within 24 hours the same call with this Idempotency-Key gets its "
        f"answer without a second charge (options.idempotency_key where the tool has options): {key}"
    )


def _api_error_text(exc: ClawifiAPIError) -> str:
    parts = [str(exc)]
    if exc.status_code is not None:
        parts.append(f"status {exc.status_code}")
    if exc.code:
        parts.append(f"code {exc.code}")
    if exc.request_id:
        parts.append(f"request_id {exc.request_id}")
    # a gateway's own 5xx page has no code: the API behind it may still have finished the call
    unanswered = exc.code == "idempotency_key_in_progress" or (exc.code is None and (exc.status_code or 0) >= 500)
    if unanswered and exc.idempotency_key:
        parts.append(_may_have_run(exc.idempotency_key))
    return redact("; ".join(parts))


@mcp.tool(title="Get crawl status", annotations=ACCOUNT_READ)
def get_crawl(crawl_id: str) -> dict[str, Any]:
    """Get the status of a crawl that start_crawl started, and the pages read so far."""
    return _call(lambda client: client.get_crawl(crawl_id))


@mcp.tool(title="Create a job", annotations=WEB_START)
def create_job(operation: str, payload: dict[str, Any], dry_run: DryRun = None) -> dict[str, Any]:
    """Create an asynchronous job for a billable operation. Returns a job_id to poll."""
    if dry_run is not None or "dry_run" in payload:
        raise ToolError(NO_DRY_RUN)
    return _paid(lambda client, **fields: client.create_job(operation, payload, **fields), {})


@mcp.tool(title="Get job status", annotations=ACCOUNT_READ)
def get_job(job_id: str) -> dict[str, Any]:
    """Get the current status and results of a job."""
    return _call(lambda client: client.get_job(job_id))


@mcp.tool(title="Account profile", annotations=ACCOUNT_READ)
def account() -> dict[str, Any]:
    """Get the authenticated account's profile and plan."""
    return _call(lambda client: client.account())


@mcp.tool(title="Credit usage", annotations=ACCOUNT_READ)
def credits() -> dict[str, Any]:
    """Get the authenticated account's credits: balance (what can be spent now) and monthly_credit_used. total_events
    and total_units count recorded calls, not credits."""
    return _call(lambda client: client.credits())


@mcp.tool(title="List request history", annotations=ACCOUNT_READ)
def list_history(
    limit: int | None = None,
    cursor: str | None = None,
    operation: str | None = None,
    status: str | None = None,
    kind: str | None = None,
    created_after: str | None = None,
    created_before: str | None = None,
) -> dict[str, Any]:
    """List past requests for the authenticated account, newest first. Filters: operation (e.g. search_free),
    status, kind and a created_after/created_before window (ISO 8601); pass next_cursor back as cursor."""
    params = {key: value for key, value in dict(limit=limit, cursor=cursor, operation=operation, status=status, kind=kind, created_after=created_after, created_before=created_before).items() if value is not None}
    return _call(lambda client: client.list_history(**params))


@mcp.tool(title="List monitors", annotations=ACCOUNT_READ)
def list_monitors(limit: int | None = None, include_deleted: bool | None = None) -> dict[str, Any]:
    """List configured Evidence Monitor checks for the authenticated account."""
    params = {key: value for key, value in dict(limit=limit, include_deleted=include_deleted).items() if value is not None}
    return _call(lambda client: client.list_monitors(**params))


def run() -> None:
    if not os.getenv("CLAWIFI_API_KEY"):
        raise SystemExit(
            "CLAWIFI_API_KEY is required. Get one at https://clawifi.dev/signup, "
            "then export CLAWIFI_API_KEY=... before starting this MCP server."
        )
    mcp.run()


if __name__ == "__main__":
    run()
