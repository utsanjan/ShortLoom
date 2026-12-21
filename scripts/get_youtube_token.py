"""One-time YouTube sign-in. Opens the Google consent screen and prints a refresh token.

Set YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET in .env first, then run:
    python scripts/get_youtube_token.py
"""

import sys

from google_auth_oauthlib.flow import InstalledAppFlow

from autopilot.config import load_environment, require_env
from autopilot.errors import ConfigError
from autopilot.youtube import SIGN_IN_SCOPES


def main() -> int:
    load_environment()
    try:
        client_id, secret = require_env("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET")
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1
    client = {
        "installed": {
            "client_id": client_id,
            "client_secret": secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }
    flow = InstalledAppFlow.from_client_config(client, SIGN_IN_SCOPES)
    # "consent" makes Google return a refresh token even if this app was approved before.
    credentials = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    if not credentials.refresh_token:
        print("Google returned no refresh token. Please try again.", file=sys.stderr)
        return 1
    print("\nKeep this secret. Save it as YOUTUBE_REFRESH_TOKEN in .env and in GitHub secrets:\n")
    print(credentials.refresh_token)
    return 0


if __name__ == "__main__":
    sys.exit(main())
