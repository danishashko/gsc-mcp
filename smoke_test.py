"""Drive the server over stdio the way an MCP client does: initialize, list tools, call a few.
Run: python smoke_test.py            (protocol only, no Google account needed)
     GSC_TEST_SITE=https://example.com/ python smoke_test.py   (also calls every tool on that property)"""

import json
import os
import re
from datetime import date, timedelta
import subprocess
import sys
from pathlib import Path

EXPECTED = {
    "list_accounts", "auth_status", "list_properties", "search_analytics", "compare_periods",
    "detect_change", "striking_distance", "cannibalization", "brand_split", "ai_traffic", "inspect_url",
    "inspect_urls", "list_sitemaps", "get_sitemap",
}  # fmt: skip
p = subprocess.Popen(
    [sys.executable, str(Path(__file__).parent / "server.py")],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.DEVNULL,
    text=True,
    encoding="utf-8",
)
n = 0
fails = 0


def rpc(method, params=None, notify=False):
    global n
    msg = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        msg["params"] = params
    if not notify:
        n += 1
        msg["id"] = n
    p.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
    p.stdin.flush()
    while not notify:
        r = json.loads(p.stdout.readline())
        if r.get("id") == n:
            return r


def check(name, cond, info=""):
    global fails
    fails += 0 if cond else 1
    print("PASS" if cond else "FAIL", name, info)


def call(name, args, expect_err=False):
    r = rpc("tools/call", {"name": name, "arguments": args})
    res = r.get("result", {})
    is_err = bool(r.get("error") or res.get("isError"))
    text = "".join(c.get("text", "") for c in res.get("content", []))
    check(
        f"{name}{' (expected error)' if expect_err else ''}",
        is_err == expect_err and bool(text),
        text[:160].replace("\n", " "),
    )
    return text


init = rpc(
    "initialize",
    {
        "protocolVersion": "2024-11-05",
        "capabilities": {},
        "clientInfo": {"name": "smoke", "version": "1"},
    },
)
check("initialize", "result" in init)
rpc("notifications/initialized", notify=True)
tools = {t["name"]: t for t in rpc("tools/list")["result"]["tools"]}
check("tools/list", set(tools) == EXPECTED, str(sorted(set(tools) ^ EXPECTED)))
check("every tool has a description", all(t.get("description") for t in tools.values()))
call("list_accounts", {})
call("detect_change", {"site_url": "https://example.invalid/", "metric": "bogus"}, True)
call("brand_split", {"site_url": "https://example.invalid/", "brand_terms": []}, True)
call("list_accounts", {})  # still alive after errors

site = os.environ.get("GSC_TEST_SITE")
if site:
    # A domain property is named sc-domain:example.com; inspect its homepage.
    home = site if site.startswith("http") else f"https://{site.split(':', 1)[1]}/"
    brand = home.split("//")[-1].removeprefix("www.").split(".")[0]
    for name, args in [
        ("auth_status", {}),
        ("list_properties", {}),
        ("search_analytics", {"site_url": site, "start_date": str(date.today() - timedelta(days=31)), "end_date": str(date.today() - timedelta(days=4)), "dimensions": ["query"], "row_limit": 5}),
        ("compare_periods", {"site_url": site, "top_n": 3}),
        ("detect_change", {"site_url": site}),
        ("striking_distance", {"site_url": site, "top_n": 5}),
        ("cannibalization", {"site_url": site, "top_n": 5}),
        ("brand_split", {"site_url": site, "brand_terms": [brand]}),
        ("ai_traffic", {"site_url": site, "top_n": 5}),
        ("inspect_url", {"site_url": site, "url": home}),
        ("list_sitemaps", {"site_url": site}),
    ]:  # fmt: skip
        out = call(name, args)
    call("inspect_urls", {"site_url": site, "urls": [home]})
    sitemap = re.search(
        r"https?://[^\s|)\]]+", out
    )  # first sitemap that list_sitemaps printed
    if sitemap:
        call("get_sitemap", {"site_url": site, "sitemap_url": sitemap.group(0)})
    else:
        print("SKIP get_sitemap (the property has no submitted sitemap)")
p.kill()
print("\nALL PASS" if not fails else f"\n{fails} FAILED")
sys.exit(1 if fails else 0)
