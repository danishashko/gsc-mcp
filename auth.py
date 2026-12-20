"""CLI: `python auth.py add` | `python auth.py list`."""

import sys

import requests
from google_auth_oauthlib.flow import InstalledAppFlow

from gsc_common import CLIENT_SECRET, SCOPES, TOKENS_DIR, accounts


def add():
    if not CLIENT_SECRET.exists():
        sys.exit(f"Missing {CLIENT_SECRET}")
    flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_SECRET), SCOPES)
    args = sys.argv[2:]
    hint = next((a for a in args if "@" in a), None)
    extra = {"login_hint": hint} if hint else {}
    creds = flow.run_local_server(
        port=0,
        prompt="consent",
        access_type="offline",
        open_browser="--no-browser" not in args,
        **extra,
    )
    r = requests.get(
        "https://www.googleapis.com/oauth2/v3/userinfo",
        headers={"Authorization": f"Bearer {creds.token}"},
        timeout=30,
    )
    r.raise_for_status()
    email = r.json()["email"].lower()
    TOKENS_DIR.mkdir(parents=True, exist_ok=True)
    (TOKENS_DIR / f"{email}.json").write_text(creds.to_json())
    print(f"Saved token for {email}")


def lst():
    for e in accounts():
        print(e)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    {"add": add, "list": lst}.get(cmd, lambda: sys.exit("usage: auth.py add|list"))()
