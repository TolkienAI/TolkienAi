"""The verifier: scripted checks, never the builder's word.

A build reaches `passed` only if every check here passes. Each check is a
direct file / git / process check made by the chief:

  report        the report file exists in staging and is not empty
  diff          there is a change, and it holds no links or nested repos
  secrets       nothing secret-looking in the diff (a hit quarantines the job)
  claims        the report's stated files / lines match the real diff
  dependencies  every new dependency is declared and MIT / BSD / Apache-2.0
  tests         the slice's test suite passes (run here, counted here; nothing skipped)
  slice0-tests  the Slice 0 tests still pass (a regression is a fail)

Tests are builder-written code, so they run inside the jail with no network
(loopback only), on an exported copy of exactly the tree a merge would
produce. They see the machine's system folders read-only and nothing else:
no home folder, no live repo, no secrets.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from . import staging as stg

PERMISSIVE = re.compile(r"^(MIT|BSD|BSD[- ][23][- ]Clause|Apache[- ]2\.0|Apache License,? (Version )?2\.0)$", re.I)
CLAIM = r"^[\s\-*`]*{name}[`\s]*:[`\s]*(.+?)[`\s]*$"
PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
SECRET_VALUE = re.compile(
    r"((GEMINI|RADIUM|OPENAI|ANTHROPIC|NANOGPT)_API_KEY|[A-Z0-9_]*(BOT_TOKEN|SECRET_KEY|ACCESS_TOKEN))"
    r"\s*[\"']?\s*[=:]\s*[\"']?[A-Za-z0-9_\-:.]{16,}"
    r"|AIza[0-9A-Za-z_\-]{30,}|\bsk-[A-Za-z0-9_\-]{20,}|\bghp_[A-Za-z0-9]{30,}|\bxox[abp]-[A-Za-z0-9\-]{20,}"
    r"|\b\d{8,10}:[A-Za-z0-9_\-]{35}\b")
SECRET_MENTION = re.compile(r"secrets\.env|GEMINI_API_KEY|RADIUM_API_KEY")
DEPENDENCY_FILES = re.compile(r"(^|/)(requirements[^/]*\.txt|pyproject\.toml|setup\.py|setup\.cfg|Pipfile|package\.json)$")
IMPORT = re.compile(r"^\+\s*(?:import|from)\s+([A-Za-z_]\w*)")
RAN = re.compile(r"^Ran (\d+) tests? in ", re.M)
VERDICT = re.compile(r"^(OK|FAILED)(?: \((.*)\))?\s*$", re.M)


def check(name: str, ok: bool, detail: str) -> dict:
    return {"name": name, "ok": bool(ok), "detail": detail}


def parse_claims(report_text: str) -> dict:
    """The machine-checked block every builder report must carry."""
    claims: dict = {}
    for key in ("files-changed", "lines-added", "lines-removed", "tests-run"):
        match = re.search(CLAIM.format(name=key), report_text, re.M | re.I)
        if match and re.fullmatch(r"\d+", match.group(1).strip()):
            claims[key] = int(match.group(1).strip())
    match = re.search(CLAIM.format(name="new-dependencies"), report_text, re.M | re.I)
    if match:
        claims["new-dependencies"] = match.group(1).strip()
    return claims


def parse_dependencies(text: str) -> tuple[list[tuple[str, str]], list[str]]:
    """'none' or 'name (License), name (License)' -> ([(name, license)], [entries that could not be read])."""
    if text.strip().lower().rstrip(".") in ("none", "no", "0", "nothing"):
        return [], []
    deps, unreadable = [], []
    for entry in re.split(r"[;,]\s*(?![^()]*\))", text):
        match = re.fullmatch(r"\s*([A-Za-z0-9_.\-]+)\s*\(([^()]+)\)\s*", entry)
        if match:
            deps.append((match.group(1), match.group(2).strip()))
        elif entry.strip():
            unreadable.append(entry.strip())
    return deps, unreadable


def scan_secrets(diff: stg.Diff, secret_values: list[str]) -> tuple[list[str], list[str]]:
    """(hits, mentions). A hit quarantines the job. A mention is only the NAME of
    a secret (e.g. code that reads GEMINI_API_KEY from the secrets file): it is
    listed for the owner on the approval card, not treated as a leak."""
    hits, mentions = [], []
    for status, path in diff.paths:
        if status != "D" and stg.SECRET_FILE_NAMES.match(path.rsplit("/", 1)[-1]):
            hits.append(f"{path}: a secret-looking file is part of the change")
    text = diff.patch.decode("utf-8", "replace")
    for value in secret_values:
        if len(value) >= 6 and value in text:
            hits.append("the diff contains the value of a real secret from the secrets file")
            break
    current = "?"
    for line in text.splitlines():
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else line[4:]
        elif line.startswith("+"):
            if PRIVATE_KEY.search(line):
                hits.append(f"{current}: private-key marker")
            elif SECRET_VALUE.search(line):
                hits.append(f"{current}: something shaped like a key or token value")
            elif SECRET_MENTION.search(line):
                mentions.append(current)
    counted = [f"{path} ({mentions.count(path)} line(s))" for path in dict.fromkeys(mentions)]
    return list(dict.fromkeys(hits)), counted


def undeclared_imports(diff: stg.Diff, tree: Path, declared: list[str]) -> list[str]:
    """Modules newly imported by added Python lines that are neither standard
    library, nor part of this repo, nor declared in the report."""
    known = {name.lower().replace("-", "_") for name in declared}
    local = {p.name for p in tree.iterdir() if p.is_dir()} | {p.stem for p in tree.glob("*.py")}
    for sub in tree.glob("*/"):
        local |= {p.stem for p in sub.glob("*.py")} | {p.name for p in sub.iterdir() if p.is_dir()}
    found, current = [], ""
    for line in diff.patch.decode("utf-8", "replace").splitlines():
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else ""
        elif current.endswith(".py") and not line.startswith("+++"):
            match = IMPORT.match(line)
            if match:
                top = match.group(1)
                if (top not in sys.stdlib_module_names and top not in local and top != "__future__"
                        and top.lower() not in known and top not in found):
                    found.append(top)
    return found


def parse_unittest(output: str, exit_code: int | None) -> dict:
    ran = RAN.findall(output)
    verdicts = VERDICT.findall(output)
    result = {"ran": int(ran[-1]) if ran else 0, "failures": 0, "errors": 0, "skipped": 0, "ok": False}
    if verdicts:
        word, extra = verdicts[-1]
        for key, value in re.findall(r"(\w+)=(\d+)", extra or ""):
            if key in result:
                result[key] = int(value)
        result["ok"] = word == "OK" and exit_code == 0 and result["ran"] > 0
    result["passed"] = max(0, result["ran"] - result["failures"] - result["errors"] - result["skipped"])
    return result


def run_tests(tree: Path, argv: list[str], *, home: Path, timeout_s: float, log) -> dict:
    """Run one test command inside the jail (no network) with `tree` as the only
    visible, writable folder. Returns parse_unittest()'s dict plus exit/timeout."""
    read_fd, write_fd = os.pipe()
    cmd = stg.jail_command(net="none", cwd=tree, home=home, rw=[tree], status_fd=write_fd,
                           view="host") + [argv[0], *argv]
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home), "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8",
           "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"}
    timed_out, code = False, None
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                env=env, cwd="/", pass_fds=(write_fd,), start_new_session=True)
    finally:
        os.close(write_fd)
    try:
        output, _ = proc.communicate(timeout=timeout_s)
        code = proc.returncode
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, 15)
        except ProcessLookupError:
            pass
        proc.kill()
        output, _ = proc.communicate()
    note = os.read(read_fd, 4096).decode("utf-8", "replace")
    os.close(read_fd)
    text = output.decode("utf-8", "replace")
    log.write(f"\n$ {' '.join(argv)}   (jailed, no network, in {tree})\n{text}\n[exit {code}]\n")
    if note != "ok":   # the jail was not established: no host fallback, the tests did not run
        return {"ran": 0, "failures": 0, "errors": 0, "skipped": 0, "passed": 0, "ok": False,
                "problem": f"jail could not be set up ({note[:200]}); tests were not run"}
    result = parse_unittest(text, code)
    if timed_out:
        result.update(ok=False, problem=f"timed out after {int(timeout_s)} s")
    return result


