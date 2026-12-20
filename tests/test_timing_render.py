import os
import subprocess
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageFont

from autopilot import broll
from autopilot.broll import Clip, card_text, choose_clip, parse_coverr, parse_pixabay
from autopilot.captions import (
    LABEL_SIZE,
    ass_color,
    ass_time,
    build_ass,
    caption_events,
    chunk_words,
)
from autopilot.config import AudioSettings, VideoSettings
from autopilot.effects import CUT, Transition
from autopilot.errors import ProviderError
from autopilot.models import JobStatus, Scene, Word
from autopilot.render import (
    RenderPlan,
    build_render_args,
    build_shrink_args,
    clip_durations,
    frame_align,
    space_cuts,
)
from autopilot.transcribe import align, scene_boundaries
from autopilot.utils.ffmpeg import escape_filter_path, find_ffmpeg
from autopilot.voice.kokoro_tts import speakable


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
    assert [len(c) for c in chunks] == [4, 2, 2]
    narrow = chunk_words(words("aaaa bbbb cccc"), width, 450)
    assert [len(c) for c in narrow] == [2, 1]


def test_caption_events_never_overlap_or_leave_gaps_inside_a_chunk():
    chunks = chunk_words(words("one two three four five"), width, 2000)
    events = caption_events(chunks, 3.0, "&H00FFFFFF", width, 2000)
    assert len(events) == 5
    assert all(a[1] <= b[0] for a, b in pairwise(events))
    assert events[0][1] == events[1][0]


def test_ass_formatting():
    assert ass_color("#FFE600") == "&H0000E6FF"
    assert ass_time(3725.456) == "1:02:05.46"


def test_ass_file_escapes_text_and_holds_labels_back(config, make_job):
    job = make_job(JobStatus.VOICED)
    style = config.channel.visual_styles[0]
    font = config.assets_dir / "fonts" / f"{style.font}.ttf"
    cuts = [0, 2, 4, 6, 8, 10, 12]
    text = build_ass(
        words("{\\b1}hi there"), job.script.lines, cuts, style, font, VideoSettings(), 1.5
    )
    assert "(/b1)hi" in text
    assert "Dialogue: 1,0:00:01.50,0:00:02.00,Label" in text
    assert "Montserrat ExtraBold" in text


def test_speakable():
    assert speakable("**50%** of `x` 🎉 see https://a.b/c now") == "50 percent of x see now"


