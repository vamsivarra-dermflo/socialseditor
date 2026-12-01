"""Group takes into sentences and pick the best take of each.

Every take is assumed to be one attempt at one sentence. Takes are grouped either by
matching them to a script (if provided) or by clustering similar transcripts, then scored.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path

from .textutil import containment, f1, find_restarts, is_filler, matched, norm_token, tokens
from .transcribe import Transcript

JOIN_F1 = 0.6  # transcripts this similar are takes of the same sentence
JOIN_CONTAINMENT = 0.8  # ...or a fragment (false start) of it
SCRIPT_MIN_F1 = 0.5


@dataclass
class Analysis:
    """A take's words with fillers and re-said false starts identified."""

    tokens: list[str]  # clean tokens: no fillers, no false starts
    raw_tokens: list[str]  # no fillers, but false starts kept
    clean_text: str
    drop: set[int]  # indices into Transcript.words to cut (false starts)
    fillers: int
    restarts: int


def analyze(tr: Transcript) -> Analysis:
    if not tr.words:  # no word timing: fall back to plain text
        toks = tokens(tr.text)
        return Analysis(toks, toks, tr.text, set(), 0, 0)
    content = [(i, norm_token(w.text)) for i, w in enumerate(tr.words)]
    fillers = sum(1 for _, t in content if t and is_filler(t))
    content = [(i, t) for i, t in content if t and not is_filler(t)]
    raw = [t for _, t in content]
    drop_pos, restarts = find_restarts(raw)
    drop = {content[p][0] for p in drop_pos}
    keep = [(i, t) for i, t in content if i not in drop]
    clean_text = " ".join(tr.words[i].text for i, _ in keep)
    return Analysis([t for _, t in keep], raw, clean_text, drop, fillers, restarts)


@dataclass
class TakeScore:
    file: str
    text: str
    score: float
    completeness: float
    precision: float
    confidence: float
    fillers: int
    repeats: int
    long_pauses: float
    notes: list[str] = field(default_factory=list)


@dataclass
class Sentence:
    index: int
    reference: str
    chosen: str | None
    takes: list[TakeScore]


@dataclass
class Plan:
    project: str
    script_used: bool
    sentences: list[Sentence]
    skipped: list[dict]
    missing_script_lines: list[str] = field(default_factory=list)

    def to_json(self) -> dict:
        return {"version": 1, **asdict(self)}

    @classmethod
    def from_json(cls, d: dict) -> "Plan":
        sentences = [
            Sentence(s["index"], s["reference"], s.get("chosen"), [TakeScore(**t) for t in s.get("takes", [])])
            for s in d["sentences"]
        ]
        return cls(d["project"], d.get("script_used", False), sentences, d.get("skipped", []),
                   d.get("missing_script_lines", []))


def _long_pauses(tr: Transcript, threshold: float = 0.6) -> float:
    total = 0.0
    words = tr.words
    for a, b in zip(words, words[1:]):
        gap = b.start - a.end
        if gap > threshold:
            total += gap - threshold
    return total


def score_take(file: str, tr: Transcript, an: Analysis, reference: list[str], recency: float) -> TakeScore:
    m = matched(an.tokens, reference)
    completeness = m / len(reference) if reference else 0.0
    precision = m / len(an.tokens) if an.tokens else 0.0
    content_words = [w for i, w in enumerate(tr.words) if not is_filler(w.text) and i not in an.drop]
    confidence = sum(w.prob for w in content_words) / len(content_words) if content_words else 0.0
    pauses = _long_pauses(tr)

    # Fillers and restarts get cut out, so they cost less than missing words — but each
    # one adds a jump-cut mid-sentence, and they signal a less confident delivery.
    score = (
        100 * (0.55 * completeness + 0.15 * precision + 0.20 * confidence + 0.10)
        - 4 * an.fillers
        - 5 * an.restarts
        - 2 * min(pauses, 3.0)
        + 2 * recency
    )
    notes = []
    if completeness < 0.9:
        notes.append(f"incomplete ({completeness:.0%} of sentence)")
    if precision < 0.85:
        notes.append("extra/ad-libbed words")
    if an.fillers:
        notes.append(f"{an.fillers} filler word{'s' * (an.fillers > 1)} (cut out)")
    if an.restarts:
        notes.append(f"{an.restarts} stutter/restart{'s' * (an.restarts > 1)} (cut out)")
    if pauses > 0.5:
        notes.append(f"hesitation ({pauses:.1f}s of long pauses)")
    if confidence < 0.75:
        notes.append("unclear audio")
    return TakeScore(file, tr.text, round(score, 2), round(completeness, 3), round(precision, 3),
                     round(confidence, 3), an.fillers, an.restarts, round(pauses, 2), notes)


