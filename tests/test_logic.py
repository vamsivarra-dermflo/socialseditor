from socialseditor.captions import TimedWord, build_ass, chunk_words, CaptionStyle
from socialseditor.choose import analyze, build_plan
from socialseditor.cuts import CutSettings, plan_segments
from socialseditor.platforms import PLATFORMS, parse_platforms
from socialseditor.textutil import find_restarts, split_script, tokens
from socialseditor.transcribe import Transcript, Word


def tr(text: str, start: float = 1.0, gap: float = 0.05, word_len: float = 0.3,
       pauses: dict[int, float] | None = None, prob: float = 0.95) -> Transcript:
    """Fake transcript: words spoken back to back starting at ``start``."""
    words, t = [], start
    for i, w in enumerate(text.split()):
        t += (pauses or {}).get(i, 0.0)
        words.append(Word(round(t, 3), round(t + word_len, 3), w, prob))
        t += word_len + gap
    return Transcript(text, words, "en", round(t + 1.5, 3))


# --- text ---------------------------------------------------------------------------

def test_find_restarts_false_start():
    toks = tokens("First put your phone First put your phone away an hour before bed")
    drop, events = find_restarts(toks)
    assert drop == [0, 1, 2, 3] and events == 1


def test_find_restarts_partial_false_start():
    toks = tokens("So the reason so the real reason is sleep")
    drop, events = find_restarts(toks)
    kept = [t for i, t in enumerate(toks) if i not in drop]
    assert kept == ["so", "the", "real", "reason", "is", "sleep"] and events == 1


def test_find_restarts_stutter_and_clean():
    assert find_restarts(tokens("the the cat sat"))[0] == [0]
    assert find_restarts(tokens("keep your bedroom cool and dark"))[0] == []


def test_split_script_keeps_leading_numbers_in_sentences():
    script = "1. Here are 3 tips.\n- 3 tips is enough. Really!\n\n"
    assert split_script(script) == ["Here are 3 tips.", "3 tips is enough.", "Really!"]


# --- choosing takes -------------------------------------------------------------------

TAKES = {
    "IMG_1.mp4": tr("Here are three, um, tips to get better sleep."),
    "IMG_2.mp4": tr("Here are three tips to get better sleep tonight."),
    "IMG_3.mp4": tr("First, put your phone. First, put your phone away an hour before bed."),
    "IMG_4.mp4": tr("First, put your phone away an hour before bed."),
    "IMG_5.mp4": tr("Second, keep your bedroom cool and dark."),
    "IMG_6.mp4": Transcript("", [], "en", 3.0),
}


def test_groups_and_picks_clean_takes():
    plan = build_plan("p", list(TAKES), TAKES)
    assert [s.chosen for s in plan.sentences] == ["IMG_2.mp4", "IMG_4.mp4", "IMG_5.mp4"]
    assert [len(s.takes) for s in plan.sentences] == [2, 2, 1]
    assert plan.sentences[1].reference.startswith("First, put your phone away")
    assert [s["file"] for s in plan.skipped] == ["IMG_6.mp4"]


def test_restart_take_still_usable_when_only_option():
    takes = {"a.mp4": TAKES["IMG_3.mp4"]}
    plan = build_plan("p", list(takes), takes)
    assert plan.sentences[0].chosen == "a.mp4"
    assert plan.sentences[0].takes[0].completeness == 1.0


def test_script_mode_orders_by_script_and_reports_missing():
    script = ["Here are three tips to get better sleep tonight.",
              "Second, keep your bedroom cool and dark.",
              "First, put your phone away an hour before bed.",
              "Third, no caffeine after noon."]
    plan = build_plan("p", list(TAKES), TAKES, script)
    assert [s.chosen for s in plan.sentences] == ["IMG_2.mp4", "IMG_5.mp4", "IMG_4.mp4"]
    assert plan.missing_script_lines == ["Third, no caffeine after noon."]


