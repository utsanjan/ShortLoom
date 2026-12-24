import os
import subprocess
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

from autopilot import broll
from autopilot.broll import Clip, choose_clip, parse_coverr, parse_pixabay, plan_kinds
from autopilot.captions import (
    CAPTION_Y,
    FONT_SIZE,
    ass_color,
    ass_time,
    build_ass,
    chunk_end,
    chunk_words,
    word_events,
)
from autopilot.cards import stack_words, stamp_card, title_card
from autopilot.config import AudioSettings, VideoSettings
from autopilot.errors import ProviderError
from autopilot.models import Graphic, JobStatus, Scene, Word
from autopilot.render import (
    VOICE_POLISH,
    RenderPlan,
    Stamp,
    build_render_args,
    build_shrink_args,
    frame_align,
    space_cuts,
)
from autopilot.transcribe import align, scene_boundaries
from autopilot.utils.ffmpeg import escape_filter_path, find_ffmpeg, run_ffmpeg
from autopilot.voice.kokoro_tts import speakable

TEAL = (25, 188, 156)  # #19BC9C, the accent color


def words(text: str, step: float = 0.4) -> list[Word]:
    return [
        Word(word=w, start=round(i * step, 3), end=round(i * step + 0.3, 3))
        for i, w in enumerate(text.split())
    ]


def width(text: str) -> float:
    return len(text) * 50


def test_alignment_keeps_script_spelling():
    result = align("Use NumPy's arange, friend".split(), words("use numpies arrange friend"), 2)
    assert [w.word for w in result] == ["Use", "NumPy's", "arange,", "friend"]
    assert result[0].start == 0 and result[3].start == 1.2


@pytest.mark.parametrize("heard", ["a c d", "a b x c d", "b c", "x y z", "a b c d e f"])
def test_alignment_always_covers_the_script_in_order(heard):
    result = align(["a", "b", "c", "d"], words(heard), 3.0)
    assert [w.word for w in result] == ["a", "b", "c", "d"]
    assert all(a.start <= b.start for a, b in pairwise(result))
    assert all(0 <= w.start <= w.end <= 3.0 for w in result)


def test_scene_boundaries_put_the_cta_in_the_last_scene():
    timed = words("a b c d e f")
    assert scene_boundaries(["a b", "c", "d e", "f"], timed, 3.0) == [0, 0.8, 1.2, 3.0]


def test_cuts_are_spaced_and_on_frames():
    cuts = frame_align(space_cuts([0, 0.1, 0.2, 9.9, 10]), 30)
    assert all(b - a > 0.55 for a, b in pairwise(cuts))
    assert all(abs(c * 30 - round(c * 30)) < 1e-9 for c in cuts)
    assert cuts[0] == 0 and cuts[-1] == 10


def test_caption_chunks():
    chunks = chunk_words(words("one two three four five six. Seven eight"), width, 2000)
    assert [len(c) for c in chunks] == [5, 1, 2]
    narrow = chunk_words(words("aaaa bbbb cccc"), width, 450)
    assert [len(c) for c in narrow] == [2, 1]


def test_a_number_stays_with_its_unit():
    def lines(text, width_limit=2000, most=4):
        chunks = chunk_words(words(text), width, width_limit, most)
        return [" ".join(word.word for word in chunk) for chunk in chunks]

    assert lines("free cloud from 15 GB to 5 GB.") == ["free cloud from", "15 GB to", "5 GB."]
    assert lines("pay just about ₹130 a month") == ["pay just about", "₹130 a month"]
    assert lines("from 31 Mar 2027 accounts close") == ["from 31 Mar 2027", "accounts close"]
    assert lines("aaaa 30 Jun", 500, 9) == ["aaaa", "30 Jun"]
    slow = words("by 30 Jun files vanish", step=1.5)  # a pause after every word
    assert [len(chunk) for chunk in chunk_words(slow, width, 2000)] == [1, 2, 1, 1]


