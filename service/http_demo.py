"""创建临时空间，真实发送 HTTP 请求，重启 Uvicorn，再查原单。无需访问外网。"""

from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import argparse, os, sys, socket, time, subprocess, json
import httpx

ROOT = Path(__file__).resolve().parent


@contextmanager
def serving(root, live=False):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    url = "http://127.0.0.1:" + str(port)
    args = [sys.executable, "-B", str(ROOT / "server.py"), "--root", str(root), "--port", str(port)]
    if live:
        args.append("--live")
    server = subprocess.Popen(args, stdout=subprocess.DEVNULL, cwd=ROOT)
    try:
        with httpx.Client(base_url=url, trust_env=False, timeout=60) as c:
            for _ in range(180):
                if server.poll() is not None:
                    raise RuntimeError("服务未启动")
                try:
                    if c.get("/api/info").status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                time.sleep(0.1)
            else:
                raise TimeoutError("服务启动超时")
            yield c, url
    finally:
        if server.poll() is None:
            server.terminate()
            try:
                server.wait(5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


def upload(client, part):
    fn = "scan.png" if part == "scan" else "training.pdf"
    mime = "image/png" if part == "scan" else "application/pdf"
    return (
        client.post(
            "/api/files",
            data={"part": part},
            files={"file": (fn, (ROOT / "samples" / fn).read_bytes(), mime)},
        )
        .raise_for_status()
        .json()["file_id"]
    )


def experiment(case, live=False):
    log = []

    def mark(label, **data):
        print(label, *(str(v) for v in data.values()))
        log.append(dict(step=label, **data))

    with TemporaryDirectory() as root:
        with serving(root, live) as (c, url):
            key = c.post("/api/labs", json={"scenario": case}).raise_for_status().json()["lab"]
            c.headers["X-Lab"] = key
            f, h = upload(c, "invoice"), upload(c, "folio_a")
            mark("上传 2 个附件", tables=c.get("/api/state").json()["counts"])
            p = dict(intent="prepare", client_id="m1", invoice=f, folio=h)
            draft = c.post("/api/runs", json=p).raise_for_status().json()
            assert draft["task"]["state"] == "WAIT_CONFIRM" and draft["rounds"] == 3
            mark(
                "准备草稿",
                tools=draft["trace"],
                runtime=draft["runtime"],
                llm_requests=draft["llm_requests"],
            )
            assert c.post("/api/runs", json=p).json()["replayed"]
            mark("同一消息重投", tables=c.get("/api/state").json()["counts"])
            q = c.get("/api/info").json()["questions"]["limit"]
            answer = (
                c.post(
                    "/api/runs", json=dict(intent="query", question=q, client_id="m2", task_id=1)
                )
                .raise_for_status()
                .json()
            )
            assert (
                answer["task"] == draft["task"]
                and "400 元" in answer["answer"]["evidence"][0]["quote"]
            )
            mark("只读插问，任务快照不变", rounds=answer["rounds"], answer=answer["answer"])
            for label in ("第一次确认", "同一版再次确认"):
                item = c.post("/api/tasks/1/confirm", json={"version": 1}).raise_for_status().json()
                expect = "SUBMITTED" if case == "normal" else "RECONCILING"
                assert item["state"] == expect
                mark(
                    label,
                    request_id=item["request_id"],
                    status=item["state"],
                    receipt=item["receipt"],
                )
            assert c.get("/api/state").json()["counts"]["actions"] == 1
        mark("旧服务进程退出，保留两份数据库")
        with serving(root, live) as (c, url):
            c.headers["X-Lab"] = key
            v = c.get("/api/state").raise_for_status().json()
            assert v["tasks"][0]["request_id"] == item["request_id"]
            final = c.post("/api/tasks/1/reconcile").raise_for_status().json()
            count = c.get("/api/observer").json()["simulated_orders"]
            assert final["state"] == ("RECONCILING" if case == "before" else "SUBMITTED")
            assert final["receipt"] == (None if case == "before" else "R1")
            assert count == (0 if case == "before" else 1)
            end = c.get("/api/state").json()
            mark(
                "重启后查单",
                state=final["state"],
                receipt=final["receipt"],
                orders=count,
                tables=end["counts"],
            )
            log.append({"events": end["events"]})
    return log


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--case", choices=["normal", "lost", "before"], default="lost")
    p.add_argument("--live", action="store_true")
    p.add_argument("--write", type=Path)
    a = p.parse_args()
    result = experiment(a.case, a.live)
    if a.write:
        a.write.write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
