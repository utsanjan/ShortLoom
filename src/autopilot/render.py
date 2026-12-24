"""Assemble the final video with a single FFmpeg command."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

from autopilot.config import AudioSettings, VideoSettings
from autopilot.utils.ffmpeg import COLORS, escape_filter_path, run_ffmpeg

HOOK_SECONDS = 1.8
THUMBNAIL_AT = 0.8
TAIL = 0.15  # picture after the last spoken word. Short, so the replay starts without a gap
MUSIC_FADE = 0.2
LOGO_WIDTH = 56  # the watermark, in the top-right corner
LOGO_MARGIN = (48, 48)  # from the right edge, and from the top
MUSIC_EVEN = "loudnorm=I=-16:TP=-2:LRA=11"  # tracks differ by 12 dB, which hides the quiet ones
MUSIC_TYPES = {".mp3", ".m4a", ".aac", ".wav", ".ogg", ".flac"}
# Most people listen on a phone speaker: no rumble, less mud, words a touch clearer, softer "s"
# sounds. On the owner's voice it scored as natural and as alike as without it; a warmer low end
# and a compressor made it less of both, and loudnorm evens the mix anyway.
VOICE_POLISH = (
    "highpass=f=70,equalizer=f=380:t=q:w=1.2:g=-1.5,equalizer=f=3500:t=q:w=1.2:g=1,deesser=i=0.35"
)


def space_cuts(cuts: list[float], gap: float = 0.6) -> list[float]:
    """Keep every scene at least `gap` long, even if the word timings are poor."""
    cuts = list(cuts)
    for i in range(1, len(cuts) - 1):
        cuts[i] = max(cuts[i], cuts[i - 1] + gap)
    for i in range(len(cuts) - 2, 0, -1):
        cuts[i] = min(cuts[i], cuts[i + 1] - gap)
    return cuts


def frame_align(cuts: list[float], fps: int) -> list[float]:
    """Move cuts onto frame boundaries so rounding never adds up across scenes."""
    return [round(cut * fps) / fps for cut in cuts]


class Stamp(NamedTuple):
    """A fact printed over the picture for a while."""

    card: Path
    start: float
    end: float


@dataclass
class RenderPlan:
    clips: list[Path]
    cuts: list[float]  # scene boundaries, from 0 to the total length
    hook_card: Path
    captions: Path
    fonts_dir: Path
    voice: Path
    output: Path
    video: VideoSettings
    audio: AudioSettings = field(default_factory=AudioSettings)
    stamps: list[Stamp] = field(default_factory=list)
    music: Path | None = None
    effects: Path | None = None
    watermark: Path | None = None

    @property
    def total(self) -> float:
        return self.cuts[-1]


# Cards are RGB. Converting them here keeps the accent color exact.
CARD = "scale=out_color_matrix=bt709:out_range=tv,format=yuva420p"


def _video_filters(plan: RenderPlan, hook_input: int, watermark_input: int | None) -> list[str]:
    video = plan.video
    graph, joined = [], ""
    for i, (start, end) in enumerate(zip(plan.cuts, plan.cuts[1:], strict=False)):
        # Exact frame counts, so pictures never drift away from the voice.
        graph.append(
            f"[{i}:v]settb=AVTB,setpts=PTS-STARTPTS,fps={video.fps},tpad=stop_mode=clone:stop=3,"
            f"trim=end_frame={round((end - start) * video.fps)},setpts=PTS-STARTPTS,"
            f"format=yuv420p[c{i}]"
        )
        joined += f"[c{i}]"
    graph.append(f"{joined}concat=n={len(plan.clips)}:v=1:a=0[base]")

    # The hook card pops in past its full size, settles and fades out.
    zoom = "if(lt(t,0.13),0.8+0.26*t/0.13,1.06-0.06*min((t-0.13)/0.12,1))"
    graph += [
        f"[{hook_input}:v]format=rgba,"
        f"scale=w='trunc(iw*({zoom})/2)*2':h='trunc(ih*({zoom})/2)*2':eval=frame,"
        f"fade=t=out:st={HOOK_SECONDS - 0.2:.2f}:d=0.2:alpha=1,{CARD}[hook]",
        "[base][hook]overlay=x='(W-w)/2':y='(H-h)/2':eof_action=pass[hooked]",
    ]
    last = "hooked"
    for number, stamp in enumerate(plan.stamps, 1):  # each comes down onto the picture
        zoom = "if(lt(t,0.1),1.35-0.35*t/0.1,1)"
        graph += [
            f"[{hook_input + number}:v]format=rgba,"
            f"scale=w='trunc(iw*({zoom})/2)*2':h='trunc(ih*({zoom})/2)*2':eval=frame,"
            f"{CARD},setpts=PTS+{stamp.start:.3f}/TB[stamp{number}]",
            f"[{last}][stamp{number}]overlay=x='(W-w)/2':y='(H-h)/2':eof_action=pass"
            f"[stamped{number}]",
        ]
        last = f"stamped{number}"
    if watermark_input is not None:
        graph += [
            f"[{watermark_input}:v]format=rgba,scale={LOGO_WIDTH}:-1,colorchannelmixer=aa=0.6,{CARD}[logo]",
            f"[{last}][logo]overlay=W-w-{LOGO_MARGIN[0]}:{LOGO_MARGIN[1]}[marked]",
        ]
        last = "marked"
    graph.append(
        f"[{last}]subtitles=filename={escape_filter_path(plan.captions)}"
        f":fontsdir={escape_filter_path(plan.fonts_dir)},format=yuv420p[v]"
    )
    return graph


def _audio_filters(
    plan: RenderPlan, voice_input: int, music_input: int | None, effects_input: int | None
) -> list[str]:
    audio, total = plan.audio, plan.total
    stereo = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"
    finish = f"loudnorm=I={audio.loudnorm_target}:TP=-1.5:LRA=11,aresample=48000[a]"
    polish = f"{VOICE_POLISH}," if audio.voice_polish else ""
    graph = [f"[{voice_input}:a]{polish}{stereo},apad=whole_dur={total:.3f}[voice]"]
    layers = ["[voice]"]
    if music_input is not None:
        fade_at = max(total - MUSIC_FADE, 0)
        graph.append(
            f"[{music_input}:a]{MUSIC_EVEN},{stereo},volume={audio.music_volume_db}dB,"
            f"atrim=duration={total:.3f},afade=t=out:st={fade_at:.3f}:d={MUSIC_FADE}[music]"
        )
        layers.append("[music]")
        if audio.duck_under_voice:
            graph += [
                "[voice]asplit=2[say][key]",
                "[music][key]sidechaincompress=threshold=0.03:ratio=6:attack=20:release=350[low]",
            ]
            layers = ["[say]", "[low]"]
    if effects_input is not None:
        graph.append(f"[{effects_input}:a]{stereo},volume={audio.effects_volume_db}dB[effects]")
        layers.append("[effects]")
    if len(layers) == 1:
        return [*graph, f"[voice]{finish}"]
    mix = f"amix=inputs={len(layers)}:duration=first:normalize=0"
    return [*graph, f"{''.join(layers)}{mix},{finish}"]


def build_render_args(plan: RenderPlan) -> list[str]:
    inputs: list[str] = []
    for clip in plan.clips:
        inputs += ["-i", str(clip)]
    hook_input = len(plan.clips)
    inputs += [
        "-loop", "1", "-framerate", str(plan.video.fps), "-t", str(HOOK_SECONDS),
        "-i", str(plan.hook_card),
    ]  # fmt: skip
    for stamp in plan.stamps:
        inputs += [
            "-loop", "1", "-framerate", str(plan.video.fps),
            "-t", f"{stamp.end - stamp.start:.3f}", "-i", str(stamp.card),
        ]  # fmt: skip
    voice_input = hook_input + 1 + len(plan.stamps)
    inputs += ["-i", str(plan.voice)]
    next_input = voice_input + 1
    music_input = watermark_input = effects_input = None
    if plan.music:
        inputs += ["-stream_loop", "-1", "-i", str(plan.music)]
        music_input, next_input = next_input, next_input + 1
    if plan.watermark:
        inputs += ["-i", str(plan.watermark)]
        watermark_input, next_input = next_input, next_input + 1
    if plan.effects:
        inputs += ["-i", str(plan.effects)]
        effects_input = next_input
    graph = [
        *_video_filters(plan, hook_input, watermark_input),
        *_audio_filters(plan, voice_input, music_input, effects_input),
    ]
    return [
        *inputs,
        "-filter_complex", ";".join(graph),
        "-map", "[v]", "-map", "[a]", "-t", f"{plan.total:.3f}",
        "-c:v", "libx264", "-preset", plan.video.preset, "-crf", str(plan.video.crf),
        "-maxrate", "8M", "-bufsize", "16M",  # the dots would make the file huge
        "-profile:v", "high", "-pix_fmt", "yuv420p", *COLORS, "-r", str(plan.video.fps),
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(plan.output),
    ]  # fmt: skip


def render(plan: RenderPlan, job_id: str | None = None) -> Path:
    plan.output.parent.mkdir(parents=True, exist_ok=True)
    run_ffmpeg(build_render_args(plan), job_id=job_id)
    return plan.output


def build_shrink_args(source: Path, dest: Path, seconds: float, max_bytes: int) -> list[str]:
    """Re-encode to fit a size limit, with 8% to spare for the container."""
    audio_rate = 128_000
    video_rate = int(max_bytes * 8 * 0.92 / seconds) - audio_rate
    return [
        "-i", str(source), "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
        "-maxrate", str(video_rate), "-bufsize", str(video_rate), "-c:a", "aac",
        "-b:a", str(audio_rate), "-movflags", "+faststart", str(dest),
    ]  # fmt: skip
