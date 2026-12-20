"""Multi-account Google Search Console MCP server (read-only)."""

import json
import math
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from urllib.parse import quote, unquote

import requests
from mcp.server.fastmcp import FastMCP

import gsc_common as g

mcp = FastMCP("gsc")
_owner_cache: dict[str, str] = {}
_PERM_RANK = {"siteOwner": 0, "siteFullUser": 1, "siteRestrictedUser": 2}
SEARCH_TYPES = (
    "web",
    "image",
    "video",
    "news",
    "discover",
    "googleNews",
    "webMultimodal",
)
SCOPES = ("generativeAi",)  # AI Overviews and AI Mode only; data starts 2026-05-18
AI_DATA_START = date(2026, 5, 18)
DATA_STATES = ("final", "all", "hourly_all")
API_PAGE = 25000  # Search Analytics max rows per request
# A Google OAuth app in Testing mode issues refresh tokens that die after 7 days.
# Set GSC_MCP_TOKEN_TTL_DAYS=0 once the app is published to production.
TOKEN_TTL_DAYS = int(os.environ.get("GSC_MCP_TOKEN_TTL_DAYS", "7"))


def _fmt(data, response_format: str, md: str) -> str:
    return json.dumps(data, indent=2, default=str) if response_format == "json" else md


def _iso(d: date) -> str:
    return d.isoformat()


def _default_end() -> date:
    return date.today() - timedelta(days=3)  # final GSC data lags ~2-3 days


def _all_sites() -> dict[str, list[tuple[str, str]]]:
    """site_url -> [(account, permission)] across every connected account."""
    out: dict[str, list[tuple[str, str]]] = {}
    for email in g.accounts():
        try:
            for s in g.list_sites(email):
                out.setdefault(s["siteUrl"], []).append((email, s["permissionLevel"]))
        except Exception as e:
            g.log(f"list_sites failed for {email}: {e}")
    return out


def _find_account(site_url: str, account: str | None = None) -> str:
    if account:
        if account not in g.accounts():
            raise ValueError(
                f"Account {account} is not connected. Connected: {g.accounts()}"
            )
        return account
    if site_url in _owner_cache:
        return _owner_cache[site_url]
    sites = _all_sites()
    for url, owners in sites.items():
        best = sorted(owners, key=lambda o: _PERM_RANK.get(o[1], 9))[0]
        _owner_cache[url] = best[0]
    if site_url not in _owner_cache:
        hint = [u for u in sites if site_url.split("//")[-1].strip("/") in u]
        raise ValueError(
            f"No connected account has access to {site_url}."
            + (
                f" Did you mean: {hint}?"
                if hint
                else " Use list_properties for exact site_url values."
            )
        )
    return _owner_cache[site_url]


def _query(
    site_url,
    start,
    end,
    dimensions,
    filters=None,
    row_limit=1000,
    search_type="web",
    data_state="final",
    aggregation_type="auto",
    account=None,
    scope=None,
):
    if scope and scope not in SCOPES:
        raise ValueError(f"scope must be one of {SCOPES} or omitted")
    if search_type not in SEARCH_TYPES:
        raise ValueError(f"search_type must be one of {SEARCH_TYPES}")
    if data_state not in DATA_STATES:
        raise ValueError(f"data_state must be one of {DATA_STATES}")
    if "hour" in (dimensions or []) and data_state != "hourly_all":
        raise ValueError("The 'hour' dimension requires data_state='hourly_all'.")
    email = _find_account(site_url, account)
    url = f"{g.API}/sites/{quote(site_url, safe='')}/searchAnalytics/query"
    rows, start_row = [], 0
    while len(rows) < row_limit:
        body = {
            "startDate": start,
            "endDate": end,
            "rowLimit": min(API_PAGE, row_limit - len(rows)),
            "startRow": start_row,
            "type": search_type,
            "dataState": data_state,
            "aggregationType": aggregation_type,
        }
        if scope:
            body["scope"] = scope
        if dimensions:
            body["dimensions"] = dimensions
        if filters:
            body["dimensionFilterGroups"] = [{"groupType": "and", "filters": filters}]
        batch = g.api_post(email, url, body).get("rows", [])
        rows += batch
        if len(batch) < body["rowLimit"]:
            break
        start_row += len(batch)
    return rows


def _totals(rows):
    c = sum(r["clicks"] for r in rows)
    i = sum(r["impressions"] for r in rows)
    pos = sum(r.get("position", 0) * r["impressions"] for r in rows) / i if i else 0
    return {"clicks": c, "impressions": i, "ctr": (c / i if i else 0), "position": pos}


def _table(rows, dims):
    head = "| " + " | ".join(dims + ["clicks", "impr", "ctr", "pos"]) + " |"
    lines = [head, "|" + "---|" * (len(dims) + 4)]
    for r in rows:
        cells = [str(k).replace("|", "\\|") for k in r.get("keys", [])] + [
            str(int(r["clicks"])),
            str(int(r["impressions"])),
            f"{r['ctr'] * 100:.1f}%",
            f"{r['position']:.1f}"
            if "position" in r
            else "-",  # Discover has no position
        ]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def _filters(page=None, query=None, country=None, device=None):
    f = []
    if page:
        f.append(
            {
                "dimension": "page",
                "operator": "equals" if page.startswith("http") else "contains",
                "expression": page,
            }
        )
    if query:
        f.append({"dimension": "query", "operator": "equals", "expression": query})
    if country:
        f.append(
            {
                "dimension": "country",
                "operator": "equals",
                "expression": country.lower(),
            }
        )
    if device:
        f.append(
            {"dimension": "device", "operator": "equals", "expression": device.upper()}
        )
    return f or None


