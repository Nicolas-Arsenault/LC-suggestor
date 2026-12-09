"""speech.py with fake ffmpeg/whisper (no binaries needed)."""

import json
import subprocess
from pathlib import Path

import pytest

from app import speech as S

DOC = {"transcription": [
    {"timestamps": {"from": "00:00:00,000", "to": "00:00:04,500"}, "offsets": {"from": 0, "to": 4500},
     "text": " So I'd use a hash map."},
    {"timestamps": {"from": "00:01:02,250", "to": "00:01:05,000"}, "text": " Then sort by end."},
    {"offsets": {"from": 70000, "to": 71000}, "text": "   "},
]}


def test_parse_offsets_and_timestamps():
    segs = S.parse_whisper_json(DOC)
    assert segs == [S.Segment(0.0, 4.5, "So I'd use a hash map."), S.Segment(62.25, 65.0, "Then sort by end.")]


def fake_tools(tmp_path, rc=0):
    calls = []

    def run(cmd):
        calls.append(cmd)
        if cmd[0] == "ffmpeg":
            Path(cmd[-1]).write_bytes(b"wav")
        else:
            Path(cmd[cmd.index("-of") + 1] + ".json").write_text(json.dumps(DOC))
        return subprocess.CompletedProcess(cmd, rc, "", "boom\nlast line")
    return run, calls


def test_transcribe_converts_then_cleans_up(tmp_path):
    model = tmp_path / "m.bin"
    model.write_bytes(b"x")
    run, calls = fake_tools(tmp_path)
    t = S.Transcriber(model, run=run, which=lambda n: f"/bin/{n}" if n in ("ffmpeg", "whisper-cli") else None)
    audio = tmp_path / "rec.webm"
    audio.write_bytes(b"webm")
    segs = t.transcribe(audio)
    assert len(segs) == 2 and calls[0][0] == "ffmpeg" and calls[1][0] == "/bin/whisper-cli"
    assert ["-ar", "16000"] == calls[0][calls[0].index("-ar"):calls[0].index("-ar") + 2]
    assert not (tmp_path / "rec.wav").exists() and not (tmp_path / "rec.json").exists()


def test_missing_setup_is_reported(tmp_path):
    t = S.Transcriber(tmp_path / "none.bin", which=lambda n: None)
    assert len(t.missing()) == 3
    with pytest.raises(S.SpeechUnavailable, match="whisper-cpp"):
        t.transcribe(tmp_path / "a.webm")


def test_tool_failure_raises(tmp_path):
    model = tmp_path / "m.bin"
    model.write_bytes(b"x")
    run, _ = fake_tools(tmp_path, rc=1)
    t = S.Transcriber(model, run=run, which=lambda n: f"/bin/{n}")
    with pytest.raises(S.SpeechError, match="ffmpeg failed: last line"):
        t.transcribe(tmp_path / "a.webm")
