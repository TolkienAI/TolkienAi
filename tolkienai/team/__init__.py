"""Team bots (service half): the people on one server, who may use which bot, the facts the team shares,
and group threads where people and bots work together.

  people.py    the team: owner + members, invites, roles; which paired device is which person
  memory.py    team memory: explicit, owner-prunable, audit-logged
  threads.py   group threads, @-mentions, handoffs between bots with context
"""

from .memory import TeamMemoryError, TeamMemory
from .people import OWNER_ID, TeamError, TeamStore, home_of
from .threads import ThreadError, ThreadStore, Threads

__all__ = ["OWNER_ID", "TeamError", "TeamStore", "TeamMemory", "TeamMemoryError", "ThreadError", "ThreadStore",
           "Threads", "home_of"]