def test_captions_light_up_word_by_word_without_gaps():
    chunks = chunk_words(words("one two three four five six"), width, 2000)
    events = [
        event
        for number, chunk in enumerate(chunks)
        for event in word_events(chunk, chunk_end(chunks, number, 3.0))
    ]
    assert len(events) == 6 and all(a[1] == b[0] for a, b in pairwise(events))
    waiting = [event[2].partition("}")[2].split() for event in events]  # fainter until spoken
    assert waiting == [
        ["two", "three", "four", "five"], ["three", "four", "five"], ["four", "five"], ["five"],
        [], [],
    ]  # fmt: skip


def test_ass_formatting():
    assert ass_color("#FFE600") == "&H0000E6FF"
    assert ass_time(3725.456) == "1:02:05.46"


def caption_font(config) -> Path:
    return config.assets_dir / "fonts" / f"{config.channel.visual_styles[0].font}.ttf"


def test_captions_sit_on_a_strip_of_the_accent_color(config):
    style, video = config.channel.visual_styles[0], VideoSettings()
    text = build_ass(
        words("{\\b1}hi there"), 4, style, caption_font(config), video, "Source: Wikipedia", 1.8
    )
    events = [line for line in text.splitlines() if line.startswith("Dialogue")]
    assert len(events) == 5  # a strip, two words, then the credit on its own strip
    assert "\\1c&H009CBC19&" in events[0] and events[0].startswith("Dialogue: 0,0:00:00.00,")
    assert "(/b1)hi" in text and "Poppins" in text
    assert events[-1].startswith("Dialogue: 1,0:00:01.80,0:00:04.00,Credit")


def test_speakable():
    assert speakable("**50%** of `x` 🎉 see https://a.b/c now") == "50 percent of x see now"


def coverr_hit(id="a", **changes):
    hit = {
        "id": id, "max_width": 1080, "max_height": 1920, "duration": 9.5,
        "is_premium": False, "is_ai_generated": False, "urls": {"mp4_download": f"https://c/{id}"},
        "title": "A laptop on a desk", "description": "Close-up shot of a laptop.",
    }  # fmt: skip
    return hit | changes


def test_coverr_results_skip_watermarked_ai_and_tiny_clips():
    hits = [
        coverr_hit("premium", is_premium=True),
        coverr_hit("ai", is_ai_generated=True),
        coverr_hit("tiny", max_width=360, max_height=640),
        coverr_hit("no_url", urls=None),
        coverr_hit("good"),
    ]
    assert parse_coverr({"hits": hits}, "laptop") == [
        Clip("coverr_good", "https://c/good", 1080, 1920, 9.5)
    ]


def test_coverr_clips_must_show_what_was_searched():
    delivery = coverr_hit("delivery", title="Bicycle food delivery", tags=["police car"],
                          description="Food delivery, a police car behind.")  # fmt: skip
    sign = coverr_hit("sign", title="'Year end sale' Sign", tags=["money"], description="")
    cash = coverr_hit("cash", title="Dollar bills on a table", description="Stacks of money.")
    assert parse_coverr({"hits": [delivery]}, "police officer") == []  # only one word of two
    assert [c.id for c in parse_coverr({"hits": [sign, cash]}, "money")] == ["coverr_cash"]


def test_the_more_relevant_provider_wins(studio, make_job, monkeypatch):
    monkeypatch.setenv("PIXABAY_API_KEY", "key-two")
    monkeypatch.setattr(broll, "enabled", lambda: False)

    def find(query, seconds, avoid, provider, *args):
        match = 0.7 if provider == "coverr" else 1.0
        return Clip(f"{provider}_{len(avoid)}_{provider}", "u", 1920, 1080, 9, match)

    monkeypatch.setattr(broll, "find_clip", find)
    job = make_job(JobStatus.VOICED)
    studio.shoot(job)
    assert {c.split("_")[0] for c in job.clips} == {"pixabay"}


def test_most_relevant_clip_first():
    loose = Clip("p_1", "", 1080, 1920, 20, 0.67)
    close = Clip("p_2", "", 1920, 1080, 20, 1.0)
    assert choose_clip([loose, close], 5, set(), 3, True) == close  # even though it's wide


