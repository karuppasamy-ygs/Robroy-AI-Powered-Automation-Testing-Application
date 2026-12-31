"""FastAPI server: REST API, live progress stream (SSE), screenshots, exports and the dashboard."""
from __future__ import annotations

import asyncio
import base64
import json
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import select

from . import triage, repsheet, clarify, db, events, intent as intents, llm, memory, orchestrator, report as reporting
from .agents.base import AGENT_NAMES, AGENT_TITLES
from .browser import BrowserManager
from .config import ConfigError, Credentials, get_credentials, get_site, load_sites, lock_plain_credentials, redact, save_credentials
from .git_mirror import GitError, GitMirror
from .settings import settings

FRONTEND_DIST = settings.root / "frontend" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.init_db()
    lock_plain_credentials()  # logins typed into the file by hand are encrypted now
    # Runs that were in progress when the server stopped can never finish: say so.
    async with db.session() as s:
        stale = await s.execute(select(db.Run).where(db.Run.status.in_(("running", "queued"))))
        for run in stale.scalars():
            run.status, run.summary, run.finished_at = "error", "Interrupted: the server was restarted during this run.", db.now()
        await s.commit()
    yield
    await db.close_db()


app = FastAPI(title="Robroy QA Platform", lifespan=lifespan)


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    """Optional dashboard login (HTTP Basic). On when DASHBOARD_PASSWORD is set."""
    if settings.dashboard_password:
        ok = False
        header = request.headers.get("authorization", "")
        if header.lower().startswith("basic "):
            try:
                user, _, pw = base64.b64decode(header[6:]).decode().partition(":")
                ok = secrets.compare_digest(user, settings.dashboard_user) and secrets.compare_digest(pw, settings.dashboard_password)
            except Exception:
                ok = False
        if not ok:
            return Response("Login required", status_code=401, headers={"WWW-Authenticate": 'Basic realm="Robroy QA"'})
    return await call_next(request)


