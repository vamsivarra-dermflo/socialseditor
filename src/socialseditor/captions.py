"""Word-by-word "social style" captions as an ASS subtitle file for ffmpeg to burn in."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .platforms import Platform


@dataclass
class TimedWord:
    text: str
    start: float  # output timeline
    end: float
    sentence: int


@dataclass
class CaptionStyle:
    font: str = "Arial Black"
    size: int = 82
    max_words: int = 3
    max_chars: int = 18
    uppercase: bool = True
    color: str = "FFFFFF"  # RRGGBB
    highlight: str = "FFE81F"  # current word
    outline: int = 7


def _ass_color(rgb: str) -> str:
    rgb = rgb.lstrip("#")
    r, g, b = rgb[0:2], rgb[2:4], rgb[4:6]
    return f"&H00{b}{g}{r}".upper()


def _ts(t: float) -> str:
    t = max(t, 0.0)
    cs = int(round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _clean(word: str, upper: bool) -> str:
    w = word.replace("\\", "").replace("{", "(").replace("}", ")").strip()
    w = re.sub(r"[,.;:]+$", "", w)  # keep ?, ! and apostrophes
    return w.upper() if upper else w


def merge_fragments(words: list[TimedWord]) -> list[TimedWord]:
    """Whisper splits "over-the-counter" into "over" "-the" "-counter" and "0.1%" into "0" ".1%".
    Glue such pieces back onto the previous word."""
    out: list[TimedWord] = []
    for w in words:
        prev = out[-1] if out else None
        if prev and prev.sentence == w.sentence and (
            re.match(r"^[-.%'’]", w.text) and not w.text.startswith("...") or prev.text.endswith("-")
        ):
            out[-1] = TimedWord(prev.text + w.text, prev.start, w.end, prev.sentence)
        else:
            out.append(w)
    return out


def chunk_words(words: list[TimedWord], style: CaptionStyle) -> list[list[TimedWord]]:
    words = merge_fragments(words)
    chunks: list[list[TimedWord]] = []
    cur: list[TimedWord] = []
    for w in words:
        if cur:
            chars = sum(len(x.text) + 1 for x in cur) + len(w.text)
            ends_phrase = bool(re.search(r"[.?!,;:]$", cur[-1].text))
            if (len(cur) >= style.max_words or chars > style.max_chars or ends_phrase
                    or w.sentence != cur[-1].sentence or w.start - cur[-1].end > 0.6):
                chunks.append(cur)
                cur = []
        cur.append(w)
    if cur:
        chunks.append(cur)
    return chunks


def build_ass(words: list[TimedWord], platform: Platform, style: CaptionStyle | None = None) -> str:
    style = style or CaptionStyle()
    hl = _ass_color(style.highlight)
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {platform.width}
PlayResY: {platform.height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Caption,{style.font},{style.size},{_ass_color(style.color)},{hl},&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,{style.outline},2,2,{platform.caption_margin_h},{platform.caption_margin_h},{platform.caption_margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    chunks = chunk_words(words, style)
    for ci, chunk in enumerate(chunks):
        next_start = chunks[ci + 1][0].start if ci + 1 < len(chunks) else None
        chunk_end = chunk[-1].end + 0.25
        if next_start is not None:
            chunk_end = min(chunk_end, next_start)
        chunk_end = max(chunk_end, chunk[-1].end)
        texts = [_clean(w.text, style.uppercase) for w in chunk]
        for wi, w in enumerate(chunk):
            start = chunk[0].start if wi == 0 else w.start
            end = chunk[wi + 1].start if wi + 1 < len(chunk) else chunk_end
            if end - start < 0.01:
                continue
            parts = [f"{{\\c{hl}&}}{t}{{\\r}}" if j == wi else t for j, t in enumerate(texts)]
            pop = "{\\fscx108\\fscy108\\t(0,90,\\fscx100\\fscy100)}" if wi == 0 else ""
            events.append(f"Dialogue: 0,{_ts(start)},{_ts(end)},Caption,,0,0,0,,{pop}{' '.join(parts)}")
    return header + "\n".join(events) + "\n"