def test_later_take_wins_tie():
    takes = {"a.mp4": tr("This is the one."), "b.mp4": tr("This is the one.")}
    assert build_plan("p", list(takes), takes).sentences[0].chosen == "b.mp4"


def test_abandoned_take_joins_its_retake_despite_spelling_variant():
    takes = {
        "a.mov": tr("Topical retinone is super pre..."),
        "b.mov": tr("Topical retinoin is very frequently prescribed, and it is retinoic acid."),
        "c.mov": tr("Topical retinoin is very frequently prescribed, and it is the active molecule."),
    }
    plan = build_plan("p", list(takes), takes)
    assert len(plan.sentences) == 1
    assert plan.sentences[0].chosen != "a.mov"
    assert "trailed off / unfinished" in next(t for t in plan.sentences[0].takes if t.file == "a.mov").notes


def test_finished_take_beats_shorter_abandoned_ones():
    takes = {
        "a.mov": tr("It has great data and efficacy for..."),
        "b.mov": tr("It has great data for..."),
        "c.mov": tr("It has great data for acne and fine lines. However, sunlight inactivates it."),
    }
    plan = build_plan("p", list(takes), takes)
    assert [s.chosen for s in plan.sentences] == ["c.mov"]


def test_later_reworded_take_is_the_reference():
    takes = {
        "a.mov": tr("Topical retinoin is often prescribed, and it is retinoic acid."),
        "b.mov": tr("Topical retinoin is often prescribed, and it is the molecule retinoic acid, which is active."),
    }
    plan = build_plan("p", list(takes), takes)
    assert plan.sentences[0].chosen == "b.mov"


def test_short_pickup_does_not_become_reference():
    takes = {
        "a.mov": tr("The last one is tazarotene. It is very potent. It works for acne and is used for psoriasis."),
        "b.mov": tr("It works well for acne and is used for psoriasis."),
    }
    plan = build_plan("p", list(takes), takes)
    assert plan.sentences[0].chosen == "a.mov"


def test_restart_at_top_of_take_drops_whole_abandoned_opening():
    toks = tokens("Although it can work, it can work well for acne")
    drop, _ = find_restarts(toks)
    assert [t for i, t in enumerate(toks) if i not in drop] == ["it", "can", "work", "well", "for", "acne"]


def test_later_pickup_replaces_ending_of_full_take():
    from socialseditor.choose import chosen_files, overlap_drops

    full = tr("The last one is tazarotene. It is very potent. "
              "It works well for acne, and is used for psoriasis and topical precancers.")
    pick = tr("Although it works, it works well for acne, and is used for psoriasis and precancers.")
    takes = {"a.mov": full, "b.mov": pick}
    plan = build_plan("p", list(takes), takes)
    s = plan.sentences[0]
    assert (s.chosen, s.pickup) == ("a.mov", "b.mov")
    assert chosen_files(plan) == ["a.mov", "b.mov"]
    (drop_a, _), (drop_b, _) = overlap_drops([("a.mov", full), ("b.mov", pick)])
    kept_a = [w.text for i, w in enumerate(full.words) if i not in drop_a]
    assert kept_a[-1] == "potent."


def test_earlier_partial_take_is_not_a_pickup():
    takes = {
        "a.mov": tr("It works well for acne, and is used for psoriasis."),
        "b.mov": tr("The last one is tazarotene. It is very potent. It works well for acne, and is used for psoriasis."),
    }
    assert build_plan("p", list(takes), takes).sentences[0].pickup is None


def test_only_abandoned_takes_are_skipped():
    takes = {"a.mov": tr("Here is the intro."), "b.mov": tr("And another thing that...")}
    plan = build_plan("p", list(takes), takes)
    assert [s.chosen for s in plan.sentences] == ["a.mov"]
    assert [s["file"] for s in plan.skipped] == ["b.mov"]


