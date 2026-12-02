from pathlib import Path

from socialseditor.captions import TimedWord, build_ass
from socialseditor.cuts import CutSettings, Segment
from socialseditor.framing import Face, base_zooms, crop_for, face_in_output
from socialseditor.layout import _list_items, _split_points, build_timeline, find_mentions
from socialseditor.platforms import PLATFORMS
from socialseditor.style import Style, load_style
from socialseditor.transcribe import Word

TIKTOK = PLATFORMS["tiktok"]


def words_from(sentences: list[str], gap: float = 0.3) -> list[TimedWord]:
    out, t = [], 0.0
    for si, s in enumerate(sentences):
        for w in s.split():
            out.append(TimedWord(w, t, t + 0.25, si))
            t += 0.3
        t += gap
    return out


# --- style files ------------------------------------------------------------------------

def test_style_files_layer(tmp_path):
    a = tmp_path / "a.toml"
    a.write_text('[branding]\nname = "Dr A"\n[pacing]\npunch_in = 1.2\n', encoding="utf-8")
    b = tmp_path / "b.toml"
    b.write_text("[pacing]\npunch_in = 1.1\n", encoding="utf-8")
    s = load_style(a, b, tmp_path / "missing.toml")
    assert s.branding.name == "Dr A" and s.pacing.punch_in == 1.1
    assert s.popups.min_gap == Style().popups.min_gap


def test_platform_overrides_layer_on_builtin_defaults(tmp_path):
    f = tmp_path / "s.toml"
    f.write_text("[platform.tiktok.list]\ncolor = \"FF0000\"\n[hook]\nsize = 60\n", encoding="utf-8")
    s = load_style(f)
    tt = s.for_platform("tiktok")
    assert tt.list.color == "FF0000"  # your override
    assert tt.list.margin_top == 360  # built-in TikTok default kept
    assert tt.hook.size == 60  # base setting applies everywhere
    assert s.for_platform("reels").list.color == Style().list.color
    assert s.for_platform("square").list.margin_top == Style().list.margin_top


def test_popups_keep_clear_of_frame_edges():
    from socialseditor.layout import Timeline, _popup_box
    from socialseditor.captions import CaptionStyle
    from socialseditor.render import Clip, Shot

    style = Style().for_platform("tiktok")
    face = Face(2160, 3840, 0.35, 0.23, 0.30, 0.24, 0.5, 0.32)
    crop = crop_for(face, 1080, 1920, 1.25, style.framing.eye_line)
    tl = Timeline([Clip(Path("a"), 0, 5, [Shot(0, 5, crop)])], [])
    x, y, width, _ = _popup_box(tl, 1, 3, TIKTOK, style, {Path("a"): face}, CaptionStyle())
    shadow = 18
    left, right = x + shadow, x + shadow + width
    assert left >= style.popups.side_margin - 1
    assert TIKTOK.width - right >= style.popups.side_margin - 1
    if right > TIKTOK.width / 2:  # right side: also clears TikTok's buttons
        assert TIKTOK.width - right >= style.popups.side_margin + style.popups.right_extra - 1


# --- keywords & lists -------------------------------------------------------------------

def test_keyword_matching_is_strict_but_allows_slips():
    words = words_from(["then retinoic acid", "topical tretinone is great"])
    assert find_mentions(words, "tretinoin") == [4]  # not "retinoic"
    assert find_mentions(words, "retinoic acid") == [1]


def test_list_items_found_at_sentence_starts():
    words = words_from([
        "Here are four topical retinoids you should know about.",
        "The first one is retinol.",
        "Retinol becomes retinaldehyde and then retinoic acid.",
        "Topical tretinoin is often prescribed.",
        "Adapalene comes in two strengths.",
        "The last one I'll mention is topical tazarotene.",
    ])
    vocab = ["retinol", "retinaldehyde", "retinoic acid", "tretinoin", "adapalene", "tazarotene", "retinoids"]
    items = _list_items(words, vocab, 0, 4)
    assert [t for t, _ in items] == ["retinol", "tretinoin", "adapalene", "tazarotene"]


def test_concept_popups_pick_picturable_words(monkeypatch):
    import socialseditor.concreteness as conc
    from socialseditor.layout import _concept_mentions

    fake = {"sunlight": 4.45, "can": 4.55, "efficacy": 1.6, "acne": 4.89, "line": 4.5, "phone": 4.86}
    monkeypatch.setattr(conc, "ratings", lambda: fake)
    words = words_from([
        "Here are two tips.",
        "It can be inactivated by sunlight and helps acne.",
        "It treats fine lines with great efficacy.",
        "Put your phone away. Your phone. Your phone again.",
    ])
    found = [t for _, t in _concept_mentions(words, ["retinol"], 0, Style().popups)]
    assert "sunlight" in found and "acne" in found and "fine lines" in found
    assert "can" not in found  # a verb here, not a container
    assert "efficacy" not in found  # abstract
    assert "phone" not in found  # said 3 times: the backdrop, not a moment


