"""Popup images: find one per keyword and turn it into a card that pops up on screen.

Images are saved to ``<takes folder>/images/<term>.png`` so you can review them. Replace a
file with your own image to use that instead; delete it and add the term to
``popups.exclude`` in style.toml to never show it.
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import urllib.parse
import urllib.request
from pathlib import Path

log = logging.getLogger(__name__)

UA = {"User-Agent": "socialseditor/0.1 (video editing tool)"}
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp")


def _get(url: str, timeout: float = 20) -> bytes | None:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
            return r.read()
    except Exception as e:
        log.debug("fetch failed %s: %s", url, e)
        return None


Found = tuple[bytes, dict]  # image bytes, credit info


def _pubchem(query: str, licenses: list[str]) -> Found | None:
    """2D chemical structure for a compound name (U.S. government database, public domain)."""
    q = urllib.parse.quote(query)
    data = _get(f"https://pubchem.ncbi.nlm.nih.gov/rest/pug/compound/name/{q}/PNG?image_size=600x600")
    return (data, {"source": "PubChem", "license": "public domain", "url": "https://pubchem.ncbi.nlm.nih.gov"}) \
        if data else None


def _wikipedia(query: str, licenses: list[str]) -> Found | None:
    """Lead image of the Wikipedia article (Wikimedia Commons; check its licence before posting)."""
    q = urllib.parse.quote(query.replace(" ", "_"))
    data = _get(f"https://en.wikipedia.org/api/rest_v1/page/summary/{q}")
    if not data:
        return None
    try:
        info = json.loads(data)
    except ValueError:
        return None
    src = (info.get("thumbnail") or {}).get("source") or (info.get("originalimage") or {}).get("source")
    if not src or info.get("type") == "disambiguation":
        return None
    # Wikimedia only serves standard thumbnail widths; 960px is one, the default (330px) is the fallback.
    img = _get(re.sub(r"/\d+px-", "/960px-", src)) or _get(src)
    page = (info.get("content_urls") or {}).get("desktop", {}).get("page", "")
    return (img, {"source": "Wikipedia / Wikimedia Commons", "license": "see file page", "url": page}) \
        if img else None


def _openverse(query: str, licenses: list[str]) -> Found | None:
    """Openly licensed photos (Flickr, Wikimedia, museums...) via the Openverse public API."""
    # Photographs only: diagrams and artwork are unreadable at popup size.
    params = {"q": query, "page_size": "20", "mature": "false", "category": "photograph"}
    if licenses:
        params["license"] = ",".join(licenses)
    data = _get("https://api.openverse.org/v1/images/?" + urllib.parse.urlencode(params))
    if not data:
        return None
    try:
        results = json.loads(data).get("results", [])
    except ValueError:
        return None
    want = set(re.findall(r"[a-z0-9]+", query.lower()))
    for r in results:
        w, h = r.get("width") or 0, r.get("height") or 0
        if w and h and (min(w, h) < 300 or not 0.5 <= w / h <= 2.0):
            continue  # too small, or a banner/strip
        # Relevance: every search word must be in the photo's tags or title.
        tags = {t.get("name", "").lower() for t in r.get("tags") or []}
        described = set(re.findall(r"[a-z0-9]+", " ".join([r.get("title") or "", *tags]).lower()))
        if not want <= described:
            continue
        for url in (r.get("url"), r.get("thumbnail")):
            img = _get(url, timeout=30) if url else None
            if img and _is_image(img):
                return img, {
                    "source": f"Openverse ({r.get('source', '')})",
                    "title": r.get("title", ""),
                    "creator": r.get("creator", ""),
                    "license": f"CC {r.get('license', '').upper()} {r.get('license_version', '')}".strip(),
                    "url": r.get("foreign_landing_url", ""),
                }
    return None


SOURCES = {"openverse": _openverse, "pubchem": _pubchem, "wikipedia": _wikipedia}


def slug(term: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", term.lower()).strip("-")


def find_image(term: str, images_dir: Path, sources: list[str], query: str | None = None,
               licenses: list[str] | None = None) -> Path | None:
    """Your own image if present, else a cached download, else download one now."""
    for ext in IMAGE_EXTS:
        p = images_dir / f"{slug(term)}{ext}"
        if p.exists():
            return p
    if (images_dir / f"{slug(term)}.none").exists():  # looked before, nothing found
        return None
    images_dir.mkdir(parents=True, exist_ok=True)
    for name in sources:
        fetch = SOURCES.get(name)
        found = fetch(query or term, licenses or []) if fetch else None
        if found and _is_image(found[0]):
            p = images_dir / f"{slug(term)}.png"
            _to_png(found[0], p)
            (images_dir / f"{slug(term)}.credit.json").write_text(
                json.dumps({"term": term, "query": query or term, **found[1]}, indent=1), encoding="utf-8")
            log.info("  popup image for %r from %s -> %s", term, name, p.name)
            return p
    (images_dir / f"{slug(term)}.none").write_text("no image found; add your own <term>.png to use one\n")
    log.info("  no popup image found for %r", term)
    return None


def credit_for(image: Path) -> dict | None:
    f = image.with_name(image.stem + ".credit.json")
    if not f.exists():
        return None  # your own image
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except ValueError:
        return None


def _is_image(data: bytes) -> bool:
    from PIL import Image

    try:
        Image.open(io.BytesIO(data)).verify()
        return True
    except Exception:
        return False


def _to_png(data: bytes, dest: Path) -> None:
    from PIL import Image

    Image.open(io.BytesIO(data)).convert("RGBA").save(dest)


def _font(size: int, bold: bool = True):
    from PIL import ImageFont

    windir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for name in (["arialbd.ttf", "Arial Bold.ttf"] if bold else ["arial.ttf", "Arial.ttf"]):
        for d in (windir, Path("/Library/Fonts"), Path("/System/Library/Fonts/Supplemental")):
            if (d / name).exists():
                return ImageFont.truetype(str(d / name), size)
    return ImageFont.load_default(size)


def _is_line_drawing(rgb) -> bool:
    """Mostly white, almost colourless, with thin dark strokes (e.g. a chemical structure).
    Product shots on white backgrounds have colour, so they don't count."""
    import numpy as np

    px = np.asarray(rgb.convert("RGB").resize((64, 64)), dtype=np.int16).reshape(-1, 3)
    white = float(np.mean(px.min(axis=1) > 235))
    colourful = float(np.mean(px.max(axis=1) - px.min(axis=1) > 40))
    return white > 0.75 and colourful < 0.03


