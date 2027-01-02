"""S01-compatible, opt-in, no tools, no credentials or employee profile in the prompt."""

import asyncio
import json
import re

import httpx

from ..config import ROOT


def redact(text):
    return re.sub(
        r"(?i)(?:[\w.+-]+@[\w.-]+|(?:工号|姓名|员工号|身份证|手机号|真实姓名)\s*[：:]?\s*[^，。；\s]+|\d{7,}|https?://\S+)",
        "[已移除]",
        text,
    )


class Model:
    def __init__(self, settings, transport=None):
        self.settings = settings
        self.transport = transport
        self.limit = asyncio.Semaphore(3)

    async def call(self, task, payload, trace):
        s = self.settings
        if not s.llm_url or trace.calls >= 2:
            return None
        data = json.dumps(payload, ensure_ascii=False)
        if len(data) > 6000:
            return None
        trace.calls += 1
        try:
            prompt = (ROOT / "prompts" / (task + ".md")).read_text("utf8")
            async with (
                asyncio.timeout(s.model_timeout),
                self.limit,
                httpx.AsyncClient(
                    transport=self.transport, timeout=s.model_timeout, trust_env=False
                ) as client,
            ):
                response = await client.post(
                    s.llm_url,
                    headers={"Authorization": "Bearer " + s.api_key},
                    json={
                        "model": s.llm_model,
                        "temperature": 0,
                        "max_tokens": 1500,
                        "response_format": {"type": "json_object"},
                        "messages": [
                            {"role": "system", "content": prompt},
                            {"role": "user", "content": data},
                        ],
                    },
                )
            response.raise_for_status()
            result = response.json()
            trace.tokens += max(0, int(result.get("usage", {}).get("total_tokens", 0)))
            value = json.loads(result["choices"][0]["message"]["content"])
            if isinstance(value, dict):
                return value
        except (
            httpx.HTTPError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            IndexError,
            TimeoutError,
        ):
            pass
        trace.warn("MODEL_UNAVAILABLE", retryable=True)
        return None
