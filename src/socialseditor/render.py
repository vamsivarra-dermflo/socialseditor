"""Stitch clips into a platform-ready MP4 with ffmpeg."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .media import ffmpeg_exe, ffmpeg_major_version, hdr_transfer
from .platforms import Platform

log = logging.getLogger(__name__)

AUDIO_FADE = 0.012  # tiny fades at every cut so jump-cuts don't click


@dataclass
class Clip:
    source: Path
    start: float
    duration: float  # already quantized to whole frames


def quantize(seconds: float, fps: int) -> float:
    return max(1, round(seconds * fps)) / fps


def default_font_file() -> Path | None:
    candidates = [
        Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "ariblk.ttf",
        Path("/Library/Fonts/Arial Black.ttf"),
        Path("/System/Library/Fonts/Supplemental/Arial Black.ttf"),
        Path("/usr/share/fonts/truetype/msttcorefonts/Arial_Black.ttf"),
    ]
    return next((p for p in candidates if p.exists()), None)


def _to_sdr(transfer: str) -> str:
    """Tone-map HDR (e.g. iPhone HLG) to normal BT.709 video. Without this, HDR footage
    comes out grey and washed-out. Hable at 100 nits looked most natural on iPhone footage."""
    return (
        f"zscale=tin={transfer}:min=bt2020nc:pin=bt2020:rin=tv:t=linear:npl=100,format=gbrpf32le,"
        "zscale=p=bt709,tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,"
    )


def _filtergraph(clips: list[Clip], p: Platform, captions: bool) -> str:
    parts = []
    for k, c in enumerate(clips):
        d = f"{c.duration:.6f}"
        hdr = hdr_transfer(c.source)
        parts.append(
            f"[{k}:v:0]setpts=PTS-STARTPTS,fps={p.fps},"
            f"scale={p.width}:{p.height}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={p.width}:{p.height},{_to_sdr(hdr) if hdr else ''}setsar=1,format=yuv420p,"
            f"tpad=stop_mode=clone:stop_duration=1,trim=duration={d},setpts=PTS-STARTPTS[v{k}]"
        )
        parts.append(
            f"[{k}:a:0]asetpts=PTS-STARTPTS,aresample=48000,"
            f"aformat=sample_fmts=fltp:channel_layouts=stereo,"
            f"apad=whole_dur={d},atrim=duration={d},"
            f"afade=t=in:d={AUDIO_FADE},afade=t=out:st={max(c.duration - AUDIO_FADE, 0):.6f}:d={AUDIO_FADE},"
            f"asetpts=PTS-STARTPTS[a{k}]"
        )
    joined = "".join(f"[v{k}][a{k}]" for k in range(len(clips)))
    parts.append(f"{joined}concat=n={len(clips)}:v=1:a=1[vc][ac]")
    if captions:
        parts.append("[vc]subtitles=filename=captions.ass:fontsdir=fonts[vout]")
    else:
        parts.append("[vc]null[vout]")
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
) -> Path:
    if not clips:
        raise ValueError("Nothing to render: no clips selected.")
    work_dir.mkdir(parents=True, exist_ok=True)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    if ass_text is not None:
        (work_dir / "captions.ass").write_text(ass_text, encoding="utf-8")
        fonts = work_dir / "fonts"
        fonts.mkdir(exist_ok=True)
        font_file = font_file or default_font_file()
        if font_file and font_file.exists():
            shutil.copy2(font_file, fonts / font_file.name)
    (work_dir / "filter.txt").write_text(_filtergraph(clips, platform, ass_text is not None), encoding="utf-8")

    cmd = [ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]
    for c in clips:
        cmd += ["-ss", f"{c.start:.3f}", "-t", f"{c.duration + 0.3:.3f}", "-i", str(c.source.resolve())]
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