def _group_without_script(order: list[str], toks: dict[str, list[str]]) -> list[list[str]]:
    groups: list[list[str]] = []
    for name in order:
        best, best_sim = None, 0.0
        for gi, g in enumerate(groups):
            sim = 0.0
            for member in g:
                a, b = toks[name], toks[member]
                s = f1(a, b)
                if s < JOIN_F1 and min(len(a), len(b)) >= 2 and containment(a, b) >= JOIN_CONTAINMENT:
                    s = JOIN_F1
                sim = max(sim, s)
            if gi == len(groups) - 1:
                sim += 0.05  # retakes are usually back-to-back
            if sim >= JOIN_F1 and sim >= best_sim:
                best, best_sim = gi, sim
        if best is None:
            groups.append([name])
        else:
            groups[best].append(name)
    return groups


def _reference(group: list[str], an: dict[str, Analysis]) -> str:
    """The take that best represents what the sentence is meant to say."""

    def centrality(n: str) -> tuple:
        sim = sum(f1(an[n].tokens, an[o].tokens) for o in group if o != n)
        return (round(sim, 6), -an[n].restarts - an[n].fillers, len(an[n].tokens))

    return max(group, key=centrality)


def build_plan(project: str, order: list[str], transcripts: dict[str, Transcript],
               script: list[str] | None = None) -> Plan:
    """``order`` is the take filenames in recording order."""
    an = {n: analyze(transcripts[n]) for n in order}
    toks = {n: an[n].tokens for n in order}
    skipped: list[dict] = []
    usable = []
    for n in order:
        if not toks[n]:
            skipped.append({"file": n, "text": transcripts[n].text, "reason": "no speech detected"})
        else:
            usable.append(n)

    missing: list[str] = []
    if script:
        script_toks = [tokens(s) for s in script]
        buckets: list[list[str]] = [[] for _ in script]
        for n in usable:
            sims = [max(f1(toks[n], st), containment(toks[n], st) * 0.9 if len(toks[n]) >= 3 else 0)
                    for st in script_toks]
            i = max(range(len(sims)), key=sims.__getitem__)
            if sims[i] >= SCRIPT_MIN_F1:
                buckets[i].append(n)
            else:
                skipped.append({"file": n, "text": transcripts[n].text, "reason": "does not match any script line"})
        groups = [(script[i], script_toks[i], b) for i, b in enumerate(buckets) if b]
        missing = [script[i] for i, b in enumerate(buckets) if not b]
    else:
        groups = []
        for g in _group_without_script(usable, toks):
            ref = _reference(g, an)
            groups.append((an[ref].clean_text, toks[ref], g))

    sentences = []
    for idx, (ref_text, ref_toks, members) in enumerate(groups):
        k = len(members)
        scored = [score_take(n, transcripts[n], an[n], ref_toks, (i / (k - 1)) if k > 1 else 1.0)
                  for i, n in enumerate(members)]
        scored.sort(key=lambda t: t.score, reverse=True)
        sentences.append(Sentence(idx, ref_text, scored[0].file, scored))
    return Plan(project, bool(script), sentences, skipped, missing)


def plan_report(plan: Plan) -> str:
    lines = [f"# Edit plan: {plan.project}", ""]
    lines.append(f"Grouped by: {'script' if plan.script_used else 'similar transcripts'}")
    lines.append("")
    for s in plan.sentences:
        lines.append(f"## {s.index + 1}. {s.reference}")
        lines.append("")
        for t in s.takes:
            mark = "**USING**" if t.file == s.chosen else "        "
            why = "; ".join(t.notes) or "clean"
            lines.append(f"- {mark} `{t.file}` score {t.score:.1f} - {why}")
            lines.append(f"  > {t.text}")
        lines.append("")
    if plan.missing_script_lines:
        lines.append("## Script lines with no matching take")
        lines += [f"- {m}" for m in plan.missing_script_lines]
        lines.append("")
    if plan.skipped:
        lines.append("## Skipped takes")
        lines += [f"- `{s['file']}`: {s['reason']} ({s['text']!r})" for s in plan.skipped]
        lines.append("")
    lines.append("To override: edit `plan.json` (change `chosen`, reorder or delete sentences), "
                 "then re-run with `--plan plan.json`.")
    return "\n".join(lines)


def chosen_files(plan: Plan) -> list[str]:
    return [s.chosen for s in plan.sentences if s.chosen]


def resolve(folder: Path, name: str) -> Path:
    p = folder / name
    if not p.exists():
        raise FileNotFoundError(f"Plan references {name}, which is not in {folder}")
    return p
