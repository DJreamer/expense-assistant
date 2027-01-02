"""Unified enterprise development app, sharing M07 identities and evidence routes."""

import os

from knowledge_ingestion.db import engine
from knowledge_ingestion.reader import Reader
from knowledge_ingestion.web import create_app as finance_app
from policy_retrieval.service import PolicyService
from policy_retrieval.web import attach


def create_app(db=None, auth=None):
    db = db or engine()
    app = finance_app(db, auth)
    app.title = "Expense Assistant · M07 + M08"
    service = PolicyService(Reader(db))
    app.state.policy = service
    if os.getenv("M08_DEBUG") == "1":
        attach(app, service)
    return app
