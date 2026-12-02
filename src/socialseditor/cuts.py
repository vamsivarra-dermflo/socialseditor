"""Decide exactly which time ranges of a take to keep.

Trims dead air before/after the sentence (refined with audio energy, since Whisper word
boundaries are approximate), jump-cuts long internal pauses, and cuts out filler words.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .textutil import is_filler
from .transcribe import Transcript, Word

SR = 16000
HOP = 0.01  # seconds per energy frame


@dataclass
class CutSettings:
    lead: float = 0.12  # kept before the first word
    tail: float = 0.20  # kept after the last word, so it doesn't sound clipped
    max_gap: float = 0.50  # internal pauses longer than this get jump-cut
    inner_pad: float = 0.10  # kept on each side of an internal cut
    cut_fillers: bool = True
    cut_restarts: bool = True  # remove stutters / false starts the speaker re-said
    refine_with_audio: bool = True


@dataclass
class Segment:
    start: float
    end: float
    words: list[Word]  # spoken words inside this range (source timeline)

    @property
    def duration(self) -> float:
        return self.end - self.start


def _frame_rms(audio: np.ndarray) -> np.ndarray:
    n = int(SR * HOP)
    frames = len(audio) // n
    if frames == 0:
        return np.zeros(0)
    x = audio[: frames * n].astype(np.float32).reshape(frames, n)
    return np.sqrt(np.mean(x * x, axis=1))


def _threshold(rms: np.ndarray, speech_start: float, speech_end: float) -> float | None:
    a, b = int(speech_start / HOP), max(int(speech_end / HOP), int(speech_start / HOP) + 1)
    speech = rms[a:b]
    if len(speech) < 5 or len(rms) < 10:
        return None
    loud = float(np.percentile(speech, 90))
    noise = float(np.percentile(rms, 10))
    # Soft consonants and the natural fade at the end of words sit ~30 dB below the loudest
    # speech, so "silence" must be far quieter than that, but still clearly above room noise.
    thr = max(loud * 10 ** (-35 / 20), noise * 10 ** (10 / 20))
    if loud <= 0 or thr >= 0.3 * loud:  # too noisy to tell speech from background
        return None
    return thr


QUIET = 8  # frames of silence that count as "speech has stopped"
LOUD = 3  # frames of energy that count as "speech has started"


def _frame(t: float, n: int) -> int:
    return min(max(int(round(t / HOP)), 0), n)


def _speech_onset(rms: np.ndarray, thr: float, t: float, lo_t: float, hi_t: float) -> float:
    """Where speech really starts near Whisper's (approximate) word start ``t``.

    Searches only within [lo_t, hi_t] so it never crosses into a neighbouring word.
    """
    n = len(rms)
    f0, lo, hi = _frame(t, n - 1), _frame(lo_t, n), _frame(hi_t, n - LOUD)
    if rms[f0] >= thr:  # already talking: Whisper started late, walk back to the silence
        f = f0
        while f > lo and not np.all(rms[max(f - QUIET, 0) : f] < thr):
            f -= 1
        return f * HOP
    f = f0  # Whisper started early (in silence): walk forward to the first sustained energy
    while f < hi:
        if np.all(rms[f : f + LOUD] >= thr):
            return f * HOP
        f += 1
    return t


def _speech_offset(rms: np.ndarray, thr: float, t: float, lo_t: float, hi_t: float) -> float:
    """Where speech really ends near Whisper's word end ``t``, searching within [lo_t, hi_t]."""
    n = len(rms)
    f0, lo, hi = _frame(t, n - 1), _frame(lo_t, n), _frame(hi_t, n - QUIET)
    if np.any(rms[max(f0 - 2, 0) : f0 + 1] >= thr):  # still talking: walk forward to the silence
        f = f0
        while f < hi and not np.all(rms[f : f + QUIET] < thr):
            f += 1
        return f * HOP
    f = f0  # Whisper ended late: walk back to the last energy
    while f > lo:
        if rms[f - 1] >= thr:
            return f * HOP
        f -= 1
    return t


