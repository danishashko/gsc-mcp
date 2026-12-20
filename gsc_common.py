"""Shared helpers: token storage, credentials, Search Console REST calls."""

import json
import sys
from pathlib import Path

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials

CONFIG_DIR = Path.home() / ".config" / "gsc-mcp"
TOKENS_DIR = CONFIG_DIR / "tokens"
CLIENT_SECRET = CONFIG_DIR / "client_secret.json"
SCOPES = [
    "https://www.googleapis.com/auth/webmasters.readonly",
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
]
API = "https://www.googleapis.com/webmasters/v3"
INSPECT_API = "https://searchconsole.googleapis.com/v1/urlInspection/index:inspect"


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def accounts() -> list[str]:
    TOKENS_DIR.mkdir(parents=True, exist_ok=True)
    return sorted(p.stem for p in TOKENS_DIR.glob("*.json"))


def creds_for(email: str) -> Credentials:
    data = json.loads((TOKENS_DIR / f"{email}.json").read_text())
    c = Credentials.from_authorized_user_info(data, SCOPES)
    if not c.valid:
        c.refresh(Request())
    return c


def _headers(email: str) -> dict:
    return {"Authorization": f"Bearer {creds_for(email).token}"}


class GSCError(RuntimeError):
    pass


def _check(r: requests.Response) -> dict:
    if not r.ok:
        try:
            msg = r.json().get("error", {}).get("message", r.text)
        except ValueError:
            msg = r.text
        raise GSCError(f"HTTP {r.status_code}: {msg[:500]}")
    return r.json()


def api_get(email: str, path: str) -> dict:
    return _check(requests.get(f"{API}{path}", headers=_headers(email), timeout=60))


def api_post(email: str, url: str, body: dict) -> dict:
    return _check(requests.post(url, headers=_headers(email), json=body, timeout=120))


def list_sites(email: str) -> list[dict]:
    return api_get(email, "/sites").get("siteEntry", [])
