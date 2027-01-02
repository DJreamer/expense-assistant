"""The optional benchmark runs only against an isolated M07 test schema."""

import hashlib
import os
from pathlib import Path

import pytest

from knowledge_ingestion.db import run
from knowledge_ingestion.samples import notice
from knowledge_ingestion.tests.test_database import apply, approve, edit, step, upload
from policy_retrieval.evaluation.scenarios import evaluate, load_cases
from policy_retrieval.evidence import CONFIG

from .test_database import publish_public_fixture


def test_case_counts():
    dev = load_cases("dev")
    holdout = load_cases("test")
    assert (len(dev), len(holdout)) == (140, 60)
    assert len({row["id"] for row in dev + holdout}) == 200


@pytest.mark.skipif(
    not all(
        os.getenv(k)
        for k in (
            "M07_MODEL_DIR",
            "M07_SAMPLE",
            "M07_TEST_DATABASE_URL",
            "M08_EVALUATE",
        )
    ),
    reason="opt-in 24-page policy evaluation",
)
def test_fixed_cases(db):
    path = Path(os.environ["M07_SAMPLE"])
    assert hashlib.sha256(path.read_bytes()).hexdigest() == CONFIG["document_sha256"]
    publish_public_fixture(db, path)
    with db.connect() as conn:
        base_id = run(conn, "SELECT id FROM policy_version").scalar_one()
    sid = upload(db, notice(), base_id=base_id)["snapshot_id"]
    step(db)
    edit(db, sid, "REPLACE", "HOTEL:其他:T1")
    approve(db, sid)
    apply(db, sid)
    failures = []
    for split in os.environ["M08_EVALUATE"].split(","):
        assert split in {"dev", "test"}
        for strategy in os.getenv("M08_STRATEGIES", "auto").split(","):
            report = evaluate(db, split, strategy, Path("var/m08-eval"))
            print(
                split, strategy, report["passed"], report["total"], report["failures"]
            )
            failures += report["failures"]
    assert not failures
