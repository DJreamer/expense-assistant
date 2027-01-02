"""Finance workspace and M08 read boundary. Use uvicorn knowledge_ingestion.web:create_app --factory."""

import io
import json
import os
import secrets
from datetime import date
from pathlib import Path
from threading import Lock
from typing import Annotated

import pdfplumber
from fastapi import Depends, FastAPI, File, Form, Query, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from starlette.middleware.sessions import SessionMiddleware

from . import catalog, published, release, worker
from .db import (
    Problem,
    audit,
    check,
    current,
    digest,
    engine,
    home,
    items,
    one,
    rows,
    snapshot,
)
from .domain import TAGS, Batch, Decision, Edit, Registration, ReleaseRequest

ROOT = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=ROOT / "templates")
render_lock = Lock()


def view(req, name, **context):
    return templates.TemplateResponse(request=req, name=name, context=context)


def authenticate(req, token):
    if token and token.isascii():
        for person in req.app.state.auth["users"]:
            if person["token"] and secrets.compare_digest(person["token"], token):
                return {k: person[k] for k in ("name", "scope", "role")}
    return None


def identity(req: Request):
    auth = req.headers.get("authorization", "")
    if auth:
        u = (
            authenticate(req, auth.removeprefix("Bearer "))
            if auth.startswith("Bearer ")
            else None
        )
    else:
        u = next(
            (
                {k: p[k] for k in ("name", "scope", "role")}
                for p in req.app.state.auth["users"]
                if p["name"] == req.session.get("name")
                and digest(p["token"]) == req.session.get("key")
            ),
            None,
        )
    check(u, "请先登录", 401)
    return u


require_login = Depends(identity)


def admin(user=require_login):
    check(user["role"] == "admin", "仅财务管理员可用", 403)
    return user


require_admin = Depends(admin)


