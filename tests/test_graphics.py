import copy

import pytest
from PIL import ImageFont

from autopilot import broll
from autopilot.captions import build_ass
from autopilot.config import VideoSettings
from autopilot.graphics import (
    HEIGHT,
    WIDTH,
    GraphicError,
    accent,
    balance,
    counter,
    lay_out,
    percentage,
)
from autopilot.models import Graphic, JobStatus, NewsItem, NewsStory, Scene, now_utc
from autopilot.scriptwriter import GRAPHIC_LIMITS, ScriptDraft, graphic_problem, usable_graphics
from autopilot.utils.ffmpeg import FFmpegError, pipe_ffmpeg
from conftest import SCRIPT

SOURCE = (
    "From 31 March the free plan drops from 15 GB to 5 GB, the company said. "
    "“We should have told users sooner,” said Asha Rao, its chief executive."
)


@pytest.fixture
def story():
    return NewsStory(
        headline="Less storage",
        items=[NewsItem(source="A", title="t", url="https://a.com", published=now_utc())],
        source_text=SOURCE,
        take="Keep 2 backups",
    )


def compare(**changes) -> dict:
    items = [{"label": "Now", "detail": "15 GB"}, {"label": "From 31 March", "detail": "5 GB"}]
    return {"kind": "compare", "title": "Free storage", "items": items} | changes


def quote(value="We should have told users sooner", title="Asha Rao") -> dict:
    return {"kind": "quote", "value": value, "title": title}


def number(value="5 GB", title="Free storage") -> dict:
    return {"kind": "number", "value": value, "title": title}


@pytest.mark.parametrize("good", [compare(), quote(), number(), number("2", "Backups to keep")])
def test_graphics_backed_by_the_source_are_used(story, good):
    assert graphic_problem(Graphic(**good), "", story) is None


@pytest.mark.parametrize(
    "bad",
    [
        number("7 GB"),  # small, but still a wrong fact
        number("5 GB", "Out of 2000 GB"),
        number("5 GB", ""),
        number("5 GB 🎉"),
        number("5 GB", "x" * 51),
        compare(items=[{"label": "Now", "detail": "15 GB"}]),
        compare(items=[{"label": "Now", "detail": "15 GB"}, {"label": "Later"}]),
        compare(items=[{"label": "Now", "detail": "15 GB"}, {"label": "May 30", "detail": "5 GB"}]),
        quote("We should have told everyone sooner"),
        quote(title="Elon Musk"),
        {"kind": "list", "items": [{"label": "free plan drops from 15 GB to 5"}] * 2},  # copied
    ],
)  # fmt: skip
def test_graphics_with_wrong_facts_or_shape_are_refused(story, bad):
    assert graphic_problem(Graphic(**bad), "", story)


def test_without_a_source_the_script_is_the_reference():
    assert graphic_problem(Graphic(**number("4")), "Append the number 4.", None) is None
    assert graphic_problem(Graphic(**number("5")), "Append the number 4.", None)
    assert graphic_problem(Graphic(**quote()), "We should have told users sooner", None)


def test_where_graphics_may_appear(story):
    def kept(graphics: dict[int, dict]) -> list[int]:
        data = copy.deepcopy(SCRIPT)
        for index, graphic in graphics.items():
            data["lines"][index]["graphic"] = graphic
        found = usable_graphics(ScriptDraft.model_validate(data), story)
        return [index for index, graphic in enumerate(found) if graphic]

    assert kept({0: compare(), 2: compare()}) == [2]
    assert kept({1: compare(), 2: compare(), 3: number()}) == [1, 3]
    assert kept({1: compare(), 2: number(), 3: quote(), 4: number()}) == [1, 2, 3]
    assert kept({1: number("99%"), 2: number()}) == [2]


def test_null_fields_are_accepted():
    assert Graphic.model_validate({"kind": "number", "title": None, "items": None}).title == ""


