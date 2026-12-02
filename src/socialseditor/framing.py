"""Find the speaker's face and compute crops that frame it consistently.

All face measurements are fractions of the source video's displayed frame (after the
phone's rotation flag is applied), so they don't depend on resolution.
"""

from __future__ import annotations

import json
import logging
import statistics
import subprocess
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from .media import ffmpeg_exe
from .style import Framing
from .transcribe import app_home, file_fingerprint

log = logging.getLogger(__name__)

YUNET_URL = ("https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/"
             "face_detection_yunet_2023mar.onnx")
SAMPLE_WIDTH = 540


@dataclass
class Face:
    """Median face position in a take, as fractions of the displayed frame."""

    src_w: int  # displayed source size in pixels
    src_h: int
    x: float  # face box left/top/width/height
    y: float
    w: float
    h: float
    eye_x: float
    eye_y: float


@dataclass
class Crop:
    x: int
    y: int
    w: int
    h: int
    zoom: float


def _model_path() -> Path:
    p = app_home() / "models" / "face_detection_yunet_2023mar.onnx"
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        log.info("  downloading face detection model (one time, 230 KB)")
        req = urllib.request.Request(YUNET_URL, headers={"User-Agent": "socialseditor"})
        with urllib.request.urlopen(req, timeout=60) as r:
            p.write_bytes(r.read())
    return p


def _grab_frame(path: Path, t: float) -> np.ndarray | None:
    import cv2

    png = subprocess.run(
        [ffmpeg_exe(), "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(path), "-frames:v", "1",
         "-vf", f"scale={SAMPLE_WIDTH}:-2", "-f", "image2pipe", "-c:v", "png", "-"],
        capture_output=True).stdout
    if not png:
        return None
    return cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)


def _display_size(path: Path, sample: np.ndarray) -> tuple[int, int]:
    """Full-resolution displayed size: coded size, swapped if the phone rotated it."""
    import av

    with av.open(str(path)) as c:
        cc = c.streams.video[0].codec_context
        w, h = cc.width, cc.height
    sh, sw = sample.shape[:2]
    if (sw < sh) != (w < h):
        w, h = h, w
    return w, h


def detect_face(path: Path, times: list[float]) -> Face | None:
    """Median face over frames sampled at ``times`` (seconds). Cached per file."""
    cache = app_home() / "cache" / "faces" / f"{file_fingerprint(path)}.json"
    if cache.exists():
        d = json.loads(cache.read_text(encoding="utf-8"))
        return Face(**d) if d else None

    import cv2

    det = None
    found, size = [], None
    for t in times:
        img = _grab_frame(path, t)
        if img is None:
            continue
        h, w = img.shape[:2]
        if size is None:
            size = _display_size(path, img)
        if det is None:
            try:
                cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)
            except AttributeError:
                pass
            det = cv2.FaceDetectorYN.create(str(_model_path()), "", (w, h), 0.7)
        det.setInputSize((w, h))
        _, faces = det.detect(img)
        if faces is None or not len(faces):
            continue
        f = max(faces, key=lambda r: r[2] * r[3])  # the biggest face is the speaker
        found.append((f[0] / w, f[1] / h, f[2] / w, f[3] / h, (f[4] + f[6]) / 2 / w, (f[5] + f[7]) / 2 / h))
    face = None
    if found and size:
        med = [statistics.median(v[i] for v in found) for i in range(6)]
        face = Face(size[0], size[1], *[round(float(m), 4) for m in med])
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(asdict(face) if face else None), encoding="utf-8")
    return face


def crop_for(face: Face, out_w: int, out_h: int, zoom: float, eye_line: float) -> Crop:
    """Crop (in source pixels) at ``zoom`` that puts the face centred with eyes on ``eye_line``."""
    sw, sh = face.src_w, face.src_h
    aspect = out_w / out_h
    if sw / sh > aspect:
        fit_w, fit_h = sh * aspect, sh
    else:
        fit_w, fit_h = sw, sw / aspect
    cw, ch = fit_w / zoom, fit_h / zoom
    cx = (face.x + face.w / 2) * sw
    x = min(max(cx - cw / 2, 0), sw - cw)
    y = min(max(face.eye_y * sh - eye_line * ch, 0), sh - ch)
    even = lambda v: int(v) // 2 * 2
    return Crop(even(x), even(y), even(cw), even(ch), zoom)


def face_in_output(face: Face, crop: Crop, out_w: int, out_h: int) -> tuple[float, float, float, float, float]:
    """(left, top, right, bottom, eye_y) of the face in output pixels for this crop."""
    s = out_w / crop.w
    left = (face.x * face.src_w - crop.x) * s
    top = (face.y * face.src_h - crop.y) * s
    right = ((face.x + face.w) * face.src_w - crop.x) * s
    bottom = ((face.y + face.h) * face.src_h - crop.y) * s
    eye = (face.eye_y * face.src_h - crop.y) * s
    return left, top, right, bottom, eye


def centering_zoom(face: Face, out_w: int, out_h: int, cfg: Framing) -> float:
    """Smallest zoom at which the face sits centred (within tolerance) on the eye line."""
    z = 1.0
    while z < cfg.max_zoom:
        c = crop_for(face, out_w, out_h, z, cfg.eye_line)
        left, _, right, _, eye = face_in_output(face, c, out_w, out_h)
        off_x = abs((left + right) / 2 / out_w - 0.5)
        off_y = abs(eye / out_h - cfg.eye_line)
        if off_x <= cfg.center_tolerance and off_y <= cfg.center_tolerance:
            return round(z, 3)
        z += 0.02
    return cfg.max_zoom


def base_zooms(faces: dict[str, Face], out_w: int, out_h: int, cfg: Framing) -> dict[str, float]:
    """Per-take zoom: everyone zoomed enough to be centred, and (optionally) the same head size."""
    if not faces:
        return {}
    need = {n: centering_zoom(f, out_w, out_h, cfg) for n, f in faces.items()}
    common = max(need.values())
    if not cfg.match_face_size:
        return {n: common for n in faces}
    ref = statistics.median(f.w for f in faces.values())
    return {n: round(min(max(common * ref / f.w, need[n]), cfg.max_zoom), 3) for n, f in faces.items()}
