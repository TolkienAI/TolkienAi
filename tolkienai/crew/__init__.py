"""The crew: the chief (TolkienAI itself) plus the owner's named bots.

  bots.py    who is on the crew — ~/.tolkienai/bots.json
  tasks.py   what each bot has been given and where it stands
  chief.py   the chief's side: picks a bot, hands the task over, reports back

A bot is not a second agent. It is the same agent core taking a turn with a
different prompt, fewer tools and its own bucket in the token counter — so the
allowlist, the approval queue, the sandbox and the audit log are the very same
ones the chief answers to.
"""

from .bots import CHIEF_ID, BotError, BotStore, parse_tools, tools_words
from .chief import Crew, CrewError, WarningNeeded
from .tasks import DONE, FAILED, NEEDS_REWORK, QUEUED, RUNNING, WAITING, TaskError, TaskStore

__all__ = ["CHIEF_ID", "BotError", "BotStore", "Crew", "CrewError", "WarningNeeded", "DONE", "FAILED",
           "NEEDS_REWORK", "QUEUED", "RUNNING", "WAITING", "TaskError", "TaskStore", "parse_tools", "tools_words"]

