"""Local speech-to-text for mock interviews: ffmpeg + whisper.cpp. Audio never leaves the Mac.

User decision 2026-12-08: local Whisper (not browser recognition, which sends audio to Google).

Setup (once; see README):
    brew install whisper-cpp            # provides `whisper-cli`
    python -m app.speech --install-model   # downloads ggml-small.en.bin (~466 MB) to data/models/
ffmpeg converts the browser's webm/ogg recording to 16 kHz mono wav (what whisper.cpp needs), then
    whisper-cli -m <model> -f <wav> -oj -of <base>   → <base>.json
whisper.cpp's JSON: {"transcription": [{"offsets": {"from": ms, "to": ms}, "timestamps":
{"from": "HH:MM:SS,mmm", ...}, "text": "..."}]}. `parse_whisper_json` reads offsets, else the
timestamp strings (format confirmed against a real run during setup, see ARCHITECTURE.md).

Failure modes: missing binaries/model → SpeechUnavailable (the Mock page shows the setup steps);
a failed conversion/transcription → SpeechError with the tool's last stderr line.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

MODEL_NAME = "ggml-small.en.bin"
MODEL_URL = f"https://huggingface.co/ggerganov/whisper.cpp/resolve/main/{MODEL_NAME}"
WHISPER_BINARIES = ("whisper-cli", "whisper-cpp")

Run = Callable[[list[str]], subprocess.CompletedProcess]


class SpeechUnavailable(Exception):
    """Whisper/ffmpeg/model missing: the message says what to install."""


class SpeechError(Exception):
    """A conversion or transcription failed."""


@dataclass(frozen=True)
class Segment:
    start: float   # seconds from the start of the recording
    end: float
    text: str


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=1800)


def _ts(s: str) -> float:
    h, m, rest = s.replace(".", ",").split(":")
    sec, ms = (rest.split(",") + ["0"])[:2]
    return int(h) * 3600 + int(m) * 60 + int(sec) + int(ms) / 1000


def parse_whisper_json(doc: dict) -> list[Segment]:
    out = []
    for item in doc.get("transcription") or []:
        text = str(item.get("text", "")).strip()
        if not text:
            continue
        off = item.get("offsets") or {}
        if "from" in off and "to" in off:
            start, end = off["from"] / 1000, off["to"] / 1000
        else:
            t = item.get("timestamps") or {}
            start, end = _ts(t.get("from", "00:00:00,000")), _ts(t.get("to", "00:00:00,000"))
        out.append(Segment(round(start, 2), round(end, 2), text))
    return out


@dataclass
class Transcriber:
    model: Path
    run: Run = _run
    which: Callable[[str], str | None] = shutil.which

    def binary(self) -> str | None:
        return next((b for b in (self.which(n) for n in WHISPER_BINARIES) if b), None)

    def missing(self) -> list[str]:
        """What's not set up yet (empty = ready)."""
        out = []
        if not self.which("ffmpeg"):
            out.append("ffmpeg (brew install ffmpeg)")
        if not self.binary():
            out.append("whisper.cpp (brew install whisper-cpp)")
        if not self.model.exists():
            out.append(f"the Whisper model (python -m app.speech --install-model → {self.model})")
        return out

    def to_wav(self, src: Path, dst: Path) -> Path:
        p = self.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src), "-ar", "16000", "-ac", "1", str(dst)])
        if p.returncode != 0:
            raise SpeechError(f"ffmpeg failed: {(p.stderr.strip().splitlines() or ['?'])[-1]}")
        return dst

    def transcribe(self, audio: Path) -> list[Segment]:
        """Any audio file → timestamped segments. Temporary wav/json are removed."""
        missing = self.missing()
        if missing:
            raise SpeechUnavailable("set up first: " + "; ".join(missing))
        wav = self.to_wav(audio, audio.with_suffix(".wav"))
        base = audio.with_suffix("")
        try:
            p = self.run([self.binary(), "-m", str(self.model), "-f", str(wav), "-oj", "-of", str(base), "-np"])
            if p.returncode != 0:
                raise SpeechError(f"whisper failed: {(p.stderr.strip().splitlines() or ['?'])[-1]}")
            js = Path(f"{base}.json")
            try:
                return parse_whisper_json(json.loads(js.read_text()))
            finally:
                js.unlink(missing_ok=True)
        finally:
            wav.unlink(missing_ok=True)


def install_model(dest: Path) -> Path:
    """Download the Whisper model (only when you run this). ~466 MB from Hugging Face."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".part")
    urllib.request.urlretrieve(MODEL_URL, tmp)
    tmp.replace(dest)
    return dest


def main(argv: list[str]) -> int:
    from .config import MOCK, DataPaths
    model = DataPaths().data_dir / MOCK.model_file
    if "--install-model" in argv:
        print(f"downloading {MODEL_URL} → {model}")
        install_model(model)
    t = Transcriber(model)
    missing = t.missing()
    print("speech: ready" if not missing else "speech: missing " + "; ".join(missing))
    if len(argv) > 1 and not argv[-1].startswith("--"):
        for s in t.transcribe(Path(argv[-1])):
            print(f"[{s.start:7.2f}–{s.end:7.2f}] {s.text}")
    return 0 if not missing else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