def test_footage_search_tries_vertical_then_any_shape(config, monkeypatch):
    monkeypatch.setenv("COVERR_API_KEY", "test-key")
    calls = []

    def fake(method, url, *, headers, params, **kwargs):
        calls.append(params["filter"])
        assert headers == {"x-api-key": "test-key"} and "test-key" not in url + str(params)
        vertical = "is_vertical:true" in params["filter"]
        hit = coverr_hit("wide", max_width=1920, max_height=1080)
        return SimpleNamespace(json=lambda: {"hits": [] if vertical else [hit]})

    monkeypatch.setattr(broll, "request", fake)
    assert broll.find_clip("laptop", 4, set(), "coverr", config).id == "coverr_wide"
    assert len(calls) == 2 and all("is_premium:false" in c for c in calls)


def test_footage_search_stops_when_coverr_fails(config, state, make_job, monkeypatch):
    monkeypatch.setenv("COVERR_API_KEY", "test-key")
    calls = []

    def limited(*args, **kwargs):
        calls.append(1)
        raise ProviderError("HTTP 429")

    monkeypatch.setattr(broll, "request", limited)
    monkeypatch.setattr(broll, "render_motion", lambda *a: (0.0, 0.0))
    job = make_job(JobStatus.VOICED)
    scenes = len(job.script.lines)
    style = config.channel.visual_styles[0]
    font = config.assets_dir / "fonts" / f"{style.font}.ttf"
    shots = broll.gather_shots(job, [3.0] * scenes, style, font, config, state, None)
    assert len(calls) == 1 and job.clips == []
    assert [shot.kind for shot in shots] == ["lines"] * scenes


def pixabay_hit(id=1, sizes=((2542, 1440), (1906, 1079), (1270, 719), (640, 360)), **changes):
    files = [{"url": f"https://p/{id}/{w}", "width": w, "height": h} for w, h in sizes]
    names = ("large", "medium", "small", "tiny")
    videos = dict(zip(names, files, strict=True))
    return {"id": id, "duration": 12, "tags": "servers, server-room", "videos": videos} | changes


def test_pixabay_results_skip_ai_and_poor_clips_and_use_the_smallest_sharp_file():
    none = (0, 0)
    hits = [
        pixabay_hit(1, isAiGenerated=True),
        pixabay_hit(2, isLowQuality=True),
        pixabay_hit(3, sizes=(none, none, (640, 360), (426, 240))),
        pixabay_hit(4),
        pixabay_hit(5, sizes=(none, none, (1270, 719), (640, 360))),
    ]
    hits[4]["videos"]["large"]["url"] = ""
    assert parse_pixabay({"hits": hits}, "server room") == [
        Clip("pixabay_4", "https://p/4/1906", 1906, 1079, 12),
        Clip("pixabay_5", "https://p/5/1270", 1270, 719, 12),
    ]


def test_pixabay_results_must_match_the_search():
    hits = [
        pixabay_hit(1, tags="woman, bedroom, living room"),
        pixabay_hit(2, tags="robotic arm, factory, farm"),
        pixabay_hit(3, tags="robot, robotic arm, factory"),
    ]

    def found(query):
        return [clip.id for clip in parse_pixabay({"hits": hits}, query)]

    assert found("server room") == []
    assert found("robot arms in a factory") == ["pixabay_2", "pixabay_3"]
    assert found("robots") == ["pixabay_3"]


def test_pixabay_searches_are_cached_for_a_day_without_the_key(config, monkeypatch):
    monkeypatch.setenv("PIXABAY_API_KEY", "test-key")
    calls = []

    def fake(method, url, *, params, **kwargs):
        calls.append(params)
        return SimpleNamespace(json=lambda: {"hits": [pixabay_hit()]})

    monkeypatch.setattr(broll, "request", fake)
    for query in ("server room", "Server room "):
        assert broll.find_clip(query, 4, set(), "pixabay", config).id == "pixabay_1"
    assert len(calls) == 1 and calls[0]["key"] == "test-key" and calls[0]["safesearch"] == "true"
    (cached,) = (config.cache_dir / "search").iterdir()
    assert "test-key" not in cached.read_text() and "server" not in cached.name
    old = cached.stat().st_mtime - broll.SEARCH_CACHE_SECONDS - 1
    os.utime(cached, (old, old))
    broll.find_clip("server room", 4, set(), "pixabay", config)
    assert len(calls) == 2


