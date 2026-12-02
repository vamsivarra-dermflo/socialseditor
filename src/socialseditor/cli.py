"""Command-line interface."""

from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

from .captions import CaptionStyle
from .cuts import CutSettings
from .media import list_videos
from .pipeline import EditSettings, LazyTranscriber, edit_project, parse_fixes
from .platforms import PLATFORMS, parse_platforms

log = logging.getLogger("socialseditor")


def _add_edit_options(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("editing")
    g.add_argument("--platforms", default=None,
                   help=f"comma list or 'all' (default tiktok,reels,shorts). Options: {', '.join(PLATFORMS)}")
    g.add_argument("--no-captions", action="store_true", help="don't burn in captions")
    g.add_argument("--keep-fillers", action="store_true", help="don't cut out um/uh")
    g.add_argument("--keep-restarts", action="store_true", help="don't cut out stutters / false starts")
    d = CutSettings()
    g.add_argument("--max-gap", type=float, default=d.max_gap,
                   help=f"jump-cut pauses longer than this many seconds (default {d.max_gap}; 99 disables)")
    g.add_argument("--lead", type=float, default=d.lead,
                   help=f"seconds kept before each sentence (default {d.lead})")
    g.add_argument("--tail", type=float, default=d.tail,
                   help=f"seconds kept after each sentence (default {d.tail})")
    g.add_argument("--fix", action="append", default=[], metavar="WRONG=RIGHT",
                   help="correct a word in the captions, e.g. --fix tretinoic=retinoic (repeatable; "
                        "also read from fixes.txt in the takes folder)")
    g.add_argument("--caption-font", default="Arial Black", help="caption font family name")
    g.add_argument("--caption-font-file", type=Path, help="font file for --caption-font")
    g.add_argument("--caption-size", type=int, default=82)
    g.add_argument("--caption-words", type=int, default=3, help="max words on screen at once")
    g.add_argument("--nvenc", action="store_true", help="encode on the NVIDIA GPU (faster)")
    g.add_argument("--style", type=Path, default=Path("style.toml"),
                   help="style guide settings (default: style.toml in the current folder; a style.toml "
                        "in the takes folder overrides it). See STYLE.md")
    g = p.add_argument_group("transcription")
    g.add_argument("--model", help="Whisper model (default large-v3-turbo on GPU, small.en on CPU)")
    g.add_argument("--device", default="auto", choices=["auto", "cuda", "cpu"])
    g.add_argument("--language", default="en", help="spoken language code, or 'auto'")
    g.add_argument("--vocab", default="",
                   help="comma list of words to spell exactly, e.g. drug names (also read from vocab.txt "
                        "in the takes folder)")


def _settings(a: argparse.Namespace) -> EditSettings:
    return EditSettings(
        platforms=parse_platforms(a.platforms),
        captions=not a.no_captions,
        caption_style=CaptionStyle(font=a.caption_font, size=a.caption_size, max_words=a.caption_words),
        font_file=a.caption_font_file,
        cuts=CutSettings(lead=a.lead, tail=a.tail, max_gap=a.max_gap, cut_fillers=not a.keep_fillers,
                         cut_restarts=not a.keep_restarts),
        encoder="nvenc" if a.nvenc else "x264",
        model=a.model,
        device=a.device,
        language=None if a.language == "auto" else a.language,
        vocab=[w.strip() for w in a.vocab.split(",") if w.strip()],
        caption_fixes=parse_fixes(a.fix),
        style_files=[a.style.resolve()],
    )


def cmd_edit(a: argparse.Namespace) -> int:
    settings = _settings(a)
    folder: Path = a.folder.resolve()
    if not folder.is_dir():
        log.error("%s is not a folder", folder)
        return 2
    if list_videos(folder):
        projects = [folder]
    else:  # a folder of project folders
        projects = [d for d in sorted(folder.iterdir()) if d.is_dir() and list_videos(d)]
        if not projects:
            log.error("No videos found in %s or its subfolders", folder)
            return 2
    if a.plan and len(projects) > 1:
        log.error("--plan only works with a single project folder")
        return 2

    transcriber = LazyTranscriber(settings)
    failed = 0
    for proj in projects:
        out_dir = a.out.resolve() if a.out and len(projects) == 1 else \
            (a.out.resolve() / proj.name if a.out else proj / "socialseditor_out")
        try:
            outputs = edit_project(proj, out_dir, settings, transcriber, a.script, a.plan)
            print(f"\n{proj.name}: done")
            for o in outputs:
                print(f"  {o}")
            print(f"  why these takes: {out_dir / 'report.md'}")
        except Exception as e:
            failed += 1
            log.error("%s: %s", proj.name, e, exc_info=a.verbose)
    return 1 if failed else 0


def cmd_drive_login(a: argparse.Namespace) -> int:
    from .drive import app_home, get_service

    svc = get_service(a.client_secret)
    about = svc.about().get(fields="user(emailAddress)").execute()
    print(f"Logged in to Google Drive as {about['user']['emailAddress']}. Token saved in {app_home()}")
    return 0


def cmd_sync(a: argparse.Namespace) -> int:
    from .drive import DriveSync, get_service, run_sync

    settings = _settings(a)
    transcriber = LazyTranscriber(settings)
    sync = DriveSync(get_service(interactive=False), a.folder, a.workspace)
    log.info("Watching Drive folder %r", sync.root["name"])

    def process(name: str, takes: Path, out_dir: Path) -> list[Path]:
        return edit_project(takes, out_dir, settings, transcriber, name=name)

    while True:
        n = run_sync(sync, process, settle_seconds=a.settle, upload=not a.no_upload, force=a.force,
                     only=a.project)
        if not a.watch:
            print(f"Rendered {n} project(s). Local files: {sync.workspace}")
            return 0
        a.force = False
        time.sleep(a.interval)


def cmd_platforms(a: argparse.Namespace) -> int:
    for p in PLATFORMS.values():
        print(f"{p.key:8} {p.name:40} {p.width}x{p.height} @{p.fps}fps  max {p.max_seconds}s")
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="socialseditor",
                                 description="Auto-edit one-sentence takes into social-ready videos.")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("edit", help="edit a local folder of takes (or a folder of project folders)")
    p.add_argument("folder", type=Path)
    p.add_argument("--out", type=Path, help="output folder (default: <folder>/socialseditor_out)")
    p.add_argument("--script", type=Path, help="script file, one sentence per line (default: script.txt in folder)")
    p.add_argument("--plan", type=Path, help="re-render from an edited plan.json")
    _add_edit_options(p)
    p.set_defaults(func=cmd_edit)

    p = sub.add_parser("drive-login", help="log in to Google Drive (one time)")
    p.add_argument("--client-secret", type=Path, help="OAuth client JSON from Google Cloud Console")
    p.set_defaults(func=cmd_drive_login)

    p = sub.add_parser("sync", help="pull project folders from Google Drive, edit them, upload the results")
    p.add_argument("--folder", required=True, help="Drive folder name or id holding one subfolder per video")
    p.add_argument("--workspace", type=Path, default=Path("workspace"), help="local working folder")
    p.add_argument("--project", help="only this project subfolder")
    p.add_argument("--watch", action="store_true", help="keep running and pick up new/changed folders")
    p.add_argument("--interval", type=int, default=120, help="seconds between checks with --watch")
    p.add_argument("--settle", type=int, default=180,
                   help="wait until a folder hasn't changed for this many seconds (uploads finished)")
    p.add_argument("--no-upload", action="store_true", help="don't upload videos back to Drive")
    p.add_argument("--force", action="store_true", help="re-render even if nothing changed")
    _add_edit_options(p)
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("platforms", help="list output presets")
    p.set_defaults(func=cmd_platforms)
    return ap


def _warn_bad_runtime() -> None:
    """Anaconda ships an old msvcp140.dll that makes ctranslate2 (Whisper) crash with an access violation."""
    if sys.platform == "win32" and (Path(sys.base_prefix) / "conda-meta").exists():
        log.warning("This Python is from Anaconda, whose old C++ runtime crashes the Whisper engine on Windows. "
                    "If transcription exits silently, recreate .venv with a python.org Python (see README).")


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    if not a.verbose:  # only our own messages, plus anyone's warnings
        handler.addFilter(lambda r: r.name.startswith("socialseditor") or r.levelno >= logging.WARNING)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO, handlers=[handler])
    _warn_bad_runtime()
    try:
        return a.func(a)
    except KeyboardInterrupt:
        return 130
    except Exception as e:
        log.error("%s", e, exc_info=a.verbose)
        return 1


if __name__ == "__main__":
    sys.exit(main())
