"""End-to-end: folder of takes -> transcripts -> plan -> cuts -> rendered videos."""

from __future__ import annotations

import json
import logging
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .captions import CaptionStyle, build_ass
from .choose import Plan, analyze, build_plan, chosen_files, overlap_drops, plan_report, resolve
from .cuts import CutSettings, load_audio, plan_segments
from .framing import Face, base_zooms, detect_face
from .layout import build_timeline
from .media import list_videos
from .platforms import Platform
from .render import render
from .style import load_style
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
    style_files: list[Path] = field(default_factory=list)  # style.toml files, later ones win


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

    # Which plan sentence each file belongs to (a pickup shares its sentence).
    sentence_of = [s.index for s in plan.sentences if s.chosen for _ in ([s.chosen] + [s.pickup] * bool(s.pickup))]

    # Source-time segments for each chosen take.
    pieces: list[tuple[int, Path, list]] = []
    for si, ((fname, src, tr), (overlap, _)) in zip(sentence_of, zip(chosen, overlaps)):
        audio = load_audio(src) if settings.cuts.refine_with_audio else None
        drop = (analyze(tr).drop if settings.cuts.cut_restarts else set()) | overlap
        segs = plan_segments(tr, audio, settings.cuts, drop)
        if segs:
            pieces.append((si, src, segs))

    style = load_style(*settings.style_files, takes_dir / "style.toml")
    faces: dict[Path, Face] = {}
    if style.framing.enabled:
        for src in dict.fromkeys(src for _, src, _ in pieces):
            segs = [seg for _, s, ss in pieces if s == src for seg in ss]
            face = detect_face(src, [(g.start + g.end) / 2 for g in segs][:5])
            if face:
                faces[src] = face
            else:
                log.info("  no face found in %s; using a centre crop", src.name)

    outputs = []
    report_extra: list[str] = []
    for platform in settings.platforms:
        pstyle = style.for_platform(platform.key)
        zooms = base_zooms(faces, platform.width, platform.height, pstyle.framing)
        work = work_root / platform.key
        tl = build_timeline(pieces, platform, pstyle, settings.cuts, faces, zooms, vocab,
                            lambda w: apply_fix(w, fixes), takes_dir / "images", work, settings.caption_style)
        if tl.duration > platform.max_seconds:
            log.warning("  %s: %.1fs is over the %ds limit for %s", platform.key, tl.duration,
                        platform.max_seconds, platform.name)
        ass = build_ass(tl.words, platform, settings.caption_style, tl.texts, pstyle,
                        pstyle.captions.keyword_color) if settings.captions else None
        out = out_dir / f"{name}_{platform.key}.mp4"
        shots = sum(len(c.shots) or 1 for c in tl.clips)
        log.info("  rendering %s (%.1fs, %d shots, %d popups) -> %s", platform.name, tl.duration, shots,
                 len(tl.popups), out.name)
        if not report_extra:
            report_extra = _timeline_report(tl, zooms)
            for n in tl.notes:
                log.info("  %s", n)
        render(tl.clips, platform, out, work, ass, settings.font_file, settings.encoder, tl.popups)
        shutil.rmtree(work, ignore_errors=True)
        outputs.append(out)
    shutil.rmtree(work_root, ignore_errors=True)
    if report_extra:
        with (out_dir / "report.md").open("a", encoding="utf-8") as f:
            f.write("\n\n" + "\n".join(report_extra) + "\n")
    return outputs


def _ts(t: float) -> str:
    return f"{int(t // 60)}:{t % 60:04.1f}"


def _timeline_report(tl, zooms: dict[Path, float]) -> list[str]:
    lines = ["## On screen", ""]
    for o in tl.texts:
        label = {"hook": "Title", "list": "List label", "name": "Name card"}[o.kind]
        lines.append(f"- {_ts(o.start)}–{_ts(o.end)} {label}: {o.text}" + (f" / {o.subtitle}" if o.subtitle else ""))
    for p in tl.popups:
        lines.append(f"- {_ts(p.start)}–{_ts(p.end)} Popup: {p.path.stem.split('_', 1)[-1]}")
    lines += [f"- {n}" for n in tl.notes]
    if zooms:
        lines.append("- framing zoom per take: " + ", ".join(f"{s.name} {z:.2f}x" for s, z in zooms.items()))
    lines.append("")
    lines.append("Popup images are in the takes folder's `images/`: replace one with your own image (same name), "
                 "or add the term to `popups.exclude` in style.toml.")
    if tl.credits:
        lines += ["", "## Image credits (paste into the post description)", ""]
        for c in tl.credits:
            who = f" by {c['creator']}" if c.get("creator") else ""
            title = f"\"{c['title']}\"" if c.get("title") else c.get("term", "")
            lines.append(f"- {c.get('term')}: {title}{who}, {c.get('license', '')}, {c.get('source', '')} "
                         f"{c.get('url', '')}".rstrip())
    return lines
