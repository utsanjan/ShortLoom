import pytest
from PIL import Image, ImageFont

from autopilot import broll
from autopilot.config import VideoSettings
from autopilot.graphics import (
    MIDDLE,
    ROOM,
    WIDTH,
    GraphicError,
    Kit,
    balance,
    counter,
    lay_out,
    percentage,
    render_graphic,
)
from autopilot.models import Graphic, JobStatus, Story, StoryItem, now_utc
from autopilot.scriptwriter import GRAPHIC_LIMITS, SceneDraft, graphic_problem, usable_graphics
from autopilot.utils.ffmpeg import FFmpegError, pipe_ffmpeg, run_ffmpeg

SOURCE = (
    "From 31 March the free plan drops from 15 GB to 5 GB, the company said. "
    "“We should have told users sooner,” said Asha Rao, its chief executive."
)


@pytest.fixture
def story():
    return Story(
        headline="Less storage",
        items=[StoryItem(source="A", title="t", url="https://a.com", published=now_utc())],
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
        scenes = [SceneDraft(broll_query="desk") for _ in range(6)]
        for index, graphic in graphics.items():
            scenes[index].graphic = Graphic(**graphic)
        found = usable_graphics(scenes, "", story)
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


@pytest.mark.parametrize("kind", GRAPHIC_LIMITS)
def test_the_longest_allowed_text_fits(config, kind):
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
    fonts = config.assets_dir / "fonts"
    kit = Kit(fonts / "Poppins-Regular.ttf", fonts / "Anton-Regular.ttf", "#19BC9C")
    drawing = lay_out(graphic, kit, 4)
    left, top, right, bottom = drawing.frame(drawing.done).getbbox()
    assert left >= 20 and right <= WIDTH - 20 and bottom - top <= ROOM + 20
    assert abs((left + right) / 2 - WIDTH / 2) <= 2 and abs((top + bottom) / 2 - MIDDLE) < 40


def test_a_graphic_sits_on_solid_black(config, tmp_path):
    style = config.channel.visual_styles[0]
    font = config.assets_dir / "fonts" / f"{style.font}.ttf"
    clip, frame = tmp_path / "clip.mp4", tmp_path / "frame.png"
    video = VideoSettings(width=270, height=480)
    render_graphic(Graphic(**number()), clip, 1.5, style, font, video)
    run_ffmpeg(["-ss", "1.2", "-i", str(clip), "-frames:v", "1", str(frame)])
    picture = Image.open(frame).convert("RGB")
    assert max(high for _, high in picture.getextrema()) > 180
    for box in ((0, 0, 270, 150), (0, 330, 270, 480), (0, 0, 4, 480), (266, 0, 270, 480)):
        assert max(high for _, high in picture.crop(box).getextrema()) <= 2  # compression noise


def test_no_word_is_left_alone_on_the_last_line(config):
    font = ImageFont.truetype(str(config.assets_dir / "fonts" / "Poppins-Regular.ttf"), 64)
    lines = balance("Free accounts storing over 5 GB", font, 800, 2)
    assert len(lines) == 2 and lines[1].endswith("5 GB") and len(lines[1].split()) >= 3


def test_a_graphic_that_fails_gets_a_picture_instead(studio, make_job, monkeypatch):
    job = make_job(JobStatus.VOICED)
    scenes = job.script.lines
    scenes[1].graphic, scenes[2].graphic = Graphic(**number()), Graphic(**compare())

    def plan(graphic, *args):
        if graphic.kind == "compare":
            raise GraphicError("too much text")

    monkeypatch.setattr(broll, "plan_graphic", plan)
    assert studio.shoot(job)[:3] == ["drawing", "graphic", "drawing"]
    assert scenes[1].graphic and scenes[2].graphic is None


def test_ffmpeg_errors_are_reported_when_piping(tmp_path):
    frames = (b"\0" * 4_000_000 for _ in range(20))
    with pytest.raises(FFmpegError, match="nope"):
        pipe_ffmpeg(frames, ["-f", "nope", "-i", "pipe:0", str(tmp_path / "x.mp4")])
