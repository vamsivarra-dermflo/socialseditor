"""Tokenizing and fuzzy matching of spoken text."""

from __future__ import annotations

import re
from difflib import SequenceMatcher

FILLERS = {"um", "umm", "uh", "uhh", "uhm", "er", "erm", "ah", "ahh", "hmm", "hm", "mm", "mhm"}

_TOKEN_RE = re.compile(r"[a-z0-9']+")


def norm_token(word: str) -> str:
    return "".join(_TOKEN_RE.findall(word.lower().replace("’", "'"))).strip("'")


def is_filler(word: str) -> bool:
    return norm_token(word) in FILLERS


def tokens(text: str) -> list[str]:
    """Lowercased word tokens, fillers removed."""
    out = []
    for raw in text.split():
        t = norm_token(raw)
        if t and t not in FILLERS:
            out.append(t)
    return out


def matched(a: list[str], b: list[str]) -> int:
    """Number of tokens matched in order between a and b."""
    if not a or not b:
        return 0
    return sum(m.size for m in SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks())


def f1(a: list[str], b: list[str]) -> float:
    if not a or not b:
        return 0.0
    return 2 * matched(a, b) / (len(a) + len(b))


def containment(a: list[str], b: list[str]) -> float:
    """How much of the shorter sequence appears (in order) in the longer one."""
    if not a or not b:
        return 0.0
    return matched(a, b) / min(len(a), len(b))


def find_restarts(toks: list[str], max_span: int = 8, min_ratio: float = 0.6) -> tuple[list[int], int]:
    """Find stutters and false starts that the speaker then re-said.

    "the the cat" -> drops the first "the"; "first put your phone first put your phone away"
    -> drops the first four words. Returns (indices to drop, number of restart events).
    """
    items = list(range(len(toks)))
    dropped: list[int] = []
    events = 0
    changed = True
    while changed:
        changed = False
        seq = [toks[k] for k in items]
        for i in range(len(seq) - 1):
            if seq[i] == seq[i + 1]:
                dropped.append(items[i])
                del items[i]
                changed = True
            else:
                for j in range(i + 2, min(i + 1 + max_span, len(seq) - 1)):
                    if seq[j : j + 2] == seq[i : i + 2]:
                        cand = seq[i:j]
                        if matched(cand, seq[j : j + len(cand) + 2]) / len(cand) >= min_ratio:
                            dropped += items[i:j]
                            del items[i:j]
                            changed = True
                            break
            if changed:
                events += 1
                break
    return sorted(dropped), events


def split_script(text: str) -> list[str]:
    """Split a script into sentences: one per line, and also at sentence-ending punctuation."""
    out: list[str] = []
    for line in text.splitlines():
        line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", line).strip()
        if not line:
            continue
        for sent in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'])", line):
            if tokens(sent):
                out.append(sent.strip())
    return out