def create_app(db=None, auth=None):
    app = FastAPI(title="Expense Assistant · M07", version="0.1.0")
    app.state.auth = auth or json.loads((home() / "access.json").read_text("utf8"))
    check(len(app.state.auth["secret"]) >= 32, "请配置独立会话密钥")
    db = db or engine()
    app.add_middleware(
        SessionMiddleware,
        secret_key=app.state.auth["secret"],
        session_cookie="m07_session",
        same_site="strict",
        https_only=os.getenv("M07_SECURE_COOKIE") == "1",
        max_age=8 * 3600,
    )
    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")

    @app.middleware("http")
    async def protect(req, call_next):
        if (
            req.method not in {"GET", "HEAD", "OPTIONS"}
            and "authorization" not in req.headers
            and req.headers.get("origin") != str(req.base_url).rstrip("/")
        ):
            return JSONResponse({"detail": "请从本站发起操作"}, 403)
        res = await call_next(req)
        res.headers["Cache-Control"] = "private, no-store"
        res.headers["X-Content-Type-Options"] = "nosniff"
        res.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' blob:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
        )
        return res

    @app.exception_handler(Problem)
    async def business_error(req, error):
        if error.status == 401 and "text/html" in req.headers.get("accept", ""):
            return RedirectResponse("/login", 303)
        return JSONResponse({"detail": str(error)}, error.status)

    @app.exception_handler(IntegrityError)
    async def conflict(req, error):
        return JSONResponse(
            {"detail": "记录冲突或缺少引用，请刷新数据后重新核对。"}, 409
        )

    @app.get("/login")
    def login(req: Request):
        return view(req, "login.html")

    @app.post("/login")
    def start(req: Request, token: str = Form(...)):
        u = authenticate(req, token.strip())
        if not u:
            return view(req, "login.html", error="口令无效，请检查本地身份配置。")
        req.session.update(name=u["name"], key=digest(token.strip()))
        return RedirectResponse("/" if u["role"] == "admin" else "/lookup", 303)

    @app.post("/logout")
    def logout(req: Request):
        req.session.clear()
        return RedirectResponse("/login", 303)

    def dashboard_data(conn):
        return rows(
            conn,
            """SELECT s.id,s.state,s.created,d.code,d.title,d.kind,v.version,v.id AS vid,
            v.starts,v.ends,v.scope,v.pages,j.stage,j.status,j.error,j.id AS job,
            (SELECT min(details->>'stop_from') FROM policy_review WHERE snapshot_id=s.id AND action='STOP') AS stop_from,
            (SELECT count(*) FROM policy_chunk c WHERE c.snapshot_id=s.id AND c.included) AS selected
            FROM ingestion_snapshot s JOIN policy_version v ON v.id=s.version_id
            JOIN policy_document d ON d.id=v.document_id
            LEFT JOIN LATERAL(SELECT * FROM ingestion_job j WHERE j.snapshot_id=s.id
            ORDER BY id DESC LIMIT 1) j ON true ORDER BY s.id DESC""",
        )

    @app.get("/")
    @app.get("/list")
    def dashboard(req: Request, u=require_admin):
        with db.connect() as conn:
            docs = dashboard_data(conn)
            return view(
                req,
                "list.html" if req.url.path == "/list" else "home.html",
                user=u,
                docs=docs,
                active=current(conn),
                pending=sum(d["state"] == "REVIEW" for d in docs),
                count=sum(d["state"] == "PUBLISHED" for d in docs),
            )

    @app.get("/review/{sid}")
    def review(req: Request, sid: int, u=require_admin):
        with db.connect() as conn:
            s = snapshot(conn, sid)
            return view(
                req, "review.html", user=u, s=s, tags=sorted(TAGS), active=current(conn)
            )

    @app.get("/api/snapshots")
    def listing(u=require_admin):
        with db.connect() as conn:
            return {"active": current(conn), "snapshots": dashboard_data(conn)}

    @app.post("/api/snapshots")
    def upload(
        file: Annotated[UploadFile, File()],
        metadata: Annotated[str, Form()],
        u=require_admin,
    ):
        try:
            meta = Registration.model_validate_json(metadata)
        except ValidationError as exc:
            raise Problem(exc.errors()[0]["msg"], 422) from exc
        data = file.file.read(catalog.MAX_BYTES + 1)
        with db.begin() as conn:
            return catalog.register(conn, u["name"], meta, file.filename or "", data)

    @app.get("/api/snapshots/{sid}")
    def get_snapshot(sid: int, u=require_admin):
        with db.connect() as conn:
            s = snapshot(conn, sid)
            cs = items(conn, sid)
            old = release.prior(conn, s["baseline"])
            job = rows(
                conn,
                """SELECT id,stage,status,error,attempts,updated FROM ingestion_job
                WHERE snapshot_id=:s ORDER BY id DESC""",
                s=sid,
            )
            reviews = rows(
                conn,
                "SELECT * FROM policy_review WHERE snapshot_id=:s ORDER BY id DESC",
                s=sid,
            )
            return {
                "snapshot": s,
                "active": current(conn),
                "chunks": cs,
                "jobs": job,
                "reviews": reviews,
                "targets": catalog.available(conn, s),
                "notices": release.notices(old, s),
            }

    @app.get("/api/snapshots/{sid}/preview")
    @app.post("/api/snapshots/{sid}/preview")
    def preview(sid: int, day: date, data: Decision | None = None, u=require_admin):
        with db.connect() as conn:
            s = snapshot(conn, sid)
            if data:
                check(
                    s["revision"] == data.revision
                    and s["state"] in ("REVIEW", "REJECTED"),
                    "请刷新当前快照",
                )
                s["decisions"] = data.carry
            before = release.prior(conn, s["baseline"])
            after = release.plan(conn, s, items(conn, sid))
            changed = [e for e in after if e not in before]
            previous = [e for e in before if e not in after]
            ids = {e.cid for e in changed + previous}
            bodies = rows(
                conn,
                "SELECT id,body FROM policy_chunk WHERE id=ANY(CAST(:ids AS bigint[]))",
                ids="{" + ",".join(map(str, ids)) + "}",
            )
            return {
                "prior": len(before),
                "next": len(after),
                "changes": changed,
                "previous": previous,
                "bodies": {b["id"]: b["body"] for b in bodies},
                "effective": [e for e in after if e.covers(day) and not e.removed],
            }

    @app.get("/api/snapshots/{sid}/source/{bid}")
    def source(sid: int, bid: int, u=require_admin):
        with db.connect() as conn:
            s = snapshot(conn, sid)
            return one(
                conn,
                """SELECT page,original,box,grid FROM policy_source_block
                WHERE id=:b AND version_id=:v""",
                b=bid,
                v=s["version_id"],
            )

    @app.get("/api/snapshots/{sid}/page/{n}")
    def page(sid: int, n: int, u=require_admin):
        with db.connect() as conn:
            s = snapshot(conn, sid)
        check(0 < n <= s["pages"], "页码无效", 404)
        path = catalog.file_path(s["digest"])
        check(
            path.is_file() and digest(path.read_bytes()) == s["digest"],
            "原件损坏或丢失",
        )
        with render_lock, pdfplumber.open(path) as pdf:
            p = pdf.pages[n - 1]
            img = p.to_image(width=1150).original
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            return Response(
                buf.getvalue(),
                media_type="image/png",
                headers={"X-Page-Width": str(p.width), "X-Page-Height": str(p.height)},
            )

    @app.post("/api/jobs/{jid}/retry")
    def retry(jid: int, u=require_admin):
        with db.begin() as conn:
            result = worker.retry(conn, jid)
            j = one(conn, "SELECT snapshot_id FROM ingestion_job WHERE id=:i", i=jid)
            audit(conn, j["snapshot_id"], u["name"], "RETRY", "人工重试", job=jid)
            return result

    @app.put("/api/snapshots/{sid}/items/{cid}")
    def update(sid: int, cid: int, data: Edit, u=require_admin):
        with db.begin() as conn:
            return catalog.edit(conn, sid, cid, u["name"], data)

    @app.post("/api/snapshots/{sid}/release")
    def apply(sid: int, data: ReleaseRequest, u=require_admin):
        with db.begin() as conn:
            return release.publish(conn, sid, u["name"], data)

    @app.post("/api/snapshots/{sid}/{action}")
    def decision(sid: int, action: str, data: Decision, u=require_admin):
        with db.begin() as conn:
            if action == "revise":
                return catalog.revise(conn, sid, u["name"], data)
            if action == "rebase":
                return release.rebase(conn, sid, u["name"], data)
            check(action in ("approve", "reject"), "未知操作", 404)
            return release.decide(conn, sid, u["name"], data, action == "approve")

    @app.get("/lookup")
    def lookup(req: Request, u=require_login):
        with db.connect() as conn:
            return view(
                req, "lookup.html", user=u, active=current(conn), today=date.today()
            )

    @app.get("/api/published")
    def lookup_api(
        day: date, fee: str, grade: str = "", city: str = "", u=require_login
    ):
        with db.connect() as conn:
            return published.select(conn, u["scope"], day, fee, grade, city)

    @app.post("/api/published/batch")
    def batch(data: Batch, u=require_login):
        # Only resolve the current release once, even if a publication races this request.
        with db.connect() as conn:
            rid = current(conn)
            return {
                "release_id": rid,
                "lines": [
                    published.select(conn, u["scope"], **line.model_dump(), rid=rid)
                    for line in data.lines
                ],
            }

    @app.get("/api/search")
    def search(
        day: date,
        q: str = Query(min_length=1, max_length=160),
        semantic: bool = False,
        u=require_login,
    ):
        with db.connect() as conn:
            return published.search(conn, u["scope"], day, q, semantic)

    @app.get("/api/evidence/{rid}/{entry}")
    def evidence(rid: int, entry: int, u=require_login):
        with db.connect() as conn:
            return published.evidence(conn, rid, entry, u["scope"])

    @app.get("/health")
    def health():
        with db.connect() as conn:
            current(conn)
        if hasattr(app.state, "policy"):
            return {
                "ok": True,
                "policy_reader": "available",
                "optional_generation": "configured"
                if app.state.policy.settings.llm_url
                else "disabled",
            }
        return {"ok": True}

    return app
