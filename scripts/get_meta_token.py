"""Turn a short-lived Meta token into a Page token that doesn't expire, and save the IDs.

1. In .env, set META_APP_ID and META_APP_SECRET from your Meta app (App settings → Basic).
2. In the Graph API Explorer, pick your app, add the permissions listed below, click
   "Generate Access Token", and put it in .env as META_USER_TOKEN. It lasts about an hour.
3. Run this from the repo root. It saves META_PAGE_ID, META_PAGE_TOKEN and META_IG_USER_ID
   to .env and removes META_USER_TOKEN. With several Pages, pass the Page's name.
"""

from __future__ import annotations

import sys
from pathlib import Path

import requests
from dotenv import dotenv_values, set_key, unset_key

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".env"
GRAPH = "https://graph.facebook.com/v27.0"
PERMISSIONS = (
    "pages_show_list, pages_read_engagement, pages_manage_posts, pages_manage_engagement, "
    "instagram_basic, instagram_content_publish, instagram_manage_comments, "
    "instagram_manage_insights, business_management"
)


def get(path: str, **params: str) -> dict:
    answer = requests.get(f"{GRAPH}/{path}", params=params, timeout=30).json()
    if "error" in answer:
        sys.exit(f"Meta said: {answer['error'].get('message')}")
    return answer


def main() -> None:
    values = dotenv_values(ENV)
    app, secret, short = (
        values.get(k) for k in ("META_APP_ID", "META_APP_SECRET", "META_USER_TOKEN")
    )
    if not (app and secret and short):
        sys.exit(
            "Set META_APP_ID, META_APP_SECRET and META_USER_TOKEN in .env.\n"
            f"Permissions: {PERMISSIONS}"
        )
    long_lived = get(
        "oauth/access_token",
        grant_type="fb_exchange_token",
        client_id=app,
        client_secret=secret,
        fb_exchange_token=short,
    )["access_token"]
    pages = get(
        "me/accounts",
        access_token=long_lived,
        fields="name,id,access_token,instagram_business_account{id,username}",
    ).get("data", [])
    wanted = " ".join(sys.argv[1:]).strip().casefold()
    choices = [p for p in pages if not wanted or p["name"].casefold() == wanted]
    if not choices:
        sys.exit("No Facebook Page found. Did you tick your Page when generating the token?")
    if len(choices) > 1:
        names = ", ".join(p["name"] for p in choices)
        sys.exit(f"You manage several Pages ({names}). Run again with the Page's name.")
    page = choices[0]
    expiry = get("debug_token", input_token=page["access_token"], access_token=f"{app}|{secret}")[
        "data"
    ].get("expires_at")
    instagram = page.get("instagram_business_account") or {}
    set_key(ENV, "META_PAGE_ID", page["id"], quote_mode="never")
    set_key(ENV, "META_PAGE_TOKEN", page["access_token"], quote_mode="never")
    if instagram.get("id"):
        set_key(ENV, "META_IG_USER_ID", instagram["id"], quote_mode="never")
    unset_key(ENV, "META_USER_TOKEN")
    print(f"Saved the token for the Page “{page['name']}”.")
    print("It never expires." if expiry == 0 else "Warning: this token expires. See docs/SETUP.md.")
    if instagram.get("username"):
        print(f"Instagram: @{instagram['username']}")
    else:
        print("No Instagram account is linked to this Page, so only Facebook will be used.")
    print("Add META_PAGE_ID, META_PAGE_TOKEN and META_IG_USER_ID to your GitHub secrets.")


if __name__ == "__main__":
    main()