# ---------------------------------------------------------------- accounts


@mcp.tool()
def list_accounts(response_format: str = "markdown") -> str:
    """List connected Google accounts."""
    a = g.accounts()
    return _fmt(
        a,
        response_format,
        "\n".join(f"- {e}" for e in a) or "No accounts. Run auth.py add.",
    )


@mcp.tool()
def auth_status(response_format: str = "markdown") -> str:
    """Check every connected account: token works or expired, property count, and when it was granted.
    A Google OAuth app in Testing mode issues refresh tokens that expire about 7 days after grant;
    publishing the app to production removes that limit. Re-run `python auth.py add <email>`
    for any account marked EXPIRED."""
    out = []
    for email in g.accounts():
        path = g.TOKENS_DIR / f"{email}.json"
        granted = datetime.fromtimestamp(path.stat().st_mtime)
        row = {
            "account": email,
            "granted": granted.strftime("%Y-%m-%d %H:%M"),
            "expires_approx": (
                (granted + timedelta(days=TOKEN_TTL_DAYS)).strftime("%Y-%m-%d %H:%M")
                if TOKEN_TTL_DAYS
                else "no fixed expiry"
            ),
        }
        try:
            row["properties"] = len(g.list_sites(email))
            row["status"] = "OK"
        except Exception as e:
            msg = str(e)
            row["status"] = (
                "EXPIRED"
                if ("invalid_grant" in msg or "expired" in msg.lower())
                else "ERROR"
            )
            row["error"] = msg[:200]
        out.append(row)
    md = (
        "| account | status | properties | granted | expires ~ |\n|---|---|---|---|---|\n"
        + "\n".join(
            f"| {r['account']} | {r['status']} | {r.get('properties', '-')} | {r['granted']} | {r['expires_approx']} |"
            for r in out
        )
    )
    bad = [r["account"] for r in out if r["status"] != "OK"]
    if bad:
        md += "\n\nRe-auth: " + "; ".join(f"`python auth.py add {b}`" for b in bad)
    return _fmt(out, response_format, md)


@mcp.tool()
def list_properties(response_format: str = "markdown") -> str:
    """List every Search Console property across ALL connected accounts with permission level.
    A property under several accounts is listed once per account; tools auto-pick the highest permission."""
    out = []
    for email in g.accounts():
        try:
            for s in g.list_sites(email):
                out.append(
                    {
                        "account": email,
                        "site_url": s["siteUrl"],
                        "permission": s["permissionLevel"],
                    }
                )
        except Exception as e:
            out.append({"account": email, "error": str(e)})
    md = "| account | property | permission |\n|---|---|---|\n" + "\n".join(
        f"| {o['account']} | {o.get('site_url', 'ERROR: ' + o.get('error', ''))} | {o.get('permission', '')} |"
        for o in out
    )
    return _fmt(out, response_format, md)


# ---------------------------------------------------------------- performance


@mcp.tool()
def search_analytics(
    site_url: str,
    start_date: str,
    end_date: str,
    dimensions: list[str] | None = None,
    filters: list[dict] | None = None,
    row_limit: int = 100,
    search_type: str = "web",
    data_state: str = "final",
    aggregation_type: str = "auto",
    compare_start: str | None = None,
    compare_end: str | None = None,
    scope: str | None = None,
    account: str | None = None,
    response_format: str = "markdown",
) -> str:
    """Query Search Analytics (dates YYYY-MM-DD).
    dimensions: query, page, country, device, date, searchAppearance, brandedClassification, hour (hour needs data_state='hourly_all').
    filters: [{"dimension":"page","operator":"contains|equals|notContains|notEquals|includingRegex|excludingRegex","expression":"/blog"}] (AND-ed).
    search_type: web | image | video | news | discover | googleNews | webMultimodal (Lens, Circle to Search).
    scope: "generativeAi" limits the numbers to AI Overviews and AI Mode (no position, no query dimension, data from 2026-05-18).
    data_state: final (default) | all (includes fresh, not-yet-final last 1-2 days) | hourly_all.
    aggregation_type: auto | byPage | byProperty.
    row_limit: up to 100000 (paged in 25k chunks).
    Optional compare_start/compare_end runs the same query for a second period.
    account: force a specific connected account; default auto-picks the one with the highest permission."""
    row_limit = max(1, min(row_limit, 100000))
    dims = dimensions or []
    kw = dict(
        search_type=search_type,
        data_state=data_state,
        aggregation_type=aggregation_type,
        account=account,
        scope=scope,
    )
    rows = _query(site_url, start_date, end_date, dims, filters, row_limit, **kw)
    result = {
        "site_url": site_url,
        "account": _find_account(site_url, account),
        "rows": rows,
    }
    md = (
        f"### {site_url} {start_date}..{end_date} ({search_type}{', ' + scope if scope else ''}, {len(rows)} rows)\n"
        + _table(rows, dims)
    )
    if compare_start and compare_end:
        prev = _query(
            site_url, compare_start, compare_end, dims, filters, row_limit, **kw
        )
        result["compare_rows"] = prev
        md += (
            f"\n\n### Compare {compare_start}..{compare_end} ({len(prev)} rows)\n"
            + _table(prev, dims)
        )
    return _fmt(result, response_format, md)