def test_repeated_line_across_takes_is_cut_once():
    from socialseditor.choose import overlap_drops

    a = tr("The first one is retinol. It is not as potent as other formulations.")
    b = tr("Retinol is not as potent as other retinoids because it must be converted first.")
    (drop_a, notes_a), (drop_b, _) = overlap_drops([("a", a), ("b", b)])
    assert [a.words[i].text for i in sorted(drop_a)] == "It is not as potent as other formulations.".split()
    assert drop_b == set() and notes_a


# --- cuts ---------------------------------------------------------------------------

NO_AUDIO = CutSettings(refine_with_audio=False)


def test_trims_silence_around_sentence():
    t = tr("keep your bedroom cool", start=1.5)
    segs = plan_segments(t, None, NO_AUDIO)
    assert len(segs) == 1
    assert abs(segs[0].start - (1.5 - NO_AUDIO.lead)) < 1e-6
    assert abs(segs[0].end - (t.words[-1].end + NO_AUDIO.tail)) < 1e-6


def test_jump_cuts_long_pause():
    t = tr("keep your bedroom cool and dark", pauses={4: 1.2})
    segs = plan_segments(t, None, NO_AUDIO)
    assert [len(s.words) for s in segs] == [4, 2]
    assert segs[1].start - segs[0].end > 1.0


def test_short_pause_kept():
    t = tr("keep your bedroom cool and dark", pauses={4: 0.2})
    assert len(plan_segments(t, None, NO_AUDIO)) == 1


def test_cuts_filler_and_restart():
    t = tr("First put your phone um First put your phone away")
    an = analyze(t)
    segs = plan_segments(t, None, NO_AUDIO, an.drop)
    kept = [w.text for s in segs for w in s.words]
    assert kept == ["First", "put", "your", "phone", "away"]
    # nothing before the real start survives
    assert segs[0].start >= t.words[4].end - 1e-6


def test_keep_fillers_option():
    t = tr("so um yes")
    segs = plan_segments(t, None, CutSettings(refine_with_audio=False, cut_fillers=False))
    assert [w.text for s in segs for w in s.words] == ["so", "um", "yes"]


def test_energy_refinement_finds_speech_edges():
    import numpy as np

    sr = 16000
    audio = np.zeros(int(4 * sr), dtype=np.float32)
    rng = np.random.default_rng(0)
    audio += rng.normal(0, 0.001, audio.shape).astype(np.float32)  # room noise
    s, e = int(1.0 * sr), int(2.5 * sr)
    audio[s:e] += 0.3 * np.sin(np.arange(e - s) * 2 * np.pi * 200 / sr).astype(np.float32)
    cfg = CutSettings()
    # Whisper's boundaries are a bit off: start too early, end too early...
    t = Transcript("hello there", [Word(0.7, 1.4, "hello", 0.9), Word(1.5, 2.2, "there", 0.9)], "en", 4.0)
    seg = plan_segments(t, audio, cfg)[0]
    assert abs(seg.start - (1.0 - cfg.lead)) < 0.03
    assert abs(seg.end - (2.5 + cfg.tail)) < 0.03
    # ...or start too late, end too late.
    t = Transcript("hello there", [Word(1.2, 1.8, "hello", 0.9), Word(1.9, 2.9, "there", 0.9)], "en", 4.0)
    seg = plan_segments(t, audio, cfg)[0]
    assert abs(seg.start - (1.0 - cfg.lead)) < 0.03
    assert abs(seg.end - (2.5 + cfg.tail)) < 0.03


def test_pause_missed_by_whisper_is_cut_from_audio():
    import numpy as np

    sr = 16000
    audio = np.zeros(int(5 * sr), dtype=np.float32)
    tone = lambda a, b: np.sin(np.arange(int((b - a) * sr)) * 2 * np.pi * 200 / sr).astype(np.float32) * 0.3
    audio[int(1.0 * sr):int(2.0 * sr)] = tone(1.0, 2.0)
    audio[int(2.8 * sr):int(3.5 * sr)] = tone(2.8, 3.5)
    # Whisper stretched the first word over the pause, so its gap looks tiny.
    t = Transcript("first, second", [Word(1.0, 2.7, "first,", 0.9), Word(2.75, 3.5, "second", 0.9)], "en", 5.0)
    segs = plan_segments(t, audio, CutSettings())
    assert [[w.text for w in s.words] for s in segs] == [["first,"], ["second"]]
    assert segs[0].end < 2.2 and segs[1].start > 2.6


