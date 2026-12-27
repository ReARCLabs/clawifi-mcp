# Clawifi

The `clawifi` MCP server (https://api.clawifi.dev/mcp) gives you web search and page reading. Docs: https://clawifi.dev/docs

- Search: `search` returns ranked results (url, title, snippet). `read_pages` (1 to 5) also reads the top results.
- Read a page or PDF as Markdown: `read` with `urls` (one address, or up to 10). Add `question` to get only the passages that answer it.
- Ask several pages at once: `read` with 2 to 10 `urls` and `questions`, one for each address in the same order. Match the results by `input_index`.
- Check whether a page holds an exact text: `read` with one address and `find` (case-sensitive, no `question`). `data.find.count` is the number of matches; `null` means unknown, not zero, and `reason` says why.
- Named values from a page: `extract` with `fields` or a `preset`. A site's URLs: `map`. An overview of linked pages: `crawl`.
- `detail="compact"` on any tool leaves out repeated metadata.
- Costs: 1 credit a page or search, 3 in a browser, 2 for each started 50 PDF pages. `question`, `questions` and `find` add nothing, except that a `question` on a PDF over 50 pages searches the whole file, for at most 20 credits. `dry_run=true` gives the price without running the call.
- Every call needs an account. When a tool asks for sign-in, tell the user to run `/mcp auth clawifi` and sign in or create a free account (1,000 credits a month, no card), then make the call again.
- Cite the URL of every passage you use. Clawifi reads public pages; it does not bypass logins, paywalls or CAPTCHAs.
