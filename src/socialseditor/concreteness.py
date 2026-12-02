"""How easy a word is to picture, from Brysbaert, Warriner & Kuperman (2014), "Concreteness
ratings for 40 thousand generally known English word lemmas", Behavior Research Methods.

Ratings run from 1 (abstract: "efficacy", "irritation") to 5 (concrete: "sun", "phone").
The dataset is downloaded once from the paper's supplementary materials and cached.
"""

from __future__ import annotations

import functools
import json
import logging
import urllib.request

from .transcribe import app_home

log = logging.getLogger(__name__)

SOURCE = ("https://static-content.springer.com/esm/art%3A10.3758%2Fs13428-013-0403-5/MediaObjects/"
          "13428_2013_403_MOESM1_ESM.xlsx")


@functools.lru_cache(maxsize=1)
def ratings() -> dict[str, float]:
    cache = app_home() / "data" / "concreteness.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    cache.parent.mkdir(parents=True, exist_ok=True)
    xlsx = cache.with_suffix(".xlsx")
    log.info("  downloading word concreteness ratings (one time, 2 MB)")
    req = urllib.request.Request(SOURCE, headers={"User-Agent": "socialseditor"})
    with urllib.request.urlopen(req, timeout=120) as r:
        xlsx.write_bytes(r.read())
    import openpyxl

    wb = openpyxl.load_workbook(xlsx, read_only=True)
    rows = wb.active.iter_rows(values_only=True)
    next(rows)  # header: Word, Bigram, Conc.M, ...
    data = {}
    for row in rows:
        word, bigram, conc = row[0], row[1], row[2]
        if word and conc is not None and not bigram:
            data[str(word).lower()] = round(float(conc), 2)
    wb.close()
    cache.write_text(json.dumps(data), encoding="utf-8")
    xlsx.unlink(missing_ok=True)
    return data


def lemma_candidates(word: str) -> list[str]:
    w = word.lower()
    out = [w]
    if w.endswith("ies") and len(w) > 4:
        out.append(w[:-3] + "y")
    if w.endswith("es") and len(w) > 3:
        out.append(w[:-2])
    if w.endswith("s") and len(w) > 3:
        out.append(w[:-1])
    return out


def concreteness(word: str) -> float | None:
    r = ratings()
    for cand in lemma_candidates(word):
        if cand in r:
            return r[cand]
    return None
