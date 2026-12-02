# Style guide

The rules socialseditor follows to make short-form videos engaging. Each rule says what it
does and why. The numbers live in `style.toml` (repo root = your defaults; a `style.toml` in
a takes folder overrides them for one video). Defaults are in
[`src/socialseditor/style.py`](src/socialseditor/style.py).

When something feels off in a finished video, change the rule here and its number or code,
and note why in the changelog at the bottom.

## Hook (the first ~2 seconds decide whether people keep watching)

- **Start on the first word.** No lead-in silence on the first clip. `[pacing] first_lead`
- **Open tight.** The first shot is punched in. `[pacing] punch_first_shot`
- **Title the hook.** The first sentence appears as a title at the top while it's spoken, so
  people scrolling with sound off still get the promise of the video. `[hook] title, size`

## Pacing: something changes on screen every few seconds

- **Punch-ins hide jump cuts.** Shots alternate between normal and tighter framing
  (`[pacing] punch_in`, default 1.15×), so cuts look deliberate, not glitchy.
- **No static shot over 4.5 s.** Long takes get extra framing changes, at commas and sentence
  ends where possible. `[pacing] max_shot`
- **End on the last word.** No tail, so the video loops cleanly into the replay. `[pacing] end_tail`

## Framing

- **Centred, eyes on the top third.** Your face is detected in every take and the crop puts
  your eyes ~33% down the frame, centred. `[framing] eye_line, center_tolerance`
- **Same head size in every shot.** Takes are zoomed so you don't appear to jump closer or
  further between cuts. `[framing] match_face_size, max_zoom`
- 4K source footage makes these crops lossless at 1080×1920.

## Credibility

- **Name card after the hook.** "Name, MD / title" appears once, right when the second
  sentence starts, so viewers know who's talking before the content starts.
  `[branding] name, title, duration`

## Lists ("Here are four ...")

- **Number the items.** When the first sentence announces a count, each item named near the
  start of a later sentence (and in your vocab list) gets a label, "1. RETINOL", shown at the
  top for that item's whole section. It's a progress bar that keeps people watching to the end.
  `[list] enabled, color, box`

## Popups: show what you're talking about, often

- **High density.** A popup roughly every 2.5 s where there's something to show, 1.8 s each,
  up to 14 per video. `[popups] min_gap, duration, max_count`
- **Priority:** list items the moment they're introduced → your vocab terms → everyday things
  you can picture. Each level fills the gaps the one before leaves.
- **What counts as "picturable":** words rated ≥ 4.4/5 for concreteness (Brysbaert et al.
  2014: "sun" 4.8, "phone" 4.9, "efficacy" ~1.6), said at most twice (words you repeat are the
  backdrop, not a moment). Describing words are kept ("fine lines", "dark spots"). Common
  words that are only concrete as nouns ("can", "well") never count.
  `[popups] concepts, concept_min, concept_max_mentions`
- **Where pictures come from.** Vocab terms (products, drugs): an openly licensed *photo*
  from Openverse (product shots), else the PubChem chemical structure, else Wikipedia.
  Everyday concepts: Wikipedia's lead image first (hand-picked to represent the topic), then
  Openverse. Openverse results must be photographs tagged with the search words.
  `[popups] sources, concept_sources`
- **Licences:** only images that allow commercial use (CC0, public domain, CC BY, CC BY-SA)
  by default. `report.md` lists credits to paste into the post description. `[popups] licenses`
- **Better search terms:** `[popups.queries]`, e.g. `adapalene = "differin gel"`.
- **One thing at a time.** Never during the name card.
- **Beside you, at shoulder height,** on whichever side has more room, never covering your eyes.
- **You have the final say.** Images are saved to `images/` in the takes folder: replace a
  file with your own picture (same name), e.g. a photo you took of the product, or list a
  word in `[popups] exclude`.

## Captions

- 1–3 words at a time, current word highlighted yellow, vocab terms in cyan so key words
  stand out. `[captions] keyword_color`
- Placed above each app's bottom UI (description, buttons).

## Safe zones (1080×1920)

```
 0-200     app top bar          -> keep clear
 200-330   title / list label
 ~450-1050 you (eyes at ~640)   -> popups beside you, at shoulder height
 ~1050-1180 name card
 ~1180-1290 captions
 1290-1920 app description + buttons -> keep clear
```

## Changelog

- v1 (2026-12-01): first version: hook title, punch-ins, framing, name card, list labels,
  popups, keyword captions.
- v2 (2026-12-01): popups aren't just molecules: product/object photos first, everyday
  "picturable" words get popups too, density raised (every ~2.5 s, up to 14).
