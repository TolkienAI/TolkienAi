"""Gemini brain — free AI Studio API tier, plain HTTPS, key from secrets.env.

Standard library only. The key travels in a header, never in a URL or a log.
A rate limit or an error is reported as such; there is no fallback to anything paid.
"""

from __future__ import annotations

import json
import uuid
import urllib.error
import urllib.request
from typing import Iterator

from .base import (Brain, BrainError, BrainNotReady, BrainStatus, Completed, Delta, Message, ToolCall,
                   ToolSpec, Usage)

KEY_NAME = "GEMINI_API_KEY"

# Reasoning levels (item #0) -> Gemini's own thinking-token budget. `fast` always forces 0, whatever
# the level says -- it means "answer quickly", not "think hard but briefly".
_THINKING_BUDGETS = {"off": 0, "low": 1024, "medium": 8192, "high": 24576, "max": 32768}


def _thinking_budget(reasoning: str, fast: bool) -> int:
    if fast:
        return 0
    return _THINKING_BUDGETS.get(reasoning, _THINKING_BUDGETS["medium"])


def _schema(node):
    """Our small JSON-schema objects -> Gemini's schema (upper-case type names)."""
    if isinstance(node, dict):
        return {k: (v.upper() if k == "type" and isinstance(v, str) else _schema(v)) for k, v in node.items()}
    if isinstance(node, list):
        return [_schema(v) for v in node]
    return node


def _content(m: Message) -> dict:
    if m.role == "tool":
        parts = []
        for r in m.tool_results:
            response = {"name": r.name, "response": {"status": r.status, **r.content}}
            if r.provider_id:
                response["id"] = r.provider_id
            parts.append({"functionResponse": response})
        return {"role": "user", "parts": parts}
    if m.role == "assistant":
        if m.raw:  # replay the model's own parts untouched (thought signatures included)
            return {"role": "model", "parts": m.raw}
        return {"role": "model", "parts": [{"text": m.text}]}
    return {"role": "user", "parts": [{"text": m.text}]}