def describe_tests(result: dict) -> str:
    if result.get("problem"):
        return result["problem"]
    bad = result["failures"] + result["errors"]
    return (f"{result['passed']}/{result['ran']} passed" + (f", {bad} failed" if bad else "")
            + (f", {result['skipped']} skipped" if result["skipped"] else ""))


def test_tree(tree: Path, job: dict, bcfg: dict, *, home: Path, log) -> tuple[list[dict], dict]:
    """The two test checks, on an exported tree. Returns (checks, tests record)."""
    timeout = float(bcfg.get("test_timeout_s", 900))
    suite = list(job.get("test_command") or bcfg.get("test_command") or
                 ["/usr/bin/python3", "-m", "unittest", "discover", "-s", "tests"])
    slice0 = list(bcfg.get("slice0_test_command") or ["/usr/bin/python3", "-m", "unittest", "tests.test_slice0"])
    minimum = int(bcfg.get("slice0_tests_min", 31))
    suite_result = run_tests(tree, suite, home=home, timeout_s=timeout, log=log)
    slice0_result = run_tests(tree, slice0, home=home, timeout_s=timeout, log=log)
    slice0_ok = slice0_result["ok"] and slice0_result["passed"] >= minimum
    # The builder's own quick run may skip the tests its jail cannot run. The chief's run is
    # the verdict, so here a skipped test is a test that did not pass.
    suite_ok = suite_result["ok"] and not suite_result["skipped"]
    skip_note = (" — a skipped test counts as not passed in the chief's run"
                 if suite_result["ok"] and suite_result["skipped"] else "")
    checks = [
        check("tests", suite_ok, f"{' '.join(suite[1:])}: {describe_tests(suite_result)}{skip_note}"),
        check("slice0-tests", slice0_ok,
              f"Slice 0 tests: {describe_tests(slice0_result)} (at least {minimum} must pass)"),
    ]
    return checks, {"suite": suite_result, "slice0": slice0_result, "slice0_required": minimum,
                    "passed": suite_result["passed"], "failed": suite_result["failures"] + suite_result["errors"],
                    "ran": suite_result["ran"]}


