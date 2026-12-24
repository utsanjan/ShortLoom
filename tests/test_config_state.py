import json

import pytest
import yaml

from autopilot import config as cfg
from autopilot import state as state_module
from autopilot.errors import AutopilotError, ConfigError
from autopilot.models import JobStatus, VideoMetadata
from autopilot.state import State, write_json_atomic
from autopilot.utils.logging import redact


def write_channel(root, data):
    (root / "config").mkdir(exist_ok=True)
    text = data if isinstance(data, str) else yaml.safe_dump(data)
    (root / "config" / "channel.yaml").write_text(text)


def test_shipped_template_lists_every_placeholder():
    with pytest.raises(ConfigError) as error:
        cfg._load_yaml(cfg.ROOT / "config" / "channel.example.yaml", cfg.ChannelConfig)
    for name in ("channel.name", "persona.tone"):
        assert name in str(error.value)


def test_valid_channel_loads(tmp_path, channel_data):
    write_channel(tmp_path, channel_data)
    assert cfg.load_channel(tmp_path).channel.name == "Test"


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda d: d["channel"].pop("niche"), "channel.niche"),
        (lambda d: d["schedule"].update(timezone="Mars/Base"), "unknown timezone"),
        (lambda d: d["schedule"].update(publish_slots=["7pm"]), "24-hour"),
        (lambda d: d["visual_styles"][0].update(accent_color="yellow"), "accent_color"),
        (lambda d: d["channel"].update(nich="typo"), "channel.nich"),
        # Only one format would be left to rotate through.
        (lambda d: [f.update(only_for="scams") for f in d["formats"][1:]], "at least two formats"),
    ],
)
def test_bad_values_are_named(tmp_path, channel_data, change, expected):
    change(channel_data)
    write_channel(tmp_path, channel_data)
    with pytest.raises(ConfigError, match=expected):
        cfg.load_channel(tmp_path)


def test_opinions_are_only_needed_without_stories(config):
    config.channel.persona.opinions = []
    config.settings.stories.enabled = True
    cfg.require_takes(config.channel, config.settings)
    config.settings.stories.enabled = False
    with pytest.raises(ConfigError, match="persona.opinions"):
        cfg.require_takes(config.channel, config.settings)


def test_bad_yaml_and_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="file not found"):
        cfg.load_channel(tmp_path)
    write_channel(tmp_path, "channel: [unclosed")
    with pytest.raises(ConfigError, match="not valid YAML"):
        cfg.load_channel(tmp_path)


def test_failed_write_keeps_the_old_file(tmp_path, monkeypatch):
    path = tmp_path / "data.json"
    write_json_atomic(path, {"v": 1})

    def crash(*args):
        raise OSError("disk full")

    monkeypatch.setattr(state_module.os, "replace", crash)
    with pytest.raises(OSError):
        write_json_atomic(path, {"v": 2})
    assert json.loads(path.read_text()) == {"v": 1}
    assert [p.name for p in tmp_path.iterdir()] == ["data.json"]


def test_jobs_survive_a_restart(state, make_job):
    job = make_job(JobStatus.SCRIPTED)
    loaded = State(state.dir).job(job.id)
    assert loaded == job
    state.save_job(job, JobStatus.VOICED)
    assert State(state.dir).job(job.id).status == JobStatus.VOICED


def test_read_only_state_writes_nothing(tmp_path):
    state = State(tmp_path / "state", read_only=True)
    state.add_used_topic("x")
    assert not (tmp_path / "state").exists()


def test_corrupt_state_is_reported(tmp_path):
    (tmp_path / "jobs.json").write_text("[{]")
    with pytest.raises(AutopilotError, match="corrupt"):
        State(tmp_path)


def test_secrets_are_redacted(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:secret")
    assert redact("https://example.com/123:secret/x") == (
        "https://example.com/[TELEGRAM_BOT_TOKEN]/x"
    )


def test_old_descriptions_lose_the_ai_note():
    old = (
        "A true story.\n\nMusic: a track\n\nAI voice used. Some visuals are AI illustrations. "
        "Videos by Coverr (coverr.co): https://coverr.co\n\nAI voice used.\n\n#shorts"
    )
    meta = VideoMetadata(title="t", description=old, tags=[], hashtags=[])
    assert meta.description == (
        "A true story.\n\nMusic: a track\n\nVideos by Coverr (coverr.co): https://coverr.co\n\n#shorts"
    )
    plain = "Line one.\n\n\nLine two"  # untouched when there was no note
    assert VideoMetadata(title="t", description=plain, tags=[], hashtags=[]).description == plain
    last = VideoMetadata(title="t", description="A story.\n\nAI voice used.", tags=[], hashtags=[])
    assert last.description == "A story."  # nothing left hanging at the end
