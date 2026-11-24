"""Reasoning levels (item #0): how hard a brain thinks before it answers.

Four layers, closest-to-the-turn wins, same shape as Second look (#57): a conversation's own
override, then the bot's own setting, then the owner's global default; a crew task's own level
narrows a bot's own setting the same way. `fast` always means "answer quickly", separate from (and
on top of) whatever `level` says.
"""

LEVELS = ("off", "low", "medium", "high", "max")
DEFAULT_LEVEL = "medium"

# Provider-native params exist for some brains (Gemini's thinking budget, the OpenAI-compatible and
# Codex-direct "reasoning effort"); brains without a native lever fall back to this central gating,
# applied uniformly in Agent.turn() regardless of brain.
_ROUND_SCALE = {"off": 0.5, "low": 0.75, "medium": 1.0, "high": 1.5, "max": 2.0}


def clamp(level: str | None) -> str:
    """A valid level, or the default if `level` is missing/unrecognized."""
    return level if level in LEVELS else DEFAULT_LEVEL


def rounds_for(base: int, level: str, fast: bool) -> int:
    """How many tool rounds this turn gets. `fast` always takes the lowest, whatever `level` says."""
    if fast:
        return max(1, int(base * _ROUND_SCALE["off"]))
    return max(1, round(base * _ROUND_SCALE.get(clamp(level), 1.0)))


def reasoning_prompt(level: str, fast: bool) -> str:
    """A system-prompt line for brains with no native reasoning/effort parameter (Claude Agent SDK,
    the Claude CLI, the ChatGPT/Codex CLI route): the only lever those routes have."""
    if fast:
        return "Answer quickly: keep thinking brief and ship the first good answer."
    level = clamp(level)
    if level == "off":
        return "Skip deliberation: answer directly, without extra thinking steps."
    if level == "low":
        return "Keep thinking light: a quick check is enough before answering."
    if level == "high":
        return "Think this through carefully before answering: check your work, consider alternatives."
    if level == "max":
        return ("Think this through as thoroughly as the task warrants: check your work, consider "
                "alternatives, and don't settle for the first answer that seems to fit.")
    return ""  # "medium" is the ordinary default; no extra line needed


def effort_3way(level: str, fast: bool) -> str:
    """The off/low/medium/high/max scale folded into the 3-way "low"/"medium"/"high" that the
    OpenAI-compatible APIs (Grok, Kimi) and the Codex direct (Responses API) route accept natively."""
    if fast:
        return "low"
    level = clamp(level)
    if level in ("off", "low"):
        return "low"
    if level in ("high", "max"):
        return "high"
    return "medium"