@app.middleware("http")
async def protect(request: Request, call_next):
    """Blocks requests that another website sends through the tester's browser, and hardens every answer."""
    host = request.headers.get("host", "")
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if (origin and urlsplit(origin).netloc != host) or request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
            return Response("This request came from another website and was refused.", status_code=403)
    if not settings.dashboard_password and (request.client and request.client.host in ("127.0.0.1", "::1")) \
            and host.rsplit(":", 1)[0] not in ("127.0.0.1", "localhost", "[::1]"):
        return Response("Open the dashboard with http://127.0.0.1 or http://localhost.", status_code=403)  # DNS rebinding
    response = await call_next(request)
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = ("default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                                                   "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


class Answer(BaseModel):
    id: str = Field(max_length=30)
    question: str = Field(max_length=300)
    answer: str = Field(max_length=1000)
    round: int = Field(default=1, ge=1, le=5)


class RunRequest(BaseModel):
    sites: list[str] = Field(default_factory=list, description="Site keys, or ['all']; empty = taken from the prompt")
    mode: str = "full_site"
    env: str = "both"
    prompt: str = Field(default="", max_length=4000)
    multi_agent: bool = True
    agents: list[str] = Field(default_factory=list)
    scopes: list[str] = Field(default_factory=list, description="latest, complete, custom, reps: one or more")
    rep_file: str = Field(default="", max_length=32, description="id of an uploaded rep sheet")
    answers: list[Answer] = Field(default_factory=list, max_length=12)
    last_n: int | None = Field(default=None, ge=1, le=500)
    commit_day: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$", description="Test the commits of this day (default: newest)")
    since: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    max_routes: int = Field(default=40, ge=1, le=300)
    use_vision: bool = True


@app.get("/api/meta")
async def meta():
    sites = load_sites()
    return {
        "sites": [s.public() | {
            "has_dev": s.has_url("dev"), "has_live": s.has_url("live"),
            "admin_dev": get_credentials(s.key, "dev").usable, "admin_live": get_credentials(s.key, "live").usable,
        } for s in sites.values()],
        "modes": [{"key": k, "label": v} for k, v in orchestrator.MODES.items()],
        "offered_modes": list(orchestrator.OFFERED_MODES),
        "agents": [{"key": a, "label": AGENT_TITLES[a]} for a in AGENT_NAMES],
        "stages": orchestrator.STAGES,
        "ai": llm.status(),
        "test_data": {"email": "dds@encoretma.com", "prefix": "test / tester"},
    }


class InterpretRequest(BaseModel):
    prompt: str = Field(default="", max_length=4000)
    sites: list[str] = Field(default_factory=list)
    mode: str = "full_site"
    env: str = "both"
    scopes: list[str] = Field(default_factory=list)
    answers: list[Answer] = Field(default_factory=list, max_length=12)


@app.post("/api/interpret")
async def interpret(req: InterpretRequest):
    return orchestrator.interpret(req.prompt, req.sites, req.mode, req.env, req.scopes, [a.model_dump() for a in req.answers])


@app.post("/api/rep-sheet")
async def upload_rep_sheet(file: UploadFile):
    """The client's rep list. The answer says what was understood, before a run starts."""
    data = await file.read(repsheet.MAX_BYTES + 1)
    try:
        file_id, rows = await asyncio.to_thread(repsheet.save, file.filename or "", data)
    except repsheet.SheetError as exc:
        raise HTTPException(400, str(exc)) from exc
    sites = {s.rep_brand: s for s in load_sites().values() if s.rep_brand}
    found, other = [], []
    for brand in dict.fromkeys(r.brand for r in rows):
        mine = [r for r in rows if r.brand == brand]
        if brand in sites:
            found.append({"site": sites[brand].key, "name": sites[brand].name, "places": len({r.place for r in mine}), "reps": len({r.code for r in mine})})
        else:
            other.append({"brand": brand or "no brand", "rows": len(mine)})
    return {"id": file_id, "name": file.filename, "sites": found, "other": other}


@app.post("/api/clarify")
async def clarify_request(req: InterpretRequest):
    """Questions back to the tester. An empty list means: clear enough, start the test."""
    sites, answers = load_sites(), [a.model_dump() for a in req.answers]
    intent = intents.understand(req.prompt, answers, sites)
    chosen = [k for k in req.sites if k in sites] or (list(sites) if intent.all_sites else intent.sites)
    return {"questions": [q.model_dump() for q in await clarify.questions_for(req.prompt, intent, sites, chosen, answers, not req.scopes or "custom" in req.scopes)]}


@app.get("/api/sites/{key}/commits")
async def commits(key: str):
    """The latest days with commits, newest first (reads the server's Git copy after a fetch)."""
    try:
        mirror = GitMirror(get_site(key))
        await mirror.sync()
        return {"days": await mirror.commit_days(8)}
    except (ConfigError, GitError, OSError) as exc:
        raise HTTPException(400, str(exc))


# ---- admin logins: they can be saved, tested and removed here, but never read back

class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=500)


_login_tests: list[float] = []


def _login_target(request: Request, key: str, env: str) -> None:
    if env not in ("dev", "live"):
        raise HTTPException(400, "env must be dev or live")
    try:
        get_site(key)
    except ConfigError as exc:
        raise HTTPException(404, str(exc))
    # Without a dashboard password anybody on the network could replace the logins.
    if not settings.dashboard_password and (request.client is None or request.client.host not in ("127.0.0.1", "::1")):
        raise HTTPException(403, "Logins can only be changed on the server itself until DASHBOARD_PASSWORD is set in .env")


@app.put("/api/logins/{key}/{env}")
async def save_login(key: str, env: str, body: LoginRequest, request: Request):
    _login_target(request, key, env)
    save_credentials(key, env, Credentials(username=body.username.strip(), password=body.password))
    return {"saved": True}


@app.delete("/api/logins/{key}/{env}")
async def remove_login(key: str, env: str, request: Request):
    _login_target(request, key, env)
    save_credentials(key, env, None)
    return {"saved": False}


@app.post("/api/logins/{key}/{env}/test")
async def test_login(key: str, env: str, request: Request):
    """Really logs in on the site with the saved login."""
    import tempfile

    _login_target(request, key, env)
    recent = [t for t in _login_tests if time.monotonic() - t < 60]
    if len(recent) >= 5:  # Drupal locks an account after a few wrong logins
        raise HTTPException(429, "Too many login tests. Wait one minute.")
    _login_tests[:] = [*recent, time.monotonic()]
    try:
        with tempfile.TemporaryDirectory() as tmp:
            async with BrowserManager(Path(tmp)) as bm:
                result = await (await bm.session(get_site(key), env, label="login-test")).login()
    except Exception as exc:
        return {"ok": False, "reason": redact(str(exc).splitlines()[0][:200])}
    return {"ok": result.ok, "reason": redact(result.reason)}