def make_card(image: Path, label: str, width: int, dest: Path) -> tuple[int, int]:
    """White rounded card: the image on top, the term underneath. Returns (w, h)."""
    from PIL import Image, ImageDraw, ImageFilter

    pad, radius, shadow = int(width * 0.06), int(width * 0.08), 18
    inner = width - 2 * pad
    img = Image.open(image).convert("RGBA")
    # Trim plain white/transparent borders (PubChem images have lots).
    bg = Image.new("RGBA", img.size, (255, 255, 255, 255))
    flat = Image.alpha_composite(bg, img).convert("RGB")
    diff = Image.eval(flat, lambda v: 255 - v).getbbox()
    if diff:
        img = img.crop(diff)
        flat = flat.crop(diff)
    scale = min(inner / img.width, inner / img.height)
    if _is_line_drawing(flat) and scale < 0.9:
        # Structure diagrams have hairline strokes that vanish when shrunk: thicken them first.
        grow = max(3, int(round(1.6 / scale)) | 1)
        img = Image.alpha_composite(Image.new("RGBA", flat.size, (255, 255, 255, 255)),
                                    flat.filter(ImageFilter.MinFilter(grow)).convert("RGBA"))
    img = img.resize((max(1, int(img.width * scale)), max(1, int(img.height * scale))), Image.LANCZOS)

    font = _font(int(width * 0.105))
    text = label.upper()
    tw = font.getbbox(text)[2]
    while tw > inner and font.size > 12:
        font = _font(font.size - 2)
        tw = font.getbbox(text)[2]
    th = font.getbbox("AG")[3]

    card_h = pad + img.height + int(pad * 0.7) + th + pad
    W, H = width + 2 * shadow, card_h + 2 * shadow
    out = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    sh = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle([shadow, shadow + 6, shadow + width, shadow + card_h + 6],
                                         radius, fill=(0, 0, 0, 110))
    out = Image.alpha_composite(out, sh.filter(ImageFilter.GaussianBlur(10)))
    d = ImageDraw.Draw(out)
    d.rounded_rectangle([shadow, shadow, shadow + width, shadow + card_h], radius, fill=(255, 255, 255, 255))
    out.alpha_composite(img, (shadow + (width - img.width) // 2, shadow + pad))
    d.text((shadow + (width - tw) // 2, shadow + pad + img.height + int(pad * 0.7)), text,
           font=font, fill=(20, 24, 33, 255))
    dest.parent.mkdir(parents=True, exist_ok=True)
    out.save(dest)
    return W, H
