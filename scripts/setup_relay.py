"""Put the Telegram relay on your Cloudflare account, for free, and point your bot at it.

Telegram throws away button taps that nobody collects within a few minutes. The relay
(relay/worker.js) takes every update the moment it happens, answers taps at once, and starts
the review workflow on GitHub.

Needs Node.js. Sign in to Cloudflare once with `npx wrangler login`, then run this from the
repo root. Running it again is safe: it keeps what exists. `--remove` points the bot back at
plain Telegram.
"""

from __future__ import annotations

import json
import re
import secrets
import subprocess
import sys
from pathlib import Path

import requests
from dotenv import dotenv_values, set_key

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".env"
RELAY = ROOT / "relay"
LOCAL = RELAY / "wrangler.local.toml"
DATABASE = "shortloom-relay"
WRANGLER = ["npx", "--yes", "wrangler@4"]


def wrangler(*args: str, secret: str | None = None) -> str:
    result = subprocess.run(
        [*WRANGLER, *args], cwd=RELAY, input=secret, capture_output=True, text=True
    )
    if result.returncode:
        sys.exit(f"wrangler {args[0]} failed:\n{result.stdout[-1500:]}\n{result.stderr[-1500:]}")
    return result.stdout


def telegram(token: str, method: str, **payload: object) -> dict:
    answer = requests.post(
        f"https://api.telegram.org/bot{token}/{method}", json=payload, timeout=30
    )
    body = answer.json()
    if not body.get("ok"):
        sys.exit(f"Telegram {method} failed: {body.get('description')}")
    return body["result"]


def github_repo() -> str:
    """The repo's current name. Its old name redirects, which would turn a POST into a GET."""
    remote = subprocess.run(
        ["git", "remote", "get-url", "origin"], cwd=ROOT, capture_output=True, text=True
    ).stdout
    match = re.search(r"github\.com[:/]([\w.-]+/[\w.-]+?)(?:\.git)?$", remote.strip())
    if not match:
        sys.exit("Could not read the GitHub repo from `git remote get-url origin`.")
    answer = requests.get(f"https://api.github.com/repos/{match.group(1)}", timeout=30)
    return answer.json().get("full_name", match.group(1))


def database_id() -> str:
    def find() -> str | None:
        listed = json.loads(wrangler("d1", "list", "--json"))
        return next((db["uuid"] for db in listed if db["name"] == DATABASE), None)

    if found := find():
        return found
    wrangler("d1", "create", DATABASE)
    return find() or sys.exit("The database was created, but can't be found.")


def main() -> None:
    values = dotenv_values(ENV)
    token, chat = values.get("TELEGRAM_BOT_TOKEN"), values.get("TELEGRAM_CHAT_ID")
    if not (token and chat):
        sys.exit("Fill in TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env first.")
    if not re.fullmatch(r"-?\d+", chat):
        sys.exit("TELEGRAM_CHAT_ID in .env must be a number, with nothing after it.")
    if "--remove" in sys.argv:
        telegram(token, "deleteWebhook")
        set_key(ENV, "TELEGRAM_RELAY_URL", "", quote_mode="never")
        print("The bot no longer uses the relay. Remove TELEGRAM_RELAY_URL from GitHub secrets.")
        return
    dispatch = values.get("GITHUB_DISPATCH_TOKEN", "")
    if not dispatch:
        print("No GITHUB_DISPATCH_TOKEN in .env: taps will wait for the next scheduled review.")
    for name in ("TELEGRAM_RELAY_KEY", "TELEGRAM_WEBHOOK_SECRET"):
        if not values.get(name):
            values[name] = secrets.token_urlsafe(32)
            set_key(ENV, name, values[name], quote_mode="never")

    print("Checking your Cloudflare sign-in...")
    wrangler("whoami")
    repo = github_repo()
    template = (RELAY / "wrangler.toml").read_text()
    LOCAL.write_text(
        template.replace("filled-in-by-setup_relay.py", database_id())
        + f'\n[vars]\nCHAT_ID = "{chat}"\nGITHUB_REPO = "{repo}"\n'
    )
    print("Deploying the relay...")
    output = wrangler("deploy", "--config", LOCAL.name)
    match = re.search(r"https://[\w.-]+\.workers\.dev", output)
    if not match:
        sys.exit(f"Deployed, but no workers.dev address was printed:\n{output[-1500:]}")
    url = match.group(0)
    for name, value in (
        ("BOT_TOKEN", token),
        ("WEBHOOK_SECRET", values["TELEGRAM_WEBHOOK_SECRET"]),
        ("RELAY_KEY", values["TELEGRAM_RELAY_KEY"]),
        ("GITHUB_TOKEN", dispatch),
    ):
        if value:
            wrangler("secret", "put", name, "--config", LOCAL.name, secret=value)

    check = requests.post(
        f"{url}/getUpdates",
        headers={"authorization": f"Bearer {values['TELEGRAM_RELAY_KEY']}"},
        json={"offset": 0},
        timeout=30,
    )
    if check.status_code != 200 or not check.json().get("ok"):
        sys.exit(f"The relay is up but didn't answer as expected (HTTP {check.status_code}).")
    telegram(
        token,
        "setWebhook",
        url=f"{url}/telegram",
        secret_token=values["TELEGRAM_WEBHOOK_SECRET"],
        allowed_updates=["message", "callback_query"],
        max_connections=5,
    )
    set_key(ENV, "TELEGRAM_RELAY_URL", url, quote_mode="never")
    print(
        f"\nDone. The bot now sends everything to {url}\n"
        "Add these GitHub secrets, with the values from .env:\n"
        "  TELEGRAM_RELAY_URL\n  TELEGRAM_RELAY_KEY"
    )


if __name__ == "__main__":
    main()
