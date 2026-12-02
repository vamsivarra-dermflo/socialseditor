"""The style guide's numbers, loaded from style.toml files.

Defaults live here. A ``style.toml`` in the current folder (your personal defaults, e.g.
the repo root) overrides them, and a ``style.toml`` in a takes folder overrides that for
one video. See STYLE.md for what each rule is for.
"""

from __future__ import annotations

import copy
import logging
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib

log = logging.getLogger(__name__)


@dataclass
class Framing:
    enabled: bool = True
    eye_line: float = 0.33  # eyes this far down the frame (rule of thirds)
    center_tolerance: float = 0.06  # how far off-centre the face may sit before zooming to fix it
    max_zoom: float = 1.6  # never crop tighter than this (relative to the full frame)
    match_face_size: bool = True  # zoom takes so your head is the same size in every shot


@dataclass
class Pacing:
    punch_in: float = 1.15  # alternate shots are this much tighter, hiding jump cuts
    max_shot: float = 4.5  # no shot stays unchanged longer than this many seconds
    punch_first_shot: bool = True  # open tight for the hook
    first_lead: float = 0.02  # start the video on the first word
    end_tail: float = 0.10  # end right after the last word so the video loops


@dataclass
class Hook:
    title: bool = True  # show the first sentence as a title at the top while it's spoken
    size: int = 66
    margin_top: int = 230


@dataclass
class ListLabels:
    enabled: bool = True  # "1. RETINOL" labels when the hook announces a count
    size: int = 72
    color: str = "FFFFFF"
    box: str = "1F6FEB"  # label background
    margin_top: int = 230


@dataclass
class Branding:
    name: str = ""  # e.g. "Jane Doe, MD"; empty = no name card
    title: str = ""  # e.g. "Board-certified dermatologist"
    after_hook: bool = True  # show at the start of the second sentence
    duration: float = 2.8
    size: int = 58


@dataclass
class Popups:
    enabled: bool = True
    duration: float = 1.8
    min_gap: float = 2.5  # seconds between popups (start to start)
    max_count: int = 14
    width: int = 420  # max card width in px (shrinks to fit beside your face)
    side_margin: int = 72  # gap between a card and the left/right edge of the frame
    right_extra: int = 0  # extra gap on the right (apps put their like/comment buttons there)
    # Where images come from, in order. openverse = openly licensed photos (products, objects),
    # pubchem = chemical structures, wikipedia = the article's lead image (hand-picked to
    # represent the topic, so best for everyday concepts).
    sources: list[str] = field(default_factory=lambda: ["openverse", "pubchem", "wikipedia"])  # vocab terms
    concept_sources: list[str] = field(default_factory=lambda: ["wikipedia", "openverse"])  # everyday words
    licenses: list[str] = field(default_factory=lambda: ["cc0", "pdm", "by", "by-sa"])  # allow commercial use
    queries: dict[str, str] = field(default_factory=dict)  # term -> image search, e.g. adapalene = "differin gel"
    exclude: list[str] = field(default_factory=list)  # words that never get a popup
    # Popups for everyday things you mention ("sunlight", "phone"), not just vocab terms.
    concepts: bool = True
    concept_min: float = 4.4  # concreteness rating 1-5: how easy the word is to picture
    concept_max_mentions: int = 2  # words you say more often are the backdrop, not a moment


@dataclass
class CaptionLook:
    keyword_color: str = "6FE3FF"  # vocab terms stand out in this colour


@dataclass
class Style:
    framing: Framing = field(default_factory=Framing)
    pacing: Pacing = field(default_factory=Pacing)
    hook: Hook = field(default_factory=Hook)
    list: ListLabels = field(default_factory=ListLabels)
    branding: Branding = field(default_factory=Branding)
    popups: Popups = field(default_factory=Popups)
    captions: CaptionLook = field(default_factory=CaptionLook)
    # Per-platform overrides of any setting above, e.g. [platform.tiktok.list] margin_top = 360.
    # Each app covers different parts of the screen with its own buttons and text.
    platform: dict = field(default_factory=lambda: copy.deepcopy(PLATFORM_DEFAULTS))

    def for_platform(self, key: str) -> "Style":
        """This style with the platform's overrides applied."""
        s = copy.deepcopy(self)
        overrides = s.platform.get(key) or {}
        s.platform = {}
        _apply(s, overrides, f"[platform.{key}]")
        return s


# Built-in per-platform tuning (your style.toml can override any of it).
PLATFORM_DEFAULTS: dict = {
    # TikTok's top bar (tabs, search, "related" suggestions) reaches lower than other apps',
    # so top text moves down, and you're framed a little lower to leave it room.
    "tiktok": {
        "hook": {"margin_top": 360},
        "list": {"margin_top": 360},
        "framing": {"eye_line": 0.37},
        "popups": {"right_extra": 50},
    },
    "reels": {"hook": {"margin_top": 270}, "list": {"margin_top": 270}, "popups": {"right_extra": 30}},
    "shorts": {"hook": {"margin_top": 270}, "list": {"margin_top": 270}, "popups": {"right_extra": 30}},
}


def _merge(base: dict, extra: dict) -> dict:
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def _apply(obj, data: dict, where: str) -> None:
    known = {f.name: f for f in fields(obj)}
    for key, value in data.items():
        if key not in known:
            log.warning("%s: unknown style setting %r (ignored)", where, key)
            continue
        current = getattr(obj, key)
        if key == "platform" and isinstance(current, dict) and isinstance(value, dict):
            _merge(current, value)  # keep built-in platform defaults you didn't override
            continue
        if is_dataclass(current):
            if isinstance(value, dict):
                _apply(current, value, f"{where} [{key}]")
            else:
                log.warning("%s: [%s] should be a section", where, key)
        else:
            setattr(obj, key, value)


def load_style(*files: Path | None) -> Style:
    """Defaults, then each existing file in order (later files win)."""
    style = Style()
    for f in files:
        if f and f.exists():
            with f.open("rb") as fh:
                _apply(style, tomllib.load(fh), str(f))
            log.info("  style: %s", f)
    return style