def test_pixabay_gets_what_coverr_missed_even_after_coverr_fails(studio, make_job, monkeypatch):
    monkeypatch.setenv("PIXABAY_API_KEY", "key-two")
    monkeypatch.setattr(broll, "enabled", lambda: False)  # so every other scene wants a clip
    asked = []

    def find(query, seconds, avoid, provider, *args):
        asked.append(provider)
        if provider == "coverr" and asked.count("coverr") == 2:
            raise ProviderError("HTTP 429")
        return Clip(f"{provider}_{len(asked)}", "u", 1920, 1080, 9)

    monkeypatch.setattr(broll, "find_clip", find)
    job = make_job(JobStatus.VOICED)
    assert studio.shoot(job) == ["clip", "lines"] * 3
    assert asked == ["coverr", "pixabay", "coverr", "pixabay", "pixabay"]  # both, every scene
    assert [c.split("_")[0] for c in job.clips] == ["coverr", "pixabay", "pixabay"]  # tie: Coverr


def test_neighboring_scenes_look_different():
    def scene(graphic=None):
        return Scene(text="a", broll_query="a", graphic=graphic)

    fact = Graphic(kind="number", value="5 GB", title="Free")
    scenes = [scene(), scene(), scene(fact), scene(), scene(), scene()]
    assert plan_kinds(scenes, True, True) == [
        "drawing", "clip", "graphic", "drawing", "lines", "drawing",
    ]  # fmt: skip
    assert plan_kinds(scenes[:5], True, True)[-3:] == ["graphic", "clip", "drawing"]  # the payoff
    assert plan_kinds(scenes[:5], True, False)[-3:] == ["graphic", "lines", "drawing"]
    assert plan_kinds(scenes, False, True)[:2] == ["clip", "lines"]
    assert set(plan_kinds(scenes, False, False)) == {"graphic", "lines"}


def test_clip_choice():
    landscape = Clip("p_1", "", 1920, 1080, 20)
    short = Clip("p_2", "", 1080, 1920, 2)
    used = Clip("p_3", "", 1080, 1920, 20)
    good = Clip("p_4", "", 1080, 1920, 20)
    clips = [landscape, short, used, good]
    assert choose_clip(clips, 5, {"p_3"}, 3, True) == good
    assert choose_clip([landscape, short], 5, set(), 3, True) == landscape
    assert choose_clip([short], 5, set(), 3, True) is None


def bounds(card: Path) -> tuple[int, int, int, int]:
    return Image.open(card).getchannel("A").getbbox()


@pytest.mark.parametrize(
    "hook", ["Your free cloud is about to shrink", "Gone", "Anticonstitutionally misrepresented"]
)
def test_the_hook_and_stamps_stay_clear_of_the_captions_and_edges(config, tmp_path, hook):
    style, video = config.channel.visual_styles[0], VideoSettings()
    font = config.assets_dir / "fonts" / f"{style.title_font}.ttf"
    for make, lowest in ((title_card, 0.5), (stamp_card, 0.82)):
        left, top, right, bottom = bounds(make(hook, tmp_path / "a.png", style, font, video))
        assert left >= 60 and right <= 1020
        assert top > video.height * (CAPTION_Y + 0.03) and bottom < video.height * lowest
    assert bounds(title_card("", tmp_path / "a.png", style, font, video)) is None


def test_only_the_last_strip_of_the_hook_is_in_color(config, tmp_path):
    style, video = config.channel.visual_styles[0], VideoSettings()
    font = config.assets_dir / "fonts" / f"{style.title_font}.ttf"
    card = title_card("A ten dollar name stopped it", tmp_path / "a.png", style, font, video)
    pixels = np.asarray(Image.open(card))
    rows = np.flatnonzero((pixels == (*TEAL, 255)).all(axis=2).any(axis=1))
    ink = np.flatnonzero(pixels[..., 3].any(axis=1))
    assert rows[-1] >= ink[-1] - 3 and rows[0] > ink[0] + 60


