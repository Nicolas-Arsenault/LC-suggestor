"""FastAPI app: thin HTTP layer over service.Coach + the static UI.

Run: ./run.sh (= `uvicorn app.main:create_app --factory`). `create_app(paths)` lets tests point at a tmp dir;
the LC_DATA_DIR env var does the same for a running server (default: ./data).
Topic tags are fetched automatically in the background (rate-limited); LC_AUTO_TAGS=0 turns that off.
Problems are classified into subpatterns by the Claude CLI in the background; LC_AUTO_CLASSIFY=0 turns that off.
Errors: StoreError → 422 {"detail": message}; unknown entry id → 404; LLMError (CLI missing,
timeout, bad output) → 503 so the UI can fall back to the form.
"""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import contests as contests_mod
from .config import KIT_DIR, DataPaths
from .llm import ClaudeCLI, LLMError
from .service import Coach
from .store import StoreError

STATIC_DIR = KIT_DIR / "static"


def create_app(paths: DataPaths | None = None, coach: Coach | None = None) -> FastAPI:
    if coach is None and paths is None and os.environ.get("LC_DATA_DIR"):
        paths = DataPaths(Path(os.environ["LC_DATA_DIR"]))
    if coach is None:
        auto = os.environ.get("LC_AUTO_TAGS", "1") != "0"
        auto_cls = os.environ.get("LC_AUTO_CLASSIFY", "1") != "0"
        coach = Coach(paths or DataPaths(), cli=ClaudeCLI(), auto_tags=auto, auto_classify=auto_cls)
        coach.auto_fetch_tags()         # background; returns immediately
        coach.auto_classify_problems()  # background CLI calls; returns immediately
    app = FastAPI(title="LC Coach", docs_url="/api/docs", redoc_url=None)
    app.state.coach = coach

    @app.middleware("http")
    async def revalidate_ui(request, call_next):
        """UI files must revalidate (ETag) so an upgrade never runs stale JS/CSS."""
        response = await call_next(request)
        if not request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    def guard(fn, *args):
        try:
            return fn(*args)
        except StoreError as exc:
            raise HTTPException(422, str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(404, f"no entry {exc}") from exc
        except LLMError as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.get("/api/today")
    def today() -> dict:
        return guard(coach.today_view)

    @app.get("/api/progress")
    def progress() -> dict:
        return guard(coach.progress_view)

    @app.get("/api/settings")
    def get_settings() -> dict:
        """{level: int | null, effective_level: {level, source, stored}}."""
        return guard(coach.settings_view)

    @app.put("/api/settings")
    def put_settings(fields: dict[str, Any] = Body(...)) -> dict:
        """Partial update, e.g. {level: 1650} or {level: null} (= use the contest rating)."""
        return guard(coach.update_settings, fields)

    @app.post("/api/queue/{slug}/restore")
    def restore_archived(slug: str) -> dict:
        """Put an archived re-solve back in the due list. 404 when it isn't archived."""
        return guard(coach.restore_archived, slug)

    @app.get("/api/checklist")
    def get_checklist() -> dict:
        """Coverage checklist: {summary, practised_at, groups: [{pattern, label, counts, items}]}."""
        return guard(coach.checklist_view)

    @app.post("/api/checklist")
    def edit_checklist(op: dict[str, Any] = Body(...)) -> dict:
        """One edit: {op: add, label, pattern} | {op: rename, id, label} | {op: hide, id, hidden}."""
        return guard(coach.edit_checklist, op)

    @app.get("/api/explore")
    def get_explore() -> dict:
        """This week's explore suggestion: {subpattern, label, reason, logged, per_week, problem, message}."""
        return guard(coach.explore_view)

    @app.post("/api/explore/skip")
    def skip_explore() -> dict:
        """Skip the open suggestion; it never comes back. 404 when there is none."""
        return guard(coach.skip_explore)

    @app.get("/api/plan")
    def get_plan(week: str | None = None) -> dict:
        """The plan for the week containing `week` (YYYY-MM-DD; default today)."""
        if week is not None:
            try:
                day = date.fromisoformat(week)
            except ValueError as exc:
                raise HTTPException(422, "week must be a date YYYY-MM-DD") from exc
            return guard(coach.plan_view, day)
        return guard(coach.plan_view)

    @app.get("/api/subpatterns")
    def subpatterns() -> list[dict]:
        """[{pattern, pattern_label, subpatterns: [{id, label}]}]: the tag picker's menu."""
        return guard(coach.subpattern_menu)

    @app.get("/api/classification")
    def classification(name: str, url: str = "") -> dict:
        """Log form: the problem's classification + the subpattern menu (for the picker)."""
        return guard(coach.classification_view, name, url)

    @app.get("/api/entries")
    def entries() -> list[dict]:
        return guard(coach.entries)

    @app.post("/api/entries", status_code=201)
    def add_entry(fields: dict[str, Any] = Body(...)) -> dict:
        return guard(coach.add_entry, fields)

    @app.put("/api/entries/{entry_id}")
    def update_entry(entry_id: str, fields: dict[str, Any] = Body(...)) -> dict:
        return guard(coach.update_entry, entry_id, fields)

    @app.delete("/api/entries/{entry_id}")
    def delete_entry(entry_id: str) -> dict:
        return guard(coach.delete_entry, entry_id)

    @app.get("/api/contests")
    def contests() -> dict:
        return guard(coach.contests_view)

    @app.post("/api/contests", status_code=201)
    def add_contest(fields: dict[str, Any] = Body(...)) -> dict:
        return guard(coach.add_contest, fields)

    @app.put("/api/contests/{contest_id}/rating")
    def rate_contest(contest_id: str, body: dict[str, Any] = Body(...)) -> dict:
        """{rating_after, rating_before?}: rating_before is changed only when sent."""
        return guard(coach.rate_contest, contest_id, body.get("rating_after"),
                     body["rating_before"] if "rating_before" in body else contests_mod.MISSING)

    @app.patch("/api/contests/{contest_id}/questions/{n}")
    def patch_contest_question(contest_id: str, n: int, body: dict[str, Any] = Body(...)) -> dict:
        """{upsolved?, upsolved_date?, subpatterns?} for Q`n` (1-4)."""
        return guard(coach.patch_contest_question, contest_id, n, body)

    @app.post("/api/contests/suggest-tags")
    def suggest_contest_tags(body: dict[str, Any] = Body(...)) -> dict:
        """{url} → {slug, subpatterns, source: cache|claude}. Not saved: the form pre-ticks them."""
        return guard(coach.suggest_contest_tags, str(body.get("url", "")))

    @app.delete("/api/contests/{contest_id}")
    def delete_contest(contest_id: str) -> dict:
        return guard(coach.delete_contest, contest_id)

    @app.get("/api/llm")
    def llm_status() -> dict:
        return {"available": coach.llm_available()}

    @app.post("/api/parse-log")
    def parse_log(body: dict[str, Any] = Body(...)) -> dict:
        """Free text → draft fields (not saved). 503 when the CLI is missing/slow/failed."""
        return {"draft": guard(coach.parse_log, str(body.get("text", "")), body.get("prefill") or {})}

    @app.get("/api/tags/status")
    def tags_status() -> dict:
        return guard(coach.tags_status)

    @app.post("/api/tags/fetch")
    def tags_fetch(body: dict[str, Any] = Body(default={})) -> dict:
        """Opt-in: fetch LeetCode topic tags in the background (rate-limited). 409 if running."""
        out = guard(coach.start_tag_fetch, int(body.get("limit", 150)))
        if not out["started"]:
            raise HTTPException(409, "a tag fetch is already running")
        return out

    @app.get("/api/import-profile")
    def import_profile_status() -> dict:
        return guard(coach.imported_view)

    @app.post("/api/import-profile")
    def import_profile(body: dict[str, Any] = Body(...)) -> dict:
        """Import your LeetCode solved problems. The cookies are used for this import only: never
        stored, logged or echoed back (lc_profile.py). 409 if an import is running."""
        out = guard(coach.start_profile_import, str(body.get("session", "")), str(body.get("csrf", "")))
        if not out["started"]:
            raise HTTPException(409, "an import is already running")
        return out

    @app.post("/api/import")
    def import_log(doc: dict[str, Any] = Body(...)) -> dict:
        return guard(coach.import_log, doc)

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(Path(STATIC_DIR) / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app

