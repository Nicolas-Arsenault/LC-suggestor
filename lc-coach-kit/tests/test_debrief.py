import pytest
from fastapi.testclient import TestClient

from app import library, llm
from app.main import create_app
from app.service import Coach
from test_api import NOW, client, paths  # noqa: F401  (fixtures)
from test_llm import StubCLI

LIB = """# Recognition Library

## Signal → reframe
- **A** → a.
- **B** → b.

## Technique preconditions (disqualify-the-tool)
- x
"""


# ---------- library append ----------

def test_append_goes_at_end_of_reframe_section(tmp_path):
    p = tmp_path / "recognition_library.md"
    p.write_text(LIB)
    assert library.append_reframe(p, "  **C** → c.\n(why)  ") == "- **C** → c. (why)"
    lines = p.read_text().splitlines()
    assert lines[lines.index("- **B** → b.") + 1] == "- **C** → c. (why)"
    assert lines[lines.index("- **C** → c. (why)") + 1] == ""          # blank line before heading kept
    assert "## Technique preconditions (disqualify-the-tool)" in lines


def test_append_is_idempotent(tmp_path):
    p = tmp_path / "recognition_library.md"
    p.write_text(LIB)
    library.append_reframe(p, "**A** → a.")
    assert p.read_text() == LIB


def test_append_creates_missing_file_and_section(tmp_path):
    p = tmp_path / "recognition_library.md"
    library.append_reframe(p, "- new one")
    assert p.read_text() == "# Recognition Library\n\n## Signal → reframe\n- new one\n"


@pytest.mark.parametrize("bad", ["", "   ", "-", "x" * 501])
def test_append_rejects_bad_text(tmp_path, bad):
    with pytest.raises(ValueError):
        library.append_reframe(tmp_path / "lib.md", bad)


# ---------- debrief ----------

REPLY = {"root_cause": "Tracked two states", "fix": "One signed balance", "trigger": "flow to root -> signed balance",
         "bucket": "recognition", "matched_reframe": "flow toward the root", "new_reframe": ""}


def test_debrief_prompt_contains_method_library_digest_and_attempt():
    cli = StubCLI(REPLY)
    out = llm.debrief(cli, "METHOD-TEXT", "LIBRARY-TEXT", "DIGEST-TEXT", "Distribute Coins", "def f(): pass", "base case")
    prompt = cli.prompts[0]
    for part in ["METHOD-TEXT", "LIBRARY-TEXT", "DIGEST-TEXT", "Distribute Coins", "def f(): pass", "base case"]:
        assert part in prompt
    assert out["reason"] == "pattern" and out["bucket"] == "recognition"


@pytest.mark.parametrize("bucket, reason", [("reading", "state"), ("execution", "bugs"),
                                            ("complexity", "slow"), ("knowledge", "pattern"), ("bogus", "pattern")])
def test_debrief_bucket_maps_to_log_reason(bucket, reason):
    out = llm.debrief(StubCLI({**REPLY, "bucket": bucket}), "m", "l", "d", "", "code", "")
    assert out["reason"] == reason


def test_debrief_requires_input():
    with pytest.raises(llm.LLMError):
        llm.debrief(StubCLI(REPLY), "m", "l", "d", "p", " ", " ")


def test_debrief_api_feeds_kit_docs_verbatim(paths):
    (paths.data_dir / "coaching_method.md").write_text("HOUSE-METHOD-VERBATIM")
    (paths.data_dir / "recognition_library.md").write_text(LIB)
    cli = StubCLI(REPLY)
    c = TestClient(create_app(coach=Coach(paths, clock=lambda: NOW, cli=cli)))
    r = c.post("/api/debrief", json={"problem": "P", "code": "x = 1", "stuck": "s"})
    assert r.status_code == 200 and r.json()["trigger"].startswith("flow to root")
    assert "HOUSE-METHOD-VERBATIM" in cli.prompts[0] and "**B** → b." in cli.prompts[0]
    assert "Band 1600-1750" in cli.prompts[0]                       # bounded digest included


def test_debrief_without_cli_is_503(client):
    assert client.post("/api/debrief", json={"code": "x"}).status_code == 503


def test_reframe_endpoint_appends_only_on_request(client, paths):
    lib = paths.data_dir / "recognition_library.md"
    lib.write_text(LIB)
    assert client.post("/api/reframe", json={"text": "**D** → d."}).json() == {"added": "- **D** → d."}
    assert "- **D** → d." in lib.read_text()
    assert client.post("/api/reframe", json={"text": "  "}).status_code == 422