@app.post("/api/runs")
async def create_run(req: RunRequest):
    sites = list(load_sites()) if "all" in req.sites else req.sites
    options = {"multi_agent": req.multi_agent, "agents": [a for a in req.agents if a in AGENT_NAMES],
               "last_n": req.last_n, "since": req.since, "commit_day": req.commit_day, "scopes": req.scopes, "rep_file": req.rep_file,
               "answers": [a.model_dump() for a in req.answers], "max_routes": req.max_routes, "use_vision": req.use_vision}
    try:
        runs = await orchestrator.create_runs(sites, req.mode, req.env, req.prompt, options)
    except ConfigError as exc:
        raise HTTPException(400, str(exc))
    return {"runs": [r.brief() for r in runs]}


@app.get("/api/runs")
async def list_runs(limit: int = 100):
    return {"runs": [r.brief() for r in await db.list_runs(min(limit, 500))]}


async def _run_or_404(run_id: int) -> db.Run:
    run = await db.get_run(run_id)
    if run is None:
        raise HTTPException(404, "Run not found")
    return run


@app.get("/api/runs/{run_id}")
async def get_run(run_id: int):
    run = await _run_or_404(run_id)
    return run.brief() | {"report": await _report(run) if run.report else None}


async def _report(run: db.Run) -> dict:
    """The saved results together with the decisions of the testers."""
    return await memory.with_answers(await triage.overlay(reporting.present(run.report, run.brief()), run))


class Decision(BaseModel):
    status: Literal["", "confirmed", "known", "false_positive", "fixed", "wont_fix"] | None = Field(default=None, description="None: only a note, '': open again")
    comment: str = Field(default="", max_length=2000)


async def _finished(run_id: int) -> db.Run:
    run = await _run_or_404(run_id)
    if run.status != "done" or not run.report:
        raise HTTPException(409, "The report is not ready yet")
    return run


@app.put("/api/runs/{run_id}/issues/{issue_id}")
async def decide(run_id: int, issue_id: str, body: Decision):
    """Status and note of one problem. They belong to the site, so the next runs know them too."""
    run = await _finished(run_id)
    if body.status is None and not body.comment.strip():
        raise HTTPException(400, "Choose a status or write a note")
    try:
        await triage.set_mark(run, await _report(run), issue_id, body.status, body.comment)
    except KeyError:
        raise HTTPException(404, "This problem is not in the report")
    if body.status is not None:
        await triage.refresh(run.site)
    return await get_run(run_id)


@app.post("/api/runs/{run_id}/rerun")
async def rerun_failed(run_id: int):
    """A new run with only the failed tests of this one."""
    run = await _finished(run_id)
    try:
        return {"run": (await orchestrator.rerun_failed(run)).brief()}
    except ConfigError as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/runs/{run_id}/issues/{issue_id}/rerun")
async def rerun_issue(run_id: int, issue_id: str):
    """Re-test a single reported issue to confirm whether the developer fixed it."""
    run = await _finished(run_id)
    try:
        return {"run": (await orchestrator.rerun_failed(run, only_issue_id=issue_id)).brief()}
    except ConfigError as exc:
        raise HTTPException(400, str(exc))


# ---- what the platform learned, see memory.py

class TesterAnswer(BaseModel):
    site: str = Field(max_length=40)
    question_key: str = Field(min_length=4, max_length=60, pattern=r"^[A-Za-z0-9:_-]+$")
    question: str = Field(min_length=3, max_length=500)
    answer: str = Field(min_length=1, max_length=1000)


def _known_site(key: str) -> str:
    try:
        return get_site(key).key
    except ConfigError as exc:
        raise HTTPException(404, str(exc))


@app.post("/api/memory/answer")
async def answer_question(body: TesterAnswer):
    """The answer of a tester. The next runs of this site use it and do not ask again."""
    site = _known_site(body.site)
    if not body.answer.strip():
        raise HTTPException(400, "Write an answer")
    return {"saved": await memory.save_answer(site, body.question_key, body.question, body.answer)}


