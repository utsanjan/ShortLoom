"""Thin Telegram Bot API client."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from autopilot.config import require_env
from autopilot.errors import AutopilotError, ProviderError
from autopilot.utils.retry import RetryableError, download, request, with_retry

log = logging.getLogger(__name__)

API = "https://api.telegram.org"
MAX_UPLOAD = 49_000_000  # bots can send up to 50 MB
MAX_CAPTION = 1024
MAX_TEXT = 4096

Buttons = list[list[tuple[str, str]]]  # rows of (label, callback data)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _markup(buttons: Buttons | None) -> dict:
    rows = [
        [{"text": label, "callback_data": data} for label, data in row] for row in buttons or []
    ]
    return {"inline_keyboard": rows}


class Telegram:
    def __init__(self, token: str, chat_id: str, dry_run: bool = False):
        self.token = token
        self.chat_id = str(chat_id)
        self.dry_run = dry_run

    @classmethod
    def from_env(cls, dry_run: bool = False) -> Telegram:
        return cls(*require_env("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"), dry_run=dry_run)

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

    def send_message(self, text: str, buttons: Buttons | None = None) -> int | None:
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
        return self.call("sendMessage", json=payload)["message_id"]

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

    def get_updates(self, offset: int) -> list[dict]:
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

    def download_file(self, file_id: str, dest: Path) -> Path:
        info = self.call("getFile", json={"file_id": file_id})
        url = f"{API}/file/bot{self.token}/{info['file_path']}"
        return download(url, dest, what="Telegram download")

    def check(self) -> str:
        bot = self.call("getMe", attempts=1, timeout=20)
        self.call("getChat", attempts=1, timeout=20, json={"chat_id": self.chat_id})
        return f"@{bot['username']} can reach your chat"
