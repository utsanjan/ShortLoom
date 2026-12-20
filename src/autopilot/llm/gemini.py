from __future__ import annotations

from autopilot.config import require_env
from autopilot.errors import ProviderError
from autopilot.utils.retry import request

API = "https://generativelanguage.googleapis.com/v1beta/models"


class GeminiProvider:
    def __init__(self, model: str):
        self.name = self.model = model

    def _headers(self) -> dict[str, str]:
        return {"x-goog-api-key": require_env("GEMINI_API_KEY")[0]}

    def complete(self, prompt: str, *, job_id: str | None = None) -> str:
        response = request(
            "POST",
            f"{API}/{self.model}:generateContent",
            what="Gemini",
            job_id=job_id,
            attempts=1,  # the next model in the list is quicker than waiting for this one
            timeout=150,
            headers=self._headers(),
            json={
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"responseMimeType": "application/json"},
            },
        )
        data = response.json()
        try:
            parts = data["candidates"][0]["content"]["parts"]
        except (KeyError, IndexError) as exc:
            reason = data.get("promptFeedback") or data.get("candidates")
            raise ProviderError(f"Gemini returned no text: {str(reason)[:200]}") from exc
        return "".join(part.get("text", "") for part in parts if not part.get("thought"))

    def check(self) -> str:
        request(
            "GET", f"{API}/{self.model}", what="Gemini", attempts=1, timeout=20,
            headers=self._headers(),
        )  # fmt: skip
        return f"{self.model} available"