def _split_on_silence(seg: Segment, rms: np.ndarray, thr: float, cfg: CutSettings) -> list[Segment]:
    """Jump-cut pauses inside a segment that the audio shows but Whisper's timings missed."""
    a, b = _frame(seg.start + cfg.inner_pad, len(rms)), _frame(seg.end - cfg.inner_pad, len(rms))
    min_frames = int(cfg.max_gap / HOP)
    pad = cfg.inner_pad
    cuts: list[tuple[float, float]] = []
    f = a
    while f < b:
        if rms[f] < thr:
            g = f
            while g < b and rms[g] < thr:
                g += 1
            if g - f >= min_frames:
                cuts.append((f * HOP + pad, g * HOP - pad))
            f = g
        else:
            f += 1
    if not cuts:
        return [seg]
    bounds = [seg.start] + [t for c in cuts for t in c] + [seg.end]
    parts = []
    for s, e in zip(bounds[::2], bounds[1::2]):
        words = [w for w in seg.words if s <= (w.start + w.end) / 2 < e]
        if words:
            parts.append(Segment(round(s, 3), round(e, 3), words))
        elif parts:  # a stray noise blip with no word in it: drop it
            continue
    # Words whose midpoint fell in a cut (bad Whisper timing) go to the nearest part.
    placed = {id(w) for p in parts for w in p.words}
    for w in seg.words:
        if id(w) not in placed and parts:
            mid = (w.start + w.end) / 2
            nearest = min(parts, key=lambda p: 0 if p.start <= mid < p.end else min(abs(mid - p.start), abs(mid - p.end)))
            nearest.words.append(w)
            nearest.words.sort(key=lambda x: x.start)
    return parts or [seg]


def plan_segments(tr: Transcript, audio: np.ndarray | None, cfg: CutSettings,
                  drop: set[int] | frozenset = frozenset()) -> list[Segment]:
    """``drop``: indices into ``tr.words`` to cut out (e.g. false starts)."""
    order = sorted(range(len(tr.words)), key=lambda i: tr.words[i].start)
    words = [tr.words[i] for i in order]
    removed = [order[k] in drop or (cfg.cut_fillers and is_filler(w.text)) for k, w in enumerate(words)]
    duration = tr.duration or (len(audio) / SR if audio is not None else (words[-1].end + 1 if words else 0))

    # Split the kept words into runs (index ranges into `words`) separated by long pauses
    # or removed words.
    spans: list[tuple[int, int]] = []
    start_i: int | None = None
    prev_kept: int | None = None
    filler_since = False
    for i, w in enumerate(words):
        if removed[i]:
            filler_since = prev_kept is not None
            continue
        if prev_kept is not None and (filler_since or w.start - words[prev_kept].end > cfg.max_gap):
            spans.append((start_i, prev_kept))
            start_i = None
        if start_i is None:
            start_i = i
        prev_kept = i
        filler_since = False
    if prev_kept is not None:
        spans.append((start_i, prev_kept))
    if not spans:
        return []

    # Each run with its neighbours' boundaries (any word, including dropped fillers), so a
    # cut never bleeds into a removed word.
    runs = []
    for a, b in spans:
        prev_end = words[a - 1].end if a > 0 else None
        next_start = words[b + 1].start if b + 1 < len(words) else None
        runs.append(([w for k, w in enumerate(words[a : b + 1], a) if not removed[k]], prev_end, next_start))

    rms = thr = None
    if cfg.refine_with_audio and audio is not None and len(audio):
        rms = _frame_rms(audio)
        thr = _threshold(rms, runs[0][0][0].start, runs[-1][0][-1].end)

    segs: list[Segment] = []
    last = len(runs) - 1
    for i, (run, prev_end, next_start) in enumerate(runs):
        first_w, last_w = run[0], run[-1]
        lead = cfg.lead if i == 0 else cfg.inner_pad
        tail = cfg.tail if i == last else cfg.inner_pad
        onset, offset = first_w.start, last_w.end
        if thr is not None:
            # Whisper's word boundaries are often off by a few hundred ms (it tends to
            # swallow leading silence and pauses), so find the real speech edges.
            lo = max(first_w.start - 0.5, prev_end if prev_end is not None else 0.0)
            onset = _speech_onset(rms, thr, first_w.start, lo, min(first_w.start + 1.0, last_w.end))
            hi = min(last_w.end + 0.6, next_start if next_start is not None else duration or 1e9)
            offset = _speech_offset(rms, thr, last_w.end, max(last_w.end - 0.8, onset + 0.05), hi)
        s, e = onset - lead, offset + tail
        if prev_end is not None:
            s = max(s, min(prev_end, first_w.start))
        if next_start is not None:
            e = min(e, max(next_start, last_w.end))
        s, e = max(0.0, s), min(duration, e) if duration else e
        if e - s < 0.1:
            e = s + 0.1
        segs.append(Segment(round(s, 3), round(e, 3), run))

    if thr is not None:
        segs = [part for seg in segs for part in _split_on_silence(seg, rms, thr, cfg)]

    # Merge segments whose cut would be imperceptible.
    merged = [segs[0]]
    for seg in segs[1:]:
        if seg.start - merged[-1].end < 0.05:
            merged[-1] = Segment(merged[-1].start, max(merged[-1].end, seg.end), merged[-1].words + seg.words)
        else:
            merged.append(seg)
    return merged


def load_audio(path) -> np.ndarray:
    from faster_whisper.audio import decode_audio

    return decode_audio(str(path), sampling_rate=SR)