def test_lines_of_a_card_are_about_as_wide_as_each_other(config):
    font = ImageFont.truetype(str(config.assets_dir / "fonts" / "Anton-Regular.ttf"), 100)
    text = "YOUR FREE CLOUD IS ABOUT TO SHRINK"
    lines = stack_words(text.split(), 3, font)
    widths = [font.getlength(line) for line in lines]
    assert " ".join(lines) == text and max(widths) < 1.6 * min(widths)


@pytest.mark.parametrize("name", ["Poppins-Regular", "Anton-Regular"])
def test_captions_are_drawn_as_wide_as_they_are_measured(tmp_path, config, name):
    """libass and Pillow size fonts differently, and a missing font falls back silently."""
    font = config.assets_dir / "fonts" / f"{name}.ttf"
    style = config.channel.visual_styles[0]
    ass = build_ass(
        [Word(word="HamburgHH", start=0, end=1)], 1, style, font, VideoSettings()
    ).replace("&H00000000,&H00000000,&H00000000,&H00000000", "&H00FFFFFF,&H00FFFFFF,&H0,&H0")
    strips = [line for line in ass.splitlines() if not line.startswith("Dialogue: 0")]
    (tmp_path / "c.ass").write_text("\n".join(strips))
    subprocess.run(
        [find_ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "color=black:s=1080x1920:d=0.1", "-vf",
         f"subtitles=c.ass:fontsdir={escape_filter_path(font.parent)}", "-frames:v", "1", "c.png"],
        cwd=tmp_path, check=True,
    )  # fmt: skip

    def ink(image: Image.Image) -> int:
        left, _, right, _ = image.point(lambda v: 255 * (v > 100)).getbbox()
        return right - left

    expected = Image.new("L", (600, 120))
    face = ImageFont.truetype(str(font), FONT_SIZE)
    ImageDraw.Draw(expected).text((20, 20), "HamburgHH", 255, face)
    assert ink(Image.open(tmp_path / "c.png").convert("L")) == pytest.approx(
        ink(expected), rel=0.02
    )


def plan(**changes) -> RenderPlan:
    values = {
        "clips": [Path("a.mp4"), Path("b.mp4"), Path("c.mp4")],
        "cuts": [0, 3, 7, 10],
        "hook_card": Path("hook.png"),
        "captions": Path("captions.ass"),
        "fonts_dir": Path("fonts"),
        "voice": Path("voice.wav"),
        "output": Path("out.mp4"),
        "video": VideoSettings(),
    }
    return RenderPlan(**{**values, **changes})


def graph(args: list[str]) -> str:
    return args[args.index("-filter_complex") + 1]


def test_render_command_without_music():
    args = build_render_args(plan())
    text = graph(args)
    frames = [f"trim=end_frame={count}" in text for count in (90, 120, 90)]
    assert all(frames) and "concat=n=3" in text
    assert "sidechaincompress" not in text and "loudnorm=I=-14" in text
    assert args[args.index("-t", args.index("[a]")) + 1] == "10.000"
    assert args[args.index("-crf") + 1] == "21" and "+faststart" in args


def test_render_command_with_stamps_music_and_logo():
    stamps = [Stamp(Path("s1.png"), 3.45, 7), Stamp(Path("s2.png"), 7.45, 10)]
    args = build_render_args(
        plan(stamps=stamps, music=Path("m.mp3"), watermark=Path("logo.png"), effects=Path("fx.wav"))
    )
    text = graph(args)
    # Three clips, the hook, two stamps, the voice, music, logo and effects.
    assert "[3:v]" in text and "PTS+3.450/TB[stamp1]" in text and "PTS+7.450/TB[stamp2]" in text
    assert args[args.index("s1.png") - 2] == "3.550"
    assert "[6:a]" in text and "[7:a]" in text and "[8:v]" in text and "[9:a]" in text
    assert "[say][low][effects]amix=inputs=3" in text and "volume=-20" in text
    assert "[7:a]loudnorm=I=-16" in text  # quiet and loud tracks sound alike
    assert "scale=56:-1" in text and "overlay=W-w-48:48" in text  # small, top right
    no_duck = plan(music=Path("m.mp3"), audio=AudioSettings(duck_under_voice=False))
    assert "sidechaincompress" not in graph(build_render_args(no_duck))


