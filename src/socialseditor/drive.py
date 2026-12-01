"""Google Drive sync: each subfolder of a root Drive folder is one video project.

    <root folder>/
        my-first-video/          <- takes (one sentence each) + optional script.txt / "script" Google Doc
            exports/             <- rendered videos are uploaded here
        another-video/
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from .media import VIDEO_EXTS
from .transcribe import app_home

log = logging.getLogger(__name__)

SCOPES = ["https://www.googleapis.com/auth/drive"]
FOLDER = "application/vnd.google-apps.folder"
GDOC = "application/vnd.google-apps.document"
EXPORTS = "exports"
FIELDS = "id,name,mimeType,md5Checksum,size,modifiedTime"


def get_service(client_secret: Path | None = None, interactive: bool = True):
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build

    home = app_home()
    token = home / "token.json"
    secret = client_secret or home / "client_secret.json"
    creds = Credentials.from_authorized_user_file(str(token), SCOPES) if token.exists() else None
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            token.write_text(creds.to_json(), encoding="utf-8")
        except Exception as e:  # revoked or expired refresh token
            log.warning("Could not refresh Google login (%s)", e)
            creds = None
    if not creds or not creds.valid:
        if not interactive:
            raise RuntimeError("Not logged in to Google Drive. Run: socialseditor drive-login")
        if not secret.exists():
            raise FileNotFoundError(
                f"Google OAuth client file not found at {secret}. See README 'Google Drive setup', "
                "or pass --client-secret PATH."
            )
        flow = InstalledAppFlow.from_client_secrets_file(str(secret), SCOPES)
        creds = flow.run_local_server(port=0)
        token.write_text(creds.to_json(), encoding="utf-8")
    return build("drive", "v3", credentials=creds, cache_discovery=False)


def _q(s: str) -> str:
    return s.replace("\\", "\\\\").replace("'", "\\'")


def list_children(svc, folder_id: str, extra_q: str = "") -> list[dict]:
    q = f"'{folder_id}' in parents and trashed = false" + (f" and {extra_q}" if extra_q else "")
    items, page = [], None
    while True:
        resp = svc.files().list(q=q, fields=f"nextPageToken,files({FIELDS})", pageToken=page, pageSize=1000,
                                supportsAllDrives=True, includeItemsFromAllDrives=True).execute()
        items += resp.get("files", [])
        page = resp.get("nextPageToken")
        if not page:
            return items


def find_folder(svc, name_or_id: str) -> dict:
    if re.fullmatch(r"[A-Za-z0-9_-]{20,}", name_or_id):
        try:
            f = svc.files().get(fileId=name_or_id, fields=FIELDS, supportsAllDrives=True).execute()
            if f["mimeType"] == FOLDER:
                return f
        except Exception:
            pass
    resp = svc.files().list(
        q=f"name = '{_q(name_or_id)}' and mimeType = '{FOLDER}' and trashed = false",
        fields=f"files({FIELDS})", supportsAllDrives=True, includeItemsFromAllDrives=True,
    ).execute()
    found = resp.get("files", [])
    if not found:
        raise FileNotFoundError(f"No Google Drive folder named or with id {name_or_id!r}")
    if len(found) > 1:
        log.warning("Several Drive folders are named %r; using the first (pass the folder id to choose).",
                    name_or_id)
    return found[0]


def _safe(name: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "untitled"


def _md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _download(svc, file: dict, dest: Path) -> None:
    from googleapiclient.http import MediaIoBaseDownload

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    if file["mimeType"] == GDOC:
        req = svc.files().export_media(fileId=file["id"], mimeType="text/plain")
    else:
        req = svc.files().get_media(fileId=file["id"], supportsAllDrives=True)
    with io.FileIO(tmp, "wb") as fh:
        dl = MediaIoBaseDownload(fh, req, chunksize=16 << 20)
        done = False
        while not done:
            _, done = dl.next_chunk()
    os.replace(tmp, dest)


def _parse_time(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


class DriveSync:
    def __init__(self, svc, root: str, workspace: Path):
        self.svc = svc
        self.root = find_folder(svc, root)
        self.workspace = workspace.resolve()
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.state_file = self.workspace / "state.json"
        self.state = json.loads(self.state_file.read_text(encoding="utf-8-sig")) if self.state_file.exists() else {}

    def save_state(self) -> None:
        self.state_file.write_text(json.dumps(self.state, indent=2), encoding="utf-8")

    def projects(self) -> list[dict]:
        folders = list_children(self.svc, self.root["id"], f"mimeType = '{FOLDER}'")
        return sorted((f for f in folders if not f["name"].startswith(("_", "."))), key=lambda f: f["name"])

    def project_dir(self, folder: dict) -> Path:
        return self.workspace / _safe(folder["name"])

    def remote_files(self, folder: dict) -> tuple[list[dict], dict | None]:
        """(video takes, script file or None)."""
        videos, script = [], None
        for f in list_children(self.svc, folder["id"]):
            ext = Path(f["name"]).suffix.lower()
            if f["mimeType"].startswith("video/") or ext in VIDEO_EXTS:
                videos.append(f)
            elif Path(f["name"]).stem.lower() == "script" and (f["mimeType"] == GDOC or ext in (".txt", ".md")):
                script = f
        return videos, script

    @staticmethod
    def fingerprint(videos: list[dict], script: dict | None) -> str:
        items = sorted(f"{f['id']}:{f.get('md5Checksum') or f['modifiedTime']}" for f in videos)
        if script:
            items.append(f"script:{script.get('md5Checksum') or script['modifiedTime']}")
        return hashlib.sha1("|".join(items).encode()).hexdigest()

    @staticmethod
    def seconds_since_change(videos: list[dict], script: dict | None) -> float:
        times = [_parse_time(f["modifiedTime"]) for f in videos + ([script] if script else [])]
        if not times:
            return float("inf")
        return (datetime.now(timezone.utc) - max(times)).total_seconds()

    def download(self, folder: dict, videos: list[dict], script: dict | None) -> Path:
        takes = self.project_dir(folder) / "takes"
        takes.mkdir(parents=True, exist_ok=True)
        seen: dict[str, int] = {}
        wanted: set[str] = set()
        for f in videos:
            name = _safe(f["name"])
            if name.lower() in seen:  # duplicate names in the Drive folder
                seen[name.lower()] += 1
                p = Path(name)
                name = f"{p.stem}__{seen[name.lower()]}{p.suffix}"
            else:
                seen[name.lower()] = 0
            wanted.add(name)
            dest = takes / name
            if dest.exists() and f.get("md5Checksum") and dest.stat().st_size == int(f.get("size", -1)) \
                    and _md5(dest) == f["md5Checksum"]:
                continue
            log.info("  downloading %s", f["name"])
            _download(self.svc, f, dest)
        script_dest = takes / "script.txt"
        if script:
            _download(self.svc, script, script_dest)
            wanted.add("script.txt")
        # Takes deleted from Drive should disappear locally too.
        for p in takes.iterdir():
            if p.is_file() and p.name not in wanted and (p.suffix.lower() in VIDEO_EXTS or p.name == "script.txt"):
                p.unlink()
        return takes

    def upload(self, folder: dict, paths: list[Path]) -> None:
        from googleapiclient.http import MediaFileUpload

        exports = list_children(self.svc, folder["id"], f"mimeType = '{FOLDER}' and name = '{EXPORTS}'")
        if exports:
            exports_id = exports[0]["id"]
        else:
            exports_id = self.svc.files().create(
                body={"name": EXPORTS, "mimeType": FOLDER, "parents": [folder["id"]]},
                fields="id", supportsAllDrives=True).execute()["id"]
        existing = {f["name"]: f["id"] for f in list_children(self.svc, exports_id)}
        for p in paths:
            mime = "video/mp4" if p.suffix == ".mp4" else "text/markdown"
            media = MediaFileUpload(str(p), mimetype=mime, resumable=True, chunksize=16 << 20)
            if p.name in existing:
                self.svc.files().update(fileId=existing[p.name], media_body=media,
                                        supportsAllDrives=True).execute()
            else:
                self.svc.files().create(body={"name": p.name, "parents": [exports_id]}, media_body=media,
                                        fields="id", supportsAllDrives=True).execute()
            log.info("  uploaded %s to %s/%s", p.name, folder["name"], EXPORTS)


def run_sync(sync: DriveSync, process, *, settle_seconds: float = 180, upload: bool = True,
             force: bool = False, only: str | None = None) -> int:
    """One pass over all projects. ``process(name, takes_dir, out_dir) -> list[Path]``.

    Returns the number of projects rendered.
    """
    rendered = 0
    for folder in sync.projects():
        name = folder["name"]
        if only and name != only:
            continue
        fp = None
        try:
            videos, script = sync.remote_files(folder)
            if not videos:
                continue
            fp = sync.fingerprint(videos, script)
            st = sync.state.get(folder["id"], {})
            if not force and fp in (st.get("done"), st.get("failed")):
                continue
            age = sync.seconds_since_change(videos, script)
            if age < settle_seconds:
                log.info("%s: changed %.0fs ago, waiting for uploads to finish", name, age)
                continue
            log.info("%s: syncing %d takes", name, len(videos))
            takes = sync.download(folder, videos, script)
            out_dir = sync.project_dir(folder) / "out"
            outputs = process(name, takes, out_dir)
            if upload:
                sync.upload(folder, outputs + [out_dir / "report.md"])
            sync.state[folder["id"]] = {"name": name, "done": fp, "outputs": [str(p) for p in outputs],
                                        "at": time.strftime("%Y-%m-%d %H:%M:%S")}
            rendered += 1
        except Exception as e:
            log.error("%s: failed: %s", name, e, exc_info=log.isEnabledFor(logging.DEBUG))
            sync.state[folder["id"]] = {**sync.state.get(folder["id"], {}), "name": name,
                                        "failed": fp, "error": str(e)[:500]}
        finally:
            sync.save_state()
    return rendered
