"""The decision layer: one small, free model that decides and reads for the rest of the service.

One provider, three jobs (each its own on/off toggle): pick a model for a task (router.py), pick a bot for an
unaddressed room message (rooms.py), and read structured things out of messages (extract.py).

The chooser is the Gemini free tier on its configured model. An alternate provider can be chosen in settings
(a manual alternative, not auto-failover). Both must be CONFIRMED free in the config (`pricing` of 0.0 for
input and output): this layer never makes a paid call, and a brain with no confirmed price is not "free", it is
unknown. If no chooser is usable (no key, switched off, the call fails) the layer is OFF for that decision and
the caller falls back: the default brain answers a task, the room's lead answers a room message, nothing is
extracted. It degrades; it never blocks and never errors a user turn.

The Cloudflare Workers AI free tier is the designed alternate. It needs an account id, an API token and a model
name TolkienAI has no confirmed value for, so it is NOT wired here (see the report's follow-ups).
"""

from __future__ import annotations

import json
import re
import uuid

from .. import logs, paths
from ..brains.base import BrainError, Completed, Message, Usage
from .credits import pricing_for

log = logs.get("router")

DEFAULT_CHOOSER = "gemini"
# Model-picking is OFF until the owner switches it on: it changes which brain answers, and spends credits.
# Room-picking only acts in a room the owner set to Auto, and extraction only runs when asked, so both default on.
TYPES = ("model_picking", "room_picking", "extraction")
DEFAULTS = {"model_picking": False, "room_picking": True, "extraction": True,
            "chooser": DEFAULT_CHOOSER, "alternate": "", "floor_usd": 1.0}
MAX_PROMPT_CHARS = 12000


def is_confirmed_free(cfg: dict, pid: str) -> bool:
    p = pricing_for(cfg, pid)
    return p is not None and p["input_per_mtok_usd"] == 0.0 and p["output_per_mtok_usd"] == 0.0


def parse_json_object(text: str) -> dict | None:
    """The first JSON object in a model's reply (it may wrap it in a code fence or a sentence)."""
    if not text:
        return None
    for match in re.finditer(r"\{", text):
        depth, in_str, esc = 0, False, False
        for end in range(match.start(), len(text)):
            ch = text[end]
            if in_str:
                esc = (ch == "\\") and not esc
                if ch == '"' and not esc:
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        value = json.loads(text[match.start():end + 1])
                    except ValueError:
                        break
                    return value if isinstance(value, dict) else None
    return None


class DecisionLayer:
    """`agent` supplies cfg, brains, secrets, ledger and the audit log. Reads the owner's settings fresh each
    call, so a change in Settings takes effect at once."""

    def __init__(self, agent, settings_override: dict | None = None):
        self.agent = agent
        self.settings_override = settings_override

    # -- settings ---------------------------------------------------------------------------------
    def settings(self) -> dict:
        merged = dict(DEFAULTS)
        if self.settings_override is not None:
            merged.update(self.settings_override)
            return merged
        try:
            from ..owner_settings import OwnerSettings
            merged.update(OwnerSettings(paths.home_dir()).all().get("decision") or {})
        except Exception as exc:                  # unreadable settings: the shipped defaults stand
            log.error("decision_settings_unreadable", extra={"error": str(exc)[:300]})
        return merged

    def enabled(self, decision_type: str) -> bool:
        return decision_type in TYPES and bool(self.settings().get(decision_type))

    # -- who decides ----------------------------------------------------------------------------------
    def chooser(self):
        """(brain, None) for the free model that decides, or (None, why not)."""
        s = self.settings()
        why = []
        for pid in [p for p in (s.get("chooser"), s.get("alternate")) if p]:
            brain = self.agent.brains.get(pid)
            if brain is None:
                why.append(f"{pid}: not a configured brain")
                continue
            if brain.kind == "abliterated":
                why.append(f"{pid}: an abliterated brain never decides")
                continue
            if not is_confirmed_free(self.agent.cfg, pid):
                why.append(f"{pid}: no confirmed free price in the config, so it is not used for decisions")
                continue
            status = brain.status()
            if status.state != "ready":
                why.append(f"{pid}: {status.detail or status.state}")
                continue
            return brain, None
        return None, "; ".join(why) or "no decision model is chosen"

    def available(self) -> bool:
        return self.chooser()[0] is not None

    # -- one decision call ------------------------------------------------------------------------------
    def ask(self, system: str, prompt: str) -> tuple[dict | None, str]:
        """Ask the free model for a JSON object. Returns (answer, note). answer None = off or failed; the
        caller then falls back. Never raises."""
        brain, why = self.chooser()
        if brain is None:
            return None, why or "no decision model"
        try:
            final = None
            for event in brain.send([Message("user", prompt[:MAX_PROMPT_CHARS])], system):
                if isinstance(event, Completed):
                    final = event
            if final is None:
                return None, f"{brain.name} gave no answer"
        except BrainError as exc:
            return None, f"{brain.name} failed: {str(exc)[:160]}"
        except Exception as exc:                  # a bug here must never end a user's turn
            log.error("decision_crashed", extra={"error": f"{exc.__class__.__name__}: {exc}"[:300]})
            return None, f"{brain.name} failed ({exc.__class__.__name__})"
        self._count(brain, final)
        answer = parse_json_object(final.text)
        if answer is None:
            return None, f"{brain.name} did not answer in the expected form"
        return answer, ""

    def _count(self, brain, final: Completed) -> None:
        """The decision call's own tokens go in the counter too (free, but visible)."""
        try:
            self.agent.ledger.record(session_id="decision-layer", turn_id=uuid.uuid4().hex, brain=brain.name,
                                     model=final.model, usage=final.usage if isinstance(final.usage, Usage) else Usage(),
                                     pricing=brain.pricing)
        except Exception as exc:
            log.warning("decision_not_counted", extra={"error": str(exc)[:200]})
