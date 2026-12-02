"""Group takes into sentences and pick the best take of each.

Every take is assumed to be one attempt at one sentence. Takes are grouped either by
matching them to a script (if provided) or by clustering similar transcripts, then scored.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path

from .textutil import containment, f1, find_restarts, is_filler, is_unfinished, matched, norm_token, tokens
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
    unfinished: bool = False  # speaker trailed off / abandoned the take


def analyze(tr: Transcript) -> Analysis:
    unfinished = is_unfinished(tr.text)
    if not tr.words:  # no word timing: fall back to plain text
        toks = tokens(tr.text)
        return Analysis(toks, toks, tr.text, set(), 0, 0, unfinished)
    content = [(i, norm_token(w.text)) for i, w in enumerate(tr.words)]
    fillers = sum(1 for _, t in content if t and is_filler(t))
    content = [(i, t) for i, t in content if t and not is_filler(t)]
    raw = [t for _, t in content]
    drop_pos, restarts = find_restarts(raw)
    drop = {content[p][0] for p in drop_pos}
    keep = [(i, t) for i, t in content if i not in drop]
    clean_text = " ".join(tr.words[i].text for i, _ in keep)
    return Analysis([t for _, t in keep], raw, clean_text, drop, fillers, restarts, unfinished)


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
    # A later take that re-records only the end of the sentence. The chosen take's matching
    # ending is cut and this plays in its place. Set to null in plan.json to keep the original.
    pickup: str | None = None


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
            Sentence(s["index"], s["reference"], s.get("chosen"), [TakeScore(**t) for t in s.get("takes", [])],
                     s.get("pickup"))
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
        - (35 if an.unfinished else 0)
    )
    notes = []
    if an.unfinished:
        notes.append("trailed off / unfinished")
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


def _attach_abandoned(groups: list[list[str]], order: list[str], an: dict[str, Analysis]) -> list[list[str]]:
    """An abandoned take ("Topical tretinoin is super pre...") is usually followed straight
    away by a retake that may be worded differently. Move such stragglers into the group of
    the take recorded right after them, if that take starts the same way."""
    pos = {n: i for i, n in enumerate(order)}
    group_of = {n: gi for gi, g in enumerate(groups) for n in g}
    for gi, g in enumerate(groups):
        if len(g) != 1 or not an[g[0]].unfinished:
            continue
        n = g[0]
        if pos[n] + 1 >= len(order):
            continue
        nxt = order[pos[n] + 1]
        if nxt not in group_of or group_of[nxt] == gi:
            continue
        a, b = an[n].tokens, an[nxt].tokens
        k = min(2, len(a))
        if k and matched(a[:k], b[:k]) == k or containment(a, b) >= 0.5:
            groups[group_of[nxt]].insert(0, n)
            g.clear()
    return [g for g in groups if g]


def _reference(group: list[str], an: dict[str, Analysis], pos: dict[str, int]) -> str:
    """The take that best represents what the sentence is meant to say.

    With several identical-ish takes, the most typical wording wins. When the wording
    differs, the speaker's later version is usually the revised one, so it wins, unless
    it's a much shorter pickup of just part of the sentence.
    """
    finished = [n for n in group if not an[n].unfinished] or group
    longest = max(len(an[n].tokens) for n in finished)
    full = [n for n in finished if len(an[n].tokens) >= 0.7 * longest]

    def centrality(n: str) -> float:
        return sum(f1(an[n].tokens, an[o].tokens) for o in full if o != n) / max(len(full) - 1, 1)

    best = max(centrality(n) for n in full)
    near = [n for n in full if centrality(n) >= best - 0.05]
    return max(near, key=lambda n: (pos[n], -an[n].restarts))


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
        pos = {n: i for i, n in enumerate(order)}
        for g in _attach_abandoned(_group_without_script(usable, toks), usable, an):
            ref = _reference(g, an, pos)
            groups.append((an[ref].clean_text, toks[ref], g))

    sentences = []
    for ref_text, ref_toks, members in groups:
        if all(an[n].unfinished for n in members):
            # Only abandoned attempts: using one would leave a half-sentence in the video.
            skipped += [{"file": n, "text": transcripts[n].text,
                         "reason": "trailed off, and no finished take of this sentence"} for n in members]
            continue
        k = len(members)
        members_sorted = sorted(members, key=order.index)
        scored = [score_take(n, transcripts[n], an[n], ref_toks, (i / (k - 1)) if k > 1 else 1.0)
                  for i, n in enumerate(members_sorted)]
        scored.sort(key=lambda t: t.score, reverse=True)
        chosen = scored[0].file
        pickup = _find_pickup(chosen, members_sorted, transcripts, an, order)
        if pickup:
            next(t for t in scored if t.file == pickup).notes.append("pickup: replaces the ending of the used take")
        sentences.append(Sentence(len(sentences), ref_text, chosen, scored, pickup))
    return Plan(project, bool(script), sentences, skipped, missing)


def _sentence_chunks(tr: Transcript, skip: set[int]) -> list[list[int]]:
    """Word indices of each sentence inside a take (split at . ? !)."""
    chunks: list[list[int]] = [[]]
    for i, w in enumerate(tr.words):
        if i in skip or is_filler(w.text):
            continue
        chunks[-1].append(i)
        if w.text.rstrip().endswith((".", "?", "!")):
            chunks.append([])
    return [c for c in chunks if c]


def _chunk_tokens(tr: Transcript, chunk: list[int]) -> list[str]:
    return [t for t in (norm_token(tr.words[i].text) for i in chunk) if t]


def overlap_drops(takes: list[tuple[str, Transcript]]) -> list[tuple[set[int], list[str]]]:
    """For takes in final video order: words to cut because the neighbouring take says them too.

    E.g. a take ends "...It's not as potent as other formulations." and the next take is a
    full re-record of that thought: the first take's last sentence is cut, so it isn't said twice.
    """
    an = [analyze(tr) for _, tr in takes]
    out: list[tuple[set[int], list[str]]] = []
    prev_kept: list[str] = []
    for i, (name, tr) in enumerate(takes):
        drop: set[int] = set()
        notes: list[str] = []
        chunks = _sentence_chunks(tr, an[i].drop)
        # Leading sentence already said at the end of the previous take (as kept).
        while i > 0 and len(chunks) > 1:
            ct = _chunk_tokens(tr, chunks[0])
            if len(ct) >= 3 and matched(ct, prev_kept) / len(ct) >= 0.7:
                drop |= set(chunks.pop(0))
                notes.append(f"{name}: cut its first sentence, already said in {takes[i - 1][0]}")
            else:
                break
        # Trailing sentence that the next take re-records.
        while i + 1 < len(takes) and len(chunks) > 1:
            ct = _chunk_tokens(tr, chunks[-1])
            if len(ct) >= 3 and matched(ct, an[i + 1].tokens) / len(ct) >= 0.7:
                drop |= set(chunks.pop())
                notes.append(f"{name}: cut its last sentence, re-recorded in {takes[i + 1][0]}")
            else:
                break
        prev_kept = [t for c in chunks for t in _chunk_tokens(tr, c)]
        out.append((drop, notes))
    return out


def _find_pickup(chosen: str, members: list[str], transcripts: dict[str, Transcript],
                 an: dict[str, Analysis], order: list[str]) -> str | None:
    """A finished take recorded after ``chosen`` that re-does only its last sentence(s)."""
    tr = transcripts[chosen]
    chunks = _sentence_chunks(tr, an[chosen].drop)
    if len(chunks) < 2:
        return None
    tail = _chunk_tokens(tr, chunks[-1])
    for n in sorted(members, key=order.index, reverse=True):  # latest first
        if n == chosen or an[n].unfinished or order.index(n) < order.index(chosen):
            continue
        p = an[n].tokens
        if len(tail) >= 3 and len(p) < 0.7 * len(an[chosen].tokens) and matched(tail, p) / len(tail) >= 0.7:
            return n
    return None


def plan_report(plan: Plan) -> str:
    lines = [f"# Edit plan: {plan.project}", ""]
    lines.append(f"Grouped by: {'script' if plan.script_used else 'similar transcripts'}")
    lines.append("")
    for s in plan.sentences:
        lines.append(f"## {s.index + 1}. {s.reference}")
        lines.append("")
        for t in s.takes:
            mark = "**USING**" if t.file == s.chosen else "**PICKUP**" if t.file == s.pickup else "        "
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
    """Takes in playback order (a sentence's pickup plays right after its main take)."""
    out = []
    for s in plan.sentences:
        if s.chosen:
            out.append(s.chosen)
            if s.pickup:
                out.append(s.pickup)
    return out


def resolve(folder: Path, name: str) -> Path:
    p = folder / name
    if not p.exists():
        raise FileNotFoundError(f"Plan references {name}, which is not in {folder}")
    return p
