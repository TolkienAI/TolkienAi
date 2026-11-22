"""The `tolkienai build` and `tolkienai builds` commands.

  tolkienai build <prompt-file> [--slice NAME] [--resume ID] [--min-minutes N]   commission a build
  tolkienai builds [--limit N]          list jobs (--limit N: only the N most recent)
  tolkienai builds <id> [--diff|--json] one job: record, log tail, diff stat, report
  tolkienai builds approve <id>         say YES to the waiting merge (merges, commits, restarts)
  tolkienai builds deny <id>            say NO (nothing merges, nothing restarts)
  tolkienai builds request <id>         ask again after a request expired
  tolkienai builds discard <id>         remove a finished, unmerged build's staging copy
  tolkienai builds usage                builder usage (separate from the brain token counter)

Everything shown comes from the job record, which the chief fills from direct
checks — never from the builder's own summary.
"""

from __future__ import annotations

import getpass
import json
import sys
from pathlib import Path

from ..approvals import ApprovalError, describe
from . import jobs as J
from . import watcher
from .. import hostos
from .driver import MERGE_KIND, WINDOWS_REFUSAL, Builder, BuildRefused, hm

VERBS = ("approve", "deny", "request", "discard", "usage")


def _tokens(usage: dict | None, source: str | None = None) -> str:
    if not usage:
        return "not known yet"
    return (f"in {usage.get('input_tokens', 0):,} · out {usage.get('output_tokens', 0):,} · "
            f"cache read {usage.get('cache_read_input_tokens', 0):,} · "
            f"cache write {usage.get('cache_creation_input_tokens', 0):,}"
            + (" · counted from the session transcript (the run wrote no result): at least this much"
               if source == "transcript" else ""))


def _time_limit(job: dict) -> str:
    """How long this build may run, and what sets that limit."""
    if not job.get("time_limit_s"):
        return "-"
    if job.get("time_limit_by") == "sign-in pass":
        why = (f"its Claude sign-in pass lapses at {job.get('signin_pass_lapses_at')}; "
               "a build cannot outlive its pass")
    else:
        why = "builder.max_runtime_s"
    return f"may run up to {hm(job['time_limit_s'])} ({why})"


def _tests(tests: dict | None) -> str:
    if not tests:
        return "-"
    slice0 = tests.get("slice0") or {}
    return (f"{tests.get('passed', 0)}/{tests.get('ran', 0)} passed · "
            f"Slice 0: {slice0.get('passed', 0)}/{slice0.get('ran', 0)}")


def _line(job: dict) -> str:
    return (f"{job['id']:34} {job['status']:8} {job.get('merge') or '-':18} "
            f"{job.get('diff_stat') or '-':24} tests {_tests(job.get('tests'))}")


def cmd_build(args) -> int:
    if hostos.IS_WINDOWS:
        print(WINDOWS_REFUSAL)
        return 1
    builder = Builder()
    floor = getattr(args, "min_minutes", None)
    if floor is not None and not 5 <= floor <= 600:
        print("--min-minutes must be between 5 and 600.")
        return 2
    try:
        job = builder.build(args.prompt_file, args.slice, resume=args.resume, report_path=args.report,
                            min_signin_s=None if floor is None else floor * 60.0)
    except (BuildRefused, J.JobError) as exc:
        print(f"Build refused — nothing was launched.\n{exc}")
        return 1
    if job["status"] != J.RUNNING:
        print(f"Build {job['id']} was NOT launched: {job['status']} — {job.get('status_detail')}")
        return 1
    print(f"Build {job['id']} launched ({job['slice']}).\n"
          f"  staging : {job['staging_dir']}  (sealed copy of {job['base_commit'][:12]})\n"
          f"  pid     : {job['pid']}\n"
          f"  time    : {_time_limit(job)}\n"
          f"  log     : {job['log_path']}\n"
          f"  errors  : {job['err_path']}\n"
          f"  watch   : tolkienai builds {job['id']}\n"
          "It runs in the background. Nothing reaches the live repo or the service without your approval.")
    return 0