def _movers(a_rows, b_rows, dim, n):
    a = {r["keys"][0]: r for r in a_rows}
    b = {r["keys"][0]: r for r in b_rows}
    diffs = []
    for k in set(a) | set(b):
        now = int(a[k]["clicks"]) if k in a else 0
        before = int(b[k]["clicks"]) if k in b else 0
        diffs.append(
            {dim: k, "prev_clicks": before, "cur_clicks": now, "delta": now - before}
        )
    losers = [d for d in sorted(diffs, key=lambda x: x["delta"]) if d["delta"] < 0][:n]
    gainers = [d for d in sorted(diffs, key=lambda x: -x["delta"]) if d["delta"] > 0][
        :n
    ]
    return losers, gainers


@mcp.tool()
def compare_periods(
    site_url: str,
    days: int = 28,
    end_date: str | None = None,
    search_type: str = "web",
    data_state: str = "final",
    page: str | None = None,
    top_n: int = 10,
    account: str | None = None,
    response_format: str = "markdown",
) -> str:
    """Totals (clicks/impressions/ctr/position) for the N days ending end_date vs the previous N days,
    plus top losing AND gaining pages and queries.
    end_date defaults to 3 days ago (final-data lag). data_state="all" includes fresh not-yet-final days, which is what the Search Console UI shows. page: optional full URL (equals) or substring (contains)
    to scope everything to one page/section."""
    end = date.fromisoformat(end_date) if end_date else _default_end()
    s1 = end - timedelta(days=days - 1)
    e0 = s1 - timedelta(days=1)
    s0 = e0 - timedelta(days=days - 1)
    f = _filters(page=page)
    kw = dict(search_type=search_type, data_state=data_state, account=account)
    cur = _totals(_query(site_url, _iso(s1), _iso(end), [], f, **kw))
    prev = _totals(_query(site_url, _iso(s0), _iso(e0), [], f, **kw))
    movers = {}
    for dim in ("page", "query"):
        a = _query(site_url, _iso(s1), _iso(end), [dim], f, row_limit=API_PAGE, **kw)
        b = _query(site_url, _iso(s0), _iso(e0), [dim], f, row_limit=API_PAGE, **kw)
        losers, gainers = _movers(a, b, dim, top_n)
        movers[dim] = {"losers": losers, "gainers": gainers}
    pct = lambda x, y: f"{(x - y) / y * 100:+.0f}%" if y else "n/a"
    data = {
        "site_url": site_url,
        "scope": page,
        "current": {"start": _iso(s1), "end": _iso(end), **cur},
        "previous": {"start": _iso(s0), "end": _iso(e0), **prev},
        "clicks_change": pct(cur["clicks"], prev["clicks"]),
        "movers": movers,
    }
    md = [
        f"## {site_url}{' [' + page + ']' if page else ''}: {_iso(s1)}..{_iso(end)} vs {_iso(s0)}..{_iso(e0)} ({search_type})",
        "| period | clicks | impr | ctr | pos |",
        "|---|---|---|---|---|",
    ]
    for n, t in (("current", cur), ("previous", prev)):
        md.append(
            f"| {n} | {int(t['clicks'])} | {int(t['impressions'])} | {t['ctr'] * 100:.2f}% | {t['position']:.1f} |"
        )
    md.append(
        f"\nClicks {pct(cur['clicks'], prev['clicks'])}, impressions {pct(cur['impressions'], prev['impressions'])}"
    )
    for dim, m in movers.items():
        for kind in ("losers", "gainers"):
            md.append(f"\n### Top {kind} by {dim} (clicks)")
            md += [
                f"- {unquote(i[dim])}: {i['prev_clicks']} -> {i['cur_clicks']} ({i['delta']:+d})"
                for i in m[kind]
            ] or ["- none"]
    return _fmt(data, response_format, "\n".join(md))


def _change_point(ys: list[float], min_seg: int):
    """Single mean-shift change point: split maximising |mean diff| * sqrt(n1*n2/n)."""
    n = len(ys)
    best = None
    for k in range(min_seg, n - min_seg + 1):
        a, b = ys[:k], ys[k:]
        ma, mb = sum(a) / len(a), sum(b) / len(b)
        score = abs(mb - ma) * math.sqrt(len(a) * len(b) / n)
        if best is None or score > best[0]:
            best = (score, k, ma, mb)
    return best