@app.get("/api/memory/{site}")
async def learned(site: str):
    return await memory.everything(_known_site(site))


@app.delete("/api/memory/{kind}/{row_id}")
async def forget(kind: Literal["selectors", "lessons", "answers"], row_id: int):
    """Removes one wrong entry."""
    if not await memory.forget(kind, row_id):
        raise HTTPException(404, "This entry does not exist any more")
    return {"forgotten": True}


@app.post("/api/runs/{run_id}/cancel")
async def cancel_run(run_id: int):
    await _run_or_404(run_id)
    return {"cancelled": orchestrator.cancel(run_id)}


@app.get("/api/testcases")
async def test_cases(limit: int = 20):
    """The written test cases of the newest runs, for the Test cases page."""
    out = []
    for run in await db.list_runs(min(limit, 50)):
        if run.report:
            view = reporting.present(run.report, run.brief())["view"]
            out.append({"run_id": run.id, "site": run.site, "env": run.env, "label": run.brief()["label"], "prompt": run.prompt,
                        "created_at": run.brief()["created_at"], "tests": view["tests"], "rep_data": run.report.get("rep_data")})
    return {"runs": out}


@app.get("/api/runs/{run_id}/events")
async def run_events(run_id: int, request: Request, after: int = 0):
    """Server-Sent Events: replays stored events, then streams new ones until the run ends."""
    await _run_or_404(run_id)

    async def stream():
        queue = events.subscribe(run_id)
        last = after
        try:
            for ev in await db.events_after(run_id, last):
                last = ev.id
                yield f"id: {ev.id}\ndata: {json.dumps(ev.as_dict())}\n\n"
            run = await db.get_run(run_id)
            if run.status not in ("queued", "running"):
                yield "event: end\ndata: {}\n\n"
                return
            while True:
                if await request.is_disconnected():
                    return
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"
                    run = await db.get_run(run_id)
                    if run.status not in ("queued", "running"):
                        yield "event: end\ndata: {}\n\n"
                        return
                    continue
                if payload["id"] <= last:
                    continue
                last = payload["id"]
                yield f"id: {payload['id']}\ndata: {json.dumps(payload)}\n\n"
                if payload["kind"] == "done":
                    yield "event: end\ndata: {}\n\n"
                    return
        finally:
            events.unsubscribe(run_id, queue)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/runs/{run_id}/export")
async def export(run_id: int, view: Literal["client", "developer"] = "developer"):
    """The report as PDF, the only export format. The client version has no technical details."""
    run = await _run_or_404(run_id)
    if not run.report:
        raise HTTPException(409, "The report is not ready yet")
    pdf = await reporting.to_pdf(await _report(run), settings.runs_dir / str(run_id), client=view == "client")
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="test-report-{run.site}-{run_id}.pdf"'})


@app.get("/files/{run_id}/{path:path}")
async def run_file(run_id: int, path: str):
    """Screenshots and downloaded PDF files of a run. The path is confined to that run's folder."""
    base = (settings.runs_dir / str(run_id)).resolve()
    target = (base / path).resolve()
    if base not in target.parents or not target.is_file():
        raise HTTPException(404, "File not found")
    if target.parent == base / "downloads":  # came from the tested website: always saved, never shown inside the dashboard
        return FileResponse(target, media_type="application/octet-stream", filename=target.name.split("_", 1)[-1])
    if target.suffix.lower() != ".png":
        raise HTTPException(404, "File not found")
    return FileResponse(target, headers={"Cache-Control": "private, max-age=86400"})


if FRONTEND_DIST.is_dir():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def dashboard(full_path: str):
        if full_path.startswith(("api/", "files/")):
            raise HTTPException(404, "Not found")
        candidate = (FRONTEND_DIST / full_path).resolve()
        if full_path and FRONTEND_DIST.resolve() in candidate.parents and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(FRONTEND_DIST / "index.html")
else:
    @app.get("/", include_in_schema=False)
    async def no_dashboard():
        return HTMLResponse("<h1>Robroy QA API is running</h1><p>The dashboard is not built yet: "
                            "<code>cd frontend && npm install && npm run build</code></p>")
