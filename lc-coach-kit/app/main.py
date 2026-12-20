"""FastAPI app: thin HTTP layer over service.Coach + the static UI.

Run: ./run.sh (= `uvicorn app.main:create_app --factory`). `create_app(paths)` lets tests point at a tmp dir;
the LC_DATA_DIR env var does the same for a running server (default: ./data).
Topic tags are fetched automatically in the background (rate-limited); LC_AUTO_TAGS=0 turns that off.
Estimated ratings are refined by the Claude CLI in the background; LC_AUTO_ESTIMATES=0 turns that off.
Problems are classified into subpatterns by the Claude CLI in the background; LC_AUTO_CLASSIFY=0 turns that off.
Interview reports (LeetCode Discuss) are refreshed weekly in the background; LC_AUTO_REPORTS=0 turns that off.
Mock interviews: /api/mock/* (audio uploads go to this local server only; see mock_service.py).
Errors: StoreError → 422 {"detail": message}; unknown entry id → 404; LLMError (CLI missing,
timeout, bad output) → 503 so the UI can fall back to the form.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .config import KIT_DIR, DataPaths
from .llm import ClaudeCLI, LLMError
from .service import BatchInProgress, Coach
from .store import StoreError

STATIC_DIR = KIT_DIR / "static"


def create_app(paths: DataPaths | None = None, coach: Coach | None = None) -> FastAPI:
    if coach is None and paths is None and os.environ.get("LC_DATA_DIR"):
        paths = DataPaths(Path(os.environ["LC_DATA_DIR"]))
    if coach is None:
        auto = os.environ.get("LC_AUTO_TAGS", "1") != "0"
        auto_est = os.environ.get("LC_AUTO_ESTIMATES", "1") != "0"
        auto_cls = os.environ.get("LC_AUTO_CLASSIFY", "1") != "0"
        coach = Coach(paths or DataPaths(), cli=ClaudeCLI(), auto_tags=auto, auto_estimates=auto_est,
                      auto_classify=auto_cls)
        coach.auto_fetch_tags()        # background; returns immediately
        coach.auto_refine_estimates()  # background CLI calls; returns immediately
        coach.auto_classify_problems()  # background CLI calls; returns immediately
        if os.environ.get("LC_AUTO_REPORTS", "1") != "0":
            coach.auto_mine_reports()   # weekly; background network + CLI calls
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
        except BatchInProgress as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/today")
    def today() -> dict:
        return guard(coach.today_view)

    @app.get("/api/progress")
    def progress() -> dict:
        return guard(coach.progress_view)

    @app.get("/api/classification")
    def classification(name: str, url: str = "") -> dict:
        """Log form: the problem's classification + the subpattern menu (for the picker)."""
        return guard(coach.classification_view, name, url)

    @app.get("/api/batch")
    def get_batch() -> dict:
        return guard(coach.current_batch)

    @app.post("/api/batch")
    def new_batch(seed: int | None = None, force: bool = False) -> dict:
        return guard(coach.make_batch, seed, force)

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
        return guard(coach.rate_contest, contest_id, body.get("rating_after"))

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

    # ---------- mock interviews ----------
    @app.get("/api/progress/history")
    def progress_history() -> dict:
        """Progress graphs: readiness % over time (weekly replay) and mock rubric scores."""
        return {"readiness": guard(coach.readiness_history), "mocks": guard(coach.mock_history)}

    @app.get("/api/mock/status")
    def mock_status() -> dict:
        return guard(coach.mock_status)

    @app.get("/api/mock/history")
    def mock_history() -> list[dict]:
        return guard(coach.mock_history)

    @app.post("/api/mock/start")
    def mock_start(body: dict[str, Any] = Body(default={})) -> dict:
        return guard(coach.mock_start, str(body.get("company") or ""), None, str(body.get("type") or "coding"))

    @app.post("/api/mock/skip-week")
    def mock_skip_week(body: dict[str, Any] = Body(default={})) -> dict:
        return guard(coach.mock_skip_week, str(body.get("type") or "coding"))

    @app.post("/api/mock/human")
    def mock_human(body: dict[str, Any] = Body(...)) -> dict:
        """Log a mock done with a person: {date, company, title, url, rating, scores{axis: 1-4}, verdict, notes}."""
        return guard(coach.mock_log_human, body)

    @app.get("/api/mock/{mid}")
    def mock_get(mid: str) -> dict:
        return guard(coach.mock_get, mid)

    @app.post("/api/mock/{mid}/clip")
    async def mock_clip(mid: str, request: Request, purpose: str, index: int = 0, ext: str = "webm") -> dict:
        """Raw audio body (a push-to-talk clip) → transcript (+ the interviewer's reply)."""
        audio = await request.body()
        return guard(coach.mock_clip, mid, audio, ext, purpose, index)

    @app.post("/api/mock/{mid}/chunk")
    async def mock_chunk(mid: str, request: Request, first: int = 0, ext: str = "webm") -> dict:
        """Raw audio chunk; first=1 starts a new recording part (new recorder after a reload)."""
        return guard(coach.mock_chunk, mid, await request.body(), bool(first), ext)

    @app.post("/api/mock/{mid}/begin")
    def mock_begin(mid: str) -> dict:
        return guard(coach.mock_begin_solve, mid)

    @app.post("/api/mock/{mid}/snapshot")
    def mock_snapshot(mid: str, body: dict[str, Any] = Body(...)) -> dict:
        return guard(coach.mock_snapshot, mid, str(body.get("code", "")))

    @app.post("/api/mock/{mid}/submit")
    def mock_submit(mid: str, body: dict[str, Any] = Body(...)) -> dict:
        return guard(coach.mock_submit, mid, str(body.get("code", "")))

    @app.post("/api/mock/{mid}/finish")
    def mock_finish(mid: str) -> dict:
        return guard(coach.mock_finish, mid)

    @app.post("/api/mock/{mid}/abandon")
    def mock_abandon(mid: str) -> dict:
        return guard(coach.mock_abandon, mid)

    @app.post("/api/reports/mine")
    def reports_mine() -> dict:
        """Fetch new interview reports + extract them (background). 409 if running."""
        if not guard(coach.start_report_mining):
            raise HTTPException(409, "report mining is already running")
        return guard(coach.reports_status)

    @app.post("/api/import")
    def import_log(doc: dict[str, Any] = Body(...)) -> dict:
        return guard(coach.import_log, doc)

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(Path(STATIC_DIR) / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app