def test_the_voice_is_polished_for_phone_speakers_before_the_mix():
    text = graph(build_render_args(plan()))
    assert f"[4:a]{VOICE_POLISH},aresample=48000" in text
    plain = graph(build_render_args(plan(audio=AudioSettings(voice_polish=False))))
    assert VOICE_POLISH not in plain and "[4:a]aresample=48000" in plain


def test_ffmpeg_can_polish_a_voice():
    source = "sine=f=220:d=0.5:sample_rate=24000"
    result = subprocess.run(
        [find_ffmpeg(), "-v", "error", "-f", "lavfi", "-i", source, "-af", VOICE_POLISH,
         "-f", "null", "-"],
        capture_output=True, text=True,
    )  # fmt: skip
    assert result.returncode == 0, result.stderr


def test_shrink_stays_under_the_limit():
    args = build_shrink_args(Path("a"), Path("b"), 60, 49_000_000)
    rate = int(args[args.index("-maxrate") + 1]) + 128_000
    assert rate * 60 / 8 < 49_000_000


def test_awkward_paths_work_in_a_filter(tmp_path, config):
    folder = tmp_path / "it's a, [test]; x:y"
    folder.mkdir()
    captions = folder / "c.ass"
    captions.write_text(
        build_ass(
            words("hi there"), 1, config.channel.visual_styles[0], caption_font(config),
            VideoSettings(),
        )
    )  # fmt: skip
    source = "color=s=108x192:d=0.1"
    vf = f"subtitles=filename={escape_filter_path(captions)}"
    result = subprocess.run(
        [find_ffmpeg(), "-v", "error", "-f", "lavfi", "-i", source, "-vf", vf, "-f", "null", "-"],
        capture_output=True, text=True,
    )  # fmt: skip
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("brightness", [-0.35, 0, 0.3])
def test_footage_is_printed_in_black_and_white_dots(tmp_path, brightness):
    """Dark and bright clips must end up about equally dark."""
    source, dest, frame = tmp_path / "in.mp4", tmp_path / "out.mp4", tmp_path / "out.png"
    look = f"testsrc2=s=1280x720:r=30:d=1,eq=brightness={brightness}:contrast=0.6"
    run_ffmpeg(["-f", "lavfi", "-i", look, str(source)])
    video = VideoSettings()
    screens = broll.write_screens(tmp_path, video)
    tone = broll.measure_tone(source)
    run_ffmpeg(broll.build_halftone_args(source, screens, dest, 0.8, video, tone))

    def still(at: float) -> Image.Image:
        run_ffmpeg(["-ss", str(at), "-i", str(dest), "-frames:v", "1", str(frame)])
        return Image.open(frame)

    first = np.asarray(still(0).convert("L"))
    picture = still(0.6)
    grey = np.asarray(picture.convert("L"))
    assert 0 < (first > 215).mean() < 0.6 * (grey > 215).mean()  # the dots grow
    assert grey.min() <= 2 and np.median(grey[grey < 40]) <= 2  # black without specks
    assert (grey < 40).mean() > 0.25 and (grey > 215).mean() > 0.12
    assert ((grey < 40) | (grey > 215)).mean() > 0.75  # hard dots
    color = np.asarray(picture.convert("YCbCr"))[..., 1:].astype(int)
    assert np.abs(color - 128).max() <= 3


def test_an_empty_clip_is_refused(tmp_path):
    (tmp_path / "bad.mp4").write_bytes(b"not a video")
    with pytest.raises(broll.FFmpegError):
        broll.measure_tone(tmp_path / "bad.mp4")
