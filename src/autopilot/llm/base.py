"""Provider-independent JSON generation: validate, retry with feedback, then fall back."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from pathlib import Path
from string import Template
from typing import Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from autopilot.config import LLMChoice, LLMSettings
from autopilot.errors import AutopilotError, LLMError
from autopilot.utils.logging import for_job

log = logging.getLogger(__name__)
M = TypeVar("M", bound=BaseModel)
Check = Callable[[M], list[str]]  # returns the problems found, empty when the answer is fine
MAX_TRIES = 3
USED_UP = re.compile(r"per ?day", re.IGNORECASE)  # how an error names a daily limit
BUSY = re.compile(r"HTTP (429|503)")
BUSY_WAITS = (20, 60)  # seconds before asking a busy writer again. A better script is worth it
# Hyphens and spaces that some models use and the fonts can't draw, written directly or as JSON
# escapes.
LOOKALIKES = {
    r"[\u2010\u2011]|\\u201[01]": "-",
    r"[\u00a0\u2009\u202f]|\\u(00a0|2009|202f)": " ",
}


class LLMProvider(Protocol):
    name: str

    def complete(self, prompt: str, *, job_id: str | None = None) -> str:
        """Return the model's raw reply, which should be a JSON object."""
        ...


class JSONGenerator(Protocol):
    def generate_json(
        self, prompt: str, schema: type[M], *, check: Check | None = None,
        job_id: str | None = None, writing: bool = False,
    ) -> M: ...  # fmt: skip


def extract_json(text: str) -> str:
    """Drop a Markdown fence or chatter around the JSON object."""
    for pattern, plain in LOOKALIKES.items():
        text = re.sub(pattern, plain, text, flags=re.IGNORECASE)
    match = re.search(r"\{.*\}", text, re.DOTALL)
    return match.group(0) if match else text


def _problems(exc: ValidationError) -> list[str]:
    return [f"{'.'.join(map(str, e['loc'])) or 'JSON'}: {e['msg']}" for e in exc.errors()]


class LLMClient:
    def __init__(self, providers: list[LLMProvider], writers: list[LLMProvider] | None = None):
        self.providers = providers
        self.writers = providers if writers is None else writers
        self._used_up: set[str] = set()  # nothing left for today, so don't ask again

    def generate_json(
        self, prompt: str, schema: type[M], *, check: Check | None = None,
        job_id: str | None = None, writing: bool = False,
    ) -> M:  # fmt: skip
        """The first usable answer. `writing` asks only the writers, and waits for busy ones."""
        failures: list[str] = []
        for provider in self.writers if writing else self.providers:
            for wait in (0, *BUSY_WAITS) if writing else (0,):
                if provider.name in self._used_up:
                    break
                if wait:
                    time.sleep(wait)
                try:
                    return self._ask(provider, prompt, schema, check, job_id)
                except AutopilotError as exc:
                    for_job(log, job_id).warning("%s gave up: %s", provider.name, exc)
                    failures.append(f"{provider.name}: {str(exc)[:300]}")
                    if USED_UP.search(str(exc)):
                        self._used_up.add(provider.name)
                    elif not BUSY.search(str(exc)):
                        break
        reason = " | ".join(failures) or "every model is used up for today"
        raise LLMError(f"No model gave a usable answer. {reason}")

    def _ask(
        self,
        provider: LLMProvider,
        prompt: str,
        schema: type[M],
        check: Check | None,
        job_id: str | None,
    ) -> M:
        base = (
            f"{prompt}\n\nReply with one JSON object only, no Markdown. It must match this JSON "
            f"schema:\n{json.dumps(schema.model_json_schema())}"
        )
        problems: list[str] = []
        for attempt in range(1, MAX_TRIES + 1):
            full = base
            if problems:
                full += (
                    "\n\nYour previous answer was rejected. Fix all of these:\n- "
                    + "\n- ".join(problems)
                )
            raw = provider.complete(full, job_id=job_id)
            try:
                answer = schema.model_validate_json(extract_json(raw))
            except ValidationError as exc:
                problems = _problems(exc)
            else:
                problems = check(answer) if check else []
                if not problems:
                    return answer
            for_job(log, job_id).info(
                "%s answer %d/%d rejected: %s", provider.name, attempt, MAX_TRIES, problems
            )
        raise LLMError(f"no valid answer in {MAX_TRIES} tries ({'; '.join(problems[:3])})")


def build_client(settings: LLMSettings, for_bot: bool = False) -> LLMClient:
    from autopilot.llm.gemini import GeminiProvider
    from autopilot.llm.github_models import GitHubModelsProvider
    from autopilot.llm.groq import GroqProvider

    classes = {"gemini": GeminiProvider, "groq": GroqProvider, "github": GitHubModelsProvider}
    if for_bot:
        return LLMClient([classes[choice.provider](choice.model) for choice in settings.bot])

    def make(choice: LLMChoice) -> LLMProvider:
        return classes[choice.provider](choice.model)

    providers = [make(choice) for choice in settings.models]
    pairs = zip(providers, settings.models, strict=True)
    writers = [provider for provider, choice in pairs if choice.writes]
    # The first writes best, so its few free requests are saved for that. It also means that
    # another model checks its facts.
    return LLMClient([*providers[1:], *providers[:1]], writers)


def load_prompt(root: Path, name: str, **values: object) -> str:
    template = Template((root / "prompts" / f"{name}.md").read_text(encoding="utf-8"))
    return template.substitute({key: str(value) for key, value in values.items()})


def bullets(items: list[str], empty: str = "(none)") -> str:
    return "\n".join(f"- {item}" for item in items) or empty