def _show(builder: Builder, job: dict) -> None:
    print(f"Build {job['id']} · {job['slice']}")
    alive = watcher.is_alive(job.get("pid"), job.get("pid_start"))
    print(f"  status   : {job['status']}" + (f" — {job['status_detail']}" if job.get("status_detail") else ""))
    if job.get("_note"):
        print(f"  note     : {job['_note']}")
    print(f"  merge    : {job.get('merge') or 'nothing waiting'}"
          + (f" — {job['merge_error']}" if job.get("merge_error") else ""))
    print(f"  process  : pid {job.get('pid')} · {'ALIVE' if alive else 'not running'}"
          f" · started {job.get('started_at') or '-'} · finished {job.get('finished_at') or '-'}")
    print(f"  model    : {job.get('model') or 'not seen yet'} (a build must run on {job.get('expected_model')})")
    if job.get("terminal_reason") or job.get("duration_ms"):
        print(f"  ended    : terminal reason {job.get('terminal_reason')} · is_error {job.get('is_error')} · "
              f"{int(job.get('duration_ms') or 0) / 1000:.0f} s · {job.get('num_turns')} turn(s)")
    if job.get("time_limit_s"):
        print(f"  time     : {_time_limit(job)}")
    print(f"  usage    : {_tokens(job.get('model_usage'), job.get('usage_source'))}")
    print(f"  base     : {job['base_commit']}")
    print(f"  staging  : {job['staging_dir']}" + ("  (removed)" if job.get("staging_removed") else ""))
    print(f"  prompt   : {job['prompt_path']}")
    print(f"  logs     : {job['log_path']} · {job['err_path']}")
    print(f"  report   : {job['report_path']} — "
          + ("exists in staging" if (Path(job['staging_dir']) / job['report_path']).is_file() else "not in staging"))
    print(f"  diff     : {job.get('diff_stat') or 'not measured yet'}"
          + (f" · sha256 {job['diff_sha256'][:16]}…" if job.get("diff_sha256") else ""))
    print(f"  tests    : {_tests(job.get('tests'))}  (run and counted by the chief)")
    if job.get("jail_refusals"):
        print(f"  jail     : {job['jail_refusals']} tool call(s) refused — {job.get('jail_log_path')}")
    if job.get("limit_reset"):
        print(f"  limit    : {job['limit_reset']}")
    if job.get("quarantined"):
        print("  QUARANTINED: secret-looking content in the diff — this build can never be merged")
    for chk in job.get("checks") or []:
        print(f"    [{'ok ' if chk['ok'] else 'FAIL'}] {chk['name']:13} {chk['detail']}")
    for warning in job.get("warnings") or []:
        print(f"    heads-up: {warning}")
    if job.get("merge_commit"):
        print(f"  merged   : {job['merge_commit']} — service: {job.get('service_after_merge')}")
    if job.get("rolled_back_to"):
        print(f"  ROLLED BACK to {job['rolled_back_to']} — service: {job.get('service_after_rollback')}")
    if job.get("resume_command"):
        print(f"  resume   : {job['resume_command']}")
    if job.get("command"):
        print(f"  command  : {job['command']}")

    files = job.get("files_changed") or []
    if files:
        print("\nFiles changed:")
        for entry in files[:40]:
            print(f"  {entry}")
        if len(files) > 40:
            print(f"  … and {len(files) - 40} more")
        print(f"  full diff: tolkienai builds {job['id']} --diff")

    err_tail = watcher.tail(job["err_path"]) if job.get("err_path") else []
    print(f"\nLast lines of {Path(job['err_path']).name if job.get('err_path') else 'the error log'}:")
    for text in err_tail or ["(empty)"]:
        print(f"  {text}")
    if job.get("jail_log_path"):
        refused = watcher.tail(job["jail_log_path"], lines=5)
        if refused:
            print("\nLast refused tool calls:")
            for text in refused:
                print(f"  {text}")

    report = Path(job["staging_dir"]) / job["report_path"]
    if report.is_file() and not report.is_symlink():
        lines = report.read_text(encoding="utf-8", errors="replace").splitlines()
        print(f"\nReport ({job['report_path']}, {len(lines)} lines — the builder's words, not evidence):")
        for text in lines[:15]:
            print(f"  | {text[:160]}")
        if len(lines) > 15:
            print(f"  | … ({len(lines) - 15} more lines)")

    if job.get("merge") == J.AWAITING and job.get("approval_id"):
        try:
            print("\nWaiting for you:\n" + describe(builder.queue.get(job["approval_id"])))
            print(f"  → tolkienai builds approve {job['id']}   |   tolkienai builds deny {job['id']}")
        except ApprovalError:
            pass


def _limit(args) -> int | None:
    """The --limit value as a whole number of 1 or more; None when the flag was
    not given. Raises ValueError for anything else."""
    raw = getattr(args, "limit", None)
    if raw is None:
        return None
    text = str(raw)
    if not (text.isascii() and text.isdigit()) or int(text) < 1:
        raise ValueError(text)
    return int(text)


