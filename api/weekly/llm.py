"""
Local open-source model through Ollama (https://ollama.com), on the same machine.

One call = one chat request with a JSON schema in `format` (Ollama's structured outputs),
so the reply is always parseable JSON of the requested shape. No data leaves the machine
except the market-data requests made elsewhere.

Settings (env):
  OLLAMA_URL       default http://127.0.0.1:11434
  WEEKLY_MODEL     default qwen3.5:4b (3.3 GB; fits an 8 GB Mac with room for the app)
  WEEKLY_NUM_CTX   context window in tokens, default 8192 (each stock's prompt is ~2–3k)
  WEEKLY_LLM_TIMEOUT seconds per call, default 600
"""
from __future__ import annotations

import json
import logging
import os
import time
from typing import Optional, Tuple

import requests

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "qwen3.5:4b"


def url() -> str:
    return (os.environ.get("OLLAMA_URL", "") or "http://127.0.0.1:11434").rstrip("/")


def model() -> str:
    return os.environ.get("WEEKLY_MODEL", "").strip() or DEFAULT_MODEL


def _num_ctx() -> int:
    try:
        return int(os.environ.get("WEEKLY_NUM_CTX", "") or 8192)
    except ValueError:
        return 8192


def _timeout() -> float:
    try:
        return float(os.environ.get("WEEKLY_LLM_TIMEOUT", "") or 600)
    except ValueError:
        return 600.0


def status() -> dict:
    """{'ok', 'model', 'installed', 'detail'}: whether Ollama is up and the model is pulled."""
    m = model()
    try:
        r = requests.get(f"{url()}/api/tags", timeout=5)
        r.raise_for_status()
        names = {t.get("name") for t in r.json().get("models", [])}
    except Exception as exc:
        return {"ok": False, "model": m, "installed": False, "detail": f"Ollama not reachable at {url()}: {type(exc).__name__}"}
    installed = m in names or f"{m}:latest" in names
    return {"ok": installed, "model": m, "installed": installed,
            "detail": None if installed else f"model {m} is not pulled (run: ollama pull {m})"}


class LLMError(RuntimeError):
    pass


def chat_json(system: str, user: str, schema: dict, temperature: float = 0.2) -> Tuple[dict, dict]:
    """(parsed JSON reply, usage). One retry at temperature 0 if the reply doesn't parse."""
    usage = {"calls": 0, "prompt_tokens": 0, "output_tokens": 0, "seconds": 0.0}
    last: Optional[Exception] = None
    for attempt, temp in enumerate((temperature, 0.0)):
        body = {"model": model(), "stream": False, "format": schema, "think": False, "keep_alive": "15m",
                "options": {"temperature": temp, "num_ctx": _num_ctx()},
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
        t0 = time.monotonic()
        r = requests.post(f"{url()}/api/chat", json=body, timeout=_timeout())
        if r.status_code == 400 and "think" in r.text.lower():
            body.pop("think")  # a model without a thinking switch
            r = requests.post(f"{url()}/api/chat", json=body, timeout=_timeout())
        usage["calls"] += 1
        usage["seconds"] = round(usage["seconds"] + time.monotonic() - t0, 1)
        if r.status_code != 200:
            raise LLMError(f"Ollama HTTP {r.status_code}: {r.text[:200]}")
        data = r.json()
        usage["prompt_tokens"] += int(data.get("prompt_eval_count") or 0)
        usage["output_tokens"] += int(data.get("eval_count") or 0)
        content = (data.get("message") or {}).get("content") or ""
        try:
            out = json.loads(content)
            if isinstance(out, dict):
                return out, usage
            last = LLMError("reply is not a JSON object")
        except json.JSONDecodeError as exc:
            last = exc
        logger.info("weekly: model reply did not parse (attempt %d): %s", attempt + 1, last)
    raise LLMError(f"model reply did not parse as JSON: {last}")