@mcp.tool()
def detect_change(
    site_url: str,
    days: int = 90,
    end_date: str | None = None,
    metric: str = "clicks",
    page: str | None = None,
    query: str | None = None,
    country: str | None = None,
    device: str | None = None,
    search_type: str = "web",
    data_state: str = "final",
    min_segment_days: int = 7,
    account: str | None = None,
    response_format: str = "markdown",
) -> str:
    """Daily time series + the single most significant level shift (drop or rise) in the window.
    metric: clicks | impressions | ctr | position. Scope with page (full URL = equals, else contains),
    query (exact), country (ISO-3 e.g. isr), device (DESKTOP|MOBILE|TABLET).
    Use data_state='all' to include the freshest 1-2 days. Returns the change date, mean before/after, % change,
    and a weekly summary. Days with no data are counted as 0 clicks/impressions."""
    if metric not in ("clicks", "impressions", "ctr", "position"):
        raise ValueError("metric must be clicks, impressions, ctr or position")
    end = (
        date.fromisoformat(end_date)
        if end_date
        else (date.today() if data_state != "final" else _default_end())
    )
    start = end - timedelta(days=days - 1)
    rows = _query(
        site_url,
        _iso(start),
        _iso(end),
        ["date"],
        _filters(page, query, country, device),
        row_limit=days + 5,
        search_type=search_type,
        data_state=data_state,
        account=account,
    )
    by_day = {r["keys"][0]: r for r in rows if r.get("impressions")}
    if not by_day:
        return _fmt(
            {"site_url": site_url, "series": []},
            response_format,
            "No data for this scope/window.",
        )
    last = max(by_day)
    series = []
    d = start
    while _iso(d) <= last:
        r = by_day.get(_iso(d))
        if r:
            val = r[metric] * (100 if metric == "ctr" else 1)
        else:
            val = 0.0 if metric in ("clicks", "impressions") else None
        series.append({"date": _iso(d), metric: val})
        d += timedelta(days=1)
    ys = [s[metric] for s in series if s[metric] is not None]
    dates = [s["date"] for s in series if s[metric] is not None]
    cp = (
        _change_point(ys, max(2, min_segment_days))
        if len(ys) >= 2 * min_segment_days
        else None
    )
    change = None
    if cp and abs(cp[3] - cp[2]) > 1e-9:
        _, k, ma, mb = cp
        change = {
            "date": dates[k],
            "mean_before": round(ma, 2),
            "mean_after": round(mb, 2),
            "pct_change": round((mb - ma) / ma * 100, 1) if ma else None,
            "direction": "up" if mb > ma else "down",
        }
    weeks = []
    for i in range(0, len(series), 7):
        chunk = [s[metric] for s in series[i : i + 7] if s[metric] is not None]
        if chunk:
            agg = (
                sum(chunk)
                if metric in ("clicks", "impressions")
                else sum(chunk) / len(chunk)
            )
            weeks.append({"week_start": series[i]["date"], metric: round(agg, 2)})
    scope = ", ".join(
        f"{k}={v}"
        for k, v in (
            ("page", page),
            ("query", query),
            ("country", country),
            ("device", device),
        )
        if v
    )
    md = [
        f"## {site_url} {metric} {_iso(start)}..{last}"
        + (f" [{scope}]" if scope else "")
    ]
    if change:
        note = " (lower = better)" if metric == "position" else ""
        md.append(
            f"**Change point: {change['date']}**: {metric} {change['direction']} from "
            f"{change['mean_before']}/day to {change['mean_after']}/day ({change['pct_change']}%){note}"
        )
    else:
        md.append("Not enough days to detect a change point.")
    md += ["", f"| week starting | {metric} |", "|---|---|"]
    md += [f"| {w['week_start']} | {w[metric]} |" for w in weeks]
    data = {
        "site_url": site_url,
        "scope": scope,
        "change": change,
        "weekly": weeks,
        "series": series,
    }
    return _fmt(data, response_format, "\n".join(md))


# ---------------------------------------------------------------- opportunities

_RE2_META = set("\\.+*?()|[]{}^$")


def _window(days: int, end_date: str | None, data_state: str) -> tuple[date, date]:
    end = (
        date.fromisoformat(end_date)
        if end_date
        else (date.today() if data_state != "final" else _default_end())
    )
    return end - timedelta(days=days - 1), end


def _term_regex(terms: list[str]) -> str:
    """Case-insensitive RE2 alternation of literal terms."""
    clean = [t.strip().lower() for t in terms or [] if t and t.strip()]
    if not clean:
        raise ValueError("Pass at least one non-empty term.")
    esc = ["".join("\\" + c if c in _RE2_META else c for c in t) for t in clean]
    return "(?i)" + "|".join(esc)


def _query_page_rows(
    site_url, start, end, page, country, exclude_terms, search_type, data_state, account
):
    if search_type in ("discover", "googleNews"):
        raise ValueError(f"search_type={search_type} has no queries or positions.")
    f = _filters(page=page, country=country) or []
    if exclude_terms:
        f.append(
            {
                "dimension": "query",
                "operator": "excludingRegex",
                "expression": _term_regex(exclude_terms),
            }
        )
    rows = _query(
        site_url,
        _iso(start),
        _iso(end),
        ["query", "page"],
        f or None,
        row_limit=API_PAGE,
        search_type=search_type,
        data_state=data_state,
        account=account,
    )
    # Search Console reports page#fragment as its own row: fold those into the page.
    merged: dict[tuple[str, str], dict] = {}
    for r in rows:
        key = (r["keys"][0], r["keys"][1].split("#")[0])
        m = merged.setdefault(
            key, {"keys": list(key), "clicks": 0, "impressions": 0, "_pos": 0.0}
        )
        m["clicks"] += r["clicks"]
        m["impressions"] += r["impressions"]
        m["_pos"] += r.get("position", 0) * r["impressions"]
    out = []
    for m in merged.values():
        i = m["impressions"]
        m["ctr"] = m["clicks"] / i if i else 0
        m["position"] = m.pop("_pos") / i if i else 0
        out.append(m)
    return out, len(rows) >= API_PAGE


