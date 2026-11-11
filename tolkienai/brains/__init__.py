"""Brain registry: config name -> Brain. Adding a brain is adding a plug here."""

from __future__ import annotations

from .base import (Brain, BrainError, BrainNotReady, BrainStatus, Completed, Delta, Message, ToolCall,
                   ToolResult, ToolSpec, Usage)
from .chatgpt_codex import ChatGPTCodexBrain
from .gemini import GeminiBrain

_FACTORIES = {
    "gemini": GeminiBrain,
    "chatgpt": ChatGPTCodexBrain,
}


def build_brains(cfg: dict, secrets) -> dict[str, Brain]:
    brains: dict[str, Brain] = {}
    for name, bcfg in (cfg.get("brains") or {}).items():
        factory = _FACTORIES.get(name)
        if factory is None or not bcfg.get("enabled", False):
            continue  # unknown or disabled plugs are simply not offered
        brains[name] = factory(name, bcfg, secrets)
    return brains


__all__ = ["Brain", "BrainError", "BrainNotReady", "BrainStatus", "Completed", "Delta", "Message",
           "ToolCall", "ToolResult", "ToolSpec", "Usage", "build_brains"]
