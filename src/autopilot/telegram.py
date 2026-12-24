"""Thin Telegram Bot API client."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from autopilot.config import env, require_env
from autopilot.errors import AutopilotError, ConfigError, ProviderError
from autopilot.utils.retry import RetryableError, download, request, with_retry

log = logging.getLogger(__name__)

API = "https://api.telegram.org"
MAX_UPLOAD = 49_000_000  # bots can send up to 50 MB
MAX_CAPTION = 1024
MAX_TEXT = 4096

Buttons = list[list[tuple[str, str]]]  # rows of (label, callback data)
Keyboard = list[list[str]]  # rows of button labels that stay under the text box


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _markup(buttons: Buttons | None) -> dict:
    rows = [
        [{"text": label, "callback_data": data} for label, data in row] for row in buttons or []
    ]
    return {"inline_keyboard": rows}


class Telegram:
    def __init__(
        self, token: str, chat_id: str, dry_run: bool = False, relay: str = "", relay_key: str = ""
    ):
        self.token = token
        self.chat_id = str(chat_id)
        self.dry_run = dry_run
        # The relay (relay/worker.js) receives updates the moment they happen. Without it,
        # Telegram drops button taps that aren't collected within a few minutes.
        self.relay = relay.rstrip("/")
        self.relay_key = relay_key

    @classmethod
    def from_env(cls, dry_run: bool = False) -> Telegram:
        relay = env("TELEGRAM_RELAY_URL")
        if relay and not env("TELEGRAM_RELAY_KEY"):
            raise ConfigError("TELEGRAM_RELAY_URL is set, but TELEGRAM_RELAY_KEY is missing")
        return cls(
            *require_env("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"),
            dry_run=dry_run,
            relay=relay,
            relay_key=env("TELEGRAM_RELAY_KEY"),
        )

    def call(self, method: str, *, attempts: int = 4, timeout: float = 60, **kwargs: Any) -> Any:
        response = request(
            "POST",
            f"{API}/bot{self.token}/{method}",
            what=f"Telegram {method}",
            attempts=attempts,
            timeout=timeout,
            **kwargs,
        )
        return response.json()["result"]

    def send_message(
        self,
        text: str,
        buttons: Buttons | None = None,
        *,
        keyboard: Keyboard | None = None,
        reply_to: int | None = None,
    ) -> int | None:
        """`keyboard` stays under the text box until replaced; `reply_to` quotes a message."""
        if self.dry_run:
            log.info("Dry run: would send a Telegram message: %s", _clip(text, 200))
            return None
        payload: dict[str, Any] = {
            "chat_id": self.chat_id,
            "text": _clip(text, MAX_TEXT),
            "link_preview_options": {"is_disabled": True},
        }
        if buttons:
            payload["reply_markup"] = _markup(buttons)
        elif keyboard:
            payload["reply_markup"] = {
                "keyboard": [[{"text": label} for label in row] for row in keyboard],
                "resize_keyboard": True,
                "is_persistent": True,
            }
        if reply_to:
            payload["reply_parameters"] = {
                "message_id": reply_to,
                "allow_sending_without_reply": True,
            }
        return self.call("sendMessage", json=payload)["message_id"]

    def edit_message(self, message_id: int, text: str, buttons: Buttons | None = None) -> None:
        self._best_effort(
            "editMessageText",
            {
                "chat_id": self.chat_id,
                "message_id": message_id,
                "text": _clip(text, MAX_TEXT),
                "link_preview_options": {"is_disabled": True},
                "reply_markup": _markup(buttons),
            },
        )

    def send_video(self, path: Path, caption: str, buttons: Buttons | None = None) -> int | None:
        if self.dry_run:
            log.info("Dry run: would send %s to Telegram", path.name)
            return None
        data = {
            "chat_id": self.chat_id,
            "caption": _clip(caption, MAX_CAPTION),
            "supports_streaming": "true",
            "width": "1080",
            "height": "1920",
        }
        if buttons:
            data["reply_markup"] = json.dumps(_markup(buttons))

        def call() -> int:
            # Open the file on each try: a failed attempt leaves it partly read.
            with path.open("rb") as handle:
                try:
                    result = self.call(
                        "sendVideo",
                        attempts=1,
                        timeout=300,
                        data=data,
                        files={"video": (path.name, handle, "video/mp4")},
                    )
                except ProviderError as exc:
                    raise RetryableError(str(exc)) from exc
            return result["message_id"]

        return with_retry(call, what="Telegram video", attempts=3)

    def send_audio(self, path: Path, caption: str, buttons: Buttons | None = None) -> None:
        if self.dry_run:
            log.info("Dry run: would send %s to Telegram", path.name)
            return
        data = {"chat_id": self.chat_id, "caption": _clip(caption, MAX_CAPTION)}
        if buttons:
            data["reply_markup"] = json.dumps(_markup(buttons))
        with path.open("rb") as handle:
            self.call("sendAudio", data=data, files={"audio": (path.name, handle, "audio/mp4")})

    def get_updates(self, offset: int) -> list[dict]:
        """Updates from `offset` on. Asking for them confirms the ones before it."""
        if self.relay:
            response = request(
                "POST",
                f"{self.relay}/getUpdates",
                what="Telegram relay",
                timeout=30,
                headers={"authorization": f"Bearer {self.relay_key}"},
                json={"offset": offset},
            )
            return response.json()["result"]
        return self.call(
            "getUpdates",
            json={"offset": offset, "timeout": 0, "allowed_updates": ["message", "callback_query"]},
        )

    def _best_effort(self, method: str, payload: dict) -> None:
        """For cosmetic calls. Telegram rejects answers to button presses older than a minute."""
        if self.dry_run:
            return
        try:
            self.call(method, attempts=1, json=payload)
        except AutopilotError as exc:
            log.debug("Ignored: %s", exc)

    def answer_callback(self, callback_id: str, text: str) -> None:
        self._best_effort(
            "answerCallbackQuery", {"callback_query_id": callback_id, "text": _clip(text, 200)}
        )

    def set_buttons(self, message_id: int, buttons: Buttons | None) -> None:
        self._best_effort(
            "editMessageReplyMarkup",
            {"chat_id": self.chat_id, "message_id": message_id, "reply_markup": _markup(buttons)},
        )

    def set_commands(self, commands: list[tuple[str, str]]) -> None:
        """Fill Telegram's "/" menu, for my chat only."""
        self._best_effort(
            "setMyCommands",
            {
                "commands": [{"command": name, "description": text} for name, text in commands],
                "scope": {"type": "chat", "chat_id": self.chat_id},
            },
        )

    def download_file(self, file_id: str, dest: Path) -> Path:
        info = self.call("getFile", json={"file_id": file_id})
        url = f"{API}/file/bot{self.token}/{info['file_path']}"
        return download(url, dest, what="Telegram download")

    def check(self) -> str:
        bot = self.call("getMe", attempts=1, timeout=20)
        self.call("getChat", attempts=1, timeout=20, json={"chat_id": self.chat_id})
        hook = self.call("getWebhookInfo", attempts=1, timeout=20)
        if not self.relay:
            if hook.get("url"):
                raise ConfigError(
                    "the bot sends updates to a relay, but TELEGRAM_RELAY_URL is empty"
                )
            return (
                f"@{bot['username']} can reach your chat, but taps can get lost without the "
                "relay. See docs/SETUP.md"
            )
        if hook.get("url") != f"{self.relay}/telegram":
            raise ConfigError("the bot doesn't send updates to the relay. Run setup_relay.py")
        if error := hook.get("last_error_message"):
            raise ConfigError(f"the relay failed to take an update: {error}")
        self.get_updates(0)  # checks the key, without confirming anything
        return f"@{bot['username']} can reach your chat, through the relay"
