from __future__ import annotations

from autopilot.config import require_env
from autopilot.errors import ProviderError
from autopilot.utils.retry import request

API = "https://api.groq.com/openai/v1"


class GroqProvider:
    name = "groq"

    def __init__(self, model: str):
        self.model = model

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {require_env('GROQ_API_KEY')[0]}"}

    def complete(self, prompt: str, *, job_id: str | None = None) -> str:
        response = request(
            "POST",
            f"{API}/chat/completions",
            what="Groq",
            job_id=job_id,
            attempts=3,
            timeout=120,
            headers=self._headers(),
            json={
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "response_format": {"type": "json_object"},
            },
        )
        try:
            return response.json()["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError) as exc:
            raise ProviderError("Groq returned no text") from exc

    def check(self) -> str:
        response = request(
            "GET", f"{API}/models", what="Groq", attempts=1, timeout=20, headers=self._headers()
        )
        if self.model not in {item["id"] for item in response.json()["data"]}:
            raise ProviderError(
                f"model {self.model} is not available; pick another in settings.yaml"
            )
        return f"{self.model} available"
