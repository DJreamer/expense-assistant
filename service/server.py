"""运行 python -B server.py 后打开 http://127.0.0.1:8765/ 。仅本地教学使用。"""

import argparse, uuid, re, threading, time, webbrowser
from pathlib import Path
from typing import Literal, Annotated
import uvicorn
from fastapi import FastAPI, Header, Depends, File, UploadFile, Form, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from pydantic import BaseModel, ConfigDict, Field
from ledger import Lab, Problem, initialize, require, HERE, PARTS
from runtime import Runtime
from policy import QUESTIONS
from documents import DATA


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Scenario(Strict):
    scenario: Literal["normal", "lost", "before", "verify_timeout"] = "normal"


class Message(Strict):
    client_id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    intent: Literal["prepare", "query"]
    task_id: int | None = Field(None, gt=0)
    revision: int | None = Field(None, gt=0)
    invoice: str | None = Field(None, min_length=1, max_length=64)
    folio: str | None = Field(None, min_length=1, max_length=64)
    question: str | None = Field(None, min_length=1, max_length=160)


class Confirmation(Strict):
    version: int = Field(gt=0)


def create_app(root=None, live=False):
    root = Path(root or HERE / "var")
    web = FastAPI(title="差旅费控助手 · 本地演示", version="1.0", docs_url=None, redoc_url=None)
    web.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"]
    )

    def session(x_lab: Annotated[str, Header()]):
        require(re.fullmatch("[a-f0-9]{32}", x_lab), "LAB_NOT_FOUND", 404)
        return Lab(root / x_lab)

    @web.exception_handler(Problem)
    async def problem(request: Request, exc: Problem):
        return JSONResponse(status_code=exc.status, content={"detail": exc.code})

    @web.middleware("http")
    async def limit(request: Request, call_next):
        if request.method == "POST":
            origin = request.headers.get("origin")
            if origin and origin != str(request.base_url).rstrip("/"):
                return JSONResponse({"detail": "ORIGIN_DENIED"}, 403)
            if (
                not request.headers.get("content-length", "").isdigit()
                or int(request.headers["content-length"]) > 550000
            ):
                return JSONResponse({"detail": "LIMIT_OR_LENGTH_REQUIRED"}, 413)
        r = await call_next(request)
        r.headers["Cache-Control"] = "no-store"
        return r

    @web.get("/", include_in_schema=False)
    def index():
        return FileResponse(HERE / "web" / "index.html")

    @web.get("/samples/{name}", include_in_schema=False)
    def sample(name: str):
        require(
            name in ["training.pdf", "scan.png", "lodging-v1.pdf", "lodging-v2.pdf"], "NO_FILE", 404
        )
        return FileResponse(DATA / name)

    @web.get("/api/info")
    def info():
        return {"live": live, "questions": QUESTIONS}

    @web.post("/api/labs", status_code=201)
    def new_lab(p: Scenario):
        code = uuid.uuid4().hex
        initialize(root / code, p.scenario)
        return {"lab": code, "scenario": p.scenario}

    @web.post("/api/files")
    def ingest(
        part: Annotated[str, Form()], file: Annotated[UploadFile, File()], lab=Depends(session)
    ):
        return lab.upload(part, file.file.read(550001))

    @web.post("/api/runs")
    def run(p: Message, lab=Depends(session)):
        return Runtime(lab, live).execute(p.model_dump(exclude_unset=True))

    @web.post("/api/tasks/{task_id}/confirm")
    def confirm(task_id: int, p: Confirmation, lab=Depends(session)):
        return lab.confirm(task_id, p.version)

    @web.post("/api/tasks/{task_id}/reconcile")
    def reconcile(task_id: int, lab=Depends(session)):
        return lab.reconcile(task_id)

    @web.get("/api/state")
    def state(lab=Depends(session)):
        return lab.state()

    @web.get("/api/observer")
    def observer(lab=Depends(session)):
        # 仅供演示对照。业务系统不从此接口决定能否重发。
        return dict(simulated_orders=lab.finance.count())

    return web


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--root", type=Path, default=HERE / "var")
    p.add_argument("--live", action="store_true", help="启用额外的本地 BGE 模型与 PGlite")
    p.add_argument("--open", action="store_true", help="服务启动后用默认浏览器打开本机页面")
    arg = p.parse_args()
    server = uvicorn.Server(
        uvicorn.Config(
            create_app(arg.root, arg.live), host="127.0.0.1", port=arg.port, log_level="info"
        )
    )
    if arg.open:

        def show():
            for _ in range(180):
                if server.started:
                    webbrowser.open(f"http://127.0.0.1:{arg.port}/")
                    break
                time.sleep(0.1)

        threading.Thread(target=show, daemon=True).start()
    server.run()
