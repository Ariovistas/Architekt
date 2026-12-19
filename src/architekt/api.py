"""Local HTTP API and web studio.

Binds to loopback by default. Every /v1 request needs the random session cookie set when the page
loads, and every change also needs the matching CSRF header. Requests from other origins or with an
unexpected Host header are refused, which blocks drive-by requests and DNS-rebinding from web pages.
"""

from __future__ import annotations

import secrets
import uuid
from contextlib import asynccontextmanager
from importlib import resources
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from . import __version__
from .canonical import MAX_DOCUMENT_BYTES, loads_strict
from .errors import ArchitektError, InvalidInput
from .jobs import JobRunner
from .service import Studio

MUTATING = {"POST", "PUT", "PATCH", "DELETE"}


def _static(name: str) -> bytes:
    return (resources.files("architekt") / "static" / name).read_bytes()


STATIC_TYPES = {".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".woff2": "font/woff2"}


def _static_names() -> set[str]:
    base = resources.files("architekt") / "static"
    names = set()
    for entry in base.iterdir():
        if entry.is_file() and any(entry.name.endswith(ext) for ext in STATIC_TYPES):
            names.add(entry.name)
    assets = base / "assets"
    if assets.is_dir():
        for entry in assets.iterdir():
            if entry.is_file() and any(entry.name.endswith(ext) for ext in STATIC_TYPES):
                names.add("assets/" + entry.name)
    return names


def create_app(data_dir: str | Path, *, allowed_hosts: set[str] | None = None, port: int = 8750,
               run_jobs: bool = True) -> FastAPI:
    studio = Studio(data_dir)
    runner = JobRunner(studio)
    static_names = _static_names()
    session_token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(32)
    hosts = allowed_hosts or {"127.0.0.1", "localhost"}

    @asynccontextmanager
    async def lifespan(_app):
        studio.store.expire_leases()
        if run_jobs:
            runner.start()
        try:
            yield
        finally:
            runner.stop()

    app = FastAPI(title="Architekt", version=__version__, docs_url=None, redoc_url=None, openapi_url="/v1/openapi.json",
                  lifespan=lifespan)
    app.state.studio = studio
    app.state.csrf_token = csrf_token
    app.state.session_token = session_token
    app.state.runner = runner

    def error(status: int, code: str, message: str, **extra) -> JSONResponse:
        body = {"error": {"code": code, "message": message, **extra, "request_id": str(uuid.uuid4())}}
        return JSONResponse(body, status_code=status)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]")
        if host not in hosts:
            return error(403, "bad_host", "unexpected Host header")
        origin = request.headers.get("origin")
        if origin is not None:
            o_host = origin.split("://", 1)[-1].rsplit(":", 1)[0]
            if o_host not in hosts:
                return error(403, "bad_origin", "cross-origin requests are not allowed")
        if request.url.path.startswith("/v1/"):
            if not secrets.compare_digest(request.cookies.get("architekt_session", ""), session_token):
                return error(401, "no_session", "open the studio page first to start a local session")
            if request.method in MUTATING and not secrets.compare_digest(request.headers.get("x-csrf-token", ""), csrf_token):
                return error(403, "csrf", "missing or wrong CSRF token")
            length = request.headers.get("content-length")
            if length and length.isdigit() and int(length) > MAX_DOCUMENT_BYTES:
                return error(413, "too_large", "request body larger than 5 MB")
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.exception_handler(ArchitektError)
    async def handle(_: Request, exc: ArchitektError):
        return JSONResponse({"error": {**exc.to_dict(), "request_id": str(uuid.uuid4())}}, status_code=exc.http_status)

    async def body(request: Request) -> dict:
        raw = await request.body()
        if not raw:
            return {}
        doc = loads_strict(raw)
        if not isinstance(doc, dict):
            raise InvalidInput("request body must be a JSON object")
        return doc

    # ---- page ----------------------------------------------------------------
    @app.get("/", response_class=HTMLResponse)
    def index():
        html = _static("index.html").decode("utf-8").replace("{{CSRF_TOKEN}}", csrf_token)
        resp = HTMLResponse(html)
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        resp.set_cookie("architekt_session", session_token, httponly=True, samesite="strict", path="/")
        return resp

    @app.get("/static/{name:path}")
    def static(name: str):
        if name not in static_names:  # names come from the packaged folder listing, never from the path
            return error(404, "not_found", "no such file")
        ext = name[name.rfind("."):]
        resp = Response(_static(name), media_type=STATIC_TYPES[ext])
        if name.startswith("assets/"):
            resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return resp

    @app.get("/healthz")
    def health():
        return {"ok": True, "version": __version__, "catalog_digest": studio.catalog.digest}

    @app.get("/v1/health")
    def health_detail():
        h = studio.store.health()
        return {"ok": h["integrity"] == "ok", "version": __version__, "catalog_digest": studio.catalog.digest,
                "jobs_worker": bool(runner._thread and runner._thread.is_alive()), **h}

    # ---- catalog and templates ----------------------------------------------
    @app.get("/v1/catalog")
    def catalog():
        return studio.catalog.summary()

    @app.get("/v1/templates")
    def templates():
        from .templates import list_templates

        return {"templates": list_templates()}

    # ---- projects --------------------------------------------------------------
    @app.get("/v1/projects")
    def projects(archived: bool = False):
        return {"projects": studio.store.list_projects(include_archived=archived)}

    @app.post("/v1/projects", status_code=201)
    async def create_project(request: Request):
        doc = await body(request)
        return studio.create_project(doc.get("title", "Untitled design"), doc.get("template"), doc.get("graph"), doc.get("layout"))

    @app.get("/v1/projects/{pid}")
    def project(pid: str):
        return studio.project_view(pid)

    @app.post("/v1/projects/{pid}/duplicate", status_code=201)
    async def duplicate(pid: str, request: Request):
        doc = await body(request)
        return studio.duplicate_project(pid, doc.get("title") or "Copy")

    @app.post("/v1/projects/{pid}/archive")
    async def archive(pid: str, request: Request):
        doc = await body(request)
        return studio.store.archive_project(pid, bool(doc.get("archived", True)))

    @app.post("/v1/projects/{pid}/delete")
    async def delete(pid: str, request: Request):
        doc = await body(request)
        studio.store.delete_project(pid, doc.get("confirm_title", ""))
        return {"deleted": pid}

    @app.get("/v1/projects/{pid}/revisions")
    def revisions(pid: str):
        return {"revisions": studio.store.list_revisions(pid)}

    @app.post("/v1/projects/{pid}/revisions", status_code=201)
    async def save(pid: str, request: Request):
        doc = await body(request)
        rev = studio.save_revision(pid, doc.get("expected_head"), doc.get("graph"), doc.get("layout"), doc.get("message", "Saved"))
        return rev

    @app.post("/v1/projects/{pid}/restore", status_code=201)
    async def restore(pid: str, request: Request):
        doc = await body(request)
        return studio.restore_revision(pid, doc.get("revision_id", ""), doc.get("expected_head"))

    # ---- revisions and analyses -------------------------------------------------
    @app.get("/v1/revisions/{rid}")
    def revision(rid: str):
        return studio.store.get_revision(rid)

    @app.get("/v1/revisions/{rid}/diff")
    def rev_diff(rid: str, against: str):
        return studio.diff(against, rid)

    @app.post("/v1/validate-draft")
    async def validate_draft(request: Request):
        doc = await body(request)
        return studio.validate_draft(doc.get("graph"))

    @app.post("/v1/revisions/{rid}/analyses", status_code=201)
    async def analyses(rid: str, request: Request):
        doc = await body(request)
        kind = doc.get("kind")
        if kind == "validation":
            return studio.validate_revision(rid)
        if kind == "scenarios":
            return studio.run_scenarios(rid)
        if kind == "cost":
            return studio.estimate_cost(rid, doc.get("assumptions"), doc.get("rate_card"))
        raise InvalidInput("kind must be validation, scenarios or cost", path="$.kind")

    @app.get("/v1/analyses/{aid}")
    def analysis(aid: str):
        return studio.store.get_analysis(aid)

    @app.get("/v1/rate-card")
    def rate_card():
        from .service import default_rate_card

        return default_rate_card()

    @app.post("/v1/revisions/{rid}/exports", status_code=201)
    async def export(rid: str, request: Request):
        doc = await body(request)
        return studio.export(rid, doc.get("analysis_id", ""))

    @app.get("/v1/artifacts/{art_id}")
    def artifact(art_id: str):
        return studio.store.get_artifact(art_id)

    @app.get("/v1/artifacts/{art_id}/download")
    def download(art_id: str):
        art = studio.store.get_artifact(art_id)
        data = studio.store.artifact_bytes(art_id)
        name = f"architekt-{art['manifest']['provider']}-{art['content_sha256'][:12]}.zip"
        return Response(data, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.post("/v1/artifacts/{art_id}/validate")
    def validate_artifact(art_id: str):
        return studio.validate_artifact(art_id)

    @app.get("/v1/revisions/{rid}/report", response_class=HTMLResponse)
    def html_report(rid: str):
        resp = HTMLResponse(studio.report_html(rid))
        resp.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; img-src data:"
        return resp

    @app.post("/v1/revisions/{rid}/notes", status_code=201)
    async def add_note(rid: str, request: Request):
        doc = await body(request)
        return studio.store.add_note(rid, doc.get("note"), doc.get("node_id"))

    @app.get("/v1/revisions/{rid}/notes")
    def notes(rid: str):
        return {"notes": studio.store.list_notes(rid)}

    # ---- 1.0 additions -----------------------------------------------------------
    @app.get("/v1/rules")
    def rules():
        return {"rules": studio.rules()}

    @app.get("/v1/catalogs")
    def catalogs():
        return {"current": studio.catalog.digest, "catalogs": studio.store.list_catalogs()}

    @app.get("/v1/projects/{pid}/catalog-drift")
    def drift(pid: str):
        return studio.catalog_drift(pid)

    @app.post("/v1/projects/{pid}/migrate-catalog", status_code=201)
    async def migrate(pid: str, request: Request):
        doc = await body(request)
        return studio.migrate_catalog(pid, doc.get("expected_head", ""))

    @app.post("/v1/layout")
    async def tidy(request: Request):
        doc = await body(request)
        return studio.tidy_layout(doc.get("graph"))

    @app.post("/v1/netplan/suggest")
    async def suggest(request: Request):
        doc = await body(request)
        return studio.suggest_cidr(doc.get("graph"), doc.get("container_id"), doc.get("prefix_length", 24), doc.get("outer"))

    @app.post("/v1/revisions/{rid}/sweep", status_code=201)
    def sweep(rid: str):
        return studio.run_sweep(rid)

    @app.post("/v1/cost/compare")
    async def cost_compare(request: Request):
        doc = await body(request)
        return studio.compare_cost(doc.get("a", ""), doc.get("b", ""), doc.get("assumptions"), doc.get("rate_card"))

    @app.get("/v1/revisions/{rid}/design")
    def design(rid: str):
        d = studio.export_design(rid)
        return JSONResponse(d, headers={"Content-Disposition": f'attachment; filename="architekt-design-{rid[:8]}.json"'})

    @app.post("/v1/import", status_code=201)
    async def import_design(request: Request):
        raw = await request.body()
        return studio.import_design(raw)

    @app.get("/v1/revisions/{rid}/report.md")
    def md_report(rid: str):
        return Response(studio.report_markdown(rid), media_type="text/markdown; charset=utf-8")

    @app.get("/v1/revisions/{rid}/diagram.svg")
    def svg_report(rid: str):
        resp = Response(studio.report_svg(rid), media_type="image/svg+xml")
        resp.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'"
        return resp

    @app.post("/v1/jobs", status_code=202)
    async def submit_job(request: Request):
        doc = await body(request)
        params = {k: v for k, v in doc.items() if k in ("revision_id", "artifact_id")}
        job, created = studio.submit_job(doc.get("kind", ""), params, request.headers.get("idempotency-key"))
        runner.notify()
        return JSONResponse({**job, "created": created}, status_code=202 if created else 200)

    @app.get("/v1/jobs")
    def list_jobs(limit: int = 50):
        return {"jobs": studio.store.list_jobs(limit)}

    @app.get("/v1/jobs/{jid}")
    def get_job(jid: str):
        return studio.store.get_job(jid)

    @app.post("/v1/jobs/{jid}/cancel")
    def cancel_job(jid: str):
        return studio.store.cancel_job(jid)

    @app.get("/v1/bundles/{sha}")
    def bundle(sha: str):
        data = studio.bundle_bytes(sha)
        return Response(data, media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="architekt-report-{sha[:12]}.zip"'})

    return app
