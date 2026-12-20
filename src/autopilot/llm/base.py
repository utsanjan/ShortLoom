"""Provider-independent JSON generation: validate, retry with feedback, then fall back."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from pathlib import Path
from string import Template
from typing import Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from autopilot.config import LLMChoice, LLMSettings
from autopilot.errors import AutopilotError, ProviderError
from autopilot.utils.logging import for_job

log = logging.getLogger(__name__)
M = TypeVar("M", bound=BaseModel)
Check = Callable[[M], list[str]]  # returns the problems found, empty when the answer is fine
MAX_TRIES = 3


class LLMProvider(Protocol):
    name: str

    def complete(self, prompt: str, *, job_id: str | None = None) -> str:
        """Return the model's raw reply, which should be a JSON object."""
        ...


class JSONGenerator(Protocol):
    def generate_json(
        self, prompt: str, schema: type[M], *, check: Check | None = None, job_id: str | None = None
    ) -> M: ...


def extract_json(text: str) -> str:
    """Drop a Markdown fence or chatter around the JSON object."""
    match = re.search(r"\{.*\}", text, re.DOTALL)
    return match.group(0) if match else text


def _problems(exc: ValidationError) -> list[str]:
    return [f"{'.'.join(map(str, e['loc'])) or 'JSON'}: {e['msg']}" for e in exc.errors()]


class LLMClient:
    def __init__(self, providers: list[LLMProvider]):
        self.providers = providers

    def generate_json(
        self, prompt: str, schema: type[M], *, check: Check | None = None, job_id: str | None = None
    ) -> M:
        failures = []
        for provider in self.providers:
            try:
                return self._ask(provider, prompt, schema, check, job_id)
            except AutopilotError as exc:
                for_job(log, job_id).warning("LLM provider %s gave up: %s", provider.name, exc)
                failures.append(f"{provider.name}: {exc}")
        raise ProviderError("No LLM provider gave a usable answer. " + " | ".join(failures))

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
        raise ProviderError(f"no valid answer in {MAX_TRIES} tries ({'; '.join(problems[:3])})")


def build_client(settings: LLMSettings) -> LLMClient:
    from autopilot.llm.gemini import GeminiProvider
    from autopilot.llm.groq import GroqProvider

    classes = {"gemini": GeminiProvider, "groq": GroqProvider}

    def make(choice: LLMChoice) -> LLMProvider:
        return classes[choice.provider](choice.model)

    choices = [settings.primary] + ([settings.fallback] if settings.fallback else [])
    return LLMClient([make(choice) for choice in choices])


def load_prompt(root: Path, name: str, **values: object) -> str:
    template = Template((root / "prompts" / f"{name}.md").read_text(encoding="utf-8"))
    return template.substitute({key: str(value) for key, value in values.items()})


def bullets(items: list[str], empty: str = "(none)") -> str:
    return "\n".join(f"- {item}" for item in items) or empty
