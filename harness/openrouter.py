"""Models from openrouter.ai. The key comes from the environment variable OPENROUTER_API_KEY and
is never stored: plans and logs may be shared.

    python -m harness run runs/x --model harness.openrouter:connect --settings '{"model": "..."}' ...
"""
from __future__ import annotations

import http.client
import json
import os
import random
import time
import urllib.error
import urllib.request

from .model import ModelError, Reply, ToolCall, Usage

URL = "https://openrouter.ai/api/v1/chat/completions"
RETRY = {408, 409, 429, 500, 502, 503, 504, 520, 522, 524, 529}
STOPS = {"tool_calls": "tools", "stop": "end", "length": "length", "content_filter": "refused"}


class _Again(Exception):
    """This attempt failed, but another may work. `wait` is what the server asked for, in seconds."""

    def __init__(self, why: str, wait: float | None = None):
        super().__init__(why)
        self.wait = wait


class OpenRouter:
    def __init__(self, model: str, max_tokens: int = 16_000, timeout: float = 240, attempts: int = 8,
                 max_wait: float = 90, extra: dict | None = None, url: str = URL):
        """`extra` is added to every request, for example {"reasoning": {"effort": "low"}}."""
        self.name, self.max_tokens, self.timeout, self.url = model, max_tokens, timeout, url
        self.attempts, self.max_wait, self.extra = attempts, max_wait, extra or {}
        self.key = os.environ.get("OPENROUTER_API_KEY", "").strip()
        if not self.key:
            raise ModelError("the environment variable OPENROUTER_API_KEY is not set")

    def complete(self, system: str, tools: list[dict], messages: list[dict]) -> Reply:
        body = {"model": self.name, "max_tokens": self.max_tokens, **self.extra,
                "messages": [{"role": "system", "content": system}, *_messages(messages)],
                "tools": [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                            "parameters": t["input_schema"]}} for t in tools]}
        start = time.perf_counter()
        for n in range(1, self.attempts + 1):
            sent = time.perf_counter()
            try:
                return _reply(self._post(body), n, sent - start)
            except _Again as e:
                wait = e.wait if e.wait is not None else min(60, 2 ** n)
                if n == self.attempts or wait > self.max_wait:
                    raise ModelError(f"{e} (attempt {n})") from None
                time.sleep(wait + random.uniform(0, 2))
        raise AssertionError

    def _post(self, body: dict) -> dict:
        r = urllib.request.Request(self.url, json.dumps(body).encode(), {
            "Authorization": f"Bearer {self.key}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(r, timeout=self.timeout) as f:
                j = json.loads(f.read())
        except urllib.error.HTTPError as e:
            why = f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:500]}"
            if e.code in RETRY:
                raise _Again(why, _wait(e.headers)) from None
            raise ModelError(why) from None
        except (OSError, http.client.HTTPException, ValueError) as e:  # no connection, timeout, cut off, not JSON
            raise _Again(f"{type(e).__name__}: {e}") from None
        # an error can also arrive with status 200, for the whole answer or for the choice
        choice = (j.get("choices") or [{}])[0]
        error = j.get("error") or choice.get("error")
        if error or choice.get("finish_reason") == "error" or not choice.get("message"):
            why = f"no usable answer: {json.dumps(error or j)[:500]}"
            if isinstance(error, dict) and error.get("code") in (400, 401, 402, 403, 404):
                raise ModelError(why)
            raise _Again(why)
        return j


def _wait(headers) -> float | None:
    try:
        if headers.get("Retry-After"):
            return float(headers["Retry-After"])
        if headers.get("X-RateLimit-Reset"):
            return max(1.0, float(headers["X-RateLimit-Reset"]) / 1000 - time.time())
    except ValueError:
        pass
    return None


def _messages(messages: list[dict]) -> list[dict]:
    out = []
    for m in messages:
        if m["role"] == "user":
            out.append({"role": "user", "content": m["text"]})
        elif m["role"] == "assistant":
            out.append(m["raw"]["message"])
        else:
            out += [{"role": "tool", "tool_call_id": r["id"], "content": r["output"]} for r in m["results"]]
    return out


def _reply(j: dict, attempts: int, waited: float) -> Reply:
    choice, u = j["choices"][0], j.get("usage") or {}
    said = choice["message"]
    # what goes back next time; reasoning must be returned exactly as it came
    back = {"role": "assistant", "content": said.get("content") or ""}
    if said.get("reasoning_details"):
        back["reasoning_details"] = said["reasoning_details"]
    elif said.get("reasoning"):
        back["reasoning"] = said["reasoning"]
    calls = []
    for i, c in enumerate(said.get("tool_calls") or []):
        name, text = c["function"].get("name") or "", c["function"].get("arguments") or "{}"
        try:
            args = json.loads(text)
        except ValueError:
            args = text  # the interface answers that this is not valid
        if not isinstance(args, dict):
            text = json.dumps({"invalid": text})  # providers reject a history with broken arguments
        ident = c.get("id") or f"call_{i}"
        calls.append(ToolCall(ident, name, args))
        back.setdefault("tool_calls", []).append(
            {"id": ident, "type": "function", "function": {"name": name, "arguments": text}})
    seen = u.get("prompt_tokens_details") or {}
    read, write = seen.get("cached_tokens") or 0, seen.get("cache_write_tokens") or 0
    usage = Usage(max(0, (u.get("prompt_tokens") or 0) - read - write), read, write, u.get("completion_tokens") or 0)
    stop = "tools" if calls else STOPS.get(choice.get("finish_reason"), "end")
    return Reply(said.get("content") or "", calls, usage, stop, {
        "message": back, "model": j.get("model"), "provider": j.get("provider"), "cost": u.get("cost"),
        "reasoning_tokens": (u.get("completion_tokens_details") or {}).get("reasoning_tokens"),
        "attempts": attempts, "waited": round(waited, 2)})


def connect(task, interface: str, seed: int, **settings) -> OpenRouter:
    return OpenRouter(**settings)
