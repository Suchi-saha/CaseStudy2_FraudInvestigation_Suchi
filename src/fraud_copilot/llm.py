"""Model adapters (OpenRouter, OpenAI-compatible chat API) and the model router.

Model A (cheap, fast) and Model B (stronger) are selected per alert by router.route().
Failures are simulated with COPILOT_FAIL_TOOLS=llm:A or llm:B.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from .tools import _failure_set


class LLMError(Exception):
    pass


def chat(model_id: str, system: str, user: str, temperature: float, timeout_s: float,
         base_url: str, max_tokens: int = 1200) -> str:
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        raise LLMError("OPENROUTER_API_KEY is not set")
    body = json.dumps({
        "model": model_id,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }).encode()
    req = urllib.request.Request(f"{base_url.rstrip('/')}/chat/completions", data=body,
                                 headers={"Authorization": f"Bearer {key}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            payload = json.loads(resp.read())
        choice = payload["choices"][0]
        content = choice["message"].get("content") or ""
    except (urllib.error.URLError, TimeoutError, KeyError, IndexError, ValueError) as exc:
        raise LLMError(f"{model_id} call failed: {exc}") from exc
    if not content.strip():
        # e.g. a reasoning model used its whole token budget and returned no text
        raise LLMError(f"{model_id} returned empty content (finish={choice.get('finish_reason')})")
    return content


class ModelRouter:
    """Policy: send an alert to Model B when it is high risk, otherwise Model A.

    Why: Model B costs more, so it is reserved for alerts where a weak brief would
    hurt most (a high-risk merchant or a large amount). Everything else goes to Model A.
    """

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.models = {"A": cfg["llm"]["model_a"], "B": cfg["llm"]["model_b"]}

    def route(self, merchant_risk: float | None, amount: float) -> tuple[str, str]:
        r = self.cfg["router"]
        if merchant_risk is not None and merchant_risk >= r["merchant_risk_threshold"]:
            return "B", f"merchant risk {merchant_risk} >= {r['merchant_risk_threshold']}"
        if amount >= r["amount_threshold_usd"]:
            return "B", f"amount {amount} >= {r['amount_threshold_usd']}"
        return "A", "routine alert"

    def call(self, key: str, system: str, user: str, temperature: float,
             failures: set[str] | None = None) -> str:
        if f"llm:{key}" in _failure_set(failures):
            raise LLMError(f"Model {key} unavailable (simulated outage)")
        return chat(self.models[key], system, user, temperature,
                    self.cfg["llm"]["timeout_s"], self.cfg["llm"]["base_url"])

    def other(self, key: str) -> str:
        return "A" if key == "B" else "B"