def test_counting_up():
    assert [counter("₹1,00,000")(p) for p in (0.5, 1)] == ["₹50,000", "₹1,00,000"]
    assert counter("₹1,00,00,000")(0.5) == "₹50,00,000"
    assert counter("2,500,000")(0.5) == "1,250,000"
    assert counter("12.5%")(0.5) == "6.2%"
    for still in ("31 March", "2027", "5 GB", "10 to 20", "Free"):
        assert counter(still)(0.5) == still
    assert (percentage("31%"), percentage("250%"), percentage("31 GB")) == (0.31, None, None)


@pytest.mark.parametrize("font", ["Montserrat-ExtraBold", "Inter-Bold"])
@pytest.mark.parametrize("kind", GRAPHIC_LIMITS)
def test_the_longest_allowed_text_fits(config, kind, font):
    def fill(limit: int) -> str:
        return ("Several longer words that fill the whole space " * 3)[:limit].strip()

    title, value, label, detail = GRAPHIC_LIMITS[kind]
    count = {"compare": 2, "list": 4, "timeline": 4}.get(kind, 0)
    graphic = Graphic(
        kind=kind,
        title=fill(title),
        value="₹99,99,99,999"[:value] if kind == "number" else fill(value),
        items=[{"label": fill(label), "detail": fill(detail)}] * count,
    )
    path = config.assets_dir / "fonts" / f"{font}.ttf"
    drawing = lay_out(graphic, path, accent(config.channel.visual_styles[0]), 4)
    left, top, right, bottom = drawing.frame(drawing.done).getbbox()
    assert left >= 20 and right <= WIDTH - 20 and top > 0 and bottom < HEIGHT
    for layer in drawing.layers:
        assert layer.x + layer.image.width <= WIDTH and layer.y + layer.image.height <= HEIGHT


def test_no_word_is_left_alone_on_the_last_line(config):
    font = ImageFont.truetype(str(config.assets_dir / "fonts" / "Inter-Bold.ttf"), 64)
    lines = balance("Free accounts storing over 5 GB", font, 960, 2)
    assert len(lines) == 2 and lines[1].endswith("5 GB") and len(lines[1].split()) >= 3


def test_a_graphic_that_fails_is_replaced_by_footage(config, state, make_job, monkeypatch):
    job = make_job(JobStatus.VOICED)
    scenes = job.script.lines
    scenes[1].graphic, scenes[2].graphic = Graphic(**number()), Graphic(**compare())
    drawn = []

    def render(graphic, dest, *args):
        if graphic.kind == "compare":
            raise GraphicError("too much text")
        drawn.append(dest.name)

    monkeypatch.setenv("COVERR_API_KEY", "test-key")
    searched = []
    monkeypatch.setattr(broll, "find_clip", lambda query, *a: searched.append(query))
    monkeypatch.setattr(broll, "_simpler_queries", lambda *a: [])
    monkeypatch.setattr(broll, "render_graphic", render)
    monkeypatch.setattr(broll, "run_ffmpeg", lambda *a, **k: None)
    style = config.channel.visual_styles[0]
    font = config.assets_dir / "fonts" / f"{style.font}.ttf"
    paths = broll.gather_clips(job, [3.0] * len(scenes), style, font, config, state, None)
    assert drawn == ["scene_01.mp4"] and len(paths) == len(scenes)
    assert searched == [s.broll_query for i, s in enumerate(scenes) if i != 1]
    assert scenes[1].graphic and scenes[2].graphic is None


def test_a_graphic_hides_the_scene_label(config):
    style = config.channel.visual_styles[0]
    font = config.assets_dir / "fonts" / f"{style.font}.ttf"
    scenes = [
        Scene(text="a", broll_query="a", label="SHOWN"),
        Scene(text="b", broll_query="b", label="HIDDEN", graphic=Graphic(**number())),
    ]
    captions = build_ass([], scenes, [0, 2, 4], style, font, VideoSettings())
    assert "SHOWN" in captions and "HIDDEN" not in captions


def test_ffmpeg_errors_are_reported_when_piping(tmp_path):
    frames = (b"\0" * 4_000_000 for _ in range(20))
    with pytest.raises(FFmpegError, match="nope"):
        pipe_ffmpeg(frames, ["-f", "nope", "-i", "pipe:0", str(tmp_path / "x.mp4")])
