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
