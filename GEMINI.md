# Clawifi

The `clawifi` MCP server (https://api.clawifi.dev/mcp) gives you web search and page reading. Docs: https://clawifi.dev/docs

- Search: `search` returns ranked results (url, title, snippet). With an account, `read_pages` (1 to 5) also reads the top results.
- Read a page or PDF as Markdown: `read` with `urls`. Add `question` to get only the passages that answer it.
- Named values from a page: `extract` with `fields` or a `preset`. A site's URLs: `map`. An overview of linked pages: `crawl`.
- Costs: 1 credit a page or search, 3 in a browser. `dry_run=true` gives the price without running the call.
- Without an account all five tools work with low limits; filters, `read_pages`, several addresses and browser pages need one. When a tool asks for sign-in, tell the user to run `/mcp auth clawifi` (a free account has 1,000 credits a month).
- Cite the URL of every passage you use. Clawifi reads public pages; it does not bypass logins, paywalls or CAPTCHAs.
