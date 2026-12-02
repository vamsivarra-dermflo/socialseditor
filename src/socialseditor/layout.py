"""Plan everything that happens on screen: shots and zooms, titles, list labels, the name
card and popups, so they follow the style guide and never collide."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from .captions import CaptionStyle, TimedWord
from .cuts import CutSettings, Segment
from .framing import Crop, Face, crop_for, face_in_output
from .platforms import Platform
from .render import Clip, ImageOverlay, Shot, quantize
from .style import Style
from .textutil import _same_word, norm_token

log = logging.getLogger(__name__)

NUMBERS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
           "ten": 10, **{str(i): i for i in range(2, 11)}}
ITEM_WINDOW = 8  # a list item must be named within the first N words of its sentence
KEYWORD_MATCH = 0.86  # spelling similarity for spotting vocab terms in the transcript


@dataclass
class TextOverlay:
    kind: str  # "hook" | "list" | "name"
    text: str
    start: float
    end: float
    subtitle: str = ""  # second line (name card title)


@dataclass
class Timeline:
    clips: list[Clip]
    words: list[TimedWord]
    texts: list[TextOverlay] = field(default_factory=list)
    popups: list[ImageOverlay] = field(default_factory=list)
    duration: float = 0.0
    notes: list[str] = field(default_factory=list)
    credits: list[dict] = field(default_factory=list)  # for downloaded popup images


# --- shots ------------------------------------------------------------------------------

def _split_points(seg: Segment, d: float, max_shot: float) -> list[float]:
    """Times (relative to the clip) to change shot, preferring natural breaks."""
    if d <= max_shot:
        return []
    gaps = []  # (time, is_punctuation)
    for a, b in zip(seg.words, seg.words[1:]):
        t = (a.end + b.start) / 2 - seg.start
        if 0.8 < t < d - 0.8:
            gaps.append((t, bool(re.search(r"[,.;:?!]$", a.text))))
    points, last = [], 0.0
    while d - last > max_shot:
        window = [g for g in gaps if last + 0.5 * max_shot <= g[0] <= last + max_shot]
        if not window:
            window = [g for g in gaps if g[0] > last + 0.8]
            if not window:
                break
            window = window[:1]
        punct = [g for g in window if g[1]]
        t = (punct[-1] if punct else window[-1])[0]
        points.append(t)
        last = t
    return points


def _shots(seg: Segment, src: Path, d: float, fps: int, face: Face | None, zoom: float, platform: Platform,
           style: Style, shot_no: int) -> tuple[list[Shot], int]:
    bounds = [0.0] + [round(round(t * fps) / fps, 6) for t in _split_points(seg, d, style.pacing.max_shot)] + [d]
    shots = []
    for a, b in zip(bounds, bounds[1:]):
        if b - a < 1 / fps:
            continue
        punch = (shot_no % 2 == 0) == style.pacing.punch_first_shot
        crop = None
        if face is not None and style.framing.enabled:
            z = zoom * (style.pacing.punch_in if punch else 1.0)
            crop = crop_for(face, platform.width, platform.height, z, style.framing.eye_line)
        shots.append(Shot(a, b, crop))
        shot_no += 1
    return shots, shot_no


# --- keywords ---------------------------------------------------------------------------

def _term_tokens(term: str) -> list[str]:
    return [t for t in (norm_token(x) for x in term.split()) if t]


def find_mentions(words: list[TimedWord], term: str) -> list[int]:
    """Indices of ``words`` where ``term`` (possibly several words) starts."""
    tt = _term_tokens(term)
    toks = [norm_token(w.text) for w in words]
    out = []
    for i in range(len(toks) - len(tt) + 1):
        # Stricter than take matching: drug names differ by a letter or two
        # (retinoic vs tretinoin) but spelling slips (tretinone) should still count.
        if all(_same_word(toks[i + k], tt[k], KEYWORD_MATCH) for k in range(len(tt))):
            out.append(i)
    return out


def _mark_keywords(words: list[TimedWord], vocab: list[str]) -> None:
    for term in vocab:
        n = len(_term_tokens(term))
        for i in find_mentions(words, term):
            for k in range(n):
                words[i + k].keyword = True


# --- the plan -----------------------------------------------------------------------------

def build_timeline(pieces: list[tuple[int, Path, list[Segment]]], platform: Platform, style: Style,
                   cuts: CutSettings, faces: dict[Path, Face], zooms: dict[Path, float],
                   vocab: list[str], fix_word, images_dir: Path | None, work_dir: Path,
                   caption_style: CaptionStyle) -> Timeline:
    fps = platform.fps
    clips: list[Clip] = []
    words: list[TimedWord] = []
    sent_start: dict[int, float] = {}
    sent_end: dict[int, float] = {}
    shot_no = 0
    t = 0.0
    flat = [(si, src, seg) for si, src, segs in pieces for seg in segs]
    for n, (si, src, seg) in enumerate(flat):
        start, end = seg.start, seg.end
        if n == 0:  # open on the first word
            start = min(start + max(cuts.lead - style.pacing.first_lead, 0), seg.words[0].start)
        if n == len(flat) - 1:  # end right after the last word so it loops
            end = max(end - max(cuts.tail - style.pacing.end_tail, 0), seg.words[-1].end)
        d = quantize(end - start, fps)
        shots, shot_no = _shots(Segment(start, end, seg.words), src, d, fps, faces.get(src),
                                zooms.get(src, 1.0), platform, style, shot_no)
        clips.append(Clip(src, start, d, shots))
        sent_start.setdefault(si, t)
        sent_end[si] = t + d
        for w in seg.words:
            ws = min(max(t + w.start - start, t), t + d)
            we = min(max(t + w.end - start, ws), t + d)
            words.append(TimedWord(fix_word(w.text), ws, we, si))
        t += d
    duration = t
    tl = Timeline(clips, words, duration=duration)
    _mark_keywords(words, vocab)

    sentences = sorted(sent_start)
    hook = sentences[0] if sentences else None
    hook_words = [w for w in words if w.sentence == hook]

    # Hook title: the first sentence, big, at the top, while it's spoken.
    if style.hook.title and hook_words:
        text = re.sub(r"\s+", " ", " ".join(w.text for w in hook_words)).strip()
        tl.texts.append(TextOverlay("hook", text, 0.0, sent_end[hook]))

    # Name card: right after the hook.
    name_win = None
    if style.branding.name and len(sentences) > 1:
        s = sent_start[sentences[1]] if style.branding.after_hook else 0.3
        e = min(s + style.branding.duration, duration)
        tl.texts.append(TextOverlay("name", style.branding.name, s, e, style.branding.title))
        name_win = (s, e)

    # List labels: "Here are four ..." then items named at the start of later sentences.
    items: list[tuple[str, float]] = []
    if style.list.enabled and hook_words:
        count = next((NUMBERS[norm_token(w.text)] for w in hook_words if norm_token(w.text) in NUMBERS), None)
        if count:
            items = _list_items(words, vocab, hook, count)
            if len(items) < 2:
                items = []
            else:
                for k, (term, ts) in enumerate(items):
                    te = items[k + 1][1] if k + 1 < len(items) else duration
                    tl.texts.append(TextOverlay("list", f"{k + 1}. {term}", ts, te))
                tl.notes.append("list: " + ", ".join(f"{k + 1}. {term}" for k, (term, _) in enumerate(items)))
                if len(items) != count:
                    tl.notes.append(f"list: hook says {count} but found {len(items)} items")

    # Popups.
    if style.popups.enabled and images_dir is not None:
        tl.popups = _plan_popups(tl, words, vocab, hook, name_win, platform, style, faces, images_dir,
                                 work_dir, caption_style, items)
    return tl


def _list_items(words: list[TimedWord], vocab: list[str], hook: int, count: int) -> list[tuple[str, float]]:
    hook_terms = {term for term in vocab if any(words[i].sentence == hook for i in find_mentions(words, term))}
    pos_in_sentence, seen = {}, {}
    for i, w in enumerate(words):
        seen[w.sentence] = seen.get(w.sentence, -1) + 1
        pos_in_sentence[i] = seen[w.sentence]
    # The first vocab term in each sentence is what that sentence is about.
    first_term_at: dict[int, int] = {}
    for term in vocab:
        for i in find_mentions(words, term):
            s = words[i].sentence
            if s not in first_term_at or i < first_term_at[s]:
                first_term_at[s] = i
    found: list[tuple[float, str]] = []
    for term in vocab:
        if term in hook_terms:
            continue
        # The item is introduced where it's the subject of a sentence, named near its start
        # ("The first one is retinol", "Adapalene comes in..."), even if mentioned in passing earlier.
        intro = [i for i in find_mentions(words, term)
                 if words[i].sentence != hook and pos_in_sentence[i] < ITEM_WINDOW
                 and first_term_at.get(words[i].sentence) == i]
        if intro:
            found.append((words[intro[0]].start, term))
    found.sort()
    return [(term, ts) for ts, term in found[:count]]


# Common words that are concrete as nouns but almost always used another way in speech
# ("it can work", "as well", "I will"), so they'd give nonsense popups.
NOT_CONCEPTS = {
    "can", "will", "may", "might", "must", "well", "lot", "lots", "kind", "sort", "bit", "way", "thing",
    "things", "stuff", "one", "ones", "back", "top", "side", "end", "part", "point", "fine", "watch",
    "lead", "lines", "line", "form", "type", "case", "time", "times", "place", "show", "work", "use",
    "set", "fit", "light", "face", "hand", "head", "mind", "matter", "spot", "film", "note", "sign",
}
# Describing words worth keeping in the image search: "fine lines", "dark spots".
PHRASE_PREFIXES = {"fine", "dark", "dry", "oily", "red", "white", "black", "brown", "deep", "sun", "face"}


def _concept_mentions(words: list[TimedWord], vocab: list[str], hook: int | None, cfg) -> list[tuple[float, str]]:
    """Everyday things that are easy to picture ("sunlight", "fine lines"), as (time, term)."""
    from .concreteness import concreteness

    in_vocab = {i + k for term in vocab for i in find_mentions(words, term) for k in range(len(_term_tokens(term)))}
    excluded = {e.lower() for e in cfg.exclude}
    counts: dict[str, int] = {}
    for w in words:
        t = norm_token(w.text)
        counts[t] = counts.get(t, 0) + 1
    out = []
    for i, w in enumerate(words):
        t = norm_token(w.text)
        if (i in in_vocab or w.sentence == hook or len(t) < 3 or not t.isalpha() or t in excluded
                or counts[t] > cfg.concept_max_mentions):
            continue
        prev = norm_token(words[i - 1].text) if i > 0 and words[i - 1].sentence == w.sentence else ""
        if prev in PHRASE_PREFIXES and f"{prev} {t}" not in excluded and (concreteness(t) or 0) >= 3.8:
            out.append((words[i - 1].start, f"{prev} {t}"))  # "fine lines" is a picture; "lines" isn't
            continue
        if t in NOT_CONCEPTS:
            continue
        c = concreteness(t)
        if c is not None and c >= cfg.concept_min:
            out.append((w.start, t))
    return out


def _caption_top(platform: Platform, cs: CaptionStyle) -> float:
    return platform.height - platform.caption_margin_v - cs.size * 1.25


def _plan_popups(tl: Timeline, words: list[TimedWord], vocab: list[str], hook: int | None, name_win,
                 platform: Platform, style: Style, faces: dict[Path, Face], images_dir: Path,
                 work_dir: Path, cs: CaptionStyle, list_items=None) -> list[ImageOverlay]:
    from .popups import credit_for, find_image, make_card

    cfg = style.popups
    excluded = {e.lower() for e in cfg.exclude}
    mentions = sorted((words[i].start, term) for term in vocab if term.lower() not in excluded
                      for i in find_mentions(words, term) if words[i].sentence != hook)
    concepts = _concept_mentions(words, vocab, hook, cfg) if cfg.concepts else []
    vocab_set = set(vocab)
    # Priority: list items the moment they're introduced, then vocab terms, then everyday
    # things you can picture, each filling the gaps left by the ones before.
    events = [(t, term) for term, t in (list_items or []) if term.lower() not in excluded] + mentions + concepts
    shown: set[str] = set()
    taken: list[float] = []
    out: list[ImageOverlay] = []
    for t0, term in events:
        if term in shown or len(out) >= cfg.max_count or any(abs(t0 - t) < cfg.min_gap for t in taken):
            continue
        t1 = min(t0 + cfg.duration, tl.duration)
        if t1 - t0 < 1.0:
            continue
        if name_win and t0 < name_win[1] and t1 > name_win[0]:
            continue  # one thing at a time
        sources = cfg.sources if term in vocab_set else cfg.concept_sources
        img = find_image(term, images_dir, sources, cfg.queries.get(term), cfg.licenses)
        if img is None:
            shown.add(term)
            continue
        credit = credit_for(img)
        if credit:
            tl.credits.append(credit)
        box = _popup_box(tl, t0, t1, platform, style, faces, cs)
        if box is None:
            continue
        x, y_top, width, max_h = box
        card = work_dir / "popups" / f"{len(out)}_{img.stem}.png"
        cw, ch = make_card(img, term, width, card)
        if ch > max_h:  # too tall for the space: shrink
            cw, ch = make_card(img, term, int(width * max_h / ch), card)
        out.append(ImageOverlay(card, t0, t1, int(x), int(y_top)))
        shown.add(term)
        taken.append(t0)
    return sorted(out, key=lambda p: p.start)


def _popup_box(tl: Timeline, t0: float, t1: float, platform: Platform, style: Style,
               faces: dict[Path, Face], cs: CaptionStyle) -> tuple[float, float, int, float] | None:
    """Where a popup card goes: beside the face, on the side with more room."""
    W = platform.width
    lefts, rights, eyes = [], [], []
    t = 0.0
    for clip in tl.clips:
        face = faces.get(clip.source)
        for sh in clip.shots:
            a, b = t + sh.start, t + sh.end
            if a < t1 and b > t0 and face is not None and sh.crop is not None:
                l, _, r, _, e = face_in_output(face, sh.crop, W, platform.height)
                lefts.append(l)
                rights.append(r)
                eyes.append(e)
        t += clip.duration
    if lefts:
        left_space, right_space, eye = min(lefts), W - max(rights), sum(eyes) / len(eyes)
        face_w = sum(r - l for l, r in zip(lefts, rights)) / len(lefts)
    else:
        left_space = right_space = W * 0.3
        eye = platform.height * style.framing.eye_line
        face_w = W * 0.4
    pc = style.popups
    right = right_space - pc.right_extra >= left_space
    margin = pc.side_margin + (pc.right_extra if right else 0)
    space = right_space if right else left_space
    # Fits between the frame edge (with margin) and your face, overlapping it by at most a
    # sliver; sits at shoulder height so it never covers the eyes.
    width = int(min(pc.width, max(space + face_w * 0.05 - margin, 240)))
    shadow = 18  # make_card adds this around the card
    top_limit = style.list.margin_top + style.list.size * 1.6
    bottom_limit = _caption_top(platform, cs) - 20
    max_h = bottom_limit - top_limit
    if max_h < 200:
        return None
    est_h = width * 1.2
    y_top = min(max(eye + face_w * 0.25, top_limit), bottom_limit - est_h)
    x = (W - margin - width - shadow) if right else (margin - shadow)
    return x, y_top - shadow, width, max_h