def coverr_hit(id="a", **changes):
    hit = {
        "id": id, "max_width": 1080, "max_height": 1920, "duration": 9.5,
        "is_premium": False, "is_ai_generated": False, "urls": {"mp4_download": f"https://c/{id}"},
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
    assert parse_coverr({"hits": hits}) == [Clip("coverr_good", "https://c/good", 1080, 1920, 9.5)]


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
    monkeypatch.setattr(broll, "run_ffmpeg", lambda *a, **k: None)
    job = make_job(JobStatus.VOICED)
    scenes = len(job.script.lines)
    style = config.channel.visual_styles[0]
    font = config.assets_dir / "fonts" / f"{style.font}.ttf"
    paths = broll.gather_clips(job, [3.0] * scenes, style, font, config, state, None)
    assert len(calls) == 1 and len(paths) == scenes and job.clips == []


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


def test_pixabay_gets_what_coverr_missed_even_after_coverr_fails(
    config, state, make_job, monkeypatch
):
    monkeypatch.setenv("COVERR_API_KEY", "key-one")
    monkeypatch.setenv("PIXABAY_API_KEY", "key-two")
    asked = []

    def find(query, seconds, avoid, provider, *args):
        asked.append(provider)
        if provider == "coverr" and len(asked) == 2:
            raise ProviderError("HTTP 429")
        return Clip(f"{provider}_{len(asked)}", "u", 1920, 1080, 9)

    monkeypatch.setattr(broll, "find_clip", find)
    monkeypatch.setattr(broll, "download", lambda *a, **k: None)
    monkeypatch.setattr(broll, "run_ffmpeg", lambda *a, **k: None)
    job = make_job(JobStatus.VOICED)
    scenes = len(job.script.lines)
    style = config.channel.visual_styles[0]
    font = config.assets_dir / "fonts" / f"{style.font}.ttf"
    broll.gather_clips(job, [3.0] * scenes, style, font, config, state, None)
    assert asked == ["coverr"] * 2 + ["pixabay"] * (scenes - 1)
    assert [c.split("_")[0] for c in job.clips] == ["coverr"] + ["pixabay"] * (scenes - 1)


def test_clip_choice():
    landscape = Clip("p_1", "", 1920, 1080, 20)
    short = Clip("p_2", "", 1080, 1920, 2)
    used = Clip("p_3", "", 1080, 1920, 20)
    good = Clip("p_4", "", 1080, 1920, 20)
    clips = [landscape, short, used, good]
    assert choose_clip(clips, 5, {"p_3"}, 3, True) == good
    assert choose_clip([landscape, short], 5, set(), 3, True) == landscape
    assert choose_clip([short], 5, set(), 3, True) is None


def test_cards_without_footage_show_script_text_not_the_search_query():
    scene = Scene(text="Try it on a list with many items now. They share data.", broll_query="desk")
    assert card_text(scene, 1) == "They share data."
    assert card_text(scene, 0) == ""
    assert card_text(Scene(text="word " * 12, broll_query="desk"), 1) == ""


@pytest.mark.parametrize("name", ["Montserrat-ExtraBold", "Inter-Bold"])
def test_captions_are_drawn_as_wide_as_they_are_measured(tmp_path, config, name):
    """libass and Pillow size fonts differently, and a missing font falls back silently."""
    font = config.assets_dir / "fonts" / f"{name}.ttf"
    style = config.channel.visual_styles[0]
    scene = Scene(text="x", broll_query="x", label="HamburgHH")
    ass = build_ass([], [scene], [0, 1], style, font, VideoSettings())
    (tmp_path / "c.ass").write_text(
        ass.replace(",1,7,3,5,", ",1,0,0,5,").replace("\\fad(120,0)", "")
    )
    subprocess.run(
        [find_ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "color=black:s=1080x1920:d=0.1", "-vf",
         f"subtitles=c.ass:fontsdir={escape_filter_path(font.parent)}", "-frames:v", "1", "c.png"],
        cwd=tmp_path, check=True,
    )  # fmt: skip
    mask = Image.open(tmp_path / "c.png").convert("L").point(lambda v: 255 * (v > 100))
    left, _, right, _ = mask.getbbox()
    expected = ImageFont.truetype(str(font), LABEL_SIZE).getbbox("HamburgHH")
    assert right - left == pytest.approx(expected[2] - expected[0], rel=0.03)


def plan(**changes) -> RenderPlan:
    values = {
        "clips": [Path("a.mp4"), Path("b.mp4"), Path("c.mp4")],
        "cuts": [0, 3, 7, 10],
        "transitions": [CUT, CUT],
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


def test_render_command_with_cuts_and_no_music():
    args = build_render_args(plan())
    assert graph(args).count("transition=fade:duration=0.0333") == 2
    assert "sidechaincompress" not in graph(args)
    assert "loudnorm=I=-14" in graph(args)
    assert args[args.index("-t", args.index("[a]")) + 1] == "10.000"
    assert args[args.index("-crf") + 1] == "21" and "+faststart" in args


def test_render_command_with_fades_music_and_logo():
    args = build_render_args(
        plan(
            transitions=[Transition("slideup", 6), CUT], music=Path("m.mp3"),
            watermark=Path("logo.png"), effects=Path("fx.wav"),
        )
    )  # fmt: skip
    text = graph(args)
    assert "xfade=transition=slideup:duration=0.2000:offset=3.000[x1]" in text
    assert "[7:a]" in text and "[say][low][effects]amix=inputs=3" in text
    assert "offset=7.000[x2]" in text
    assert "[5:a]" in text and "volume=-20" in text and "sidechaincompress" in text
    assert "[6:v]" in text
    no_duck = plan(music=Path("m.mp3"), audio=AudioSettings(duck_under_voice=False))
    assert "sidechaincompress" not in graph(build_render_args(no_duck))


def test_crossfades_do_not_change_the_length():
    lengths = clip_durations([0, 3, 7, 10], [Transition("slideup", 6), CUT], 30)
    assert lengths == pytest.approx([3.2, 4 + 1 / 30, 3])


def test_shrink_stays_under_the_limit():
    args = build_shrink_args(Path("a"), Path("b"), 60, 49_000_000)
    rate = int(args[args.index("-maxrate") + 1]) + 128_000
    assert rate * 60 / 8 < 49_000_000


def test_awkward_paths_work_in_a_filter(tmp_path, config):
    folder = tmp_path / "it's a, [test]; x:y"
    folder.mkdir()
    captions = folder / "c.ass"
    captions.write_text(
        build_ass(words("hi there"), [], [0, 1], config.channel.visual_styles[0],
                  config.assets_dir / "fonts" / "Inter-Bold.ttf", VideoSettings())
    )  # fmt: skip
    source = "color=s=108x192:d=0.1"
    vf = f"subtitles=filename={escape_filter_path(captions)}"
    result = subprocess.run(
        [find_ffmpeg(), "-v", "error", "-f", "lavfi", "-i", source, "-vf", vf, "-f", "null", "-"],
        capture_output=True, text=True,
    )  # fmt: skip
    assert result.returncode == 0, result.stderr
