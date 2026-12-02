"""Stitch clips into a platform-ready MP4 with ffmpeg."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .media import ffmpeg_exe, ffmpeg_major_version, hdr_transfer
from .platforms import Platform

if TYPE_CHECKING:
    from .framing import Crop

log = logging.getLogger(__name__)

AUDIO_FADE = 0.012  # tiny fades at every cut so jump-cuts don't click
POP_IN = 0.18  # popup slide/fade-in seconds


@dataclass
class Shot:
    """A stretch of a clip shown with one framing (times relative to the clip start)."""

    start: float
    end: float
    crop: "Crop | None" = None  # None = fill the frame from the centre


@dataclass
class Clip:
    source: Path
    start: float
    duration: float  # already quantized to whole frames
    shots: list[Shot] = field(default_factory=list)


@dataclass
class ImageOverlay:
    path: Path  # PNG with transparency
    start: float
    end: float
    x: int
    y: int


def quantize(seconds: float, fps: int) -> float:
    return max(1, round(seconds * fps)) / fps


def _fonts_dir() -> Path:
    return Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"


def default_font_file() -> Path | None:
    candidates = [
        _fonts_dir() / "ariblk.ttf",
        Path("/Library/Fonts/Arial Black.ttf"),
        Path("/System/Library/Fonts/Supplemental/Arial Black.ttf"),
        Path("/usr/share/fonts/truetype/msttcorefonts/Arial_Black.ttf"),
    ]
    return next((p for p in candidates if p.exists()), None)


def _extra_fonts() -> list[Path]:
    """Arial regular/bold for the name card."""
    return [p for p in (_fonts_dir() / "arial.ttf", _fonts_dir() / "arialbd.ttf") if p.exists()]


def _to_sdr(transfer: str) -> str:
    """Tone-map HDR (e.g. iPhone HLG) to normal BT.709 video. Without this, HDR footage
    comes out grey and washed-out. Hable at 100 nits looked most natural on iPhone footage."""
    return (
        f"zscale=tin={transfer}:min=bt2020nc:pin=bt2020:rin=tv:t=linear:npl=100,format=gbrpf32le,"
        "zscale=p=bt709,tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,"
    )


def _geometry(crop: "Crop | None", p: Platform) -> str:
    if crop is None:
        return (f"scale={p.width}:{p.height}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={p.width}:{p.height},")
    return f"crop={crop.w}:{crop.h}:{crop.x}:{crop.y},scale={p.width}:{p.height}:flags=lanczos,"


def _video_chain(k: int, c: Clip, p: Platform) -> list[str]:
    d = f"{c.duration:.6f}"
    hdr = hdr_transfer(c.source)
    tone = _to_sdr(hdr) if hdr else ""
    finish = f"tpad=stop_mode=clone:stop_duration=1,trim=duration={d},setpts=PTS-STARTPTS[v{k}]"
    head = f"[{k}:v:0]setpts=PTS-STARTPTS,fps={p.fps}"
    shots = c.shots or [Shot(0.0, c.duration, None)]
    if len(shots) == 1:
        return [f"{head},{_geometry(shots[0].crop, p)}{tone}setsar=1,format=yuv420p,{finish}"]
    # Several framings within one continuous clip: split the video only, so the audio
    # stays one uninterrupted piece.
    labels = [f"[c{k}s{j}]" for j in range(len(shots))]
    parts = [f"{head},split={len(shots)}{''.join(labels)}"]
    for j, sh in enumerate(shots):
        parts.append(f"{labels[j]}trim=start={sh.start:.6f}:end={sh.end:.6f},setpts=PTS-STARTPTS,"
                     f"{_geometry(sh.crop, p)}{tone}setsar=1,format=yuv420p[c{k}v{j}]")
    joined = "".join(f"[c{k}v{j}]" for j in range(len(shots)))
    parts.append(f"{joined}concat=n={len(shots)}:v=1:a=0,{finish}")
    return parts


def _filtergraph(clips: list[Clip], p: Platform, captions: bool, popups: list[ImageOverlay]) -> str:
    parts = []
    for k, c in enumerate(clips):
        d = f"{c.duration:.6f}"
        parts += _video_chain(k, c, p)
        parts.append(
            f"[{k}:a:0]asetpts=PTS-STARTPTS,aresample=48000,"
            f"aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"apad=whole_dur={d},atrim=duration={d},"
            f"afade=t=in:d={AUDIO_FADE},afade=t=out:st={max(c.duration - AUDIO_FADE, 0):.6f}:d={AUDIO_FADE},"
            f"asetpts=PTS-STARTPTS[a{k}]"
        )
    joined = "".join(f"[v{k}][a{k}]" for k in range(len(clips)))
    parts.append(f"{joined}concat=n={len(clips)}:v=1:a=1[vc][ac]")
    cur = "vc"
    for i, pop in enumerate(popups):
        m = len(clips) + i  # input index of the popup image
        dur = pop.end - pop.start
        parts.append(
            f"[{m}:v]format=rgba,fade=t=in:st=0:d={POP_IN}:alpha=1,"
            f"fade=t=out:st={max(dur - 0.2, 0):.3f}:d=0.2:alpha=1,setpts=PTS-STARTPTS+{pop.start:.3f}/TB[pop{i}]"
        )
        # Slides up into place while fading in.
        y = f"{pop.y}+50*pow(max(0\\,1-(t-{pop.start:.3f})/{POP_IN})\\,2)"
        parts.append(f"[{cur}][pop{i}]overlay=x={pop.x}:y={y}:eof_action=pass:eval=frame[o{i}]")
        cur = f"o{i}"
    if captions:
        parts.append(f"[{cur}]subtitles=filename=captions.ass:fontsdir=fonts[vout]")
    else:
        parts.append(f"[{cur}]null[vout]")
    parts.append("[ac]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[aout]")
    return ";\n".join(parts)


def render(
    clips: list[Clip],
    platform: Platform,
    out_path: Path,
    work_dir: Path,
    ass_text: str | None = None,
    font_file: Path | None = None,
    encoder: str = "x264",
    popups: list[ImageOverlay] | None = None,
) -> Path:
    if not clips:
        raise ValueError("Nothing to render: no clips selected.")
    popups = popups or []
    work_dir.mkdir(parents=True, exist_ok=True)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if ass_text is not None:
        (work_dir / "captions.ass").write_text(ass_text, encoding="utf-8")
        fonts = work_dir / "fonts"
        fonts.mkdir(exist_ok=True)
        for f in [font_file or default_font_file(), *_extra_fonts()]:
            if f and f.exists():
                shutil.copy2(f, fonts / f.name)
    graph = _filtergraph(clips, platform, ass_text is not None, popups)
    (work_dir / "filter.txt").write_text(graph, encoding="utf-8")

    cmd = [ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
    for c in clips:
        cmd += ["-ss", f"{c.start:.3f}", "-t", f"{c.duration + 0.3:.3f}", "-i", str(c.source.resolve())]
    for pop in popups:
        cmd += ["-loop", "1", "-framerate", str(platform.fps), "-t", f"{pop.end - pop.start:.3f}",
                "-i", str(pop.path.resolve())]
    if ffmpeg_major_version() >= 7:
        cmd += ["-/filter_complex", "filter.txt"]
    else:
        cmd += ["-filter_complex_script", "filter.txt"]
    cmd += ["-map", "[vout]", "-map", "[aout]", "-r", str(platform.fps)]
    if encoder == "nvenc":
        cmd += ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "19", "-b:v", "0",
                "-profile:v", "high"]
    else:
        cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-profile:v", "high",
                "-level:v", "4.2"]
    cmd += ["-pix_fmt", "yuv420p", "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
            "-color_range", "tv", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-movflags", "+faststart", str(out_path.resolve())]

    log.debug("ffmpeg: %s", subprocess.list2cmdline(cmd))
    creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    proc = subprocess.run(cmd, cwd=work_dir, capture_output=True, text=True, creationflags=creationflags)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed for {platform.key}:\n{proc.stderr[-3000:]}")
    return out_path
