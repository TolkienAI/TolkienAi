"""Brain registry: config name -> Brain. Adding a brain is adding a plug here."""

from __future__ import annotations

from .base import (Brain, BrainError, BrainNotReady, BrainStatus, Completed, Delta, Message, ToolCall,
                   ToolResult, ToolSpec, Usage)
from .chatgpt_codex import ChatGPTCodexBrain
from .claude_agent import ClaudeAgentBrain
from .claude_cli import ClaudeCLIBrain
from .claude_router import ClaudeRouter
from .codex_direct import CodexDirectBrain
from .gemini import GeminiBrain
from .openai_compat import GrokBrain, KimiBrain, OpenAICompatBrain

def _openai_compat(name: str, bcfg: dict, secrets) -> Brain:
    """Generic OpenAI-compatible brain: base_url / key_name / model come from the config entry, falling back
    to the provider's CATALOG entry, so a catalog provider needs no adapter code and no duplicated config."""
    from .providers import CATALOG
    merged = {k: v for k, v in CATALOG.get(name, {}).items() if k in ("base_url", "key_name", "model")}
    merged.update({k: v for k, v in bcfg.items() if v not in (None, "")})
    return OpenAICompatBrain(name, merged, secrets)


_FACTORIES = {
    "gemini": GeminiBrain,
    "chatgpt": ChatGPTCodexBrain,
    "grok": GrokBrain,
    "kimi": KimiBrain,
    "codex_direct": CodexDirectBrain,
    "claude": ClaudeRouter,
    "claude_agent": ClaudeAgentBrain,
    "openai_compat": _openai_compat,
}
# Every catalogued provider with no adapter of its own is the generic OpenAI-compatible brain.
for _pid in ("openai", "openrouter", "deepseek", "groq", "cerebras", "muse", "ollama"):
    _FACTORIES[_pid] = _openai_compat


def factory_for(name: str, bcfg: dict):
    """The factory for a configured brain. A registered plug wins; otherwise any entry with a base_url
    is an OpenAI-compatible provider - no catalog entry needed. Any model from any provider works as
    long as the provider allows it; the catalog is a convenience list, not a limit."""
    factory = _FACTORIES.get(name)
    if factory is not None:
        return factory
    if bcfg.get("base_url"):
        return _openai_compat
    return None


def build_brains(cfg: dict, secrets) -> dict[str, Brain]:
    brains: dict[str, Brain] = {}
    for name, bcfg in (cfg.get("brains") or {}).items():
        factory = factory_for(name, bcfg)
        if factory is None or not bcfg.get("enabled", False):
            continue  # unknown or disabled plugs are simply not offered
        brains[name] = factory(name, bcfg, secrets)
    return brains


__all__ = ["Brain", "BrainError", "BrainNotReady", "BrainStatus", "Completed", "Delta", "Message",
           "ToolCall", "ToolResult", "ToolSpec", "Usage", "build_brains", "factory_for"]
