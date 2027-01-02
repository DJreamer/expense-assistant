import json
import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).parent


def resource(name):
    return json.loads((ROOT / "resources" / name).read_text("utf8"))


@dataclass(frozen=True)
class Settings:
    candidates: int = 8
    rrf_k: int = 60
    deadline: float = 15
    model_timeout: float = 6
    history_seconds: int = 1800
    strategy: str = "auto"
    llm_url: str = ""
    llm_model: str = ""
    api_key: str = field(default="", repr=False)

    def __post_init__(self):
        if not (
            1 <= self.candidates <= 50
            and self.rrf_k > 0
            and 0 < self.deadline <= 120
            and 0 < self.model_timeout <= 60
        ):
            raise ValueError("无效检索预算")
        if self.strategy not in ("auto", "lexical", "vector", "hybrid"):
            raise ValueError("无效策略")
        if self.llm_url and not (
            self.llm_url.startswith("https://") and self.llm_model and self.api_key
        ):
            raise ValueError("启用生成须配置完整 HTTPS 地址、模型和凭据")

    @classmethod
    def from_env(cls):
        enabled = os.getenv("M08_ALLOW_MODEL") == "1"
        if enabled and not os.getenv("M08_LLM_URL"):
            raise ValueError("启用生成须配置 M08_LLM_URL")
        return cls(
            llm_url=os.getenv("M08_LLM_URL", "") if enabled else "",
            llm_model=os.getenv("M08_LLM_MODEL", "") if enabled else "",
            api_key=os.getenv("M08_LLM_KEY", "") if enabled else "",
            deadline=float(os.getenv("M08_TIMEOUT", "15")),
        )
