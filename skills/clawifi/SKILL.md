---
name: clawifi
description: Search the web, read pages and PDFs, map and crawl sites, and watch pages for changes through Clawifi's hosted MCP server or HTTP API. Use when an agent needs current information from the public web with sources, only the passages that answer a question, or a page's text as Markdown.
---

# Clawifi: web access for AI agents

Clawifi searches many engines as one, reads pages and PDFs, and returns the passages that answer a question, each with its source. Site: https://clawifi.dev. Every page there has a Markdown twin (add `.md`), and https://clawifi.dev/llms-full.txt has all of them.

## Connect

- Hosted MCP server: `https://api.clawifi.dev/mcp` (streamable HTTP).
- It has five tools: `search`, `read`, `map`, `crawl` and `extract`. Every call needs an account: the first one asks the person to sign in (OAuth 2.1) or create a free account (1,000 credits a month, no card). Listing the tools needs none.
- Clients without MCP sign-in send `Authorization: Bearer <key>` with a key from https://clawifi.dev/account.
- One line per client: https://clawifi.dev/install.md
  - Claude Code: `claude mcp add --scope user --transport http clawifi https://api.clawifi.dev/mcp`, then open a new Claude Code session and run `/mcp` to sign in.
  - Codex: `codex mcp add clawifi --url https://api.clawifi.dev/mcp`, then `codex mcp login clawifi`.
- No MCP client? The same server takes a plain HTTP call with a key. All three headers are needed:

```bash
curl https://api.clawifi.dev/mcp \
  -H "Authorization: Bearer $CLAWIFI_API_KEY" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"search","arguments":{"query":"model context protocol specification"}}}'
```

- HTTP API: JSON over HTTPS at `https://api.clawifi.dev` with a key as the bearer token. Reference: https://clawifi.dev/api-reference.md, OpenAPI: https://api.clawifi.dev/openapi.json

## Which tool

| Need | Tool (HTTP route) |
|---|---|
| Find pages on a topic | `search` (`POST /search/free`); optional `include_domains`, `exclude_domains`, `time_range` |
| An answer, not only links | `search` with `read_pages` 2 or 3 (`POST /search/content`): the passages of the top results that answer |
| Papers or software packages | `search` with `kind: "papers"` or `"packages"` |
| Read a page or PDF as Markdown | `read` (`POST /fetch`); `urls` takes one address or up to 10 |
| Only the passages that answer a question | `read` with `question` (over HTTP: `query` and `top_k`) |
| One question for each of 2 to 10 addresses | `read` with `urls` and `questions` in the same order; match results by `input_index` |
| Whether a page holds an exact string | `read` with `find`: `data.find.count`; null means unknown, see `reason` |
| A page that only appears once JavaScript runs | `read` with `render: "auto"` (browser only when needed; `"always"` always renders) |
| Structured fields from a page | `extract` with `fields` or a `preset` (`POST /extract`) |
| All URLs of a site | `map` (`POST /map`) |
| Several linked pages | `crawl`, up to 20 pages (`POST /crawl`); larger crawls: `POST /crawls` |
| Long work, monitors, history, balance | HTTP API: `POST /jobs`, `/monitors`, `GET /history`, `GET /account/me` |
| Price of a call before running it | `dry_run: true` on any tool or paid HTTP call |

Each tool answer says which endpoint it used (`routed_to`) and what it cost (`credits_charged`). Tool names from before 1.18.4, such as `fetch_url` and `search_free`, still answer.

`"detail": "compact"` leaves out repeated metadata; the default `"detail": "full"` keeps every field, `data.page_text_chars` and `data.content_chars` included. A compact PyPI read may shorten a long history to `data.version_history`; send `"detail": "full"` for the list (`data.note` says when only recent versions are available). When `data.find.scope` is `record_markdown`, the count covers only the record's summary.

## What comes back

Every endpoint page lists the fields it returns and the ones it does not: [search](https://clawifi.dev/docs/api/post-search-free.md), [fetch](https://clawifi.dev/docs/api/post-fetch.md), [scrape](https://clawifi.dev/docs/api/post-scrape.md), [extract](https://clawifi.dev/docs/api/post-extract.md).

- Search results carry `url`, `title`, `snippet`, `rank`, `provider` and, when the engine gives a date, `published_at` / `modified_at`. No page text unless you set `read_pages`: read a result with `read`. An identical search within 60 seconds answers from the cache with `cache_hit: true` for 0 credits.
- A page read carries `data.title`, `data.content_markdown` (over HTTP also `data.content_text`), `data.published_at` / `modified_at` when the page gives them, `data.fetched_at`, and `content_status` (`ok`, `thin`, `blocked`, `needs_javascript`, `not_found`). `data.page_text_chars` and `data.content_chars` say how much text the page had and how much was returned, `data.scope_used` says what the content covers (`main`, `whole`, `selector` or `full`) and `data.language` is the page's `<html lang>`. With `links: true` (over HTTP `include_links`) it also carries the page's links as `data.links`. Not returned: `author`, a summary, favicon or `og:image`.

Monitors are on the HTTP API and need a key; the hosted MCP server has no tool for them. A page monitor checks a page on a schedule, from every 5 minutes to once a month (`include_selectors` limits it to part of the page). A search monitor (`kind: "search"` with `query`) runs a search at most hourly and reports only results it has not seen before. Either can email its creator (`notify_email: true`) or call a signed webhook on change. Price it with `POST /monitors/estimate` (free), create it with `POST /monitors`, then read `GET /monitors/{id}/diffs`. Details: https://clawifi.dev/docs/monitors.md

## Costs

Most calls cost 1 credit. Asking a question about a page (`question`; over HTTP `query`) adds nothing. A page or search with nothing to read costs 0, and failures on Clawifi's side are free. A page that needs the browser costs 3 (`render: "auto"` charges 3 only when it actually renders; `"always"` always does), and a PDF costs 2 for each started 50 pages. A question on a long PDF searches up to 2,000 pages (500 without an account) and costs at most 20 credits. A crawl costs 1 per page, and a monitor check costs 1 (3 with the browser). A repeated identical search within 60 seconds is a cache hit and costs 0. Every response says what it charged in `X-Clawifi-Credits-Charged`. `"dry_run": true` quotes a call before it runs, a `render: "auto"` fetch included. Full table: https://clawifi.dev/pricing.md

## Rules for agents

- Prefer `read` with a `question` (over HTTP: `query` and `top_k`) over reading whole pages: fewer tokens, same cost. Over HTTP, ask for `content_scope: "full"` only when the main content misses what you need (compare `content_chars` with `page_text_chars`).
- `read` opens a browser by itself when a single page needs JavaScript. Set `render: "never"` to skip the browser.
- Price large jobs (a crawl, many pages, a long PDF) with `dry_run: true` first, and ask the person before running them.
- Cite the URL of every passage you use.
- Clawifi reads public pages. It does not bypass logins, paywalls, bot protection or CAPTCHAs; a blocked page answers with the reason (`content_status`, `block_type`) and costs nothing.
