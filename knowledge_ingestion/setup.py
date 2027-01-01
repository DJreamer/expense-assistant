"""Create local identities, or pass --download to install only the pinned ONNX model."""

import argparse
import hashlib
import json
import os
import secrets
from pathlib import Path

import httpx

from .db import home
from .indexing import FILES, MODEL


def init():
    root = home()
    root.mkdir(exist_ok=True, parents=True)
    f = root / "access.json"
    if not f.exists():
        users = [
            {
                "name": name,
                "role": role,
                "scope": "demo",
                "token": secrets.token_urlsafe(24),
            }
            for name, role in (("finance", "admin"), ("employee", "reader"))
        ]
        with os.fdopen(
            os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
            "w",
            encoding="utf8",
        ) as handle:
            json.dump(
                {"secret": secrets.token_hex(32), "users": users}, handle, indent=2
            )
    print("本地登录口令文件，请妥善保管：", f)


def download():
    root = Path(os.getenv("M07_MODEL_DIR", "models/embed"))
    root.mkdir(exist_ok=True, parents=True)
    repo, rev = MODEL.split("@")
    for name, sha in FILES.items():
        target = root / name
        if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() == sha:
            continue
        url = (
            f"https://huggingface.co/{repo}/resolve/{rev}/"
            + ("onnx/" if name.endswith("onnx") else "")
            + name
        )
        r = httpx.get(url, follow_redirects=True, timeout=120)
        r.raise_for_status()
        if hashlib.sha256(r.content).hexdigest() != sha:
            raise ValueError(f"{name} 文件摘要不匹配")
        target.write_bytes(r.content)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--download", action="store_true")
    if p.parse_args().download:
        download()
    else:
        init()
