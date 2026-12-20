# gsc-mcp

A Google Search Console MCP server. It gives Claude, Cursor or any MCP client read-only access to your search performance, index status and sitemaps, across as many Google accounts as you connect.

It is three small Python files that you can read in one sitting and change to fit how you work.

- 14 tools, all read-only (the `webmasters.readonly` scope)
- Several Google accounts at once: a property is found under whichever account can see it
- Runs on your machine over stdio. Your data goes from Google to your MCP client and nowhere else
- Markdown tables by default, raw JSON with `response_format="json"`

## Tools

The tools are shaped around the questions people ask about a site. Some wrap the API directly. Others do the follow-up work an analyst would do by hand.

| Tool | Question it answers |
|---|---|
| `compare_periods` | Did traffic drop? Last N days against the previous N, with the pages and queries that lost and gained the most |
| `detect_change` | When did it start? Daily series plus the date of the biggest level shift |
| `striking_distance` | Which queries sit just below the top results, and on which page? |
| `cannibalization` | Which queries are split between two or more of my pages? |
| `ai_traffic` | How much of my Google traffic comes from AI Overviews and AI Mode, how did it move, and which pages get it? |
| `brand_split` | How much of my traffic is brand, how much is non-brand, and how did each move? Uses Google's own brand classification, or your list of brand spellings |
| `search_analytics` | Anything else: any dimensions, regex filters, up to 100,000 rows, optional second period |
| `inspect_url` | Is this URL indexed? Which canonical did Google pick? When was it last crawled? |
| `inspect_urls` | The same for a list of URLs or a whole sitemap, with a summary of every URL that is not indexed |
| `list_sitemaps`, `get_sitemap` | Submitted sitemaps with errors, warnings and URL counts |
| `list_properties` | Every property across every connected account, with permission level |
| `list_accounts`, `auth_status` | Which accounts are connected and whether each sign-in still works |

## Setup

You need Python 3.10 or newer and a Google account with access to at least one Search Console property.

### 1. Get the code

```bash
git clone https://github.com/danishashko/gsc-mcp.git
cd gsc-mcp
python -m venv .venv
.venv/bin/pip install -r requirements.txt
```

On Windows, use `.venv\Scripts\pip` and `.venv\Scripts\python.exe` wherever the commands here say `.venv/bin/pip` and `.venv/bin/python`.

### 2. Create a Google OAuth client

This is a one-time step in the [Google Cloud console](https://console.cloud.google.com/).

1. Create a project.
2. Enable the **Google Search Console API** for it.
3. Open **Google Auth Platform**. Under **Branding**, fill in the app name, your support email, a home page URL and a privacy policy URL (the console keeps the publish button in step 6 disabled without all four). Under **Audience**, choose **External**.
4. Under **Clients**, press **Create client**, choose the application type **Desktop app** and download its JSON file.
5. Save that file as `~/.config/gsc-mcp/client_secret.json` (on Windows: `C:\Users\<you>\.config\gsc-mcp\client_secret.json`).
6. Under **Audience**, press **Publish app**.

Step 6 matters. An app left in Testing issues sign-ins that stop working after 7 days. A published app has no such limit. Google shows an "unverified app" screen when you connect an account, which is expected for a personal tool: choose **Advanced** and continue. Then tell the server the limit is gone by setting `GSC_MCP_TOKEN_TTL_DAYS=0` (see step 4).

### 3. Connect a Google account

```bash
.venv/bin/python auth.py add you@example.com
```

A browser window opens. Sign in and allow read-only access. Run the command again for each further account. Tokens are saved to `~/.config/gsc-mcp/tokens/`, one file per account.

### 4. Add the server to your MCP client

Claude Code:

```bash
claude mcp add gsc --scope user -e GSC_MCP_TOKEN_TTL_DAYS=0 -- /full/path/to/gsc-mcp/.venv/bin/python /full/path/to/gsc-mcp/server.py
```

Claude Desktop, Cursor and other clients that read a JSON config:

```json
{
  "mcpServers": {
    "gsc": {
      "command": "/full/path/to/gsc-mcp/.venv/bin/python",
      "args": ["/full/path/to/gsc-mcp/server.py"],
      "env": { "GSC_MCP_TOKEN_TTL_DAYS": "0" }
    }
  }
}
```

## Things to ask

- "Did organic traffic to example.com drop in the last 28 days? Which pages lost the most?"
- "When did clicks to /pricing/ start falling?"
- "Show me queries where we rank between 5 and 20 with at least 200 impressions, without our brand name."
- "Which queries have two of our pages competing?"
- "How much of our Google traffic came from AI Overviews and AI Mode in the last 28 days? Which pages?"
- "Split the last 90 days into brand and non-brand. Our brand is spelled acme and akme."
- "Check every URL in our sitemap and list the ones Google has not indexed."

## Parameters that change the answer

- **`data_state`**: `final` (default) stops 2 to 3 days ago. `all` includes the newest days, which is what the Search Console interface shows. `hourly_all` with the `hour` dimension gives the last few days by hour.
- **`search_type`**: `web` (default), `image`, `video`, `news`, `discover`, `googleNews`, `webMultimodal` (Google Lens, Circle to Search, image uploads). Discover has no queries and no position.
- **`scope`** on `search_analytics`: `generativeAi` limits the numbers to AI Overviews and AI Mode. Google returns no position and no queries for it, and the data starts on 18 May 2026. `ai_traffic` uses it for you.
- **`aggregation_type`**: `auto` matches the property totals in the interface. `byPage` counts a click once per page and gives higher numbers. Keep one setting within a comparison.
- **`end_date`**: pin it when your numbers have to match a window someone else reported.
- **`account`**: force a specific connected account. By default the account with the highest permission on the property is used.
- A breakdown by query or page adds up to less than the site total, because Google leaves rare queries out. Use `compare_periods` or a query without dimensions for totals. `brand_split` reports that gap as `hidden` when you pass your own brand terms. With Google's classification every click is counted on one side or the other, but it only exists for top-level properties with enough volume.

## What the API does not expose

Page indexing report totals, manual actions, security issues, the Links report and the Core Web Vitals report are only in the Search Console interface. URL inspection is limited by Google to 2,000 URLs per property per day.

## Tests

```bash
.venv/bin/python tests/test_logic.py     # offline, no Google account needed
.venv/bin/python smoke_test.py           # starts the server and speaks MCP to it
GSC_TEST_SITE=https://example.com/ .venv/bin/python smoke_test.py   # also calls every tool on your property
```

## Changing it

Each tool is one decorated Python function in `server.py`. To add a tool, write a function that calls `_query(...)`, give it a docstring that says which question it answers, and decorate it with `@mcp.tool()`. The docstring is what the model reads when it decides which tool to call, so write it for that reader.

Two rules keep the server working: print logs to stderr only, because stdout carries the protocol, and keep `mcp` pinned below version 2 in `requirements.txt`.

## License

MIT