@mcp.tool()
def striking_distance(
    site_url: str,
    days: int = 28,
    end_date: str | None = None,
    min_position: float = 5.0,
    max_position: float = 20.0,
    min_impressions: int = 50,
    page: str | None = None,
    country: str | None = None,
    exclude_terms: list[str] | None = None,
    top_n: int = 25,
    search_type: str = "web",
    data_state: str = "final",
    account: str | None = None,
    response_format: str = "markdown",
) -> str:
    """Queries that rank just below the top results: average position between min_position and
    max_position with at least min_impressions in the window, sorted by impressions.
    Each row is one query and the page Google shows for it, so the fix has an address.
    URL fragments (#section) are merged into their page.
    page: full URL (equals) or substring (contains) to scope to a page or section.
    country: ISO-3 (e.g. usa). exclude_terms: words to drop, e.g. brand names (case-insensitive).
    Reads the top 25,000 query+page rows by clicks; `truncated` says if the site has more."""
    start, end = _window(days, end_date, data_state)
    rows, truncated = _query_page_rows(
        site_url,
        start,
        end,
        page,
        country,
        exclude_terms,
        search_type,
        data_state,
        account,
    )
    hits = [
        r
        for r in rows
        if r["impressions"] >= min_impressions
        and min_position <= r.get("position", 0) <= max_position
    ]
    hits.sort(key=lambda r: (-r["impressions"], r["position"]))
    out = [
        {
            "query": r["keys"][0],
            "page": r["keys"][1],
            "clicks": int(r["clicks"]),
            "impressions": int(r["impressions"]),
            "ctr": round(r["ctr"] * 100, 2),
            "position": round(r["position"], 1),
        }
        for r in hits[: max(1, top_n)]
    ]
    data = {
        "site_url": site_url,
        "start": _iso(start),
        "end": _iso(end),
        "position_range": [min_position, max_position],
        "min_impressions": min_impressions,
        "matches": len(hits),
        "rows_scanned": len(rows),
        "truncated": truncated,
        "rows": out,
    }
    md = [
        f"## {site_url} striking distance {_iso(start)}..{_iso(end)}",
        f"{len(hits)} query+page pairs at position {min_position:g} to {max_position:g} "
        f"with {min_impressions}+ impressions (showing {len(out)}).",
        "",
        "| query | page | pos | impr | clicks | ctr |",
        "|---|---|---|---|---|---|",
    ]
    md += [
        f"| {o['query'].replace('|', chr(92) + '|')} | {unquote(o['page'])} | {o['position']} "
        f"| {o['impressions']} | {o['clicks']} | {o['ctr']}% |"
        for o in out
    ] or ["| none | | | | | |"]
    return _fmt(data, response_format, "\n".join(md))


@mcp.tool()
def cannibalization(
    site_url: str,
    days: int = 28,
    end_date: str | None = None,
    min_impressions: int = 100,
    min_share: float = 0.2,
    page: str | None = None,
    country: str | None = None,
    exclude_terms: list[str] | None = None,
    top_n: int = 20,
    search_type: str = "web",
    data_state: str = "final",
    account: str | None = None,
    response_format: str = "markdown",
) -> str:
    """Queries where two or more of the site's pages each take a real share of the impressions.
    A query is listed when its pages total at least min_impressions and at least two pages each
    hold min_share (0.2 = 20%) of them. URL fragments (#section) are merged into their page.
    Brand queries often show several pages on purpose (sitelinks): pass exclude_terms to drop them.
    page: full URL (equals) or substring (contains) to keep only rows for that page or section.
    country: ISO-3. Reads the top 25,000 query+page rows by clicks; `truncated` says if there are more."""
    start, end = _window(days, end_date, data_state)
    rows, truncated = _query_page_rows(
        site_url,
        start,
        end,
        page,
        country,
        exclude_terms,
        search_type,
        data_state,
        account,
    )
    by_q: dict[str, dict[str, dict]] = {}
    for r in rows:
        q, p = r["keys"]
        m = by_q.setdefault(q, {}).setdefault(
            p, {"clicks": 0, "impressions": 0, "_pos": 0.0}
        )
        m["clicks"] += r["clicks"]
        m["impressions"] += r["impressions"]
        m["_pos"] += r.get("position", 0) * r["impressions"]
    found = []
    for q, pages in by_q.items():
        total = sum(m["impressions"] for m in pages.values())
        if total < min_impressions:
            continue
        strong = [
            {
                "page": p,
                "clicks": int(m["clicks"]),
                "impressions": int(m["impressions"]),
                "share": round(m["impressions"] / total, 2),
                "position": round(m["_pos"] / m["impressions"], 1),
            }
            for p, m in pages.items()
            if m["impressions"] and m["impressions"] >= min_share * total
        ]
        if len(strong) < 2:
            continue
        strong.sort(key=lambda x: -x["impressions"])
        found.append(
            {
                "query": q,
                "impressions": int(total),
                "clicks": int(sum(m["clicks"] for m in pages.values())),
                "pages": strong,
            }
        )
    found.sort(key=lambda x: -x["impressions"])
    out = found[: max(1, top_n)]
    data = {
        "site_url": site_url,
        "start": _iso(start),
        "end": _iso(end),
        "min_impressions": min_impressions,
        "min_share": min_share,
        "matches": len(found),
        "rows_scanned": len(rows),
        "truncated": truncated,
        "queries": out,
    }
    md = [
        f"## {site_url} cannibalization {_iso(start)}..{_iso(end)}",
        f"{len(found)} queries split across 2+ pages (showing {len(out)}).",
    ]
    for o in out:
        md.append(f"\n### {o['query']} ({o['impressions']} impr, {o['clicks']} clicks)")
        md += [
            f"- {unquote(p['page'])}: {p['share'] * 100:.0f}% of impr, pos {p['position']}, {p['clicks']} clicks"
            for p in o["pages"]
        ]
    return _fmt(data, response_format, "\n".join(md))


