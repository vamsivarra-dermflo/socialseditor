"""ffmpeg discovery and media-file helpers."""

from __future__ import annotations

import functools
import os
import re
import shutil
import subprocess
from pathlib import Path

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".3gp", ".mts"}


@functools.lru_cache(maxsize=1)
def ffmpeg_exe() -> str:
    """Return the ffmpeg binary to use.

    Order: $SOCIALSEDITOR_FFMPEG, the build bundled with imageio-ffmpeg (known to have
    libx264 + libass), then whatever is on PATH.
    """
    override = os.environ.get("SOCIALSEDITOR_FFMPEG")
    if override:
        return override
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # pragma: no cover - fallback path
        found = shutil.which("ffmpeg")
        if found:
            return found
    raise RuntimeError("ffmpeg not found. Install imageio-ffmpeg or put ffmpeg on PATH.")


@functools.lru_cache(maxsize=1)
def ffmpeg_major_version() -> int:
    out = subprocess.run([ffmpeg_exe(), "-hide_banner", "-version"], capture_output=True, text=True).stdout
    m = re.search(r"ffmpeg version n?(\d+)", out)
    return int(m.group(1)) if m else 0


def natural_key(name: str) -> list:
    """Sort key so IMG_2.mov comes before IMG_10.mov."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def list_videos(folder: Path) -> list[Path]:
    files = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXTS]
    return sorted(files, key=lambda p: natural_key(p.name))


HDR_TRANSFERS = {16: "smpte2084", 18: "arib-std-b67"}  # PQ (HDR10/Dolby Vision), HLG (iPhone)


@functools.lru_cache(maxsize=512)
def hdr_transfer(path: Path) -> str | None:
    """The HDR transfer function of the video, or None for normal (SDR) video."""
    import av

    try:
        with av.open(str(path)) as c:
            v = c.streams.video[0].codec_context
            return HDR_TRANSFERS.get(int(v.color_trc or 0))
    except Exception:
        return None


def media_duration(path: Path) -> float:
    import av

    with av.open(str(path)) as c:
        if c.duration:
            return c.duration / 1_000_000
        stream = next(iter(c.streams), None)
        if stream is not None and stream.duration and stream.time_base:
            return float(stream.duration * stream.time_base)
    return 0.0
