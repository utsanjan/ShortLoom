"""Load and validate config/*.yaml and the environment."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from autopilot.errors import ConfigError

ROOT = Path(os.environ.get("AUTOPILOT_ROOT") or Path(__file__).resolve().parents[2])
PLACEHOLDER = re.compile(r"^\s*<.*>\s*$")
HEX_COLOR = r"^#[0-9A-Fa-f]{6}$"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Channel(Strict):
    name: str
    niche: str
    audience: str
    language: str = "en"
    category_id: int = 27


class Persona(Strict):
    voice_mode: Literal["ai", "own"] = "ai"
    kokoro_voice: str = "am_michael"
    tone: str
    opinions: list[str] = Field(min_length=1)
    banned_topics: list[str] = []


class Format(Strict):
    id: str
    description: str


class VisualStyle(Strict):
    id: str
    caption_color: str = Field(pattern=HEX_COLOR)
    highlight_color: str = Field(pattern=HEX_COLOR)
    font: str
    transition: Literal["punchy", "smooth", "fade", "cut"] = "punchy"


class Schedule(Strict):
    timezone: str = "Asia/Kolkata"
    publish_slots: list[str] = Field(min_length=1)
    max_videos_per_day: int = Field(2, ge=1)
    produce_ahead: int = Field(3, ge=1)

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone {value!r}") from exc
        return value

    @field_validator("publish_slots")
    @classmethod
    def _valid_slots(cls, value: list[str]) -> list[str]:
        for slot in value:
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", slot):
                raise ValueError(f'{slot!r} is not a 24-hour "HH:MM" time')
        return sorted(set(value))


class ChannelConfig(Strict):
    channel: Channel
    persona: Persona
    formats: list[Format] = Field(min_length=2)  # rotation needs at least two
    visual_styles: list[VisualStyle] = Field(min_length=1)
    schedule: Schedule


class VideoSettings(Strict):
    width: int = 1080
    height: int = 1920
    fps: int = 30
    crf: int = 21
    preset: str = "veryfast"
    max_seconds: float = 45
    min_seconds: float = 20


class AudioSettings(Strict):
    voice_speed: float = Field(1.1, ge=0.8, le=1.3)  # AI voice only
    sound_effects: bool = True
    effects_volume_db: float = -14
    music_volume_db: float = -20
    duck_under_voice: bool = True
    loudnorm_target: float = -14


class LLMChoice(Strict):
    provider: Literal["gemini", "groq"]
    model: str


class LLMSettings(Strict):
    primary: LLMChoice
    fallback: LLMChoice | None = None


class WhisperSettings(Strict):
    model: str = "base.en"
    compute_type: str = "int8"


class BrollSettings(Strict):
    min_clip_seconds: float = 3
    prefer_portrait: bool = True


class DedupeSettings(Strict):
    similarity_threshold: float = Field(0.82, gt=0, le=1)


class YouTubeSettings(Strict):
    privacy_on_upload: Literal["private", "unlisted", "public"] = "private"
    use_publish_at: bool = True
    made_for_kids: bool = False

    @model_validator(mode="after")
    def _schedule_needs_private(self) -> YouTubeSettings:
        if self.use_publish_at and self.privacy_on_upload != "private":
            raise ValueError("use_publish_at only works with privacy_on_upload: private")
        return self


class NewsSource(Strict):
    name: str
    type: Literal["rss", "hackernews"] = "rss"
    url: str = ""
    min_points: int = 0  # Hacker News only

    @model_validator(mode="after")
    def _feeds_need_a_url(self) -> NewsSource:
        if self.type == "rss" and not self.url.startswith("http"):
            raise ValueError(f"news source {self.name!r} needs a feed url")
        return self


class NewsSettings(Strict):
    enabled: bool = False
    max_age_hours: float = Field(48, gt=0)
    stories_per_run: int = Field(3, ge=1, le=5)
    min_relevance: int = Field(6, ge=0, le=10)
    publish: Literal["soon", "slots"] = "soon"
    sources: list[NewsSource] = []
    avoid_domains: list[str] = []


class Settings(Strict):
    video: VideoSettings = VideoSettings()
    audio: AudioSettings = AudioSettings()
    llm: LLMSettings
    whisper: WhisperSettings = WhisperSettings()
    broll: BrollSettings = BrollSettings()
    dedupe: DedupeSettings = DedupeSettings()
    youtube: YouTubeSettings = YouTubeSettings()
    news: NewsSettings = NewsSettings()


class Config(BaseModel):
    channel: ChannelConfig
    settings: Settings
    root: Path = ROOT

    @property
    def output_dir(self) -> Path:
        return self.root / "output"

    @property
    def cache_dir(self) -> Path:
        return self.root / "cache"

    @property
    def assets_dir(self) -> Path:
        return self.root / "assets"


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def require_env(*names: str) -> list[str]:
    missing = [name for name in names if not env(name)]
    if missing:
        raise ConfigError(
            f"Missing environment variable(s): {', '.join(missing)}. See .env.example."
        )
    return [env(name) for name in names]


def upload_mode() -> Literal["manual", "api"]:
    mode = env("UPLOAD_MODE") or "manual"
    if mode not in ("manual", "api"):
        raise ConfigError(f'UPLOAD_MODE must be "manual" or "api", not {mode!r}')
    return mode  # type: ignore[return-value]


def _find_placeholders(node: Any, path: str = "") -> list[str]:
    if isinstance(node, dict):
        items = [(f"{path}.{key}" if path else str(key), value) for key, value in node.items()]
    elif isinstance(node, list):
        items = [(f"{path}[{index}]", value) for index, value in enumerate(node)]
    else:
        return [path] if isinstance(node, str) and PLACEHOLDER.match(node) else []
    return [found for child, value in items for found in _find_placeholders(value, child)]


def _load_yaml(path: Path, model: type[BaseModel]) -> Any:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        hint = ""
        if path.name == "channel.yaml":
            hint = ". Copy config/channel.example.yaml to config/channel.yaml and fill it in"
        raise ConfigError(f"{path.name}: file not found at {path}{hint}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path.name}: not valid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name}: expected a mapping at the top level")
    if placeholders := _find_placeholders(data):
        raise ConfigError(
            f"{path.name}: still has placeholder values to fill in: {', '.join(placeholders)}"
        )
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
            for error in exc.errors()
        )
        raise ConfigError(f"{path.name}: {problems}") from exc


def load_channel(root: Path = ROOT) -> ChannelConfig:
    return _load_yaml(root / "config" / "channel.yaml", ChannelConfig)


def load_settings(root: Path = ROOT) -> Settings:
    return _load_yaml(root / "config" / "settings.yaml", Settings)


def load_environment(root: Path = ROOT) -> None:
    load_dotenv(root / ".env")


def load_config(root: Path = ROOT) -> Config:
    load_environment(root)
    return Config(channel=load_channel(root), settings=load_settings(root), root=root)
