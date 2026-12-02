"""End-to-end: folder of takes -> transcripts -> plan -> cuts -> rendered videos."""

from __future__ import annotations

import json
import logging
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .captions import CaptionStyle, TimedWord, build_ass
from .choose import Plan, analyze, build_plan, chosen_files, overlap_drops, plan_report, resolve
from .cuts import CutSettings, load_audio, plan_segments
from .media import list_videos
from .platforms import Platform
from .render import Clip, quantize, render
from .textutil import split_script
from .transcribe import Transcriber, Transcript, transcribe_cached

log = logging.getLogger(__name__)

SCRIPT_NAMES = ("script.txt", "script.md")


@dataclass
class EditSettings:
    platforms: list[Platform]
    captions: bool = True
    caption_style: CaptionStyle = field(default_factory=CaptionStyle)
    font_file: Path | None = None
    cuts: CutSettings = field(default_factory=CutSettings)
    encoder: str = "x264"
    model: str | None = None
    device: str = "auto"
    language: str | None = "en"
    vocab: list[str] = field(default_factory=list)  # words Whisper should spell exactly
    caption_fixes: dict[str, str] = field(default_factory=dict)  # wrong word -> right word, captions only


class LazyTranscriber:
    """Loads the Whisper model on first use and keeps it for later projects."""

    def __init__(self, settings: EditSettings):
        self._settings = settings
        self._t: Transcriber | None = None

    def __call__(self) -> Transcriber:
        if self._t is None:
            s = self._settings
            self._t = Transcriber(s.model, s.device, language=s.language)
        return self._t


def find_script(folder: Path) -> Path | None:
    return next((folder / n for n in SCRIPT_NAMES if (folder / n).exists()), None)


def parse_fixes(items: list[str]) -> dict[str, str]:
    """["tretinoic=retinoic", ...] -> {"tretinoic": "retinoic"}."""
    fixes = {}
    for item in items:
        if "=" in item:
            wrong, right = item.split("=", 1)
            if wrong.strip() and right.strip():
                fixes[wrong.strip().lower()] = right.strip()
    return fixes


def load_fixes(folder: Path, extra: dict[str, str]) -> dict[str, str]:
    """Caption corrections from fixes.txt (one ``wrong = right`` per line) plus --fix."""
    f = folder / "fixes.txt"
    fixes = parse_fixes(f.read_text(encoding="utf-8-sig").splitlines()) if f.exists() else {}
    fixes.update(extra)
    return fixes


def apply_fix(word: str, fixes: dict[str, str]) -> str:
    """Swap a word for its correction, keeping punctuation and capitalisation."""
    m = re.match(r"^(\W*)(.*?)(\W*)$", word)
    pre, core, post = m.groups() if m else ("", word, "")
    right = fixes.get(core.lower())
    if right is None:
        return word
    if core[:1].isupper():
        right = right[:1].upper() + right[1:]
    return pre + right + post


def load_vocab(folder: Path, extra: list[str]) -> list[str]:
    """Words from --vocab plus vocab.txt in the takes folder (comma- or line-separated)."""
    words = list(extra)
    f = folder / "vocab.txt"
    if f.exists():
        words += re.split(r"[,\n]", f.read_text(encoding="utf-8-sig"))
    seen, out = set(), []
    for w in (w.strip() for w in words):
        if w and w.lower() not in seen:
            seen.add(w.lower())
            out.append(w)
    return out


