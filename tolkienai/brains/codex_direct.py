"""Codex direct-API brain — a custom Responses-API endpoint with its own key (gateway billing).

This is NOT the ChatGPT-subscription brain (`chatgpt_codex.py`, the Codex CLI sign-in), which is
untouched. This one speaks the OpenAI Responses API (`POST <base_url>/responses`) to whatever
endpoint the owner configures, with a key kept in secrets.env under `key_name`. Chat only: it
offers no tools. There is no default endpoint — until the owner sets `base_url`, it is Not set up.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Iterator

from ..reasoning import effort_3way
from .base import BrainError, BrainNotReady, Completed, Delta, Message, Usage
from .openai_compat import OpenAICompatBrain


class CodexDirectBrain(OpenAICompatBrain):
    supports_tools = False
    default_base_url = ""
    default_key_name = "CODEX_DIRECT_API_KEY"
    provider_name = "Codex (direct API)"

    @staticmethod
    def to_input(messages: list[Message]) -> list[dict]:
        return [{"role": "assistant" if m.role == "assistant" else "user", "content": m.text}
                for m in messages if m.role in ("user", "assistant")]

    def send(self, messages: list[Message], system: str, tools=None, *,
             reasoning: str = "medium", fast: bool = False) -> Iterator[Delta | Completed]:
        st = self.status()
        if st.state != "ready":
            raise BrainNotReady(st.detail, st.owner_action)
        body: dict = {"model": self.model, "input": self.to_input(messages), "stream": True, "store": False,
                      "reasoning": {"effort": effort_3way(reasoning, fast)}}
        if system:
            body["instructions"] = system
        request = urllib.request.Request(self.base_url + "/responses", data=json.dumps(body).encode("utf-8"),
                                         method="POST", headers=self._headers(self._secrets.get(self.key_name)))
        try:
            response = urllib.request.urlopen(request, timeout=float(self.cfg.get("timeout_s", 120)))
        except urllib.error.HTTPError as exc:
            raise self._http_error(exc) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise BrainError(f"{self.provider_name} did not answer: {getattr(exc, 'reason', exc)}",
                             before_output=True) from None

        parts: list[str] = []
        usage_raw = None
        model = self.model
        incomplete = ""
        with response:
            try:
                for raw in response:
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        event = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    kind = event.get("type", "")
                    if kind == "response.output_text.delta" and event.get("delta"):
                        parts.append(event["delta"])
                        yield Delta(event["delta"])
                    elif kind in ("response.completed", "response.incomplete"):
                        resp = event.get("response") or {}
                        usage_raw = resp.get("usage") or usage_raw
                        model = resp.get("model") or model
                        if kind == "response.incomplete":
                            incomplete = str((resp.get("incomplete_details") or {}).get("reason") or "unknown")
                    elif kind in ("response.failed", "error"):
                        err = (event.get("response") or {}).get("error") or event.get("error") or event
                        msg = err.get("message") if isinstance(err, dict) else str(err)
                        raise BrainError(f"{self.provider_name} error: {self._secrets.redact(str(msg))[:300]}")
            except (TimeoutError, OSError) as exc:
                raise BrainError(f"{self.provider_name} stopped answering mid-reply: {exc}") from None
        text = "".join(parts)
        if not text:
            raise BrainError(f"{self.provider_name} returned no text.")
        yield Completed(text=text, usage=self._usage(usage_raw), model=model,
                        status="incomplete" if incomplete else "complete",
                        note=f"reply ended early: {incomplete}" if incomplete else "")

    @staticmethod
    def _usage(raw: dict | None) -> Usage:
        if not raw or "input_tokens" not in raw:
            return Usage(known=False)
        inp, out = int(raw["input_tokens"]), int(raw.get("output_tokens", 0))
        details = {}
        reasoning = (raw.get("output_tokens_details") or {}).get("reasoning_tokens")
        if reasoning:
            details["thinking_tokens"] = int(reasoning)
        cached = (raw.get("input_tokens_details") or {}).get("cached_tokens")
        if cached:
            details["cached_input_tokens"] = int(cached)
        return Usage(input_tokens=inp, output_tokens=out, total_tokens=int(raw.get("total_tokens", inp + out)),
                     known=True, details=details)
