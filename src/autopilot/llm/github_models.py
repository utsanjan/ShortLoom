"""GitHub Models: free AI that a workflow reaches with its own token (`permissions: models:
read`), with daily limits of its own. The bot chats through it, so the script models keep theirs.
"""

from __future__ import annotations

from autopilot.config import require_env
from autopilot.errors import ProviderError
from autopilot.utils.retry import request

API = "https://models.github.ai/inference"


class GitHubModelsProvider:
    def __init__(self, model: str):
        self.name = self.model = model

    def complete(self, prompt: str, *, job_id: str | None = None) -> str:
        response = request(
            "POST",
            f"{API}/chat/completions",
            what="GitHub Models",
            job_id=job_id,
            attempts=3,
            timeout=60,
            headers={"Authorization": f"Bearer {require_env('GITHUB_TOKEN')[0]}"},
            json={
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "response_format": {"type": "json_object"},
            },
        )
        try:
            return response.json()["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError) as exc:
            raise ProviderError("GitHub Models returned no text") from exc
