"""Assemble the final video with a single FFmpeg command."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from autopilot.config import AudioSettings, VideoSettings
from autopilot.utils.ffmpeg import escape_filter_path, run_ffmpeg

HOOK_SECONDS = 1.5
THUMBNAIL_AT = 0.8
TAIL = 0.4  # picture after the last spoken word
CROSSFADE = 0.15
MUSIC_TYPES = {".mp3", ".m4a", ".aac", ".wav", ".ogg", ".flac"}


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


def clip_durations(cuts: list[float], crossfade: float) -> list[float]:
    """Scene lengths. With a crossfade, each clip but the last needs some overlap."""
    lengths = [end - start for start, end in zip(cuts, cuts[1:], strict=False)]
    return [*(length + crossfade for length in lengths[:-1]), lengths[-1]]


@dataclass
class RenderPlan:
    clips: list[Path]
    cuts: list[float]  # scene boundaries, from 0 to the total length
    crossfade: float  # 0 for hard cuts
    hook_card: Path
    captions: Path
    fonts_dir: Path
    voice: Path
    output: Path
    video: VideoSettings
    audio: AudioSettings = field(default_factory=AudioSettings)
    music: Path | None = None
    watermark: Path | None = None

    @property
    def total(self) -> float:
        return self.cuts[-1]


def _video_filters(plan: RenderPlan, hook_input: int, watermark_input: int | None) -> list[str]:
    video = plan.video
    count = len(plan.clips)
    graph = [
        f"[{i}:v]settb=AVTB,setpts=PTS-STARTPTS,fps={video.fps},format=yuv420p[c{i}]"
        for i in range(count)
    ]
    if plan.crossfade > 0 and count > 1:
        previous = "c0"
        for i in range(1, count):
            graph.append(
                f"[{previous}][c{i}]xfade=transition=fade:duration={plan.crossfade}"
                f":offset={plan.cuts[i]:.3f}[x{i}]"
            )
            previous = f"x{i}"
        graph.append(f"[{previous}]null[base]")
    else:
        graph.append("".join(f"[c{i}]" for i in range(count)) + f"concat=n={count}:v=1:a=0[base]")

    # The hook card grows from 90% to 100% and fades out.
    zoom = f"0.9+0.1*min(t/{HOOK_SECONDS},1)"
    graph += [
        f"[{hook_input}:v]format=rgba,"
        f"scale=w='trunc(iw*({zoom})/2)*2':h='trunc(ih*({zoom})/2)*2':eval=frame,"
        f"fade=t=out:st={HOOK_SECONDS - 0.2:.2f}:d=0.2:alpha=1[hook]",
        "[base][hook]overlay=x='(W-w)/2':y='(H-h)/2':eof_action=pass[hooked]",
    ]
    last = "hooked"
    if watermark_input is not None:
        graph += [
            f"[{watermark_input}:v]format=rgba,scale=140:-1,colorchannelmixer=aa=0.6[logo]",
            f"[{last}][logo]overlay=48:120[marked]",
        ]
        last = "marked"
    graph.append(
        f"[{last}]subtitles=filename={escape_filter_path(plan.captions)}"
        f":fontsdir={escape_filter_path(plan.fonts_dir)},format=yuv420p[v]"
    )
    return graph


def _audio_filters(plan: RenderPlan, voice_input: int, music_input: int | None) -> list[str]:
    audio, total = plan.audio, plan.total
    stereo = "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo"
    finish = f"loudnorm=I={audio.loudnorm_target}:TP=-1.5:LRA=11,aresample=48000[a]"
    graph = [f"[{voice_input}:a]{stereo},apad=whole_dur={total:.3f}[voice]"]
    if music_input is None:
        return [*graph, f"[voice]{finish}"]
    fade_at = max(total - 1.0, 0)
    graph.append(
        f"[{music_input}:a]{stereo},volume={audio.music_volume_db}dB,"
        f"atrim=duration={total:.3f},afade=t=out:st={fade_at:.3f}:d=1.0[music]"
    )
    if audio.duck_under_voice:
        graph += [
            "[voice]asplit=2[say][key]",
            "[music][key]sidechaincompress=threshold=0.03:ratio=6:attack=20:release=350[low]",
            "[say][low]amix=inputs=2:duration=first:normalize=0[mix]",
        ]
    else:
        graph.append("[voice][music]amix=inputs=2:duration=first:normalize=0[mix]")
    return [*graph, f"[mix]{finish}"]


def build_render_args(plan: RenderPlan) -> list[str]:
    inputs: list[str] = []
    for clip in plan.clips:
        inputs += ["-i", str(clip)]
    hook_input = len(plan.clips)
    inputs += [
        "-loop", "1", "-framerate", str(plan.video.fps), "-t", str(HOOK_SECONDS),
        "-i", str(plan.hook_card),
    ]  # fmt: skip
    voice_input = hook_input + 1
    inputs += ["-i", str(plan.voice)]
    next_input = voice_input + 1
    music_input = watermark_input = None
    if plan.music:
        inputs += ["-stream_loop", "-1", "-i", str(plan.music)]
        music_input, next_input = next_input, next_input + 1
    if plan.watermark:
        inputs += ["-i", str(plan.watermark)]
        watermark_input = next_input
    graph = [
        *_video_filters(plan, hook_input, watermark_input),
        *_audio_filters(plan, voice_input, music_input),
    ]
    return [
        *inputs,
        "-filter_complex", ";".join(graph),
        "-map", "[v]", "-map", "[a]", "-t", f"{plan.total:.3f}",
        "-c:v", "libx264", "-preset", plan.video.preset, "-crf", str(plan.video.crf),
        "-profile:v", "high", "-pix_fmt", "yuv420p", "-r", str(plan.video.fps),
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
