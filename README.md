# clawifi

<!-- mcp-name: io.github.atakanelik34/clawifi-mcp -->

[![PyPI](https://img.shields.io/pypi/v/clawifi.svg)](https://pypi.org/project/clawifi/)
[![Python](https://img.shields.io/pypi/pyversions/clawifi.svg)](https://pypi.org/project/clawifi/)
[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![MCP](https://img.shields.io/badge/MCP-server-purple.svg)](https://clawifi.dev/docs)
[![GitHub stars](https://img.shields.io/github/stars/ReARCLabs/clawifi-mcp?style=flat)](https://github.com/ReARCLabs/clawifi-mcp/stargazers)
[![ReARCLabs/clawifi-mcp MCP server](https://glama.ai/mcp/servers/ReARCLabs/clawifi-mcp/badges/score.svg)](https://glama.ai/mcp/servers/ReARCLabs/clawifi-mcp)
[![Clawifi MCP connector](https://glama.ai/mcp/connectors/io.github.atakanelik34/clawifi-mcp/badges/score.svg)](https://glama.ai/mcp/connectors/io.github.atakanelik34/clawifi-mcp)

Official Python SDK, CLI, and MCP server for [Clawifi](https://clawifi.dev/?utm_source=github&utm_medium=readme&utm_campaign=clawifi-mcp), web search and page reading for AI agents: search many engines as one, read pages and PDFs, map and crawl sites, and get back only the passages that answer the question, each with its source. One typed API and MCP surface for all of it.

<a href="https://github.com/waynehamadi/gtm-api-benchmarks"><img src="https://raw.githubusercontent.com/ReARCLabs/clawifi-mcp/main/assets/badges/datacircle-rank1.svg" alt="Datacircle badge: Clawifi ranked #1, Best Overall, web search API" width="240" height="162"></a>

Ranked #1 of 102 web search APIs by Overall score in [Datacircle's final benchmark](https://github.com/waynehamadi/gtm-api-benchmarks), as of 16 December 2026 (Clawifi tested on all 98 searches on 1 December 2026). Datacircle has since closed; its published results stay on GitHub.

This package is a thin client over the hosted Clawifi API (hosted API version 1.24.0 at time of release); the Clawifi server is not included. Docs, pricing and status: [clawifi.dev/docs](https://clawifi.dev/docs) · [clawifi.dev/pricing](https://clawifi.dev/pricing) · [clawifi.dev/status](https://clawifi.dev/status) · [clawifi.dev/security](https://clawifi.dev/security).

## Hosted web search MCP server

Add `https://api.clawifi.dev/mcp` to your client. There is no key to copy: the client asks you to sign in, or to create a free account (1,000 credits a month, no card), at the first call. It has five tools:

| Tool | What it does |
| --- | --- |
| `search` | Find pages on the web, ranked, with source URLs. `read_pages` also reads the top results, and `kind` searches papers or packages |
| `read` | Read a page or PDF as clean Markdown, or up to 10 addresses at once. `question` returns only the passages that answer it, `questions` takes one for each address, and `find` counts an exact text on one page |
| `map` | List a site's URLs from robots.txt, sitemaps and links |
| `crawl` | Follow a site's links and return an excerpt of each page |
| `extract` | Get named values from a page |

`detail: "compact"` on any of the five leaves out repeated metadata. `detail` is an option of the hosted server only. The Python SDK takes the API's own fields: `client.fetch(url, query=...)` asks a page a question, `client.fetch(url, find=...)` counts a text and `client.fetch_batch(urls, questions=[...])` asks each page its own. The local server in this package asks with `query`, and takes other fields in `options`.

A client without a sign-in screen sends an API key instead. The tool names the server listed before December 2026 (`search_free`, `fetch_url` and others) still answer.

Use it to give Claude Code, Cursor, Codex, Claude Desktop, VS Code, Gemini CLI or any MCP client web search and page reading. Install lines are below.

## Clawifi compared with Firecrawl, Tavily, Exa and Jina Reader

Side-by-side pages with free tiers, credit costs, rate limits and features, each read from the other product's own pages:

- [Firecrawl alternative: Clawifi vs Firecrawl](https://clawifi.dev/compare/firecrawl)
- [Tavily alternative: Clawifi vs Tavily](https://clawifi.dev/compare/tavily)
- [Exa alternative: Clawifi vs Exa](https://clawifi.dev/compare/exa)
- [Jina Reader alternative: Clawifi vs Jina Reader](https://clawifi.dev/compare/jina-reader)

## Migrating from the Google Custom Search JSON API

Google's Custom Search JSON API is closed to new customers, and existing customers have until January 1, 2027 to move ([Google](https://developers.google.com/custom-search/v1/overview)). Clawifi's `POST /search/free` takes the same kind of call: `q` becomes `query`, `num` becomes `max_results` (up to 50), `dateRestrict` becomes `time_range` (`day`, `week`, `month` or `year`), `gl` and `lr` become `country` and `language`, and there is no search engine ID: limit sites with `include_domains`. Results come back as `results[]` with `title`, `url` and `snippet`. The order differs from Google's, because Clawifi merges several engines and its own index.

```bash
curl -X POST https://api.clawifi.dev/search/free \
  -H "Authorization: Bearer $CLAWIFI_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"query":"model context protocol","max_results":10,"time_range":"month","country":"us","language":"en"}'
```

```python
from clawifi import Clawifi

client = Clawifi()  # reads CLAWIFI_API_KEY
result = client.search_free("model context protocol", max_results=10, time_range="month", country="us", language="en")
for r in result["results"]:
    print(r["rank"], r["title"], r["url"])
```

The full parameter map, what changes after the move and the cost: [Google Custom Search API alternative](https://clawifi.dev/answers/google-custom-search-api-alternative?utm_source=github&utm_medium=readme&utm_campaign=clawifi-mcp).

## One-click install (hosted server)

[![Add to Cursor](https://cursor.com/deeplink/mcp-install-dark.svg)](https://cursor.com/en/install-mcp?name=clawifi&config=eyJ1cmwiOiJodHRwczovL2FwaS5jbGF3aWZpLmRldi9tY3AifQ%3D%3D)
[![Install in VS Code](https://img.shields.io/badge/VS_Code-Install_Clawifi-0098FF?style=flat-square&logo=visualstudiocode&logoColor=white)](https://insiders.vscode.dev/redirect?url=vscode%3Amcp%2Finstall%3F%257B%2522name%2522%253A%2522clawifi%2522%252C%2522type%2522%253A%2522http%2522%252C%2522url%2522%253A%2522https%253A%252F%252Fapi.clawifi.dev%252Fmcp%2522%257D)

Gemini CLI:

```bash
gemini extensions install https://github.com/ReARCLabs/clawifi-mcp
```

Then run `/mcp auth clawifi` in Gemini CLI to sign in.

All three add the hosted remote server `https://api.clawifi.dev/mcp`. No key to copy: your client asks you to sign in, or to create a free account (1,000 credits a month), at the first call. One line for every other client (Claude Code, Codex, Claude, ChatGPT, Hermes): [clawifi.dev/install](https://clawifi.dev/install?utm_source=github&utm_medium=readme&utm_campaign=mcp_install).

## Agent skill

```bash
npx skills add ReARCLabs/clawifi-mcp
```

Installs [`skills/clawifi/SKILL.md`](skills/clawifi/SKILL.md) into your coding agent: when to use Clawifi, which tool fits, and what each call costs. The same file is at [clawifi.dev/agent-onboarding/skill.md](https://clawifi.dev/agent-onboarding/skill.md).

## Install

```bash
pip install clawifi
```

## Get an API key

```bash
clawifi signup --email you@example.com
```

This asks for a password, creates an account with 1,000 free credits and sends you a mail. Open the link in it: the site asks for the same password and shows your API key. Or stay in the terminal, with the part after `token=` in that link:

```bash
clawifi verify-email --token TOKEN
```

It asks for the password you chose at sign-up, confirms the address and prints the API key. In a script, both commands take `--password`; a password given that way stays in the shell history. Export the key:

```bash
export CLAWIFI_API_KEY="clawifi_live_..."
```

## Quicktest

```bash
clawifi quicktest --url https://example.com
```

## Set up your MCP client

```bash
clawifi init
```

finds the MCP clients installed on this machine (Claude Code, Codex, Cursor, Claude Desktop, VS Code) and prints, for each one, the install line for the local server (`clawifi-mcp`, stdio) and for the remote server, followed by a first call to try. It only prints; it never shows your key, only `$CLAWIFI_API_KEY` or a masked `clawifi_live_****`. `clawifi init --all` shows every client, found or not.

To have it edit a config file for you:

```bash
clawifi init --write cursor            # ~/.cursor/mcp.json, stdio entry
clawifi init --write cursor --remote   # ~/.cursor/mcp.json, remote entry
clawifi init --write claude-desktop    # claude_desktop_config.json, stdio entry
```

`--write` asks before it changes anything and copies the existing file to `<file>.bak-<timestamp>` first. Claude Code, Codex and VS Code have their own install commands, which `init` prints.

For Claude Code, for example:

```bash
# local (stdio)
claude mcp add --env CLAWIFI_API_KEY=$CLAWIFI_API_KEY --transport stdio clawifi -- clawifi-mcp
# remote
claude mcp add --transport http clawifi https://api.clawifi.dev/mcp --header "Authorization: Bearer $CLAWIFI_API_KEY"
```

## Use as an MCP server

The local MCP server runs as:

```bash
clawifi-mcp
```

reading `CLAWIFI_API_KEY` from the environment. `clawifi mcp config` prints a minimal config for it. Every tool carries a title and the MCP hints `readOnlyHint`, `destructiveHint`, `idempotentHint` and `openWorldHint`; none is destructive.

The billable tools (`fetch`, `scrape`, `extract`, `map_site`, `crawl`, `start_crawl`, `search_free`, `search_content`) take their common options as parameters and any other API field in `options`, which is merged into the request body. They refuse `dry_run`: use the `estimate` tool to price a call. Arguments a tool does not declare are refused rather than ignored, and a field in `options` that the API does not know is named in the answer's `ignored_fields`.

When the API does not answer in time, a billable tool asks once more with the same `Idempotency-Key`, which gets the first call's answer without a second charge. If that fails too, the error says that the call may have been charged and gives the key.

`fetch` takes `content_scope` (`"main"`, the default, or `"full"` for the whole page text with scripts and styles removed) and `render` (`"never"`, the default; `"auto"` opens the browser only for a JavaScript shell; `"always"` reads in the browser). A browser render costs 3 credits instead of 1, and `estimate("fetch", {"url": ..., "render": "auto"})` quotes the range first. Any other value is refused and nothing is sent; both are sent only when they differ from the default. The page text comes back once, as Markdown, and is cut at `max_chars` (50,000 by default) with `truncated: true`. Each tool's description names the fields it returns (see [Response fields](#response-fields)).

## Remote MCP

Clawifi also runs a hosted MCP server, so nothing needs installing:

- URL: `https://api.clawifi.dev/mcp` (streamable HTTP)
- Auth: sign in from the client (OAuth 2.1), or send `Authorization: Bearer <your key>`, or the `X-Clawifi-Api-Key: <your key>` header

The old host `api.clawifi.qzz.io` (API and `/mcp`) keeps working, so `CLAWIFI_API_BASE=https://api.clawifi.qzz.io` and existing remote configs need no change.

The remote server lists `search`, `read`, `map`, `crawl` and `extract`. Every call needs an account; listing the tools does not. These are not the tools of the local server in this package, which are listed under [MCP tools](#mcp-tools).

## Credits

Calls are charged per operation (a plain fetch is 1 credit, a browser render 3, a crawl 1 per page, and so on). See [clawifi.dev/pricing](https://clawifi.dev/pricing), or print the current table, which needs no key:

```bash
clawifi credits
```

The `credits` MCP tool and `client.credits()` show your own account instead: `balance` is what you can spend now and `monthly_credit_used` what you spent this month. `total_events` and `total_units` count recorded calls, not credits.

To pay through AWS, Clawifi is on AWS Marketplace as [pay as you go](https://aws.amazon.com/marketplace/pp/prodview-7fblif63ikqxw) with no monthly fee, as [monthly or yearly plans](https://aws.amazon.com/marketplace/pp/prodview-klji7ngvoblvs), and as the [MCP server listing](https://aws.amazon.com/marketplace/pp/prodview-d55vn25l2dlva) with the same plans.

## Use as a Python SDK

```python
from clawifi import Clawifi

client = Clawifi()  # reads CLAWIFI_API_KEY from the environment
page = client.fetch("https://example.com")
print(page["success"])
```

An async client is also available as `clawifi.AsyncClawifi`.

`search_content` searches and reads the top results, for 1 credit plus 1 for each page read (3 when the page needed a browser); it is compact by default and `full=True` returns the full output:

```python
results = client.search_content("agent memory benchmarks", full=True)
```

Responses are returned as the API sends them, so fields such as `published_at`, `modified_at` and `fetched_at` come through untouched. Request fields are passed through as keyword arguments too:

```python
page = client.fetch("https://example.com/pricing", content_scope="full")   # the whole page text
page = client.fetch("https://app.example.com", render="auto")             # browser only for a JavaScript shell
```

A field the API does not know, such as a misspelled option, is ignored there; the client then warns with `ClawifiIgnoredFieldsWarning`.

`crawl` answers with the pages in the same call. For more than a few pages, crawl in the background:

```python
run = client.start_crawl("https://example.com", max_pages=50)
done = client.poll_crawl(run["crawl_id"], interval_seconds=2, timeout_seconds=600)
```

`stop_crawl`, `resume_crawl` and `delete_crawl` take the same `crawl_id`. `search_papers(query)` searches academic papers.

To test your own code without a network, pass `transport=clawifi.testing.fixture_transport()` to a client: it answers from fixtures that ship with the package.

### Response fields

Every response field, and the fields a call does not return, is listed on the endpoint pages:
[search](https://clawifi.dev/docs/api/post-search-free#response),
[search with content](https://clawifi.dev/docs/api/post-search-content#response),
[fetch](https://clawifi.dev/docs/api/post-fetch#response),
[scrape](https://clawifi.dev/docs/api/post-scrape#response) and
[extract](https://clawifi.dev/docs/api/post-extract#response).

Fields worth knowing (the search cache since hosted API 1.11.0, the page fields since 1.12.0):

- `search_free`: `cache_hit` is `true` when an identical search within 60 seconds was answered from the cache; such an answer costs 0 credits. Each result carries `url`, `title`, `snippet`, `rank`, `provider` and, when the engine gives a date, `published_at` and `modified_at`.
- `fetch`: `data.page_text_chars` (how much readable text the page holds), `data.content_chars` (the length of `content_markdown` before any `query` selection), `data.scope_used` (`main`, `whole`, `selector` or `full`) and `data.language` (the page's `<html lang>`). `mode_used` is `browser` when `render: "auto"` rendered a JavaScript shell; with the default `render: "never"` such a page answers `content_status: "needs_javascript"` and costs 0.

### Estimates (hosted API 1.7.0 and later)

```python
quote = client.estimate("fetch", url="https://example.com")
# {"dry_run": true, "route": "POST /fetch", "estimate": {"minimum": ..., "maximum": ..., "raises": [...]},
#  "balance": ..., "would_402": ..., "would_429": ..., "binding_limit": ..., "charged": 0}
client.crawl("https://example.com", max_pages=50, dry_run=True)
```

`estimate()` and `dry_run=True` work for `fetch`, `scrape`, `extract`, `map`, `crawl`, `search_free` and `search_content`. Before the first dry run the client checks the API version at `/product/manifest`; an API older than 1.7.0 would ignore `dry_run` and run (and bill) the call, so the client raises `ClawifiDryRunUnsupportedError` and sends nothing. Pre-releases such as `1.7.0rc1` count as older than 1.7.0.

`dry_run` is sent only when it is `True`, and only as the JSON boolean `true`: a normal call, or `dry_run=False`, has no `dry_run` key in its body, and a value that is not a bool raises `TypeError` before anything is sent. The API answers any `dry_run` key (even `false`) on a route that cannot dry-run with a 422, so `schema_assist` drops `dry_run=False` and refuses `dry_run=True`.

The `estimate` MCP tool does the same from an agent: `estimate(operation="fetch", args={"url": "https://example.com"})`.

### Time limits and retries

The client waits as long as a call can take: 130 seconds for one page or a map, 240 for `crawl`, `search_content` and `fetch_batch`, 30 for the rest. A call with `timeout_seconds` gets at least 10 seconds more than that. Set your own limit with `Clawifi(timeout=...)` or `CLAWIFI_TIMEOUT` (seconds); only a call's `timeout_seconds` raises it.

A `429`, a `5xx` (a gateway's HTML page too) and a lost connection are tried again, twice by default (`max_retries` or `CLAWIFI_MAX_RETRIES`), after about 0.5 and then 1 second or the server's `Retry-After`. A timeout is not, because the call may still be running.

A `429` raises `ClawifiAPIError` with `retry_after` (seconds, from the `Retry-After` header) and `limit_scope` (which limit was hit, from `details.limit_scope`). Retryable calls wait out a `Retry-After` of up to 10 seconds before retrying; a longer one is raised straight away.

Every attempt of a call carries the same `Idempotency-Key`, so a retry is not billed twice. After a timeout the call may have run: `exc.idempotency_key` holds its key, and the same call with `idempotency_key=exc.idempotency_key` gets the first answer.

## MCP tools

The tools of the local MCP server in this package (`python -m clawifi.mcp_server`). The hosted server lists the five tools under [Remote MCP](#remote-mcp).

| Tool | What it does |
| --- | --- |
| `fetch` | Fetch one URL (page or PDF) as Markdown. With `query`, only the passages that answer it; `content_scope="full"` for the whole page text; `render="auto"` opens the browser only for a JavaScript shell. |
| `scrape` | Scrape a URL with source-aware routing and return structured content. With `query`, only the passages that answer it. |
| `search_free` | Search the web and return ranked results (`url`, `title`, `snippet`, `rank`, `provider`, dates when the engine gives them). An identical search within 60 s is a `cache_hit` for 0 credits. |
| `search_content` | Search the web and read the pages found, in one call: 1 credit plus 1 for each page read (3 in a browser). |
| `extract` | Extract structured data from a URL. |
| `map_site` | Map a site's discoverable URLs starting from a seed URL. |
| `crawl` | Crawl from a seed URL and answer with the pages in the same call; for a few pages. |
| `start_crawl` | Start a crawl in the background; returns a `crawl_id` for `get_crawl`. |
| `estimate` | Price a `fetch`, `scrape`, `extract`, `map`, `crawl`, `search_free` or `search_content` call without running it or charging for it (hosted API 1.7.0+). |
| `get_crawl` | Get the status of a background crawl and the pages read so far. |
| `create_job` | Create an asynchronous job for a billable operation; returns a `job_id` to poll. |
| `get_job` | Get the current status and results of a job. |
| `account` | Get the authenticated account's profile and plan. |
| `credits` | Get the authenticated account's balance and the credits used this month. |
| `list_history` | List past requests for the authenticated account. |
| `list_monitors` | List configured Evidence Monitor checks for the authenticated account. |

## Documentation

See [clawifi.dev/docs](https://clawifi.dev/docs) for the full API reference, MCP tool list, and CLI command reference.

## License

MIT