def test_style_exclude_blocks_concepts(monkeypatch):
    import socialseditor.concreteness as conc
    from socialseditor.layout import _concept_mentions

    monkeypatch.setattr(conc, "ratings", lambda: {"acne": 4.89})
    cfg = Style().popups
    cfg.exclude = ["acne"]
    words = words_from(["Intro here.", "This helps acne."])
    assert _concept_mentions(words, [], 0, cfg) == []


def test_line_drawing_detection_spares_product_photos():
    from PIL import Image, ImageDraw
    from socialseditor.popups import _is_line_drawing

    drawing = Image.new("RGB", (200, 200), "white")
    ImageDraw.Draw(drawing).line([(20, 20), (180, 180)], fill="black", width=2)
    product = Image.new("RGB", (200, 200), "white")
    ImageDraw.Draw(product).rectangle([60, 30, 140, 190], fill=(30, 80, 200))
    assert _is_line_drawing(drawing)
    assert not _is_line_drawing(product)


# --- shots ------------------------------------------------------------------------------

def test_long_take_split_at_punctuation():
    ws = []
    t = 0.0
    for w in "one two three four five, six seven eight nine ten eleven. twelve thirteen fourteen".split():
        ws.append(Word(t, t + 0.4, w, 0.9))
        t += 0.5
    seg = Segment(0.0, t, ws)
    pts = _split_points(seg, t, 4.5)
    assert pts and all(0 < p < t for p in pts)
    assert any(abs(p - 2.45) < 0.06 for p in pts)  # right after "five,"


# --- framing ----------------------------------------------------------------------------

FACE = Face(2160, 3840, x=0.21, y=0.23, w=0.30, h=0.24, eye_x=0.33, eye_y=0.32)


def test_crop_centres_face_when_zoomed():
    z = base_zooms({Path("a"): FACE}, 1080, 1920, Style().framing)[Path("a")]
    assert 1.0 < z <= Style().framing.max_zoom
    c = crop_for(FACE, 1080, 1920, z, 0.33)
    left, _, right, _, eye = face_in_output(FACE, c, 1080, 1920)
    assert abs((left + right) / 2 / 1080 - 0.5) <= 0.061
    assert abs(eye / 1920 - 0.33) <= 0.061
    assert c.w * 1920 == c.h * 1080 or abs(c.w / c.h - 1080 / 1920) < 0.01


def test_matching_head_size_zooms_the_farther_take():
    near = Face(2160, 3840, 0.35, 0.23, 0.32, 0.24, 0.5, 0.32)
    far = Face(2160, 3840, 0.36, 0.23, 0.28, 0.21, 0.5, 0.32)
    z = base_zooms({Path("near"): near, Path("far"): far}, 1080, 1920, Style().framing)
    assert z[Path("far")] > z[Path("near")]


# --- whole timeline -------------------------------------------------------------------

def _pieces(sentences: list[str]):
    pieces, t = [], 0.0
    for si, s in enumerate(sentences):
        ws = []
        for w in s.split():
            ws.append(Word(t, t + 0.25, w, 0.9))
            t += 0.3
        pieces.append((si, Path(f"take{si}.mov"), [Segment(ws[0].start - 0.1, ws[-1].end + 0.1, ws)]))
        t += 1.0
    return pieces


def test_timeline_places_title_name_card_and_labels(tmp_path):
    style = Style()
    style.branding.name, style.branding.title = "Jane Doe, MD", "Dermatologist"
    style.popups.enabled = False
    sentences = ["Here are two things to know.", "The first one is retinol.", "Adapalene is the other."]
    tl = build_timeline(_pieces(sentences), TIKTOK, style, CutSettings(), {}, {}, ["retinol", "adapalene"],
                        lambda w: w, None, tmp_path, __import__("socialseditor.captions").captions.CaptionStyle())
    kinds = [(o.kind, o.text) for o in tl.texts]
    assert kinds[0][0] == "hook"
    assert ("name", "Jane Doe, MD") in kinds
    assert ("list", "1. retinol") in kinds and ("list", "2. adapalene") in kinds
    hook = tl.texts[0]
    name = next(o for o in tl.texts if o.kind == "name")
    assert name.start >= hook.end - 1e-6  # name card comes after the hook
    # Shots alternate tight / normal, starting tight.
    zooms = [s.crop for c in tl.clips for s in c.shots]
    assert all(z is None for z in zooms)  # no faces given -> centre crop
    ass = build_ass(tl.words, TIKTOK, texts=tl.texts, guide=style, keyword_color="6FE3FF")
    assert "Style: List" in ass and "1. RETINOL" in ass and "Jane Doe, MD" in ass