@mcp.tool()
def brand_split(
    site_url: str,
    brand_terms: list[str] | None = None,
    days: int = 28,
    end_date: str | None = None,
    page: str | None = None,
    country: str | None = None,
    search_type: str = "web",
    data_state: str = "final",
    account: str | None = None,
    response_format: str = "markdown",
) -> str:
    """Brand vs non-brand search traffic for the last N days against the previous N days.
    Leave brand_terms out to use Google's own brand classification (top-level properties with
    enough volume, data from 2026-02-21). Pass brand_terms to decide yourself: every spelling of
    the brand as people type it, e.g. ["acme", "acme corp", "akme"] (matched anywhere in the
    query, case-insensitive).
    Returns clicks, impressions, CTR and position for brand, non-brand and all queries. With
    brand_terms, Google hides rare queries, so brand + non-brand is less than the total: the gap
    is reported as `hidden`.
    page: full URL (equals) or substring (contains). country: ISO-3."""
    if search_type in ("discover", "googleNews"):
        raise ValueError(f"search_type={search_type} has no queries.")
    rx = _term_regex(brand_terms) if brand_terms is not None else None
    start, end = _window(days, end_date, data_state)
    e0 = start - timedelta(days=1)
    s0 = e0 - timedelta(days=days - 1)
    base = _filters(page=page, country=country) or []
    kw = dict(search_type=search_type, data_state=data_state, account=account)

    def seg(s, e, op):
        f = base + (
            [{"dimension": "query", "operator": op, "expression": rx}] if op else []
        )
        return _totals(_query(site_url, _iso(s), _iso(e), [], f or None, **kw))

    def google_split(s, e):
        rows = _query(
            site_url, _iso(s), _iso(e), ["brandedClassification"], base or None, **kw
        )
        by = {r["keys"][0]: r for r in rows}
        return {
            "brand": _totals([by["BRANDED"]] if "BRANDED" in by else []),
            "non_brand": _totals([by["NON_BRANDED"]] if "NON_BRANDED" in by else []),
            "all": seg(s, e, None),
            "_rows": len(rows),
        }

    if rx is None:
        cur, prev = google_split(start, end), google_split(s0, e0)
        if not cur.pop("_rows") + prev.pop("_rows"):
            raise ValueError(
                "Google has no brand classification for this property (it needs a top-level "
                "property with enough query volume). Pass brand_terms instead."
            )
    else:
        ops = (
            ("brand", "includingRegex"),
            ("non_brand", "excludingRegex"),
            ("all", None),
        )
        cur = {name: seg(start, end, op) for name, op in ops}
        prev = {name: seg(s0, e0, op) for name, op in ops}
    for d in (cur, prev):
        d["hidden"] = {
            k: max(0, d["all"][k] - d["brand"][k] - d["non_brand"][k])
            for k in ("clicks", "impressions")
        }
    known = cur["brand"]["clicks"] + cur["non_brand"]["clicks"]
    data = {
        "site_url": site_url,
        "method": "terms" if rx else "google",
        "brand_regex": rx,
        "current": {"start": _iso(start), "end": _iso(end), **cur},
        "previous": {"start": _iso(s0), "end": _iso(e0), **prev},
        "brand_share_of_known_clicks": (
            round(cur["brand"]["clicks"] / known, 3) if known else None
        ),
    }
    pct = lambda x, y: f"{(x - y) / y * 100:+.0f}%" if y else "n/a"
    md = [
        f"## {site_url} brand vs non-brand ({'your terms' if rx else 'Google classification'}): {_iso(start)}..{_iso(end)} vs {_iso(s0)}..{_iso(e0)}",
        "| segment | clicks | prev | change | impr | prev | ctr | pos |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for name in ("brand", "non_brand", "hidden", "all"):
        c, p = cur[name], prev[name]
        ctr = f"{c['ctr'] * 100:.2f}%" if "ctr" in c else "-"
        pos = f"{c['position']:.1f}" if "position" in c else "-"
        md.append(
            f"| {name} | {int(c['clicks'])} | {int(p['clicks'])} | {pct(c['clicks'], p['clicks'])} "
            f"| {int(c['impressions'])} | {int(p['impressions'])} | {ctr} | {pos} |"
        )
    if known:
        md.append(
            f"\nBrand is {cur['brand']['clicks'] / known * 100:.0f}% of clicks from visible queries."
        )
    return _fmt(data, response_format, "\n".join(md))


@mcp.tool()
def ai_traffic(
    site_url: str,
    days: int = 28,
    end_date: str | None = None,
    page: str | None = None,
    country: str | None = None,
    top_n: int = 15,
    search_type: str = "web",
    data_state: str = "final",
    account: str | None = None,
    response_format: str = "markdown",
) -> str:
    """How much Google Search traffic comes from generative AI features (AI Overviews and AI Mode):
    clicks, impressions and CTR from AI features against all search for the last N days and the
    previous N days, the AI share of each, and the pages that get the AI clicks.
    Google reports no average position and no queries for AI features, and the data starts on
    2026-05-18. search_type: web | webMultimodal | discover.
    page: full URL (equals) or substring (contains). country: ISO-3."""
    if search_type not in ("web", "webMultimodal", "discover"):
        raise ValueError(
            "AI feature data exists for web, webMultimodal and discover only."
        )
    start, end = _window(days, end_date, data_state)
    if end < AI_DATA_START:
        raise ValueError(f"AI feature data starts on {_iso(AI_DATA_START)}.")
    e0 = start - timedelta(days=1)
    s0 = e0 - timedelta(days=days - 1)
    f = _filters(page=page, country=country)
    kw = dict(search_type=search_type, data_state=data_state, account=account)

    def totals(s, e, scope):
        t = _totals(_query(site_url, _iso(s), _iso(e), [], f, scope=scope, **kw))
        return {k: t[k] for k in ("clicks", "impressions", "ctr")}

    cur = {"ai": totals(start, end, "generativeAi"), "all": totals(start, end, None)}
    prev = {"ai": totals(s0, e0, "generativeAi"), "all": totals(s0, e0, None)}

    def by_page(scope):
        out: dict[str, dict] = {}
        for r in _query(
            site_url, _iso(start), _iso(end), ["page"], f, API_PAGE, scope=scope, **kw
        ):
            m = out.setdefault(
                r["keys"][0].split("#")[0], {"clicks": 0, "impressions": 0}
            )
            m["clicks"] += r["clicks"]
            m["impressions"] += r["impressions"]
        return out

    ai_pages, all_pages = by_page("generativeAi"), by_page(None)
    ranked = sorted(
        ai_pages.items(), key=lambda kv: (-kv[1]["clicks"], -kv[1]["impressions"])
    )
    rows = []
    for url, a in ranked[: max(1, top_n)]:
        t = all_pages.get(url, {"clicks": 0, "impressions": 0})
        rows.append(
            {
                "page": url,
                "ai_clicks": int(a["clicks"]),
                "ai_impressions": int(a["impressions"]),
                "all_clicks": int(t["clicks"]),
                "all_impressions": int(t["impressions"]),
            }
        )
    share = lambda d, k: round(d["ai"][k] / d["all"][k], 4) if d["all"][k] else None
    data = {
        "site_url": site_url,
        "current": {"start": _iso(start), "end": _iso(end), **cur},
        "previous": {"start": _iso(s0), "end": _iso(e0), **prev},
        "ai_share_of_clicks": share(cur, "clicks"),
        "ai_share_of_impressions": share(cur, "impressions"),
        "previous_ai_share_of_clicks": share(prev, "clicks"),
        "previous_period_partial": s0 < AI_DATA_START,
        "pages_with_ai_impressions": len(ai_pages),
        "pages": rows,
    }
    pct = lambda x, y: f"{(x - y) / y * 100:+.0f}%" if y else "n/a"
    sh = lambda v: f"{v * 100:.1f}%" if v is not None else "n/a"
    md = [
        f"## {site_url} AI Overviews and AI Mode: {_iso(start)}..{_iso(end)} vs {_iso(s0)}..{_iso(e0)} ({search_type})",
        "| segment | clicks | prev | change | impr | prev | change | ctr |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for name, label in (("ai", "AI features"), ("all", "all search")):
        c, p = cur[name], prev[name]
        md.append(
            f"| {label} | {int(c['clicks'])} | {int(p['clicks'])} | {pct(c['clicks'], p['clicks'])} "
            f"| {int(c['impressions'])} | {int(p['impressions'])} | {pct(c['impressions'], p['impressions'])} "
            f"| {c['ctr'] * 100:.2f}% |"
        )
    md.append(
        f"\nAI features are {sh(data['ai_share_of_clicks'])} of clicks and "
        f"{sh(data['ai_share_of_impressions'])} of impressions "
        f"(previous period: {sh(data['previous_ai_share_of_clicks'])} of clicks)."
    )
    if data["previous_period_partial"]:
        md.append(
            f"The previous period starts before {_iso(AI_DATA_START)}, when this data begins."
        )
    md += [
        f"\n### Pages by AI clicks ({len(ai_pages)} pages had AI impressions, showing {len(rows)})",
        "| page | AI clicks | AI impr | all clicks | all impr |",
        "|---|---|---|---|---|",
    ]
    md += [
        f"| {unquote(r['page'])} | {r['ai_clicks']} | {r['ai_impressions']} | {r['all_clicks']} | {r['all_impressions']} |"
        for r in rows
    ] or ["| none | | | | |"]
    return _fmt(data, response_format, "\n".join(md))


# ---------------------------------------------------------------- indexing


def _inspect(email, site_url, url):
    try:
        res = g.api_post(
            email, g.INSPECT_API, {"inspectionUrl": url, "siteUrl": site_url}
        )
        return url, res.get("inspectionResult", {}), None
    except Exception as e:
        return url, {}, str(e)


@mcp.tool()
def inspect_url(
    site_url: str,
    url: str,
    account: str | None = None,
    response_format: str = "markdown",
) -> str:
    """URL Inspection (index status, canonical, last crawl, rich results) for one URL."""
    email = _find_account(site_url, account)
    _, res, err = _inspect(email, site_url, url)
    if err:
        raise g.GSCError(err)
    idx = res.get("indexStatusResult", {})
    md = "\n".join(f"- {k}: {v}" for k, v in idx.items()) or "No index status."
    rich = res.get("richResultsResult", {})
    if rich:
        md += f"\n- richResults: {rich.get('verdict')} " + ", ".join(
            d.get("richResultType", "?") for d in rich.get("detectedItems", [])
        )
    return _fmt(res, response_format, md)


def _sitemap_urls(sitemap_url: str, limit: int, depth: int = 0) -> list[str]:
    r = requests.get(
        sitemap_url, timeout=60, headers={"User-Agent": "Mozilla/5.0 (gsc-mcp)"}
    )
    r.raise_for_status()
    locs = re.findall(r"<loc>\s*(.*?)\s*</loc>", r.text, flags=re.I | re.S)
    locs = [l.replace("&amp;", "&") for l in locs]
    if "<sitemapindex" in r.text.lower() and depth < 2:
        out: list[str] = []
        for child in locs:
            if len(out) >= limit:
                break
            try:
                out += _sitemap_urls(child, limit - len(out), depth + 1)
            except Exception as e:
                g.log(f"child sitemap {child} failed: {e}")
        return out[:limit]
    return locs[:limit]


@mcp.tool()
def inspect_urls(
    site_url: str,
    urls: list[str] | None = None,
    sitemap_url: str | None = None,
    max_urls: int = 100,
    account: str | None = None,
    response_format: str = "markdown",
) -> str:
    """Bulk URL Inspection. Pass `urls`, or `sitemap_url` (sitemap or sitemap index; URLs are read from it).
    max_urls caps the run (hard max 500; Google quota is 2,000 inspections/day and 600/min per property).
    Returns a coverageState summary plus every URL that is NOT 'Submitted and indexed' with its reason,
    and any URL where Google chose a different canonical."""
    max_urls = max(1, min(max_urls, 500))
    todo = list(urls or [])
    if sitemap_url:
        todo += _sitemap_urls(sitemap_url, max_urls)
    todo = list(dict.fromkeys(todo))[:max_urls]
    if not todo:
        raise ValueError("Pass urls or sitemap_url.")
    email = _find_account(site_url, account)
    with ThreadPoolExecutor(max_workers=4) as ex:
        results = list(ex.map(lambda u: _inspect(email, site_url, u), todo))
    rows, summary = [], {}
    for url, res, err in results:
        idx = res.get("indexStatusResult", {})
        state = f"ERROR: {err[:120]}" if err else idx.get("coverageState", "unknown")
        summary[state] = summary.get(state, 0) + 1
        rows.append(
            {
                "url": url,
                "coverageState": state,
                "verdict": idx.get("verdict"),
                "googleCanonical": idx.get("googleCanonical"),
                "userCanonical": idx.get("userCanonical"),
                "lastCrawlTime": idx.get("lastCrawlTime"),
                "robotsTxtState": idx.get("robotsTxtState"),
                "indexingState": idx.get("indexingState"),
                "pageFetchState": idx.get("pageFetchState"),
            }
        )
    md = [
        f"## {site_url}: inspected {len(rows)} URLs",
        "| coverageState | count |",
        "|---|---|",
    ]
    md += [f"| {k} | {v} |" for k, v in sorted(summary.items(), key=lambda x: -x[1])]
    problems = [r for r in rows if r["coverageState"] != "Submitted and indexed"]
    if problems:
        md += [
            "",
            "### Not 'Submitted and indexed'",
            "| url | state | google canonical | last crawl |",
            "|---|---|---|---|",
        ]
        for r in problems:
            gc = (
                "self"
                if r["googleCanonical"] == r["url"]
                else (r["googleCanonical"] or "-")
            )
            md.append(
                f"| {unquote(r['url'])} | {r['coverageState']} | {unquote(gc)} | {r['lastCrawlTime'] or '-'} |"
            )
    canon_mismatch = [
        r
        for r in rows
        if r["googleCanonical"]
        and r["userCanonical"]
        and r["googleCanonical"] != r["userCanonical"]
    ]
    if canon_mismatch:
        md += ["", f"### Google chose a different canonical ({len(canon_mismatch)})"]
        md += [
            f"- {r['url']}: user={r['userCanonical']} google={r['googleCanonical']}"
            for r in canon_mismatch
        ]
    return _fmt(
        {"site_url": site_url, "summary": summary, "results": rows},
        response_format,
        "\n".join(md),
    )


def _sitemap_md(s: dict) -> str:
    contents = ", ".join(
        f"{c.get('type')}: {c.get('submitted', 0)} submitted"
        for c in s.get("contents", [])
    )
    flags = " [index]" if s.get("isSitemapsIndex") else ""
    flags += " [PENDING]" if s.get("isPending") else ""
    return (
        f"- {s['path']}{flags}: submitted {s.get('lastSubmitted', '?')}, downloaded {s.get('lastDownloaded', '?')}, "
        f"errors {s.get('errors', 0)}, warnings {s.get('warnings', 0)}"
        + (f", {contents}" if contents else "")
    )


@mcp.tool()
def list_sitemaps(
    site_url: str, account: str | None = None, response_format: str = "markdown"
) -> str:
    """List submitted sitemaps with last submitted/downloaded, errors, warnings and submitted URL counts."""
    email = _find_account(site_url, account)
    res = g.api_get(email, f"/sites/{quote(site_url, safe='')}/sitemaps").get(
        "sitemap", []
    )
    md = "\n".join(_sitemap_md(s) for s in res) or "No sitemaps."
    return _fmt(res, response_format, md)


@mcp.tool()
def get_sitemap(
    site_url: str,
    sitemap_url: str,
    account: str | None = None,
    response_format: str = "markdown",
) -> str:
    """Details for one submitted sitemap (status, errors, warnings, submitted URL counts by content type).
    Google no longer reports per-sitemap indexed counts via the API; use inspect_urls with this sitemap_url for that."""
    email = _find_account(site_url, account)
    res = g.api_get(
        email,
        f"/sites/{quote(site_url, safe='')}/sitemaps/{quote(sitemap_url, safe='')}",
    )
    return _fmt(res, response_format, _sitemap_md(res))


if __name__ == "__main__":
    mcp.run()
