"""Offline tests for the opportunity tools. No Google account needed: the API call is replaced
with canned rows. Run: python tests/test_logic.py"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import server as S

SITE = "https://example.com/"
calls = []


def row(keys, clicks, impressions, position):
    return {
        "keys": keys,
        "clicks": clicks,
        "impressions": impressions,
        "ctr": clicks / impressions if impressions else 0,
        "position": position,
    }


QP = [
    row(["blue widgets", SITE + "widgets/"], 40, 1000, 7.4),
    row(["blue widgets", SITE + "blog/blue-widgets/#faq"], 5, 300, 11.0),
    row(["blue widgets", SITE + "blog/blue-widgets/"], 10, 300, 9.0),
    row(["widget sizes", SITE + "sizes/"], 2, 400, 14.2),
    row(["cheap widgets", SITE + "widgets/"], 90, 900, 2.1),
    row(["widget repair", SITE + "repair/"], 0, 30, 12.0),
    row(["red widgets", SITE + "widgets/"], 8, 500, 6.0),
    row(["red widgets", SITE + "blog/red/"], 0, 20, 40.0),
]


AI_PAGES = [
    {"keys": [SITE + "widgets/"], "clicks": 20, "impressions": 2000, "ctr": 0.01},
    {"keys": [SITE + "sizes/#chart"], "clicks": 6, "impressions": 500, "ctr": 0.012},
    {"keys": [SITE + "sizes/"], "clicks": 4, "impressions": 500, "ctr": 0.008},
]
ALL_PAGES = [
    row([SITE + "widgets/"], 300, 7000, 6.0),
    row([SITE + "sizes/"], 100, 3000, 12.0),
    row([SITE + "repair/"], 50, 1000, 9.0),
]


def fake_query(site_url, start, end, dimensions, filters=None, row_limit=1000, **kw):
    calls.append(
        {
            "start": start,
            "end": end,
            "dims": dimensions,
            "filters": filters,
            "scope": kw.get("scope"),
        }
    )
    if dimensions == ["query", "page"]:
        return QP
    if kw.get("scope") == "generativeAi":
        if dimensions == ["page"]:
            return AI_PAGES
        clicks = 30 if start >= "2026-12-04" else 20
        return [{"clicks": clicks, "impressions": 3000, "ctr": clicks / 3000}]
    if dimensions == ["page"]:
        return ALL_PAGES
    if dimensions == ["brandedClassification"]:
        if site_url.endswith("small.example/"):
            return []
        return [
            row(["NON_BRANDED"], 380, 10400, 10.4),
            row(["BRANDED"], 70, 600, 1.2),
        ]
    ops = [f["operator"] for f in (filters or []) if f["dimension"] == "query"]
    if "includingRegex" in ops:
        return [row([], 100, 1000, 1.5)]
    if "excludingRegex" in ops:
        return [row([], 300, 9000, 12.0)]
    return [row([], 450, 11000, 10.0)]


S._query = fake_query
S._find_account = lambda site_url, account=None: "you@example.com"
fails = 0


def check(name, cond, info=""):
    global fails
    fails += 0 if cond else 1
    print(("PASS" if cond else "FAIL"), name, info)


def J(fn, **kw):
    return json.loads(fn(site_url=SITE, response_format="json", **kw))


# striking_distance
r = J(S.striking_distance, end_date="2026-12-10")
check("window is 28 days", (r["start"], r["end"]) == ("2026-11-13", "2026-12-10"))
got = [(x["query"], x["page"].split("/", 3)[3]) for x in r["rows"]]
check(
    "position 5-20 and 50+ impressions only, by impressions",
    got
    == [
        ("blue widgets", "widgets/"),
        ("blue widgets", "blog/blue-widgets/"),
        ("red widgets", "widgets/"),
        ("widget sizes", "sizes/"),
    ],
    str(got),
)
check("top result and thin query left out", r["matches"] == 4 and not r["truncated"])
blog = r["rows"][1]
check(
    "fragment rows fold into their page",
    (blog["impressions"], blog["clicks"], blog["position"], blog["ctr"])
    == (600, 15, 10.0, 2.5),
    str(blog),
)
r = J(S.striking_distance, end_date="2026-12-10", exclude_terms=["Acme Co.", " "])
rx = [f for f in calls[-1]["filters"] if f["dimension"] == "query"][0]
check(
    "exclude_terms becomes an escaped case-insensitive regex",
    rx
    == {
        "dimension": "query",
        "operator": "excludingRegex",
        "expression": "(?i)acme co\\.",
    },
    str(rx),
)
md = S.striking_distance(site_url=SITE, end_date="2026-12-10", top_n=2)
check("markdown renders and honours top_n", md.count("\n| ") == 3 and "showing 2" in md)
try:
    S.striking_distance(site_url=SITE, search_type="discover")
    check("discover rejected", False)
except ValueError:
    check("discover rejected", True)

# cannibalization
r = J(S.cannibalization, end_date="2026-12-10")
qs = [x["query"] for x in r["queries"]]
check("only the split query is listed", qs == ["blue widgets"], str(qs))
pages = r["queries"][0]["pages"]
check(
    "fragment rows merge into their page",
    [(p["page"].split("/", 3)[3], p["impressions"], p["clicks"]) for p in pages]
    == [("widgets/", 1000, 40), ("blog/blue-widgets/", 600, 15)],
    str(pages),
)
check(
    "share and weighted position",
    pages[1]["share"] == 0.38
    and pages[1]["position"] == 10.0
    and pages[0]["share"] == 0.62,
    str(pages),
)
r = J(S.cannibalization, end_date="2026-12-10", min_share=0.03, min_impressions=500)
check(
    "lower share picks up the weak second page",
    [x["query"] for x in r["queries"]] == ["blue widgets", "red widgets"],
    str([x["query"] for x in r["queries"]]),
)
check(
    "no matches renders",
    "0 queries" in S.cannibalization(site_url=SITE, min_impressions=10**6),
)

# brand_split
calls.clear()
r = J(S.brand_split, brand_terms=["Acme", "acme corp"], end_date="2026-12-10", days=7)
c, p = r["current"], r["previous"]
check(
    "periods are back to back",
    (c["start"], c["end"], p["start"], p["end"])
    == ("2026-12-04", "2026-12-10", "2026-11-27", "2026-12-03"),
)
check(
    "six API calls, no dimensions",
    len(calls) == 6 and all(x["dims"] == [] for x in calls),
)
check("regex", r["brand_regex"] == "(?i)acme|acme corp", r["brand_regex"])
check(
    "hidden = all - brand - non-brand",
    c["hidden"] == {"clicks": 50, "impressions": 1000},
    str(c["hidden"]),
)
check("brand share of visible clicks", r["brand_share_of_known_clicks"] == 0.25)
md = S.brand_split(site_url=SITE, brand_terms=["acme"], page="/blog/", country="USA")
f = calls[-1]["filters"]
check(
    "page and country filters carried",
    {"dimension": "page", "operator": "contains", "expression": "/blog/"} in f
    and {"dimension": "country", "operator": "equals", "expression": "usa"} in f,
)
check(
    "markdown has four segments",
    all(f"| {s} |" in md for s in ("brand", "non_brand", "hidden", "all")),
)
try:
    S.brand_split(site_url=SITE, brand_terms=["", " "])
    check("empty brand_terms rejected", False)
except ValueError:
    check("empty brand_terms rejected", True)

# brand_split with Google's own classification (no brand_terms)
calls.clear()
r = J(S.brand_split, end_date="2026-12-10", days=7)
c = r["current"]
check(
    "no terms uses Google's classification",
    r["method"] == "google" and r["brand_regex"] is None,
)
check(
    "brand and non-brand come from brandedClassification rows",
    (c["brand"]["clicks"], c["non_brand"]["clicks"], c["all"]["clicks"])
    == (70, 380, 450),
    str(c),
)
check(
    "nothing hidden", c["hidden"] == {"clicks": 0, "impressions": 0}, str(c["hidden"])
)
check(
    "four API calls, two grouped by brandedClassification",
    len(calls) == 4 and sum(x["dims"] == ["brandedClassification"] for x in calls) == 2,
    str([x["dims"] for x in calls]),
)
try:
    S.brand_split(site_url="https://small.example/")
    check("property without classification is explained", False)
except ValueError as e:
    check("property without classification is explained", "brand_terms" in str(e))

# ai_traffic
calls.clear()
r = J(S.ai_traffic, end_date="2026-12-10", days=7)
c, p = r["current"], r["previous"]
check(
    "ai_traffic periods are back to back",
    (c["start"], c["end"], p["start"], p["end"])
    == ("2026-12-04", "2026-12-10", "2026-11-27", "2026-12-03"),
)
check(
    "six API calls, three with the generativeAi scope",
    len(calls) == 6 and sum(x["scope"] == "generativeAi" for x in calls) == 3,
    str([(x["dims"], x["scope"]) for x in calls]),
)
check(
    "AI share of clicks and impressions",
    (
        r["ai_share_of_clicks"],
        r["ai_share_of_impressions"],
        r["previous_ai_share_of_clicks"],
    )
    == (round(30 / 450, 4), round(3000 / 11000, 4), round(20 / 450, 4)),
    str((r["ai_share_of_clicks"], r["ai_share_of_impressions"])),
)
check("no position in AI data", "position" not in json.dumps(r))
pages = [
    (x["page"].split("/", 3)[3], x["ai_clicks"], x["ai_impressions"], x["all_clicks"])
    for x in r["pages"]
]
check(
    "pages ranked by AI clicks, fragments folded, all-search clicks alongside",
    pages == [("widgets/", 20, 2000, 300), ("sizes/", 10, 1000, 100)],
    str(pages),
)
check(
    "page count",
    r["pages_with_ai_impressions"] == 2 and not r["previous_period_partial"],
)
md = S.ai_traffic(site_url=SITE, end_date="2026-12-10", days=7, top_n=1)
check(
    "ai_traffic markdown",
    "AI features are 6.7% of clicks" in md and md.count("\n| https") == 1,
    md[-200:],
)
r = J(S.ai_traffic, end_date="2026-06-10")
check("previous period before the data start is flagged", r["previous_period_partial"])
for bad in ({"search_type": "image"}, {"end_date": "2026-05-01"}):
    try:
        S.ai_traffic(site_url=SITE, **bad)
        check(f"ai_traffic rejects {bad}", False)
    except ValueError:
        check(f"ai_traffic rejects {bad}", True)
J(
    S.search_analytics,
    start_date="2026-12-01",
    end_date="2026-12-10",
    scope="generativeAi",
)
check("search_analytics passes scope through", calls[-1]["scope"] == "generativeAi")

print("\nALL PASS" if not fails else f"\n{fails} FAILED")
sys.exit(1 if fails else 0)
