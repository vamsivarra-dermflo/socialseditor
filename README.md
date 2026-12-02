# socialseditor

Record a video one sentence at a time, as many takes as you like. Drop the takes in a folder
(locally or in Google Drive), and socialseditor gives you tight, captioned, upload-ready MP4s for
TikTok, Instagram Reels and YouTube Shorts.

What it does to a folder of takes:

1. **Transcribes** every take with Whisper (runs locally; uses your NVIDIA GPU if present), with word-level timestamps.
2. **Groups takes by sentence**: either by matching them to your `script.txt`, or by clustering takes that say the same thing.
3. **Picks the best take** of each sentence: completeness, clarity, filler words, stutters/restarts, hesitation; later takes win ties.
4. **Cuts it tight**: trims dead air before/after each sentence (using the actual audio, not just Whisper's timings), jump-cuts pauses longer than 0.4s, and cuts out "um/uh" and false starts ("So the — so the reason is…").
5. **Renders** 1080×1920 H.264/AAC MP4s at 30fps, loudness-normalized to -14 LUFS, with word-by-word burned-in captions positioned clear of each app's buttons.
6. **Applies the style guide** ([STYLE.md](STYLE.md)): centred framing with punch-in zooms, a hook title, your
   name card, numbered list labels, and image popups for key terms. Tune it in `style.toml`.
7. **Explains itself** in `report.md` (which take was used for each sentence and why) and `plan.json` (edit it to override).

## Setup (Windows)

Requires a **python.org** Python 3.10+ (not Anaconda: its bundled C++ runtime crashes the Whisper engine).

```powershell
py -3.10 -m venv .venv            # or: & "C:\Program Files\Python310\python.exe" -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[gpu,dev]"   # drop "gpu," if you have no NVIDIA card
```

ffmpeg comes bundled (via `imageio-ffmpeg`), so there is nothing else to install. The first run downloads the
Whisper model (~1.6 GB for `large-v3-turbo` on GPU, ~0.5 GB for `small.en` on CPU).

## Recording tips

- **One sentence per clip.** Retake it as many times as you want, ideally back-to-back.
- Keep filenames in recording order (phone names like `IMG_1234.MOV` already are).
- Optional but more reliable: add a `script.txt` (one sentence per line) to the folder. Takes are then matched
  to script lines and the video follows the script order. The report lists script lines with no matching take.
  Without a script, sentence order = order you first recorded each sentence.
- Abandoned takes (you stop mid-sentence and restart) are fine: they're detected and skipped in favour of a finished take.
- iPhone HDR footage is converted to standard video automatically, so it won't look washed-out on social apps.

## Edit a local folder

```powershell
.\.venv\Scripts\socialseditor edit "D:\Videos\sleep-tips"
```

Output goes to `D:\Videos\sleep-tips\socialseditor_out\`:

```
sleep-tips_tiktok.mp4
sleep-tips_reels.mp4
sleep-tips_shorts.mp4
report.md      <- which take was used for each sentence, and why
plan.json      <- the edit decisions
```

Point it at a folder of project folders to do them all in one go.

**Don't like a choice?** Edit `plan.json`: change a sentence's `"chosen"` to another file from its `takes`,
reorder sentences, or delete one. Then re-render (transcripts are cached, so this is fast):

```powershell
.\.venv\Scripts\socialseditor edit "D:\Videos\sleep-tips" --plan "D:\Videos\sleep-tips\socialseditor_out\plan.json"
```

Useful options (`socialseditor edit --help` for all):

| Option | Default | |
|---|---|---|
| `--platforms` | `tiktok,reels,shorts` | also `feed` (4:5), `square`, or `all` |
| `--no-captions` | captions on | |
| `--caption-words` | 3 | max words on screen at once |
| `--caption-font` / `--caption-font-file` | Arial Black | |
| `--vocab "word, word"` | | words Whisper should spell exactly (drug names, brands). Or put them in `vocab.txt` in the takes folder |
| `--fix wrong=right` | | correct a word in the captions only (repeatable). Or put `wrong = right` lines in `fixes.txt` in the takes folder |
| `--max-gap` | 0.50 | pauses longer than this (seconds) are jump-cut; `99` keeps all pauses |
| `--lead` / `--tail` | 0.12 / 0.20 | breathing room kept before/after each sentence |
| `--keep-fillers` / `--keep-restarts` | cut | keep "um"s / false starts in |
| `--nvenc` | x264 | encode on the GPU (faster, slightly larger files) |
| `--model` | `large-v3-turbo` (GPU) / `small.en` (CPU) | any faster-whisper model |

## Google Drive

Organise Drive like this: one root folder, one subfolder per video.

```
SocialsEditor/                <- the root folder you point the app at
    sleep-tips/               <- takes + optional script.txt (or a Google Doc named "script")
        IMG_1201.MOV
        IMG_1202.MOV
        exports/              <- created by the app: rendered videos + report.md land here
    morning-routine/
```

### Option A: Drive API sync (works anywhere, uploads results back)

One-time Google Cloud setup (about 5 minutes):

1. Go to <https://console.cloud.google.com/>, create a project (any name).
2. **APIs & Services → Library**: enable **Google Drive API**.
3. **APIs & Services → OAuth consent screen**: choose *External*, fill in the app name and your email, and add your Google account under *Test users*.
   Then click **Publish app** ("In production"; no verification is needed for personal use). Otherwise Google expires your login every 7 days.
4. **APIs & Services → Credentials → Create credentials → OAuth client ID → Desktop app**. Download the JSON.
5. Save it as `%USERPROFILE%\.socialseditor\client_secret.json`, then:

```powershell
.\.venv\Scripts\socialseditor drive-login     # opens a browser once; the token is saved for later runs
```

Then:

```powershell
# process every new/changed project folder once
.\.venv\Scripts\socialseditor sync --folder SocialsEditor

# keep running: check every 2 minutes, render folders that changed
.\.venv\Scripts\socialseditor sync --folder SocialsEditor --watch
```

- A folder is processed once its contents have stopped changing for 3 minutes (`--settle`), so half-uploaded folders are left alone.
- Adding or deleting a take re-renders that project. Unchanged folders are skipped (`--force` to redo).
- Local copies live in `.\workspace\<project>\` (`takes/` and `out/`). `--no-upload` keeps results local only.
- `--folder` accepts a folder name or a folder ID (from its Drive URL).

### Option B: Google Drive for Desktop

If you have [Drive for Desktop](https://www.google.com/drive/download/) installed, your Drive is a normal folder,
so the local command works directly:

```powershell
.\.venv\Scripts\socialseditor edit "G:\My Drive\SocialsEditor" --out "D:\Videos\exports"
```

## Development

```powershell
.\.venv\Scripts\python -m pytest
```

Code map (`src/socialseditor/`):

- `transcribe.py`: Whisper wrapper and per-user transcript cache (`~/.socialseditor/cache`)
- `choose.py`: groups takes into sentences and scores them; builds `plan.json` and `report.md`
- `cuts.py`: decides the exact time ranges to keep from each take
- `captions.py`: word-by-word ASS captions
- `render.py`: the ffmpeg filter graph and encode
- `platforms.py`: output presets
- `drive.py`: Google Drive sync
- `pipeline.py`, `cli.py`: glue