# --- captions & platforms -----------------------------------------------------------

def test_caption_chunks_break_at_sentences_and_punctuation():
    words = [TimedWord(w, i * 0.3, i * 0.3 + 0.25, 0 if i < 4 else 1)
             for i, w in enumerate("One two, three four five six seven".split())]
    chunks = [[w.text for w in c] for c in chunk_words(words, CaptionStyle(max_words=3))]
    assert chunks == [["One", "two,"], ["three", "four"], ["five", "six", "seven"]]


def test_caption_fragments_are_rejoined():
    from socialseditor.captions import merge_fragments

    pieces = ["an", "over", "-the", "-counter", "0", ".1%", "form"]
    words = [TimedWord(t, i * 0.2, i * 0.2 + 0.15, 0) for i, t in enumerate(pieces)]
    assert [w.text for w in merge_fragments(words)] == ["an", "over-the-counter", "0.1%", "form"]


def test_vocab_file_and_flag_are_merged(tmp_path):
    from socialseditor.pipeline import load_vocab

    (tmp_path / "vocab.txt").write_text("tretinoin\nadapalene, Tazarotene\n", encoding="utf-8-sig")
    assert load_vocab(tmp_path, ["tazarotene", "retinaldehyde"]) == \
        ["tazarotene", "retinaldehyde", "tretinoin", "adapalene"]


def test_caption_fixes_keep_punctuation_and_case(tmp_path):
    from socialseditor.pipeline import apply_fix, load_fixes

    (tmp_path / "fixes.txt").write_text("tretinoic = retinoic\n", encoding="utf-8")
    fixes = load_fixes(tmp_path, {"tazeroti": "tazarotene"})
    assert apply_fix("tretinoic", fixes) == "retinoic"
    assert apply_fix("Tazeroti.", fixes) == "Tazarotene."
    assert apply_fix("acid,", fixes) == "acid,"


def test_soft_word_endings_are_not_clipped():
    import numpy as np

    sr = 16000
    audio = np.full(int(4 * sr), 1e-5, dtype=np.float32)  # very clean recording
    n = int(1.0 * sr)
    t = np.arange(n) / sr
    audio[sr:2 * sr] += 0.2 * np.sin(2 * np.pi * 200 * t)  # vowel
    tail = int(0.25 * sr)  # trailing "s"/decay ~35 dB quieter than the vowel
    audio[2 * sr:2 * sr + tail] += 0.004 * np.sin(2 * np.pi * 3000 * np.arange(tail) / sr)
    tr_ = Transcript("yes", [Word(1.0, 2.2, "yes", 0.9)], "en", 4.0)
    cfg = CutSettings()
    seg = plan_segments(tr_, audio, cfg)[0]
    assert seg.end >= 2.25 + cfg.tail - 0.03


def test_ass_has_one_event_per_word_and_highlight():
    words = [TimedWord("hey", 0.0, 0.3, 0), TimedWord("there.", 0.35, 0.7, 0)]
    ass = build_ass(words, PLATFORMS["tiktok"])
    events = [l for l in ass.splitlines() if l.startswith("Dialogue:")]
    assert len(events) == 2
    assert "Dialogue: 0,0:00:00.00,0:00:00.35" in events[0]
    assert "THERE" in events[1] and "THERE." not in events[1]
    assert "PlayResY: 1920" in ass


def test_parse_platforms():
    assert [p.key for p in parse_platforms(None)] == ["tiktok", "reels", "shorts"]
    assert len(parse_platforms("all")) == len(PLATFORMS)