def cmd_builds(args) -> int:
    if hostos.IS_WINDOWS:
        print(WINDOWS_REFUSAL)
        return 1
    items = list(args.items)
    limit = None
    if not items:
        try:
            limit = _limit(args)
        except ValueError as exc:
            print(f"--limit must be a whole number of 1 or more, not {str(exc)!r}.")
            return 2
    builder = Builder()
    try:
        if not items:
            jobs = builder.tick()
            if limit is not None:
                jobs = jobs[-limit:]
            if args.json:
                print(json.dumps(jobs, indent=2, ensure_ascii=False))
                return 0
            if not jobs:
                print("No builds yet. Start one with:  tolkienai build <prompt-file> [--slice NAME]")
                return 0
            print(f"{'id':34} {'status':8} {'merge':18} {'diff':24} tests (as verified)")
            for job in jobs:
                print(_line(job))
            print(f"\nJob records: {builder.store.dir}")
            return 0

        verb = items[0] if items[0] in VERBS else None
        if verb == "usage":
            snap = builder.usage.snapshot()
            if args.json:
                print(json.dumps(snap, indent=2, ensure_ascii=False))
                return 0
            print(f"Builder usage file: {builder.usage.path}\n{snap['note']}")
            total = snap["total"]
            print(f"\nAll builder runs: {total['runs']} run(s) · {_tokens(total)} · "
                  f"{total['duration_ms'] / 1000:.0f} s")
            for run in snap["runs"]:
                spent = _tokens(run, run.get("usage_source")) if run.get("usage_known", True) else \
                    "usage not known (no result and no transcript)"
                print(f"  {run['job_id']}: {run['status']} · {run['model']} · {spent} · "
                      f"{run['duration_ms'] / 1000:.0f} s · ended: {run['terminal_reason']}")
            return 0
        if verb and len(items) != 2:
            print(f"Usage: tolkienai builds {verb} <id>")
            return 2
        if not verb and len(items) != 1:
            print("Usage: tolkienai builds [<id> | approve <id> | deny <id> | request <id> | discard <id> | usage]")
            return 2
        job_id = items[-1]

        if verb in ("approve", "deny"):
            job = builder.decide(job_id, verb == "approve", by=f"cli:{getpass.getuser()}", note=args.note or "")
            if verb == "deny":
                print(f"DENIED — build {job_id} was not merged. Live repo unchanged, service untouched.\n"
                      f"Its staging copy is kept until {job.get('keep_until')} for you to look at.")
                return 0
            if job.get("merge") == J.MERGED:
                print(f"MERGED build {job_id} as commit {job['merge_commit'][:12]}.\n"
                      f"Service after restart: {job.get('service_after_merge')}\nStaging copy removed.")
                return 0
            if job.get("merge") == J.ROLLED_BACK:
                print(f"MERGED-WITH-ROLLBACK: {job.get('merge_error')}\n"
                      f"Service after rollback: {job.get('service_after_rollback')}")
                return 1
            print(f"NOT MERGED ({job.get('merge')}): {job.get('merge_error') or job.get('status_detail')}")
            return 1
        if verb == "request":
            job = builder.request_again(job_id)
            print("Asked again:\n" + describe(builder.queue.get(job["approval_id"])))
            print(f"  → tolkienai builds approve {job_id}   |   tolkienai builds deny {job_id}")
            return 0
        if verb == "discard":
            job = builder.discard(job_id)
            print(f"Staging copy of {job_id} removed." if job.get("staging_removed")
                  else f"Could not remove it: {job.get('cleanup_problem')}")
            return 0 if job.get("staging_removed") else 1

        if args.diff:
            sys.stdout.buffer.write(builder.full_diff(job_id))
            return 0
        job = builder.refresh(job_id)
        if args.json:
            print(json.dumps(job, indent=2, ensure_ascii=False))
        else:
            _show(builder, job)
        return 0
    except (BuildRefused, J.JobError, ApprovalError) as exc:
        print(f"Not done: {exc}")
        return 1


def merge_job_for(request: dict) -> str | None:
    """The build a queue entry belongs to, if it is a merge request."""
    if request.get("kind") == MERGE_KIND:
        return (request.get("meta") or {}).get("job_id")
    return None


def register(sub) -> None:
    p = sub.add_parser("build", help="commission a build from a slice prompt file (runs in a sealed staging copy)")
    p.add_argument("prompt_file", help="the slice prompt, e.g. docs/SLICE3-PROMPT.md")
    p.add_argument("--slice", help="slice name, e.g. slice-3 (default: taken from the file name)")
    p.add_argument("--resume", metavar="ID", help="continue a limit-stopped or failed build in its staging copy")
    p.add_argument("--report", metavar="PATH", help="where in staging the builder must write its report "
                                                    "(default: docs/<SLICE>-REPORT.md)")
    p.add_argument("--min-minutes", type=float, metavar="N",
                   help="start only if Claude Code's sign-in pass is good for at least N more minutes "
                        "(default: builder.min_signin_validity_s, 2 hours). A build cannot outlive its pass.")
    p.set_defaults(func=cmd_build)

    p = sub.add_parser("builds", help="list builds, show one, or approve / deny its merge")
    p.add_argument("items", nargs="*", metavar="[approve|deny|request|discard|usage] [ID]",
                   help="nothing = list · ID = one build · approve ID / deny ID = the merge gate")
    p.add_argument("--diff", action="store_true", help="with an ID: print the full staging diff")
    p.add_argument("--json", action="store_true", help="raw job record(s)")
    p.add_argument("--limit", metavar="N", nargs="?", const="",
                   help="with the list: show only the N most recent builds")
    p.add_argument("--note", default="", help="with approve / deny: a note for the audit log")
    p.set_defaults(func=cmd_builds)
