"""Speech-to-text with word timestamps (faster-whisper), cached per file."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

# Whisper drops "um"/"uh" unless the prompt shows them; we want them so we can score and cut them.
DISFLUENT_PROMPT = "Umm, so, uh, I mean, like, hmm... Okay. Uh, here's the, the thing."
CACHE_VERSION = 1


@dataclass
class Word:
    start: float
    end: float
    text: str
    prob: float


@dataclass
class Transcript:
    text: str
    words: list[Word] = field(default_factory=list)
    language: str = ""
    duration: float = 0.0

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict) -> "Transcript":
        return cls(
            text=d["text"],
            words=[Word(**w) for w in d["words"]],
            language=d.get("language", ""),
            duration=d.get("duration", 0.0),
        )


def file_fingerprint(path: Path) -> str:
    """Cheap content hash: size + first and last MiB."""
    size = path.stat().st_size
    h = hashlib.sha1(str(size).encode())
    with path.open("rb") as f:
        h.update(f.read(1 << 20))
        if size > 2 << 20:
            f.seek(-(1 << 20), os.SEEK_END)
            h.update(f.read(1 << 20))
    return h.hexdigest()[:16]


def _add_nvidia_dll_dirs() -> None:
    """Make pip-installed cuBLAS/cuDNN DLLs findable by ctranslate2 on Windows."""
    if os.name != "nt":
        return
    try:
        import nvidia  # type: ignore
    except ImportError:
        return
    for base in getattr(nvidia, "__path__", []):
        for bin_dir in Path(base).glob("*/bin"):
            os.add_dll_directory(str(bin_dir))
            os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")


class Transcriber:
    def __init__(
        self,
        model: str | None = None,
        device: str = "auto",
        compute_type: str | None = None,
        language: str | None = "en",
    ):
        self.language = language
        self._requested_model = model
        if device == "auto":
            device = "cuda" if self._cuda_available() else "cpu"
        self._load(device, compute_type)

    @staticmethod
    def _cuda_available() -> bool:
        try:
            import ctranslate2

            return ctranslate2.get_cuda_device_count() > 0
        except Exception:
            return False

    def _load(self, device: str, compute_type: str | None) -> None:
        from faster_whisper import WhisperModel

        if device == "cuda":
            _add_nvidia_dll_dirs()
        self.device = device
        self.model_name = self._requested_model or ("large-v3-turbo" if device == "cuda" else "small.en")
        if self.language not in (None, "en") and self.model_name.endswith(".en"):
            self.model_name = self.model_name[:-3]
        compute_type = compute_type or ("float16" if device == "cuda" else "int8")
        log.info("Loading Whisper model %s on %s (%s)", self.model_name, device, compute_type)
        self.model = WhisperModel(self.model_name, device=device, compute_type=compute_type)

    def transcribe(self, path: Path, vocab: list[str] | tuple = ()) -> Transcript:
        try:
            return self._transcribe(path, vocab)
        except RuntimeError as e:
            msg = str(e).lower()
            if self.device == "cuda" and any(k in msg for k in ("cublas", "cudnn", "cuda")):
                log.warning("GPU transcription failed (%s); falling back to CPU.", e)
                self._load("cpu", None)
                return self._transcribe(path, vocab)
            raise

    def _transcribe(self, path: Path, vocab: list[str] | tuple = ()) -> Transcript:
        # Listing tricky words (drug names, brands, jargon) in the prompt makes Whisper spell them right.
        prompt = DISFLUENT_PROMPT + (f" Terms: {', '.join(vocab)}." if vocab else "")
        segments, info = self.model.transcribe(
            str(path),
            language=self.language,
            word_timestamps=True,
            initial_prompt=prompt,
            condition_on_previous_text=False,
            beam_size=5,
        )
        words: list[Word] = []
        texts: list[str] = []
        for seg in segments:
            texts.append(seg.text.strip())
            for w in seg.words or []:
                t = w.word.strip()
                if t:
                    words.append(Word(round(w.start, 3), round(w.end, 3), t, round(w.probability, 4)))
        return Transcript(" ".join(texts).strip(), words, info.language, round(info.duration, 3))


def app_home() -> Path:
    """Per-user folder for the transcript cache and Google login."""
    home = Path(os.environ.get("SOCIALSEDITOR_HOME", Path.home() / ".socialseditor"))
    home.mkdir(parents=True, exist_ok=True)
    return home


def transcribe_cached(transcriber_factory, path: Path, model_key: str = "default",
                      cache_dir: Path | None = None, vocab: list[str] | tuple = ()) -> Transcript:
    """Transcribe ``path`` unless a cached transcript for identical content exists.

    ``transcriber_factory`` is a zero-arg callable so the model is only loaded if needed.
    The cache is keyed by file content (and model + vocabulary), so it survives renames,
    re-downloads and new output folders.
    """
    cache_dir = cache_dir or app_home() / "cache" / "transcripts"
    cache_dir.mkdir(parents=True, exist_ok=True)
    safe_model = "".join(c if c.isalnum() or c in "-." else "_" for c in model_key)
    if vocab:
        safe_model += "-v" + hashlib.sha1("|".join(vocab).encode()).hexdigest()[:8]
    cache_file = cache_dir / f"{file_fingerprint(path)}.{safe_model}.v{CACHE_VERSION}.json"
    if cache_file.exists():
        log.info("    (cached transcript)")
        return Transcript.from_json(json.loads(cache_file.read_text(encoding="utf-8-sig")))
    tr = transcriber_factory().transcribe(path, vocab)
    cache_file.write_text(json.dumps(tr.to_json(), indent=1), encoding="utf-8")
    return tr