def verify(job: dict, bcfg: dict, *, live: Path, home: Path, secret_values: list[str], verify_log: Path) -> dict:
    """Run every check. Returns {'ok', 'failing', 'checks', 'tests', 'diff', ...}."""
    staging = Path(job["staging_dir"])
    checks: list[dict] = []
    out: dict = {"ok": False, "failing": None, "checks": checks, "tests": None, "quarantined": False,
                 "warnings": [], "secret_mentions": []}

    def done() -> dict:
        failed = [c for c in checks if not c["ok"]]
        out["ok"] = not failed
        out["failing"] = failed[0]["name"] if failed else None
        return out

    report = staging / job["report_path"]
    report_text = ""
    if report.is_symlink() or not report.is_file():
        checks.append(check("report", False, f"{job['report_path']} does not exist in staging"))
    else:
        report_text = report.read_text(encoding="utf-8", errors="replace")
        checks.append(check("report", bool(report_text.strip()),
                            f"{job['report_path']}: {len(report_text.encode())} bytes"))

    with tempfile.TemporaryDirectory(prefix="tolkienai-verify-") as tmp:
        tree = Path(tmp) / "tree"
        try:
            diff = stg.diff(live, staging, job["base_commit"], export_to=tree)
        except stg.StagingError as exc:
            checks.append(check("diff", False, f"could not read the staging diff: {exc}"))
            return done()
        out["diff"] = diff
        if diff.files == 0:
            checks.append(check("diff", False, "the build changed nothing"))
        elif diff.odd_entries:
            checks.append(check("diff", False, "; ".join(diff.odd_entries[:5])))
        else:
            checks.append(check("diff", True, diff.stat))

        hits, mentions = scan_secrets(diff, secret_values)
        out["secret_mentions"] = mentions
        out["quarantined"] = bool(hits)
        checks.append(check("secrets", not hits, "; ".join(hits[:5]) if hits else
                            "no secret values, key markers or secret files in the diff"
                            + (f" ({len(mentions)} file(s) mention a secret's name — listed for the owner)"
                               if mentions else "")))

        claims = parse_claims(report_text)
        out["claims"] = claims
        wanted = {"files-changed": diff.files, "lines-added": diff.added, "lines-removed": diff.removed}
        missing = [key for key in wanted if key not in claims]
        wrong = [f"{key}: report says {claims[key]}, the diff says {real}"
                 for key, real in wanted.items() if key in claims and claims[key] != real]
        if missing:
            checks.append(check("claims", False, "the report does not state " + ", ".join(missing)))
        else:
            checks.append(check("claims", not wrong, "; ".join(wrong) if wrong else
                                f"report matches the diff ({diff.stat})"))

        problems = []
        declared: list[str] = []
        if "new-dependencies" not in claims:
            problems.append("the report has no new-dependencies line")
        else:
            deps, unreadable = parse_dependencies(claims["new-dependencies"])
            declared = [name for name, _ in deps]
            problems += [f"{entry!r} names no licence" for entry in unreadable]
            problems += [f"{name}: licence {lic!r} is not MIT / BSD / Apache-2.0" for name, lic in deps
                         if not PERMISSIVE.match(lic)]
            out["dependencies"] = [{"name": name, "license": lic} for name, lic in deps]
        if tree.is_dir():
            extra = undeclared_imports(diff, tree, declared)
            if extra:
                problems.append("imports not declared as dependencies: " + ", ".join(extra))
        dep_files = [path for status, path in diff.paths if status != "D" and DEPENDENCY_FILES.search(path)]
        if dep_files and not declared:
            problems.append(f"{dep_files[0]} was added or changed but no dependency is declared")
        checks.append(check("dependencies", not problems, "; ".join(problems) if problems else
                            ("none added" if not declared else "declared and permissive: " + ", ".join(declared))))

        if out["quarantined"] or diff.files == 0 or diff.odd_entries:
            checks.append(check("tests", False, "not run: the diff failed an earlier check"))
            return done()
        verify_log.parent.mkdir(parents=True, exist_ok=True)
        with open(verify_log, "a", encoding="utf-8") as log:
            log.write(f"=== verifying {job['id']} · {diff.stat} · diff sha256 {diff.sha256} ===\n")
            test_checks, out["tests"] = test_tree(tree, job, bcfg, home=home, log=log)
        checks.extend(test_checks)
        if "tests-run" in claims and claims["tests-run"] != out["tests"]["ran"]:
            out["warnings"].append(f"the report says {claims['tests-run']} tests ran; the chief counted "
                                   f"{out['tests']['ran']}")
        if any(path == "tests/test_slice0.py" for _, path in diff.paths):
            out["warnings"].append("this build changed tests/test_slice0.py — read that part of the diff")
    return done()
