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
# A recording of your own voice, for the AI voice to copy. Git keeps only its encrypted copy.
VOICE_CLIP = Path("assets") / "voice" / "clip.wav"
COVER_LOGO = Path("assets") / "cover" / "logo.png"  # the logo with the name, for Reel covers
PLACEHOLDER = re.compile(r"^\s*<.*>\s*$")
HEX_COLOR = r"^#[0-9A-Fa-f]{6}$"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Channel(Strict):
    name: str
    niche: str
    audience: str
    favor: str = ""  # stories the picker rates one point higher, such as "stories set in India"
    # The title of a YouTube playlist that every new upload goes first in, made if it doesn't
    # exist. YouTube allows 150 characters. Empty: off
    playlist: str = Field("", max_length=150)
    language: str = "en"
    category_id: int = 27


class Persona(Strict):
    voice_mode: Literal["ai", "own"] = "ai"
    kokoro_voice: str = "am_michael"
    tone: str
    opinions: list[str] = []  # for topics made up here. A story comes with the take I picked
    banned_topics: list[str] = []
    # Words the voice says wrong, respelled as they should sound, such as {"Huawei": "Wah-way"}.
    # Only the voice reads the respelling: captions, titles and descriptions keep the real word.
    pronounce: dict[str, str] = {}

    @field_validator("pronounce")
    @classmethod
    def _pronounce_is_words(cls, pronounce: dict[str, str]) -> dict[str, str]:
        for word, sound in pronounce.items():
            if not word.strip() or not sound.strip():
                raise ValueError("persona.pronounce: give each word and how it sounds")
        return {word.strip(): sound.strip() for word, sound in pronounce.items()}


class Format(Strict):
    id: str
    description: str
    only_for: str = ""  # the stories it suits, such as "scams". Empty: any story


class VisualStyle(Strict):
    """Everything on screen is solid black, white or the accent color."""

    id: str
    accent_color: str = Field("#19BC9C", pattern=HEX_COLOR)
    font: str  # captions and small text
    title_font: str = "Anton-Regular"  # the hook, stamps and big numbers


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
    formats: list[Format]
    visual_styles: list[VisualStyle] = Field(min_length=1)
    schedule: Schedule

    @model_validator(mode="after")
    def _formats_rotate(self) -> ChannelConfig:
        if sum(not f.only_for for f in self.formats) < 2:
            raise ValueError("at least two formats must suit any story (no only_for), to rotate")
        return self


class VideoSettings(Strict):
    width: int = 1080
    height: int = 1920
    fps: int = 30
    crf: int = 21
    preset: str = "veryfast"
    max_seconds: float = 45
    min_seconds: float = 20


class MusicSource(Strict):
    """Tracks by one artist, fetched when needed and credited in the description."""

    credit: str = Field(min_length=3)
    url: str  # {title} stands for the track's name
    tracks: list[str] = Field(min_length=1)


class AudioSettings(Strict):
    voice_speed: float = Field(1.2, ge=0.8, le=1.3)  # AI voice only
    # How the voice with feeling tells it
    voice_pitch: float = Field(
        0.0, ge=-2, le=2
    )  # semitones, below 0 deeper; past -0.5 less like you
    voice_shape: bool = True  # a brisk hook, a beat after it, a pause before the payoff, a calm end
    voice_polish: bool = True  # a touch clearer on phone speakers
    sound_effects: bool = True
    effects_volume_db: float = -14
    music_volume_db: float = -20
    duck_under_voice: bool = True
    loudnorm_target: float = -14
    music: list[MusicSource] = []

    def music_source(self, title: str) -> tuple[MusicSource, str] | None:
        """The listed artist of a track, and the track's exact name."""
        for source in self.music:
            for name in source.tracks:
                if name.casefold() == title.strip().casefold():
                    return source, name
        return None


class LLMChoice(Strict):
    provider: Literal["gemini", "groq", "github"]
    model: str
    writes: bool = True  # good enough for scripts. The others only help out


class LLMSettings(Strict):
    models: list[LLMChoice] = Field(min_length=1)  # tried in this order
    # The bot's own, for my messages in Telegram, so chatting never uses up the script models
    bot: list[LLMChoice] = [
        LLMChoice(provider="github", model="openai/gpt-4.1-mini"),
        LLMChoice(provider="github", model="deepseek/deepseek-v3-0324"),
    ]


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


class StorySource(Strict):
    name: str
    type: Literal["wikipedia", "justice", "rss", "hackernews"] = "rss"
    url: str = ""
    min_points: int = 0  # Hacker News only
    categories: list[str] = []  # Wikipedia only
    searches: list[str] = []  # US Justice Department only: words in the titles

    @model_validator(mode="after")
    def _complete(self) -> StorySource:
        if self.type == "rss" and not self.url.startswith("http"):
            raise ValueError(f"story source {self.name!r} needs a feed url")
        if self.type == "wikipedia" and not self.categories:
            raise ValueError(f"story source {self.name!r} needs at least one category")
        if self.type == "justice" and not self.searches:
            raise ValueError(f"story source {self.name!r} needs at least one search")
        return self


class StorySettings(Strict):
    enabled: bool = False
    max_age_hours: float = Field(48, gt=0)  # for feeds. Wikipedia's stories don't get old
    keep_days: float = Field(5, gt=0)  # how long a story waits for my choice
    stories_per_run: int = Field(3, ge=1, le=5)
    min_interest: int = Field(7, ge=0, le=10)
    publish: Literal["soon", "slots"] = "slots"
    sources: list[StorySource] = []
    avoid_domains: list[str] = []


class ShareSettings(Strict):
    """Where else each video goes, once the META_* keys are set."""

    instagram: bool = True
    facebook: bool = True
    # On: Instagram Reels also go on the profile grid and in followers' feeds, with a cover drawn
    # for the grid (`cover.py`). Off: the Reels tab only.
    instagram_feed: bool = True
    stories: bool = True  # a teaser in the story once the Reel is live, pointing to the Reel
    comments: bool = True  # a question under each video, on every platform, once it's live


class Settings(Strict):
    video: VideoSettings = VideoSettings()
    audio: AudioSettings = AudioSettings()
    llm: LLMSettings
    whisper: WhisperSettings = WhisperSettings()
    broll: BrollSettings = BrollSettings()
    dedupe: DedupeSettings = DedupeSettings()
    youtube: YouTubeSettings = YouTubeSettings()
    share: ShareSettings = ShareSettings()
    stories: StorySettings = StorySettings()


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


def require_takes(channel: ChannelConfig, settings: Settings) -> None:
    """Every script needs an opinion of mine. Stories bring one, made-up topics don't."""
    if not settings.stories.enabled and not channel.persona.opinions:
        raise ConfigError("channel.yaml: add one of your persona.opinions, or turn on stories")


def load_config(root: Path = ROOT) -> Config:
    load_environment(root)
    config = Config(channel=load_channel(root), settings=load_settings(root), root=root)
    require_takes(config.channel, config.settings)
    return config
