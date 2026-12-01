"""Output presets per social platform."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Platform:
    key: str
    name: str
    width: int
    height: int
    fps: int
    max_seconds: int
    # Distance (px) from the bottom edge to the caption baseline. Keeps captions clear of
    # each app's description text, buttons and progress bar.
    caption_margin_v: int
    # Side margins keep captions away from the like/comment/share column on the right.
    caption_margin_h: int = 110


PLATFORMS: dict[str, Platform] = {
    p.key: p
    for p in [
        Platform("tiktok", "TikTok", 1080, 1920, 30, 600, caption_margin_v=640, caption_margin_h=150),
        Platform("reels", "Instagram Reels", 1080, 1920, 30, 180, caption_margin_v=600, caption_margin_h=150),
        Platform("shorts", "YouTube Shorts", 1080, 1920, 30, 180, caption_margin_v=560, caption_margin_h=150),
        Platform("feed", "Instagram/Facebook/LinkedIn feed (4:5)", 1080, 1350, 30, 600, caption_margin_v=230),
        Platform("square", "Square (1:1)", 1080, 1080, 30, 600, caption_margin_v=170),
    ]
}

DEFAULT_PLATFORMS = ["tiktok", "reels", "shorts"]


def parse_platforms(value: str | None) -> list[Platform]:
    keys = [k.strip().lower() for k in (value or ",".join(DEFAULT_PLATFORMS)).split(",") if k.strip()]
    if keys == ["all"]:
        keys = list(PLATFORMS)
    unknown = [k for k in keys if k not in PLATFORMS]
    if unknown:
        raise ValueError(f"Unknown platform(s): {', '.join(unknown)}. Choose from: {', '.join(PLATFORMS)}")
    return [PLATFORMS[k] for k in keys]
