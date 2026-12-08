import json
import stat
from datetime import date

import pytest

from app import llm
from app.state import CoachState
from conftest import make_entry


def fake_cli(tmp_path, body: str, name="claude") -> llm.ClaudeCLI:
    """A fake `claude` executable (shell script) so the real subprocess path is exercised."""
    exe = tmp_path / name
    exe.write_text("#!/bin/sh\n" + body + "\n")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return llm.ClaudeCLI(binary=str(exe), timeout=5)


def envelope(obj, **kw):
    env = {"type": "result", "subtype": "success", "is_error": False,
           "result": json.dumps(obj), "structured_output": obj}
    env.update(kw)
    return json.dumps(env)


class StubCLI(llm.ClaudeCLI):
    """Returns canned objects and records prompts; never spawns anything."""

    def __init__(self, reply):
        super().__init__(binary="stub")
        self.reply, self.prompts, self.schemas = reply, [], []

    def available(self):
        return True

    def run_json(self, prompt, schema):
        self.prompts.append(prompt)
        self.schemas.append(schema)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


# ---------- envelope parsing ----------

def test_envelope_prefers_structured_output():
    assert llm.parse_envelope(envelope({"a": 1})) == {"a": 1}


def test_envelope_falls_back_to_result_text():
    raw = json.dumps({"subtype": "success", "is_error": False, "result": '{"a": 2}'})
    assert llm.parse_envelope(raw) == {"a": 2}


@pytest.mark.parametrize("raw, msg", [
    ("not json", "non-JSON"),
    (json.dumps({"is_error": True, "result": "rate limited"}), "rate limited"),
    (json.dumps({"subtype": "error_max_turns", "result": "x"}), "reported an error"),
    (json.dumps({"subtype": "success", "result": "plain text"}), "expected JSON"),
    (json.dumps({"subtype": "success", "result": "[1, 2]"}), "not a JSON object"),
])
def test_envelope_errors(raw, msg):
    with pytest.raises(llm.LLMError, match=msg):
        llm.parse_envelope(raw)


# ---------- subprocess wrapper ----------

def test_run_json_through_real_subprocess(tmp_path):
    out = envelope({"ok": True})
    cli = fake_cli(tmp_path, f"cat <<'EOF'\n{out}\nEOF")
    assert cli.run_json("hi", {"type": "object"}) == {"ok": True}


def test_run_json_passes_expected_flags(tmp_path):
    args_file = tmp_path / "args"
    cli = fake_cli(tmp_path, f'printf "%s\\n" "$@" > {args_file}\ncat <<\'EOF\'\n{envelope({})}\nEOF')
    cli.model = "claude-haiku-5-5"
    cli.run_json("PROMPT", {"type": "object"})
    args = args_file.read_text().splitlines()
    assert args[:2] == ["-p", "PROMPT"]
    for flag in ["--output-format", "--json-schema", "--tools", "--no-session-persistence", "--model"]:
        assert flag in args
    assert args[args.index("--tools") + 1] == ""
    assert "--bare" not in args  # would disable subscription auth


def test_missing_cli(tmp_path):
    cli = llm.ClaudeCLI(binary=str(tmp_path / "nope"))
    assert not cli.available()
    with pytest.raises(llm.LLMError, match="not found"):
        cli.run_json("x", {})


def test_nonzero_exit(tmp_path):
    cli = fake_cli(tmp_path, "echo boom >&2; exit 3")
    with pytest.raises(llm.LLMError, match="exit 3.*boom"):
        cli.run_json("x", {})


def test_timeout(tmp_path):
    cli = fake_cli(tmp_path, "sleep 5")
    cli.timeout = 0.3
    with pytest.raises(llm.LLMError, match="timed out"):
        cli.run_json("x", {})


# ---------- digest ----------

def test_digest_is_bounded_and_recent_only():
    from app.skill import rate_patterns
    st = CoachState(band=[1600, 1750], band_since_ts=0, focus="greedy_exchange", focus_since_ts=0)
    entries = [make_entry(id=f"e{i}", ts=i, name=f"Problem {i}") for i in range(100)]
    skills = rate_patterns(entries, 0, st.band, date(2026, 12, 1))
    d = llm.build_digest(entries, entries, st, [], date(2026, 12, 1), skills=skills)
    assert "Problem 99" in d and "Problem 84" not in d        # last 15 only
    assert "Band 1600-1750" in d and "Pattern ratings vs bar 1750" in d
    assert len(llm.build_digest(entries, entries, st, [], date(2026, 12, 1), max_chars=300)) <= 300


# ---------- free-text parsing ----------

def test_parse_free_text_sanitizes_and_keeps_prefill():
    cli = StubCLI({"name": "", "kind": "weird", "solved": True, "wrong": -2, "time": 30.0,
                   "hint": False, "reason": "lazy", "topics": ["Greedy", "Sorting", "Heap", "x"],
                   "note": "median minimizes shifts", "felt": "meh", "extra": "dropped"})
    d = llm.parse_free_text(cli, "solved median-K ~30 min", {"name": "Median K", "kind": "redo",
                                                            "rating": 1605, "url": "u"})
    assert d == {"name": "Median K", "kind": "redo", "solved": True, "wrong": 0, "time": 30,
                 "hint": False, "reason": "", "topics": ["Greedy", "Sorting", "Heap"],
                 "note": "median minimizes shifts", "felt": "", "rating": 1605, "url": "u"}
    assert "solved median-K" in cli.prompts[0]
    assert cli.schemas[0] is llm.PARSE_SCHEMA


def test_parse_free_text_rejects_empty():
    with pytest.raises(llm.LLMError):
        llm.parse_free_text(StubCLI({}), "   ")


# ---------- focus picker ----------

def test_pick_focus_prompt_is_bounded_to_candidates():
    cands = [{"slug": f"p{i}", "title": f"Problem {i}", "rating": 1650.4} for i in range(3)]
    cli = StubCLI({"slugs": ["p1", "p2"]})
    assert llm.pick_focus(cli, cands, "stack_monotonic", 2, "RUBRIC") == ["p1", "p2"]
    prompt = cli.prompts[0]
    assert "Stack / monotonic stack" in prompt and "RUBRIC" in prompt and "p2 | Problem 2 | 1650" in prompt