class GeminiBrain(Brain):
    supports_tools = True

    def __init__(self, name: str, cfg: dict, secrets):
        super().__init__(name, cfg)
        self._secrets = secrets

    def status(self) -> BrainStatus:
        if not self._secrets.has(KEY_NAME):
            why = self._secrets.problem or f"{KEY_NAME} is not in the secrets file"
            return BrainStatus("sign_in_required", why,
                               f"Add {KEY_NAME}=... to {self._secrets.display_path} (mode 600).")
        return BrainStatus("ready", f"key present; model {self.model}")

    def send(self, messages: list[Message], system: str, tools: list[ToolSpec] | None = None, *,
             reasoning: str = "medium", fast: bool = False) -> Iterator[Delta | Completed]:
        key = self._secrets.get(KEY_NAME)
        if not key:
            st = self.status()
            raise BrainNotReady(st.detail, st.owner_action)
        body = {"contents": [_content(m) for m in messages],
                "generationConfig": {"thinkingConfig": {"thinkingBudget": _thinking_budget(reasoning, fast)}}}
        if system:                                   # private (Q&A-only) turns send no system prompt at all
            body["systemInstruction"] = {"parts": [{"text": system}]}
        if tools:
            body["tools"] = [{"functionDeclarations": [
                {"name": t.name, "description": t.description, "parameters": _schema(t.parameters)}
                for t in tools]}]
        # The main model first, then the other free-tier models listed in config.
        # Every one of them is the same free key at $0 — this is never a paid fallback.
        models = [self.model] + [m for m in self.cfg.get("fallback_models", []) if m != self.model]
        response = None
        skipped: list[str] = []
        last_error: BrainError | None = None
        for model in models:
            try:
                response = self._open(model, key, body)
                break
            except BrainNotReady:
                raise
            except BrainError as exc:
                last_error = exc
                skipped.append(f"{model} ({exc.args[0][:80]})")
                if not getattr(exc, "retry_other_model", False):
                    raise
        if response is None:
            raise BrainError("Gemini free tier is busy on every configured model: " + "; ".join(skipped),
                             "Wait a minute and retry, or switch brain. Nothing paid is used as a fallback.",
                             before_output=True) from last_error
        requested = model

        parts: list[str] = []
        raw_parts: list[dict] = []
        calls: list[ToolCall] = []
        usage_meta: dict | None = None
        finish = ""
        model_version = requested
        with response:
            for raw in self._lines(response):
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                try:
                    chunk = json.loads(line[5:].strip())
                except json.JSONDecodeError:
                    continue
                if "error" in chunk:
                    raise BrainError(f"Gemini error: {chunk['error'].get('message', 'unknown error')}")
                blocked = (chunk.get("promptFeedback") or {}).get("blockReason")
                if blocked:
                    raise BrainError(f"Gemini declined the prompt ({blocked}).")
                if chunk.get("usageMetadata"):
                    usage_meta = chunk["usageMetadata"]
                model_version = chunk.get("modelVersion") or model_version
                for candidate in chunk.get("candidates") or []:
                    finish = candidate.get("finishReason") or finish
                    for part in (candidate.get("content") or {}).get("parts") or []:
                        raw_parts.append(part)
                        fc = part.get("functionCall")
                        if isinstance(fc, dict) and fc.get("name"):
                            args = fc.get("args")
                            calls.append(ToolCall(id=uuid.uuid4().hex[:12], name=str(fc["name"]),
                                                  args=args if isinstance(args, dict) else {},
                                                  provider_id=fc.get("id")))
                        text = part.get("text")
                        if text and not part.get("thought"):
                            parts.append(text)
                            yield Delta(text)

        text = "".join(parts)
        if not text and not calls:
            raise BrainError(f"Gemini returned no text (finish reason: {finish or 'none given'}).")
        complete = finish in ("", "STOP")
        notes = []
        if not complete:
            notes.append(f"reply ended early: {finish}")
        if skipped:
            notes.append(f"answered by {requested} (still free tier) because the main model was busy")
        yield Completed(text=text, usage=self._usage(usage_meta), model=model_version,
                        status="complete" if complete else "incomplete", note="; ".join(notes),
                        tool_calls=calls, raw=raw_parts if calls else None)

    def _open(self, model: str, key: str, body: dict):
        url = f"{self.cfg['api_base'].rstrip('/')}/models/{model}:streamGenerateContent?alt=sse"
        request = urllib.request.Request(
            url, data=json.dumps(body).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json", "x-goog-api-key": key,
                     "User-Agent": "TolkienAI/0 (personal agent)"})
        try:
            return urllib.request.urlopen(request, timeout=float(self.cfg.get("timeout_s", 45)))
        except urllib.error.HTTPError as exc:
            raise self._http_error(exc) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            error = BrainError(f"Gemini did not answer: {getattr(exc, 'reason', exc)}", before_output=True)
            error.retry_other_model = True
            raise error from None

    @staticmethod
    def _lines(response):
        try:
            yield from response
        except (TimeoutError, OSError) as exc:
            raise BrainError(f"Gemini stopped answering mid-reply: {exc}") from None

    @staticmethod
    def _usage(meta: dict | None) -> Usage:
        if not meta or "promptTokenCount" not in meta:
            return Usage(known=False)
        inp = int(meta.get("promptTokenCount", 0))
        visible = int(meta.get("candidatesTokenCount", 0))
        thinking = int(meta.get("thoughtsTokenCount", 0))
        total = int(meta.get("totalTokenCount", inp + visible + thinking))
        # Output = everything the model generated (visible reply + its thinking),
        # so input + output always equals the provider's own total.
        return Usage(input_tokens=inp, output_tokens=max(total - inp, 0), total_tokens=total, known=True,
                     details={"reply_tokens": visible, "thinking_tokens": thinking,
                              "cached_input_tokens": int(meta.get("cachedContentTokenCount", 0))})

    def _http_error(self, exc: urllib.error.HTTPError) -> BrainError:
        try:
            message = json.loads(exc.read().decode("utf-8", errors="replace"))["error"]["message"]
        except Exception:
            message = exc.reason or "request failed"
        message = self._secrets.redact(str(message))[:400]
        if exc.code in (429, 500, 503):
            what = "free-tier limit reached" if exc.code == 429 else "busy"
            error = BrainError(f"Gemini {what} (HTTP {exc.code}): {message}",
                               "Wait and retry, or switch brain. Nothing paid is used as a fallback.",
                               before_output=True)
            error.retry_other_model = True
            return error
        if exc.code in (401, 403) or "API key" in message:
            return BrainNotReady(f"Gemini rejected the key (HTTP {exc.code}): {message}",
                                 f"Check {KEY_NAME} in {self._secrets.display_path}.")
        return BrainError(f"Gemini error (HTTP {exc.code}): {message}", before_output=True)