def edit_project(
    takes_dir: Path,
    out_dir: Path,
    settings: EditSettings,
    transcriber: LazyTranscriber | None = None,
    script_path: Path | None = None,
    plan_path: Path | None = None,
    name: str | None = None,
) -> list[Path]:
    takes_dir = takes_dir.resolve()
    out_dir = out_dir.resolve()
    name = name or takes_dir.name
    transcriber = transcriber or LazyTranscriber(settings)
    out_dir.mkdir(parents=True, exist_ok=True)
    work_root = out_dir / ".work"
    model_key = f"{settings.model or 'auto'}-{settings.language or 'auto'}"

    takes = list_videos(takes_dir)
    if not takes:
        raise FileNotFoundError(f"No video files found in {takes_dir}")
    log.info("%s: %d takes", name, len(takes))
    vocab = load_vocab(takes_dir, settings.vocab)
    if vocab:
        log.info("  vocabulary: %s", ", ".join(vocab))
    fixes = load_fixes(takes_dir, settings.caption_fixes)
    if fixes:
        log.info("  caption fixes: %s", ", ".join(f"{k} -> {v}" for k, v in fixes.items()))

    transcripts: dict[str, Transcript] = {}
    for i, take in enumerate(takes, 1):
        log.info("  transcribing %d/%d %s", i, len(takes), take.name)
        transcripts[take.name] = transcribe_cached(transcriber, take, model_key, vocab=vocab)

    if plan_path:
        plan = Plan.from_json(json.loads(plan_path.read_text(encoding="utf-8-sig")))
        log.info("  using edited plan %s", plan_path)
    else:
        script_path = script_path or find_script(takes_dir)
        script = split_script(script_path.read_text(encoding="utf-8-sig")) if script_path else None
        plan = build_plan(name, [t.name for t in takes], transcripts, script)
        (out_dir / "plan.json").write_text(json.dumps(plan.to_json(), indent=2), encoding="utf-8")
    files = chosen_files(plan)
    if not files:
        (out_dir / "report.md").write_text(plan_report(plan), encoding="utf-8")
        raise RuntimeError(f"{name}: no usable takes (see {out_dir / 'report.md'})")
    for s in plan.sentences:
        if s.chosen:
            log.info("  %d. %s  <- %s", s.index + 1, s.reference, s.chosen)
            if s.pickup:
                log.info("      ending re-done in %s (pickup)", s.pickup)

    chosen = []
    for fname in files:
        src = resolve(takes_dir, fname)
        chosen.append((fname, src, transcripts.get(fname)
                       or transcribe_cached(transcriber, src, model_key, vocab=vocab)))
    overlaps = overlap_drops([(f, tr) for f, _, tr in chosen])
    overlap_notes = [n for _, notes in overlaps for n in notes]
    for n in overlap_notes:
        log.info("  %s", n)
    report = plan_report(plan)
    if overlap_notes:
        report += "\n\n## Repeated lines removed\n\n" + "\n".join(f"- {n}" for n in overlap_notes) + "\n"
    (out_dir / "report.md").write_text(report, encoding="utf-8")

    # Source-time segments for each chosen take.
    pieces: list[tuple[int, Path, list]] = []
    for si, ((fname, src, tr), (overlap, _)) in enumerate(zip(chosen, overlaps)):
        audio = load_audio(src) if settings.cuts.refine_with_audio else None
        drop = (analyze(tr).drop if settings.cuts.cut_restarts else set()) | overlap
        segs = plan_segments(tr, audio, settings.cuts, drop)
        if segs:
            pieces.append((si, src, segs))

    outputs = []
    for platform in settings.platforms:
        clips: list[Clip] = []
        words: list[TimedWord] = []
        t = 0.0
        for si, src, segs in pieces:
            for seg in segs:
                d = quantize(seg.duration, platform.fps)
                clips.append(Clip(src, seg.start, d))
                for w in seg.words:
                    ws = min(max(t + w.start - seg.start, t), t + d)
                    we = min(max(t + w.end - seg.start, ws), t + d)
                    words.append(TimedWord(apply_fix(w.text, fixes), ws, we, si))
                t += d
        if t > platform.max_seconds:
            log.warning("  %s: %.1fs is over the %ds limit for %s", platform.key, t, platform.max_seconds,
                        platform.name)
        ass = build_ass(words, platform, settings.caption_style) if settings.captions else None
        out = out_dir / f"{name}_{platform.key}.mp4"
        log.info("  rendering %s (%.1fs, %d cuts) -> %s", platform.name, t, len(clips), out.name)
        work = work_root / platform.key
        render(clips, platform, out, work, ass, settings.font_file, settings.encoder)
        shutil.rmtree(work, ignore_errors=True)
        outputs.append(out)
    shutil.rmtree(work_root, ignore_errors=True)
    return outputs
