import pytest

from knowledge_ingestion.tests.test_database import db

__all__ = ["db"]


@pytest.fixture(autouse=True)
def offline_models(monkeypatch):
    # Unit, integration and fixed regressions must never call a configured live endpoint.
    for name in (
        "M08_ALLOW_MODEL",
        "M08_LLM_URL",
        "M08_LLM_KEY",
        "M08_LLM_MODEL",
        "M08_TIMEOUT",
    ):
        monkeypatch.delenv(name, raising=False)
