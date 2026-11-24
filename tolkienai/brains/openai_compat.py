"""OpenAI-compatible brain — any provider that speaks the OpenAI chat API: a base URL plus a key.

Grok (xAI) and Kimi (Moonshot) are this adapter with different defaults. Standard library only.
The key is read from secrets.env by NAME (`key_name`), sent in an Authorization header, and never
logged or put in an error message. A plain-http base URL is refused unless it is this machine,
so a key is never sent across a network in the clear.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Iterator

from ..reasoning import effort_3way
from .base import (Brain, BrainError, BrainNotReady, BrainStatus, Completed, Delta, Message, ToolCall,
                   ToolSpec, Usage)

_LOOPBACK = ("localhost", "127.0.0.1", "::1")


def base_url_problem(url: str) -> str:
    """'' when the URL is usable, else a plain-words reason."""
    parts = urllib.parse.urlsplit(url or "")
    if not parts.scheme or not parts.hostname:
        return "no base URL is set"
    if parts.scheme == "https":
        return ""
    if parts.scheme == "http" and parts.hostname in _LOOPBACK:
        return ""
    return "the base URL must be https (plain http is only allowed for this machine)"


def http_error_words(code: int, name: str) -> tuple[str, bool]:
    """(plain-words reason, owner must act?) for an HTTP status."""
    if code in (401, 403):
        return f"{name} rejected the key", True
    if code == 404:
        return f"{name} does not know that address or model", False
    if code == 429:
        return f"{name} is rate limiting this key or out of credit", False
    if code >= 500:
        return f"{name} is having trouble (HTTP {code})", False
    return f"{name} refused the request (HTTP {code})", False


def to_chat_messages(messages: list[Message], system: str) -> list[dict]:
    out: list[dict] = []
    if system:
        out.append({"role": "system", "content": system})
    for m in messages:
        if m.role == "tool":
            for r in m.tool_results:
                out.append({"role": "tool", "tool_call_id": r.provider_id or r.call_id,
                            "content": json.dumps({"status": r.status, **r.content})})
        elif m.role == "assistant":
            entry: dict = {"role": "assistant", "content": m.text or None}
            if m.tool_calls:
                entry["tool_calls"] = [{"id": c.provider_id or c.id, "type": "function",
                                        "function": {"name": c.name, "arguments": json.dumps(c.args)}}
                                       for c in m.tool_calls]
            out.append(entry)
        else:
            out.append({"role": "user", "content": m.text})
    return out


class OpenAICompatBrain(Brain):
    supports_tools = True
    default_base_url = ""
    default_key_name = ""
    provider_name = "The provider"

    def __init__(self, name: str, cfg: dict, secrets):
        super().__init__(name, cfg)
        self._secrets = secrets

    @property
    def base_url(self) -> str:
        return str(self.cfg.get("base_url") or self.default_base_url).rstrip("/")

    @property
    def key_name(self) -> str:
        return str(self.cfg.get("key_name") or self.default_key_name)

    def status(self) -> BrainStatus:
        if not self.key_name:
            return BrainStatus("unavailable", "no key name is set for this provider",
                               "Set key_name for this provider in the config.")
        if not self._secrets.has(self.key_name):
            why = self._secrets.problem or f"{self.key_name} is not in the secrets file"
            return BrainStatus("sign_in_required", why,
                               f"Add {self.key_name}=... to {self._secrets.display_path} (mode 600).")
        problem = base_url_problem(self.base_url)
        if problem:
            return BrainStatus("unavailable", problem, "Set base_url for this provider in the config.")
        return BrainStatus("ready", f"key present; model {self.model}")

    def _headers(self, key: str) -> dict:
        return {"Content-Type": "application/json", "Authorization": f"Bearer {key}",
                "User-Agent": "TolkienAI/0 (personal agent)"}

    def send(self, messages: list[Message], system: str, tools: list[ToolSpec] | None = None, *,
             reasoning: str = "medium", fast: bool = False) -> Iterator[Delta | Completed]:
        st = self.status()
        if st.state != "ready":
            raise BrainNotReady(st.detail, st.owner_action)
        key = self._secrets.get(self.key_name)
        body: dict = {"model": self.model, "messages": to_chat_messages(messages, system), "stream": True,
                      "stream_options": {"include_usage": True}, "reasoning_effort": effort_3way(reasoning, fast)}
        if tools:
            body["tools"] = [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                               "parameters": t.parameters}} for t in tools]
        request = urllib.request.Request(self.base_url + "/chat/completions",
                                         data=json.dumps(body).encode("utf-8"), method="POST",
                                         headers=self._headers(key))
        try:
            response = urllib.request.urlopen(request, timeout=float(self.cfg.get("timeout_s", 60)))
        except urllib.error.HTTPError as exc:
            raise self._http_error(exc) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise BrainError(f"{self.provider_name} did not answer: {getattr(exc, 'reason', exc)}",
                             before_output=True) from None

        parts: list[str] = []
        pending: dict[int, dict] = {}
        usage_raw = None
        finish = ""
        model = self.model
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
                        chunk = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    if "error" in chunk:
                        err = chunk["error"]
                        msg = err.get("message") if isinstance(err, dict) else err
                        raise BrainError(f"{self.provider_name} error: "
                                         f"{self._secrets.redact(str(msg))[:300]}")
                    model = chunk.get("model") or model
                    usage_raw = chunk.get("usage") or usage_raw
                    for choice in chunk.get("choices") or []:
                        finish = choice.get("finish_reason") or finish
                        delta = choice.get("delta") or {}
                        if delta.get("content"):
                            parts.append(delta["content"])
                            yield Delta(delta["content"])
                        for tc in delta.get("tool_calls") or []:
                            slot = pending.setdefault(int(tc.get("index", 0)), {"id": "", "name": "", "args": ""})
                            slot["id"] = tc.get("id") or slot["id"]
                            fn = tc.get("function") or {}
                            slot["name"] = fn.get("name") or slot["name"]
                            slot["args"] += fn.get("arguments") or ""
            except (TimeoutError, OSError) as exc:
                raise BrainError(f"{self.provider_name} stopped answering mid-reply: {exc}") from None

        calls: list[ToolCall] = []
        for _, slot in sorted(pending.items()):
            if not slot["name"]:
                continue
            try:
                args = json.loads(slot["args"] or "{}")
            except json.JSONDecodeError:
                args = {}
            calls.append(ToolCall(id=uuid.uuid4().hex[:12], name=slot["name"],
                                  args=args if isinstance(args, dict) else {}, provider_id=slot["id"] or None))
        text = "".join(parts)
        if not text and not calls:
            raise BrainError(f"{self.provider_name} returned no text (finish reason: {finish or 'none given'}).")
        complete = finish in ("", "stop", "tool_calls")
        yield Completed(text=text, usage=self._usage(usage_raw), model=model,
                        status="complete" if complete else "incomplete",
                        note="" if complete else f"reply ended early: {finish}", tool_calls=calls)

    @staticmethod
    def _usage(raw: dict | None) -> Usage:
        if not raw or "prompt_tokens" not in raw:
            return Usage(known=False)
        inp, out = int(raw.get("prompt_tokens", 0)), int(raw.get("completion_tokens", 0))
        total = int(raw.get("total_tokens", inp + out))
        details = {}
        reasoning = (raw.get("completion_tokens_details") or {}).get("reasoning_tokens")
        if reasoning:
            details["thinking_tokens"] = int(reasoning)
        return Usage(input_tokens=inp, output_tokens=out, total_tokens=total, known=True, details=details)

    def _http_error(self, exc: urllib.error.HTTPError) -> BrainError:
        try:
            message = json.loads(exc.read().decode("utf-8", errors="replace"))["error"]["message"]
        except Exception:
            message = exc.reason or "request failed"
        message = self._secrets.redact(str(message))[:300]
        words, needs_owner = http_error_words(exc.code, self.provider_name)
        if needs_owner:
            return BrainNotReady(f"{words} (HTTP {exc.code}): {message}",
                                 f"Check {self.key_name} in {self._secrets.display_path}.")
        return BrainError(f"{words}: {message}", before_output=True)

    def ping(self, opener=urllib.request.urlopen) -> BrainStatus:
        """A free reachability + key check: GET <base>/models. Spends no tokens."""
        st = self.status()
        if st.state != "ready":
            return st
        request = urllib.request.Request(self.base_url + "/models", method="GET",
                                         headers=self._headers(self._secrets.get(self.key_name)))
        try:
            with opener(request, timeout=float(self.cfg.get("ping_timeout_s", 10))):
                pass
        except urllib.error.HTTPError as exc:
            words, needs_owner = http_error_words(exc.code, self.provider_name)
            if exc.code == 404:           # some gateways have no /models; the key was not refused
                return BrainStatus("ready", f"key present; {self.provider_name} has no model list to check")
            return BrainStatus("sign_in_required" if needs_owner else "unavailable", words,
                               f"Check {self.key_name} in {self._secrets.display_path}." if needs_owner else "")
        except (urllib.error.URLError, TimeoutError, OSError):
            return BrainStatus("unavailable", "no network (could not reach " + self.provider_name + ")", "")
        return BrainStatus("ready", f"key accepted; model {self.model}")


class GrokBrain(OpenAICompatBrain):
    default_base_url = "https://api.x.ai/v1"
    default_key_name = "XAI_API_KEY"
    provider_name = "Grok"


class KimiBrain(OpenAICompatBrain):
    default_base_url = "https://api.moonshot.ai/v1"
    default_key_name = "MOONSHOT_API_KEY"
    provider_name = "Kimi"
