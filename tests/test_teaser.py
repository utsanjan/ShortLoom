import numpy as np
import pytest
from PIL import Image

from autopilot import teaser
from autopilot.cards import end_card
from autopilot.errors import AutopilotError
from autopilot.models import JobStatus
from autopilot.utils.ffmpeg import read_ffmpeg, run_ffmpeg


@pytest.mark.parametrize(
    "cuts, stop",
    [
        ([0, 3, 6, 9.5, 13, 17, 21, 26, 30], 13),  # nearest to 12 s
        ([0, 2, 4, 6, 8, 25, 30, 35], 8),  # never into the last two scenes, with the answer
        ([0, 10, 20, 30], 12),  # too few scenes to choose from
        ([0, 10, 20], 8),
    ],
)
def test_the_teaser_stops_before_the_answer(cuts, stop):
    assert teaser.cut_point(cuts) == stop


def test_no_scene_times_no_teaser():
    with pytest.raises(AutopilotError, match="no scene times"):
        teaser.cut_point([])


def test_the_end_card_is_black_with_the_words_in_the_middle(config, tmp_path):
    style = config.channel.visual_styles[0]
    font = config.assets_dir / "fonts" / f"{style.title_font}.ttf"
    path = end_card("Full story on my profile", tmp_path / "card.png", style,
                    font, config.settings.video)  # fmt: skip
    image = np.asarray(Image.open(path).convert("RGB"))
    assert image.shape == (1920, 1080, 3)
    assert image[:500].max() == 0 and image[-500:].max() == 0  # black above and below
    assert image[800:1100].max() == 255  # the white strip is near the middle


def frames(path, size=(27, 48)) -> np.ndarray:
    raw = read_ffmpeg(["-i", str(path), "-f", "rawvideo", "-pix_fmt", "gray", "-s",
                       f"{size[0]}x{size[1]}"])  # fmt: skip
    return np.frombuffer(raw, np.uint8).reshape(-1, size[1], size[0])


def test_the_teaser_is_the_opening_then_the_card(config, make_job, tmp_path):
    job = make_job(JobStatus.UPLOADED, cuts=[0, 3, 6, 9, 12, 15, 18, 21])
    video = tmp_path / f"{job.id}.mp4"
    run_ffmpeg([
        "-f", "lavfi", "-i", "color=c=white:s=1080x1920:r=30:d=21",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=21:sample_rate=48000",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(video),
    ])  # fmt: skip
    clip = teaser.make_teaser(job, video, config)
    assert clip.name == f"{job.id}-teaser.mp4" and teaser.make_teaser(job, video, config) == clip
    seen = frames(clip)
    cut = teaser.cut_point(job.cuts)
    assert len(seen) == round((cut + teaser.CARD_SECONDS) * 30)
    assert seen[: round(cut * 30) - 1].min() > 200  # the Reel's opening
    assert seen[-1][:8].max() < 20 and seen[-1].max() > 200  # black card, white words
    sound = np.frombuffer(read_ffmpeg(["-i", str(clip), "-f", "s16le", "-ac", "1", "-ar",
                                       "8000"]), np.int16)  # fmt: skip
    assert abs(len(sound) / 8000 - (cut + teaser.CARD_SECONDS)) < 0.1
    assert np.abs(sound[-8000:]).max() < 50  # silent under the card
