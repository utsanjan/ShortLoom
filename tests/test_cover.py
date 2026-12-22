import numpy as np
import pytest
from PIL import Image

from autopilot import config as cfg
from autopilot import cover, sealing
from autopilot.cli import build_parser, cmd_cover_logo
from autopilot.config import COVER_LOGO
from autopilot.errors import AutopilotError, ConfigError
from autopilot.models import JobStatus
from autopilot.utils.ffmpeg import run_ffmpeg

CUTS = [0, 3, 6, 9, 12, 15, 18]  # six scenes; the first and the last are labeled


@pytest.mark.parametrize(
    "shots, times",
    [
        (["drawing", "motion", "clip", "drawing", "motion", "drawing"], [11.8, 8.8, 5.8]),
        (["motion", "motion", "clip", "motion", "drawing", "drawing"], [8.8, 5.8, 11.8]),
        ([], [5.8, 8.8, 11.8]),  # an older job: in order. Never the last two scenes
    ],
)
def test_drawings_then_footage_are_tried_first(make_job, shots, times):
    job = make_job(JobStatus.UPLOADED, cuts=CUTS, shots=shots)
    assert cover.picture_times(job) == times


def test_a_labeled_scene_is_never_the_cover(make_job):
    job = make_job(JobStatus.UPLOADED, cuts=CUTS, shots=["drawing"] + ["motion"] * 5)
    assert 2.8 not in cover.picture_times(job)  # not the drawing under "MISTAKE"
    for scene in job.script.lines:
        scene.label = "STAMP"
    assert cover.picture_times(job) == [2.8]  # nothing clear: the end of the first scene


def test_no_scene_times_no_cover(make_job):
    with pytest.raises(AutopilotError, match="no scene times"):
        cover.picture_times(make_job(JobStatus.UPLOADED))


def icon(size=120) -> Image.Image:
    """A small white icon alone on black, like a line animation's lock."""
    picture = Image.new("RGB", (1080, 1450), "black")
    picture.paste((255, 255, 255), (400, 300, 400 + size, 300 + size))
    return picture


def test_a_thin_picture_is_brought_closer():
    thin = icon()
    assert cover.fullness(thin) < 0.01
    closer = cover.fill(thin)
    assert closer.size == thin.size
    ys, xs = np.where(np.asarray(closer.convert("L")) > 40)
    assert xs.max() - xs.min() > 120 * (cover.CLOSEST - 0.1)  # as close as allowed
    assert ys.min() < cover.SEEN[1] / 2 < ys.max()  # in the middle of the part that shows
    full = Image.new("RGB", (1080, 1450), "white")
    assert cover.fill(full) is full


def test_the_fullest_frame_wins(make_job, tmp_path, monkeypatch):
    job = make_job(JobStatus.UPLOADED, cuts=CUTS, shots=["drawing"] * 6)
    pictures = {11.8: icon(), 8.8: Image.new("RGB", (1080, 1450), "white"), 5.8: icon(300)}

    def grab(args, job_id=None):
        frame = Image.new("RGB", (1080, 1920), "black")
        frame.paste(pictures[float(args[1])], (0, cover.CLEAN_FROM))
        frame.save(args[-1])

    monkeypatch.setattr(cover, "run_ffmpeg", grab)
    picture = cover._picture(job, tmp_path / "v.mp4")  # the drawing first in line is thin
    assert cover.fullness(picture) == 1.0
    assert not list(tmp_path.glob("*.png"))


def draw(config, make_job, tmp_path):
    job = make_job(JobStatus.UPLOADED, cuts=CUTS)
    video = tmp_path / f"{job.id}.mp4"
    run_ffmpeg([
        "-f", "lavfi", "-i", "color=c=white:s=1080x1920:r=30:d=18",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video),
    ])  # fmt: skip
    path = cover.make_cover(job, video, config)
    assert path.name == f"{job.id}-cover.jpg" and cover.make_cover(job, video, config) == path
    assert not list(tmp_path.glob("*-cover-frame.png"))  # the frame is tidied away
    return np.asarray(Image.open(path).convert("RGB")).astype(int)


def test_the_cover_is_laid_out_like_the_news_posts(config, make_job, tmp_path):
    image = draw(config, make_job, tmp_path)
    assert image.shape == (1920, 1080, 3)
    assert image[: cover.FADE[0]].min() > 230  # the picture starts at the very top
    assert (
        abs(image[cover.FADE[1] : cover.GRID_BOTTOM, 1000:].mean() - 0x16) < 2
    )  # faded into their grey
    assert abs(image[cover.GRID_BOTTOM :].mean() - 0x16) < 2  # and nothing below the grid
    accent = np.array([0x19, 0xBC, 0x9C])
    text = image[cover.FADE[1] - 120 : cover.HEADLINE_BOTTOM]
    assert (np.abs(text - accent).sum(axis=2) < 60).sum() > 5000  # the tag and the last line
    assert (text[:, :, :].min(axis=2) > 230).sum() > 5000  # white letters above it
    letters = np.where((text.min(axis=2) > 230).any(axis=0))[0]
    assert abs(letters.min() - cover.MARGIN) <= 6  # on the posts' left edge
    corner = image[cover.LOGO_TOP - 10 :, : cover.LOGO_LEFT + 200]
    assert corner.max() < 60  # no logo given, none drawn


def test_the_logo_sits_where_the_news_posts_have_it(config, make_job, tmp_path):
    logo = config.root / COVER_LOGO
    logo.parent.mkdir(parents=True)
    picture = Image.new("RGBA", (540, 180), (0, 0, 0, 0))
    picture.paste((255, 255, 255, 255), (20, 30, 520, 147))  # 500 by 117, with a clear margin
    picture.save(logo)
    image = draw(config, make_job, tmp_path)
    ys, xs = np.where(image[1400:].min(axis=2) > 200)
    left, top = xs.min(), ys.min() + 1400
    assert abs(left - cover.LOGO_LEFT) <= 1 and abs(top - cover.LOGO_TOP) <= 1
    assert abs(ys.max() + 1400 - top + 1 - cover.LOGO_HEIGHT) <= 1  # 37 high, like theirs
    assert abs(xs.max() - left + 1 - round(500 * 37 / 117)) <= 2


def test_the_logo_command_keeps_only_an_encrypted_copy_for_git(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "ROOT", tmp_path)
    monkeypatch.setenv("AUTOPILOT_KEY", sealing.new_key())

    def run(image):
        return cmd_cover_logo(build_parser().parse_args(["cover-logo", str(image)]))

    flat = tmp_path / "flat.png"
    Image.new("RGB", (400, 100), "white").save(flat)
    with pytest.raises(ConfigError, match="transparent"):
        run(flat)
    clear = tmp_path / "logo.png"
    Image.new("RGBA", (400, 100), (0, 0, 0, 0)).save(clear)
    assert run(clear) == 0
    logo = tmp_path / COVER_LOGO
    assert sealing.decrypt(sealing.sealed(tmp_path, COVER_LOGO).read_bytes()) == logo.read_bytes()
