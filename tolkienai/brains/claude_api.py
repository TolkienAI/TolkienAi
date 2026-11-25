"""Claude API brain — Anthropic's Messages API over plain HTTPS, no SDK.

Standard library only (`urllib`), the same shape as the Gemini brain: the key
travels in a header, never in a URL or a log. This is the router's second
leg: it answers when the CLI leg is down, and it is the only leg that can
carry tools (the CLI leg is chat-only).

Model ids and prices were confirmed at build time (Nov 25, 2026): Haiku is
`claude-haiku-4-5` at $1 in / $5 out per MTok. The Sonnet id in the spec,
`claude-sonnet-4-5`, is now a legacy model — the current Sonnet is
`claude-sonnet-5` at $2/$10 — so a future Sonnet escalation must use that id,
not the spec's.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
import uuid
from typing import Iterator

from .base import (Brain, BrainError, BrainNotReady, BrainStatus, Completed, Delta, Message, ToolCall,
                   ToolResult, ToolSpec, Usage)
from .claude_errors import (API_KEY_BAD, POOL_EXHAUSTED, TRANSIENT, UNKNOWN, classify_api_error,
                            classify_transport_error)

KEY_NAME = "ANTHROPIC_API_KEY"
API_VERSION = "2023-06-01"
DEFAULT_API_BASE = "https://api.anthropic.com"
DEFAULT_MAX_TOKENS = 4096


def _tool_result_text(result: ToolResult) -> str:
    """One tool result as the text the API expects inside a tool_result block."""
    if isinstance(result.content, dict) and set(result.content) == {"text"}:
        return str(result.content["text"])
    return json.dumps(result.content, ensure_ascii=False)


def _content(m: Message) -> list[dict]:
    """One conversation entry -> Anthropic content blocks. `raw` (the model's
    own blocks, kept verbatim) wins for assistant messages, the way Gemini
    replays its thought signatures untouched."""
    if m.role == "tool":
        blocks = []
        for r in m.tool_results:
            blocks.append({"type": "tool_result", "tool_use_id": r.provider_id or r.call_id,
                           "content": _tool_result_text(r),
                           "is_error": r.status not in ("ok",)})
        return blocks
    if m.role == "assistant":
        if m.raw:
            return list(m.raw)
        blocks = []
        if m.text:
            blocks.append({"type": "text", "text": m.text})
        for call in m.tool_calls:
            blocks.append({"type": "tool_use", "id": call.provider_id or call.id,
                           "name": call.name, "input": call.args})
        return blocks
    return [{"type": "text", "text": m.text}]


def _api_messages(messages: list[Message]) -> list[dict]:
    out: list[dict] = []
    for m in messages:
        role = "user" if m.role in ("user", "tool") else "assistant"
        blocks = _content(m)
        if not blocks:
            continue
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)  # the API wants strict user/assistant alternation
        else:
            out.append({"role": role, "content": blocks})
    return out


class ClaudeApiBrain(Brain):
    supports_tools = True

    def __init__(self, name: str, cfg: dict, secrets):
        super().__init__(name, cfg)
        self._secrets = secrets

    @property
    def _api_base(self) -> str:
        return (self.cfg.get("api_base") or DEFAULT_API_BASE).rstrip("/")

    def status(self) -> BrainStatus:
        if self._secrets is None or not self._secrets.has(KEY_NAME):
            why = (self._secrets.problem if self._secrets is not None else "no secrets file")
            why = why or f"{KEY_NAME} is not in the secrets file"
            return BrainStatus("sign_in_required", why,
                               f"Add {KEY_NAME}=... to "
                               f"{self._secrets.display_path if self._secrets is not None else 'secrets.env'}"
                               " (mode 600).")
        return BrainStatus("ready", f"key present; model {self.model}")

    def send(self, messages: list[Message], system: str, tools: list[ToolSpec] | None = None, *,
             reasoning: str = "medium", fast: bool = False) -> Iterator[Delta | Completed]:
        # No native reasoning/effort parameter on this route — Agent.turn()
        # already gates the turn itself (tool-round budget, system-prompt line).
        key = self._secrets.get(KEY_NAME) if self._secrets is not None else None
        if not key:
            st = self.status()
            error = BrainNotReady(st.detail, st.owner_action)
            error.error_class = API_KEY_BAD
            raise error
        body: dict = {"model": self.model, "max_tokens": int(self.cfg.get("max_tokens", DEFAULT_MAX_TOKENS)),
                      "messages": _api_messages(messages), "stream": True}
        if system:
            body["system"] = system
        if tools:
            body["tools"] = [{"name": t.name, "description": t.description, "input_schema": t.parameters}
                             for t in tools]
        response = self._open(key, body)
        yield from self._read_stream(response)

    def _open(self, key: str, body: dict):
        request = urllib.request.Request(
            f"{self._api_base}/v1/messages", data=json.dumps(body).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json", "x-api-key": key,
                     "anthropic-version": API_VERSION, "User-Agent": "TolkienAI/0 (personal agent)"})
        try:
            return urllib.request.urlopen(request, timeout=float(self.cfg.get("timeout_s", 60)))
        except urllib.error.HTTPError as exc:
            raise self._http_error(exc) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            error = BrainError(f"Anthropic did not answer: {getattr(exc, 'reason', exc)}", before_output=True)
            error.error_class = classify_transport_error(exc)
            raise error from None

    def _http_error(self, exc: urllib.error.HTTPError) -> BrainError:
        try:
            payload = json.loads(exc.read().decode("utf-8", errors="replace"))
            err = payload.get("error") or {}
            message = str(err.get("message") or exc.reason or "request failed")
        except Exception:
            message = str(exc.reason or "request failed")
        message = self._secrets.redact(message) if self._secrets is not None else message
        error_class = classify_api_error(exc.code, message, exc.headers.get("retry-after"))
        if error_class == API_KEY_BAD:
            error = BrainNotReady(f"Anthropic rejected the key (HTTP {exc.code}): {message[:300]}",
                                  f"Check {KEY_NAME} in {self._secrets.display_path}.")
        elif error_class == POOL_EXHAUSTED:
            error = BrainError(f"Anthropic pool exhausted (HTTP {exc.code}): {message[:300]}",
                               "The monthly credit pool may be out — the router's status names the next credit date.",
                               before_output=True)
        elif error_class == TRANSIENT:
            error = BrainError(f"Anthropic is busy (HTTP {exc.code}): {message[:300]}",
                               "Wait and retry — this is usually over in a minute.", before_output=True)
        else:
            error = BrainError(f"Anthropic error (HTTP {exc.code}): {message[:300]}", before_output=True)
        error.error_class = error_class
        error.full_error = message[:2000]
        return error

    def _read_stream(self, response) -> Iterator[Delta | Completed]:
        texts: list[str] = []
        blocks: list[dict] = []          # the assistant's own blocks, replayed verbatim next round
        calls: list[ToolCall] = []
        tool_json: dict[int, str] = {}   # input_json_delta fragments, per block index
        tool_meta: dict[int, dict] = {}  # id + name, per block index
        usage = Usage(known=False)
        model = self.model
        stop_reason = ""
        try:
            with response:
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
                    kind = event.get("type")
                    if kind == "error":
                        err = event.get("error") or {}
                        raw_message = str(err.get("message") or "stream error")
                        message = (self._secrets.redact(raw_message)
                                   if self._secrets is not None else raw_message)
                        error_class = classify_api_error(None, message, None)
                        error = BrainError(f"Anthropic stream error: {message[:300]}", before_output=not texts)
                        error.error_class = error_class
                        error.full_error = message[:2000]
                        raise error
                    if kind == "message_start":
                        msg = event.get("message") or {}
                        model = msg.get("model") or model
                        usage = self._usage(msg.get("usage"))
                    elif kind == "content_block_start":
                        block = event.get("content_block") or {}
                        idx = int(event.get("index", 0))
                        if block.get("type") == "tool_use":
                            tool_meta[idx] = {"id": str(block.get("id") or uuid.uuid4().hex[:12]),
                                              "name": str(block.get("name") or "")}
                            tool_json[idx] = ""
                    elif kind == "content_block_delta":
                        idx = int(event.get("index", 0))
                        delta = event.get("delta") or {}
                        if delta.get("type") == "text_delta" and delta.get("text"):
                            piece = delta["text"]
                            texts.append(piece)
                            blocks.append({"type": "text", "text": piece})
                            yield Delta(piece)
                        elif delta.get("type") == "input_json_delta" and delta.get("partial_json"):
                            tool_json[idx] = tool_json.get(idx, "") + str(delta["partial_json"])
                    elif kind == "content_block_stop":
                        idx = int(event.get("index", 0))
                        meta = tool_meta.pop(idx, None)
                        if meta:
                            try:
                                args = json.loads(tool_json.pop(idx, "") or "{}")
                            except json.JSONDecodeError:
                                args = {}
                            if not isinstance(args, dict):
                                args = {}
                            calls.append(ToolCall(id=meta["id"][:12], name=meta["name"], args=args,
                                                  provider_id=meta["id"]))
                            blocks.append({"type": "tool_use", "id": meta["id"], "name": meta["name"],
                                           "input": args})
                    elif kind == "message_delta":
                        delta = event.get("delta") or {}
                        stop_reason = delta.get("stop_reason") or stop_reason
                        if event.get("usage"):
                            usage = self._usage(event["usage"], usage)
        except (TimeoutError, OSError) as exc:
            error = BrainError(f"Anthropic stopped answering mid-reply: {exc}", before_output=not texts)
            error.error_class = TRANSIENT
            raise error from None
        text = "".join(texts)
        if not text and not calls:
            raise BrainError("Anthropic returned no text.")
        complete = stop_reason in ("", "end_turn", "stop_sequence", "tool_use")
        note = ""
        if stop_reason == "max_tokens":
            note = "reply ended early: the output limit was reached"
        yield Completed(text=text, usage=usage, model=model,
                        status="complete" if complete else "incomplete", note=note,
                        tool_calls=calls, raw=blocks if calls else None)

    @staticmethod
    def _usage(meta: dict | None, previous: Usage | None = None) -> Usage:
        """Merge the two usage fragments the stream sends: message_start
        carries input tokens, message_delta carries output tokens."""
        if not meta:
            return previous or Usage(known=False)
        inp = int(meta.get("input_tokens", 0) or 0)
        out = int(meta.get("output_tokens", 0) or 0)
        if previous is not None and previous.known:
            inp = inp or previous.input_tokens
            out = out or previous.output_tokens
        if not inp and not out:
            return previous or Usage(known=False)
        return Usage(input_tokens=inp, output_tokens=out, total_tokens=inp + out, known=True,
                     details={"cached_input_tokens": int(meta.get("cache_read_input_tokens", 0))})
