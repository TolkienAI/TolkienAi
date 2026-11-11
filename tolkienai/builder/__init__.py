"""Slice B — the builder-driver.

TolkienAI is the chief; Claude Code is its builder. The chief commissions a
build in a sealed staging copy of its own repo, watches the run, checks the
result with scripts (never the builder's word), and asks the owner before
anything reaches the live repo or the live service.

  jobs.py       the chief's bookkeeping: one JSON record per build, usage file
  staging.py    the staging copy, the seal check, the diff, the jail command
  jail_exec.py  the jail a builder (and builder-written tests) runs inside
  tool_hook.py  refuses and logs builder tool calls that reach outside staging
  prompting.py  the builder prompt: staging contract + standing rules + slice + SPEC
  claim_stat.py the builder's own counter for the numbers its report must state
  watcher.py    is it alive, how did it end, was it a usage-limit stop
  verifier.py   the scripted checks a build must pass
  driver.py     preflight, detached launch, watch, verify, the merge gate, rollback
"""
