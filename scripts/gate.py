"""zcrew gate - mechanical review gate for a ZCode worker run.

``zcrew gate [RUN|THREAD] [--self] [--no-verify] [--accept NOTE | --reject NOTE]``

Reads the worker contract the bridge recorded at agent-start
(bridge_compat.record_start: ~/.zcode-commander/gate/<runId>.json) and checks
what a program can check, so the reviewer only spends judgment on the rest:

- scope      changed files all match the SCOPE patterns written in `backticks`
- scope-tests test files outside SCOPE are only a warning: a worker that adds a
             test next to the code it changed is doing right, a person decides
             whether those tests belong to the task
- do-not     no changed file matches a DO NOT pattern
- tests      removed test lines, skip markers and deleted test files (a warning:
             a person decides whether they were intended)
- verify     every `backticked` VERIFY command, run here; items that look like
             file names are not run (listed for the reviewer instead), and on
             Windows POSIX-only commands run through Git Bash when installed;
             full output goes to a log file and only the failing lines are printed

The verdict is MECHANICAL: PASS / FAIL. Acceptance criteria written as plain
text are listed under JUDGMENT for the reviewer. ``--accept`` / ``--reject``
record the reviewer's decision (and bump nothing else), taking over the VERIFY
results of the last gate when the code has not changed since; ``--self`` is the same
check without recording, for the worker to run before it reports.

Read-only for the repository: it runs git read commands and the VERIFY commands
the contract names, and writes only its own record and logs.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Iterator, Mapping

DEFAULT_MAX_ROUNDS = 4
DEFAULT_VERIFY_TIMEOUT = 900
# VERIFY runs queue machine-wide: parallel workers' test suites (browsers,
# builds) slow each other down and turn flaky when they run at once.
QUEUE_WAIT_SECONDS = 900
QUEUE_STALE_SECONDS = 2 * 3600
QUEUE_POLL_SECONDS = 2.0
# --accept/--reject may use the last gate's VERIFY results instead of running the same
# commands on the same code again, but not for longer than this
REUSE_MAX_AGE_MS = 24 * 3600 * 1000
LINE_CLIP = 160
FAIL_LINES = 6
TEST_PATH_RE = re.compile(
    r"(^|/)(tests?|__tests__|specs?)/|\.(test|spec)\.[cm]?[jt]sx?$|(^|/)test_[^/]*\.py$"
    r"|_test\.(py|go)$|Tests?\.cs$",
    re.IGNORECASE,
)
REMOVED_TEST_RE = re.compile(
    r"^-\s*(def test_|async def test_|it\(|test\(|describe\(|\[Fact|\[Theory|\[Test|@Test|func Test|assert|expect\()"
)
SKIP_RE = re.compile(
    r"^\+.*(@(unittest\.)?skip|pytest\.mark\.skip|\bxit\(|\bxdescribe\(|\.skip\(|\.only\(|\[Ignore|t\.Skip\()"
)
ERRORISH_RE = re.compile(r"fail|error|assert|expected|exception|traceback|cannot|not found", re.IGNORECASE)
POSIX_HINT = ("this command uses POSIX shell syntax; cmd.exe cannot run it "
              "(install Git for Windows, or write it for cmd)")

Runner = Callable[..., "subprocess.CompletedProcess[str]"]

_LIB_NAME = "_zcrew_bridge_compat"
_ACTIVITY_NAME = "_zcrew_zcode_activity"


def _compat() -> ModuleType:
    """bridge_compat.py next to this file; it owns the record format."""
    module = sys.modules.get(_LIB_NAME)
    if module is not None:
        return module
    spec = importlib.util.spec_from_file_location(_LIB_NAME, Path(__file__).resolve().parent / "bridge_compat.py")
    if spec is None or spec.loader is None:
        raise ImportError("cannot load bridge_compat.py next to gate.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _activity() -> ModuleType | None:
    """zcode_activity.py next to this file, or None when it is absent."""
    module = sys.modules.get(_ACTIVITY_NAME)
    if module is not None:
        return module
    path = Path(__file__).resolve().parent / "zcode_activity.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location(_ACTIVITY_NAME, path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # registered first: the module has dataclasses
    spec.loader.exec_module(module)
    return module


class GateError(Exception):
    """A problem the user can fix; printed as one line."""


# --- pure helpers ------------------------------------------------------------------


def _norm(path: str) -> str:
    path = path.replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path


def pattern_regex(pattern: str) -> "re.Pattern[str]":
    """``**`` crosses folders, ``*`` and ``?`` stay inside one; a pattern without
    wildcards also matches everything under it (``src/hero`` and ``src/hero/``)."""
    pat = _norm(pattern).rstrip("/")
    out, i = "", 0
    while i < len(pat):
        if pat.startswith("**", i):
            out += ".*"
            i += 2
        elif pat[i] == "*":
            out += "[^/]*"
            i += 1
        elif pat[i] == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(pat[i])
            i += 1
    tail = "" if "*" in pat or "?" in pat else "(/.*)?"
    return re.compile("^" + out + tail + "$", re.IGNORECASE if os.name == "nt" else 0)


def matches_any(path: str, patterns: list[str]) -> bool:
    path = _norm(path)
    return any(pattern_regex(p).match(path) for p in patterns)


def is_test_path(path: str) -> bool:
    return bool(TEST_PATH_RE.search(_norm(path)))


def clip(text: str, limit: int = LINE_CLIP) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def failing_lines(output: str, limit: int = FAIL_LINES) -> list[str]:
    lines = [ln.rstrip() for ln in output.splitlines() if ln.strip()]
    picked = [ln for ln in lines if ERRORISH_RE.search(ln)][:limit]
    return [clip(ln) for ln in (picked or lines[-limit:])]


def scan_test_diff(diff: str) -> dict[str, dict[str, int]]:
    """Per test file: removed test lines and added skip markers, from ``git diff -U0``."""
    found: dict[str, dict[str, int]] = {}
    current: str | None = None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            target = line[4:].strip()
            current = _norm(target[2:]) if target.startswith("b/") else None
        elif line.startswith("--- ") or line.startswith("@@") or current is None:
            continue
        elif REMOVED_TEST_RE.match(line):
            found.setdefault(current, {"removed": 0, "skips": 0})["removed"] += 1
        elif SKIP_RE.match(line):
            found.setdefault(current, {"removed": 0, "skips": 0})["skips"] += 1
    return found


def _norm_command(text: str) -> str:
    """Comparable form of a command line: quotes stripped (workers quote the
    executable path), whitespace collapsed, lower-case (Windows paths do not
    care about case, nor about / versus \\)."""
    return " ".join(text.replace('"', "").replace("'", "").replace("\\", "/").split()).lower()


def worker_ran_verify(commands: list[str], session_activities: list[Any], since_ms: int) -> list[str]:
    """VERIFY commands with no matching worker shell command at or after ``since_ms``.

    A worker command (the one-line summary, leading ``cd <dir> &&`` already
    stripped, possibly clipped) matches a VERIFY command when, normalised via
    ``_norm_command``, it contains the whole command or its first three words -
    so ``npm run lint 2>&1 | tail``, a quoted executable, an env-assignment
    prefix and a clipped summary still match.
    """
    ran = [
        _norm_command(str(a.summary))
        for a in session_activities
        if getattr(a, "kind", None) == "command" and int(getattr(a, "at_ms", 0)) >= since_ms
    ]
    missing: list[str] = []
    for command in commands:
        compact = _norm_command(command)
        head = " ".join(compact.split()[:3])
        if not any(compact in text or (head and head in text) for text in ran):
            missing.append(command)
    return missing


# --- records and config --------------------------------------------------------------


def _same_dir(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    def norm(path: str) -> str:
        return os.path.normcase(os.path.realpath(path))

    return norm(a) == norm(b)


def resolve_record(env: Mapping[str, str], ident: str | None, cwd: str) -> tuple[Path, dict[str, Any]]:
    compat = _compat()
    files = compat.record_files(env)
    if not files:
        raise GateError(f"no gate records yet in {compat.state_dir(env)} (they are written by agent-start)")
    if ident:
        hits = []
        for path in files:
            data = compat._read_json(path) or {}
            ids = [str(data.get("threadId") or "")] + [str(r) for r in data.get("runIds") or []]
            if any(i == ident or (len(ident) >= 4 and (i.startswith(ident) or i.startswith("sess_" + ident))) for i in ids):
                hits.append((path, data))
        if not hits:
            raise GateError(f"no gate record matches {ident!r}")
        if len(hits) > 1:
            raise GateError(f"{ident!r} matches {len(hits)} records; give a longer id")
        return hits[0]
    for path in files:
        data = compat._read_json(path) or {}
        if _same_dir(data.get("cwd"), cwd):
            return path, data
    raise GateError(f"no gate record for {cwd}; pass a run id or thread id")


def max_rounds(cwd: str | None, env: Mapping[str, str]) -> int:
    compat = _compat()
    home = Path(env.get("USERPROFILE") or env.get("HOME") or Path.home())
    paths = ([Path(cwd) / ".claude" / "zcode-commander.json"] if cwd else []) + [home / ".zcode-commander" / "config.json"]
    for path in paths:
        value = (compat._read_json(path) or {}).get("maxCorrectionRounds")
        if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
            return value
    return DEFAULT_MAX_ROUNDS


# --- git ------------------------------------------------------------------------------


def _git(cwd: str, *args: str, run: Runner = subprocess.run) -> str:
    try:
        done = run(["git", "-C", cwd, *args], capture_output=True, text=True, errors="replace", timeout=60, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise GateError(f"git {args[0]} failed: {exc}") from exc
    if done.returncode != 0:
        raise GateError(f"git {args[0]} failed: {clip(done.stderr or done.stdout)}")
    return done.stdout


def _git_succeeds(cwd: str, *args: str, run: Runner = subprocess.run) -> bool:
    try:
        return run(["git", "-C", cwd, *args], capture_output=True, text=True, errors="replace",
                   timeout=60, check=False).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def diff_base(cwd: str, base: str, run: Runner = subprocess.run) -> tuple[str, dict[str, Any] | None]:
    """What to diff the worker's folder against, and a ``history`` check when HEAD moved.

    Workers never commit (AGENTS.md), so after a merge or fast-forward into the folder the
    commits past the recorded base belong to the commander: the worker's change is what is
    uncommitted on top of HEAD. A base that is no longer an ancestor of HEAD (history was
    rewritten) cannot be told apart, so the recorded base stays.
    """
    head = _git(cwd, "rev-parse", "HEAD", run=run).strip()
    if head == base:
        return base, None
    if not _git_succeeds(cwd, "merge-base", "--is-ancestor", base, "HEAD", run=run):
        return base, check("history", "WARN", "base commit is not an ancestor of HEAD; diffing against the recorded base")
    count = _git(cwd, "rev-list", "--count", f"{base}..HEAD", run=run).strip()
    committed = sorted({_norm(p) for p in _git(cwd, "diff", "--name-only", base, "HEAD", run=run).splitlines() if p.strip()})
    return "HEAD", check(
        "history", "WARN",
        f"HEAD moved since agent-start ({count} commits); files changed by them are not checked as worker changes",
        committed[:8])


def changed_files(cwd: str, base: str, dirty: list[str], run: Runner = subprocess.run) -> list[str]:
    tracked = _git(cwd, "diff", "--name-only", base, run=run).splitlines()
    untracked = _git(cwd, "ls-files", "--others", "--exclude-standard", run=run).splitlines()
    skip = {_norm(p) for p in dirty}
    seen: dict[str, None] = {}
    for path in tracked + untracked:
        if path.strip() and _norm(path) not in skip:
            seen[_norm(path)] = None
    return sorted(seen)


def code_fingerprint(data: Mapping[str, Any], cwd: str, base: str | None,
                     run: Runner = subprocess.run) -> str | None:
    """A hash of everything a gate result depends on: the contract, the round, HEAD, the
    index, the uncommitted diff, size, time, mode and link target of every file, and the content
    of new ones (reading all of a big repository takes longer than many a VERIFY). None when something cannot be read whole (a submodule, a nested checkout, a link to
    a folder); then no result is reused. A needless None or change only costs a VERIFY run,
    so doubt goes that way. Not covered: files git ignores, and an edit git's diff hides that
    also keeps size and time."""
    digest = hashlib.sha256()
    root = Path(cwd)
    try:
        rev = _git(cwd, "rev-parse", base, run=run).strip() if base else None  # a branch name can move
        digest.update(json.dumps(
            [data.get("contract"), data.get("rounds"), data.get("runIds"), data.get("base"), data.get("dirty"), rev],
            sort_keys=True).encode())
        digest.update(_git(cwd, "rev-parse", "HEAD", run=run).encode())
        for args in (["ls-files", "-s", "-z"], ["diff", "--binary", "--no-ext-diff", "HEAD"]):
            done = subprocess.run(["git", "-C", cwd, *args], capture_output=True, timeout=60, check=False)
            if done.returncode != 0:
                return None
            digest.update(done.stdout)
        # git's diff hides assume-unchanged files, line-ending changes and what a link leads to
        new = set(_ls_files(cwd, "--others", "--exclude-standard"))
        for rel in filter(None, sorted({*_ls_files(cwd), *new})):
            path = root / rel
            target = os.readlink(path) if path.is_symlink() else ""
            digest.update(f"\0{rel}\0{target}\0".encode("utf-8", "surrogateescape"))
            try:
                info = path.stat()
            except FileNotFoundError:
                digest.update(b"gone")
                continue
            if not stat.S_ISREG(info.st_mode):
                return None
            if rel not in new:
                digest.update(f"{info.st_size} {info.st_mtime_ns} {info.st_mode}".encode())
                continue
            digest.update(f"{info.st_size} {info.st_mode}\0".encode())
            with open(path, "rb") as handle:
                while chunk := handle.read(1 << 20):
                    digest.update(chunk)
    except (GateError, OSError, subprocess.SubprocessError, TypeError, ValueError):
        return None
    return digest.hexdigest()


def _ls_files(cwd: str, *args: str) -> list[str]:
    done = subprocess.run(["git", "-C", cwd, "ls-files", "-z", *args], capture_output=True, timeout=60, check=True)
    return sorted(set(os.fsdecode(done.stdout).split("\0")))


def reusable_result(data: Mapping[str, Any], fingerprint: str | None, now_ms: int) -> dict[str, Any] | None:
    """The record's last gate when it ran VERIFY on exactly this code, else None."""
    last = data.get("lastGate")
    if not fingerprint or not isinstance(last, dict) or last.get("code") != fingerprint:
        return None
    if not isinstance(last.get("verify"), list) or not 0 <= now_ms - int(last.get("at") or 0) <= REUSE_MAX_AGE_MS:
        return None
    return last


# --- checks ---------------------------------------------------------------------------


def check(name: str, status: str, detail: str = "", lines: list[str] | None = None) -> dict[str, Any]:
    return {"name": name, "status": status, "detail": detail, "lines": lines or []}


def check_scope(files: list[str], scope: list[str]) -> list[dict[str, Any]]:
    """The ``scope`` check, plus a ``scope-tests`` WARN when test files sit
    outside SCOPE: adding a test next to the code a worker changes is good
    behaviour, so the gate only points them out and a person decides."""
    if not scope:
        return [check("scope", "SKIP", "no `backticked` path in SCOPE, so nothing to check by program")]
    outside = [f for f in files if not matches_any(f, scope)]
    stray_tests = [f for f in outside if is_test_path(f)]
    outside_rest = [f for f in outside if not is_test_path(f)]
    out: list[dict[str, Any]] = []
    if outside_rest:
        out.append(check("scope", "FAIL", f"{len(outside_rest)} of {len(files)} changed files outside SCOPE", outside_rest[:8]))
    else:
        note = f" ({len(stray_tests)} test file(s) outside it, see scope-tests)" if stray_tests else ""
        out.append(check("scope", "PASS", f"{len(files)} files changed, all inside {', '.join(scope)}{note}"))
    if stray_tests:
        out.append(check("scope-tests", "WARN",
                         f"{len(stray_tests)} test files outside SCOPE (check they belong to this task)", stray_tests[:8]))
    return out


def check_do_not(files: list[str], do_not: list[str]) -> dict[str, Any]:
    if not do_not:
        return check("do-not", "SKIP", "no `backticked` path in DO NOT")
    hit = [f for f in files if matches_any(f, do_not)]
    if hit:
        return check("do-not", "FAIL", f"{len(hit)} changed files match DO NOT", hit[:8])
    return check("do-not", "PASS", f"no change in {', '.join(do_not)}")


def check_tests(cwd: str, base: str, files: list[str], run: Runner = subprocess.run) -> dict[str, Any]:
    deleted = [
        _norm(p) for p in _git(cwd, "diff", "--name-only", "--diff-filter=D", base, run=run).splitlines()
        if is_test_path(p)
    ]
    touched = [f for f in files if is_test_path(f) and f not in deleted]
    notes = [f"deleted test file {p}" for p in deleted]
    if touched:
        diff = _git(cwd, "diff", "-U0", base, "--", *touched, run=run)
        for path, counts in sorted(scan_test_diff(diff).items()):
            if counts["removed"]:
                notes.append(f"{path}: {counts['removed']} test/assert line(s) removed")
            if counts["skips"]:
                notes.append(f"{path}: {counts['skips']} skip/only marker(s) added")
    if notes:
        return check("tests", "WARN", "check these were intended", notes[:8])
    return check("tests", "PASS", "no removed tests, skip markers or deleted test files")


def find_git_bash(run: Runner = subprocess.run) -> str | None:
    """Git for Windows' bash.exe, or None when it cannot be found.

    ``shutil.which("bash")`` is not good enough on Windows: it can return the
    WSL launcher ``C:\\Windows\\System32\\bash.exe``, which cannot run a VERIFY
    command against the working tree. Derive bash from ``git --exec-path``
    (``.../mingw64/libexec/git-core`` -> ``.../bin/bash.exe`` or
    ``.../usr/bin/bash.exe``), else ``%ProgramFiles%\\Git\\bin\\bash.exe``;
    anything in System32 is never used.
    """
    candidates: list[Path] = []
    try:
        done = run(["git", "--exec-path"], stdin=subprocess.DEVNULL, capture_output=True,
                   text=True, timeout=15, check=False)
    except (OSError, subprocess.SubprocessError):
        done = None
    if done is not None and done.returncode == 0 and (done.stdout or "").strip():
        for parent in Path(done.stdout.strip()).parents:
            candidates += [parent / "bin" / "bash.exe", parent / "usr" / "bin" / "bash.exe"]
    program_files = os.environ.get("ProgramFiles")
    if program_files:
        candidates.append(Path(program_files) / "Git" / "bin" / "bash.exe")
    for candidate in candidates:
        if "system32" in str(candidate).lower():
            continue
        if candidate.is_file():
            return str(candidate)
    return None


def check_verify(
    commands: list[str], cwd: str, log_dir: Path, tag: str, timeout: int,
    run: Runner = subprocess.run,
    bash_finder: Callable[[], str | None] | None = None,
    outputs: dict[str, tuple[int | None, str]] | None = None,
    name: str = "verify",
) -> list[dict[str, Any]]:
    """Run each command; ``outputs`` (when given) collects command -> (exit code or None
    for a timeout, full output) for the acceptance-criteria verdicts."""
    if not commands:
        return [check("verify", "SKIP", "no `backticked` command in VERIFY")]
    compat = _compat()
    bash_cache: dict[str, str | None] = {}

    def find_bash() -> str | None:
        if "bash" not in bash_cache:  # one git --exec-path lookup per gate run
            bash_cache["bash"] = bash_finder() if bash_finder else find_git_bash(run)
        return bash_cache["bash"]

    log_dir.mkdir(parents=True, exist_ok=True)
    out: list[dict[str, Any]] = []
    for n, command in enumerate(commands, 1):
        log = log_dir / f"{tag}-{name}{n}.log"
        started = time.monotonic()
        argv: list[str] | str = command
        shell = True
        via_bash = False
        missing_bash = False
        # cmd.exe cannot run POSIX syntax (rm, env assignments, $(...)); Git Bash can
        if os.name == "nt" and compat.needs_posix_shell(command):
            bash = find_bash()
            if bash:
                argv, shell, via_bash = [bash, "-c", command], False, True
            else:
                missing_bash = True
        try:
            done = run(argv, shell=shell, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
                       text=True, errors="replace", timeout=timeout, check=False)
            text, code = (done.stdout or "") + (done.stderr or ""), done.returncode
        except subprocess.TimeoutExpired as exc:
            text = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
            code = None
        except OSError as exc:
            text, code = str(exc), 127
        try:
            log.write_text(text, encoding="utf-8")
        except OSError:
            pass
        if outputs is not None:
            outputs[command] = (code, text)
        took = f"{time.monotonic() - started:.0f}s"
        note = " (via bash)" if via_bash else ""
        if code == 0:
            out.append(check(name, "PASS", f"{command} -> exit 0 ({took}){note}"))
        else:
            lines = failing_lines(text)
            if missing_bash:
                lines = lines + [POSIX_HINT]
            if code is None:
                out.append(check(name, "FAIL", f"{command} -> timed out after {timeout}s (log: {log}){note}", lines))
            else:
                out.append(check(name, "FAIL", f"{command} -> exit {code} ({took}, log: {log}){note}", lines))
    return out


@contextlib.contextmanager
def verify_queue(
    lock: Path, wait: float, *,
    sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
) -> Iterator[dict[str, Any]]:
    """Hold the machine-wide VERIFY lock; yields ``{"waited": s, "held": bool}``.

    Waits at most ``wait`` seconds, then runs without the lock rather than block
    a review forever; a lock older than QUEUE_STALE_SECONDS (a gate that died) is
    taken over. ``wait <= 0`` skips the queue.
    """
    start, held = clock(), False
    if wait > 0:
        lock.parent.mkdir(parents=True, exist_ok=True)
        while True:
            try:
                fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                try:
                    if time.time() - lock.stat().st_mtime > QUEUE_STALE_SECONDS:
                        lock.unlink()
                        continue
                except OSError:
                    continue  # released between the two calls: try again
                if clock() - start >= wait:
                    break
                sleep(QUEUE_POLL_SECONDS)
                continue
            os.write(fd, f"{os.getpid()} {int(time.time())}".encode())
            os.close(fd)
            held = True
            break
    try:
        yield {"waited": round(clock() - start, 1), "held": held}
    finally:
        if held:
            with contextlib.suppress(OSError):
                lock.unlink()


def default_activity_reader(env: Mapping[str, str]) -> Callable[[str], list[Any]] | None:
    """Read one session's activities from ZCode's db, or None without the reader module."""
    mod = _activity()
    if mod is None:
        return None

    def read(session_id: str) -> list[Any]:
        activities, _cursor = mod.session_activity(mod.default_db_path(env), session_id)
        return activities

    return read


def worker_verify_notes(
    commands: list[str], thread: str, since_ms: int, reader: Callable[[str], list[Any]],
) -> list[str]:
    """JUDGMENT notes about VERIFY commands the worker's session never ran.

    Any read problem (db missing, session unknown) only skips the note: the gate
    reviews the diff, not the db. MECHANICAL never depends on this.
    """
    try:
        activities = reader(thread)
    except Exception:  # the db is optional context, never a reason to fail a review
        return []
    missing = worker_ran_verify(commands, activities, since_ms)
    if not missing:
        return []
    if len(missing) == len(commands):
        return ["the worker's session shows none of the VERIFY commands being run (check its REPORT claims)"]
    return ["the worker's session does not show these VERIFY commands being run: " + ", ".join(missing)]


def draft_correction(checks: list[dict[str, Any]], rnd: int, budget: int,
                     acceptance: list[dict[str, Any]] | None = None) -> str:
    lines = [f"REVIEW RESULT: FAIL (correction round {rnd} of {budget})"]
    for item in checks:
        if item["status"] not in ("FAIL", "WARN") or item["name"] in ("history", "acceptance"):
            continue  # history: not the worker's to fix; acceptance: listed per criterion below
        lines.append(f"- {item['name']}: {item['detail']}")
        lines.extend(f"    {ln}" for ln in item["lines"][:4])
    for ac in acceptance or []:
        if ac["status"] in ("FAIL", "INCONCLUSIVE"):
            lines.append(f"- acceptance criterion {ac['n']} {ac['status']}: {ac['text']} ({clip(ac['detail'], 140)})")
    lines.append("Scope unchanged. Fix only these.")
    return "\n".join(lines)


# --- acceptance criteria: one verdict each (contract v2) ------------------------------
#
# PASS / FAIL come only from something this machine ran or read; a proof that could
# not run is INCONCLUSIVE, never PASS (RULES.md DoD). Plain-text proofs, and criteria of
# a v1 contract that name no proof, are JUDGMENT: the reviewer decides from the diff.

AC_STATUSES = ("PASS", "FAIL", "INCONCLUSIVE", "JUDGMENT")
_RESULT_FAIL_RE = re.compile(r"\b(FAIL(ED|URE)?|ERROR)\b|\u2717|\u2715", re.IGNORECASE)
_RESULT_PASS_RE = re.compile(r"\.\.\.\s*ok\b|\bok\b|\bPASS(ED)?\b|\u2713|\u2714", re.IGNORECASE)


_SKIP_RE = re.compile(r"\b(skip(ped)?|ignored|deselected|xfail(ed)?|pending|todo)\b", re.IGNORECASE)
# a line that defines a test, in the languages zcrew meets (Python, JS/TS, Rust, Go, C#/Java)
_TEST_DEF_RE = re.compile(r"\b(def|fn|func|function|class|void|async)\b|\b(it|test|describe)\s*\(|\[(Test|Fact|Theory)\]|@Test")


def test_leaf(name: str) -> str:
    """The part of a test id that the code and the test output both name:
    ``Suite.test_x`` -> ``test_x``, ``tests/x.py::test_y[1]`` -> ``test_y``."""
    base = re.sub(r"\[[^\]]*\]$", "", name.strip("`"))  # parametrized ids: drop the [..] case
    parts = [p for p in re.split(r"[.:/]+", base) if p]
    return parts[-1] if parts else base


def test_defined(cwd: str, name: str, run: Runner = subprocess.run) -> bool | None:
    """Whether a test called ``name`` is defined in the repository: a line in a test file,
    or a line that reads like a definition, names it. A mention in docs or a comment
    elsewhere does not count. None when git cannot tell."""
    word = test_leaf(name)
    try:
        done = run(["git", "-C", cwd, "grep", "-n", "-I", "-w", "-F", "--untracked", word], capture_output=True,
                   text=True, errors="replace", timeout=60, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode == 1:
        return False
    if done.returncode != 0:
        return None
    for hit in (done.stdout or "").splitlines():
        path, _, rest = hit.partition(":")
        _lineno, _, text = rest.partition(":")
        if is_test_path(path) or _TEST_DEF_RE.search(text):
            return True
    return False


def test_result(name: str, outputs: Mapping[str, tuple[int | None, str]]) -> tuple[str, str]:
    """A named test's verdict from the VERIFY outputs. Only a line that names the test and
    says how it went counts: a pass marker (``... ok``, ``PASSED``, ``✓``) is PASS, a fail
    marker is FAIL, skipped / ignored / deselected is INCONCLUSIVE. A command's exit code
    says nothing about one test, so a line with no marker (``?? tests/test_x.py``) is ignored."""
    word = test_leaf(name)
    pattern = re.compile(r"(?<![\w])%s(?![\w])" % re.escape(word))
    seen_pass = seen_fail = seen_skip = False
    for _command, (_code, text) in outputs.items():
        for line in text.splitlines():
            if not pattern.search(line):
                continue
            if _SKIP_RE.search(line):
                seen_skip = True
            elif _RESULT_FAIL_RE.search(line):
                seen_fail = True
            elif _RESULT_PASS_RE.search(line):
                seen_pass = True
    if seen_fail:
        return "FAIL", f"test {name} failed in VERIFY output"
    if seen_skip:
        return "INCONCLUSIVE", f"test {name} was skipped, ignored or deselected in VERIFY output"
    if seen_pass:
        return "PASS", f"test {name} passed in VERIFY output"
    return "INCONCLUSIVE", (f"test {name} is in the code, but no VERIFY output says how it went "
                            "(run the suite verbosely, e.g. unittest -v / pytest -v / cargo test)")


def evaluate_acceptance(
    criteria: list[dict[str, Any]], checks: list[dict[str, Any]], outputs: dict[str, tuple[int | None, str]],
    *, cwd: str, verify: bool, version: int, run: Runner = subprocess.run,
    run_commands: Callable[[list[str]], None] | None = None,
) -> list[dict[str, Any]]:
    """One verdict per acceptance criterion (see AC_STATUSES). ``run_commands`` runs
    the proof commands VERIFY did not already run, filling ``outputs``."""
    extra = [c for ac in criteria for c in ac.get("commands") or [] if c not in outputs]
    if verify and extra and run_commands is not None:
        run_commands(list(dict.fromkeys(extra)))
    by_name = {}
    for item in checks:
        by_name.setdefault(item["name"], []).append(item["status"])
    out: list[dict[str, Any]] = []
    for ac in criteria:
        verdicts: list[tuple[str, str]] = []
        for command in ac.get("commands") or []:
            if not verify:
                verdicts.append(("INCONCLUSIVE", f"{command} not run (--no-verify)"))
            elif command not in outputs:
                verdicts.append(("INCONCLUSIVE", f"{command} could not be run"))
            else:
                code, _text = outputs[command]
                if code == 0:
                    verdicts.append(("PASS", f"{command} -> exit 0"))
                elif code is None or code == 127:
                    verdicts.append(("INCONCLUSIVE", f"{command} -> {'timed out' if code is None else 'not found (exit 127)'}"))
                else:
                    verdicts.append(("FAIL", f"{command} -> exit {code}"))
        for name in ac.get("tests") or []:
            defined = test_defined(cwd, name, run)
            if defined is False:
                verdicts.append(("FAIL", f"test {name} is not in the code"))
            elif not verify:
                verdicts.append(("INCONCLUSIVE", f"test {name} not run (--no-verify)"))
            else:
                verdicts.append(test_result(name, outputs))
        for gate_check in ac.get("gate") or []:
            states = by_name.get(gate_check) or []
            if not states or all(st == "SKIP" for st in states):
                verdicts.append(("INCONCLUSIVE", f"gate {gate_check} did not run"))
            elif "FAIL" in states:
                verdicts.append(("FAIL", f"gate {gate_check} FAIL"))
            elif "WARN" in states:
                verdicts.append(("JUDGMENT", f"gate {gate_check} WARN: check it was intended"))
            else:
                verdicts.append(("PASS", f"gate {gate_check} PASS"))
        if not verdicts:
            if ac.get("proof"):
                verdicts.append(("JUDGMENT", f"proof to judge: {ac['proof']}"))
            elif version >= 2:
                verdicts.append(("INCONCLUSIVE", "no proof named"))
            else:
                verdicts.append(("JUDGMENT", "no proof named (v1 contract)"))
        states = [v[0] for v in verdicts]
        status = next(st for st in ("FAIL", "INCONCLUSIVE", "JUDGMENT", "PASS") if st in states)
        out.append({"n": ac.get("n"), "text": ac.get("text", ""), "proof": ac.get("proof", ""),
                    "status": status, "detail": "; ".join(v[1] for v in verdicts)})
    return out


def dod_counts(acceptance: list[dict[str, Any]]) -> dict[str, int]:
    """How many criteria passed, failed, are inconclusive or wait for judgment."""
    counts = {st.lower(): sum(1 for ac in acceptance if ac["status"] == st) for st in AC_STATUSES}
    counts["total"] = len(acceptance)
    return {"passed": counts["pass"], "failed": counts["fail"], "inconclusive": counts["inconclusive"],
            "judgment": counts["judgment"], "total": counts["total"]}


def build_report(
    data: dict[str, Any], *, cwd: str, env: Mapping[str, str], verify: bool, self_check: bool,
    timeout: int, run: Runner = subprocess.run, log_dir: Path | None = None,
    queue_wait: float = QUEUE_WAIT_SECONDS, base_override: str | None = None,
    activity_reader: Callable[[str], list[Any]] | None = None, reuse: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """``reuse`` is a ``lastGate`` of this very code (see reusable_result): its VERIFY
    results and criteria are taken over and nothing is run again."""
    contract = data.get("contract") or {}
    compat = _compat()
    # records written before is_verify_command filtering still carry file names as commands
    verify_all = contract.get("verify") or []
    commands = [c for c in verify_all if compat.is_verify_command(c)]
    dropped = [c for c in verify_all if not compat.is_verify_command(c)]
    dropped += list(contract.get("verify_skipped") or [])
    work_dir = data.get("cwd") or cwd
    base = data.get("base")
    if not base:
        raise GateError("the record has no git base commit (was the folder a git repository at agent-start?)")
    history = None
    if base_override:
        base = base_override
    else:
        base, history = diff_base(work_dir, base, run)
    files = changed_files(work_dir, base, data.get("dirty") or [], run)
    checks = [*check_scope(files, contract.get("scope") or []), check_do_not(files, contract.get("do_not") or []),
              check_tests(work_dir, base, files, run)]
    if history:
        checks.append(history)
    tag = (data.get("runIds") or ["run"])[-1]
    queue: dict[str, Any] = {"waited": 0.0, "held": False}
    sections = contract.get("sections") or {}
    # records from before contract v2 carry no parsed criteria: parse them now
    criteria = contract.get("acceptance")
    if not isinstance(criteria, list):
        criteria = compat.parse_acceptance(list(sections.get("ACCEPTANCE CRITERIA") or []))
    version = int(contract.get("version") or (2 if sections.get("PROMISE") else 1))
    outputs: dict[str, tuple[int | None, str]] = {}
    logs = log_dir or (Path(tempfile.gettempdir()) / "zcrew-gate")
    proof_checks: list[dict[str, Any]] = []
    acceptance: list[dict[str, Any]] = []
    ran = len(checks)
    if reuse is not None:
        checks.extend(dict(item) for item in reuse["verify"])
        acceptance = [dict(ac) for ac in reuse.get("acceptance") or []]
    elif verify:
        lock = compat.state_dir(env) / "verify.lock"
        needs_queue = bool(commands) or any(ac.get("commands") for ac in criteria)
        with verify_queue(lock, queue_wait if needs_queue else 0) as queue:
            checks.extend(check_verify(commands, work_dir, logs, tag, timeout, run, outputs=outputs))
            acceptance = evaluate_acceptance(
                criteria, checks, outputs, cwd=work_dir, verify=True, version=version, run=run,
                run_commands=lambda extra: proof_checks.extend(
                    check_verify(extra, work_dir, logs, tag, timeout, run, outputs=outputs, name="proof")))
    else:
        checks.append(check("verify", "SKIP", "--no-verify"))
        acceptance = evaluate_acceptance(criteria, checks, outputs, cwd=work_dir, verify=False,
                                         version=version, run=run)
    checks.extend(proof_checks)
    verify_checks = checks[ran:]
    failed_ac = [ac for ac in acceptance if ac["status"] == "FAIL"]
    if failed_ac:
        checks.append(check("acceptance", "FAIL", f"{len(failed_ac)} of {len(acceptance)} acceptance criteria failed",
                            [f"AC {ac['n']}: {clip(ac['detail'], 120)}" for ac in failed_ac[:8]]))
    failed = [c for c in checks if c["status"] == "FAIL"]
    raw_items = list(sections.get("ACCEPTANCE CRITERIA") or [])
    judgment = [
        (f"AC {ac['n']}: {ac['text']}" + (f" (proof: {ac['proof']})" if ac["proof"] else "")) if version >= 2
        else (raw_items[ac["n"] - 1] if 0 < ac["n"] <= len(raw_items) else ac["text"])  # v1: as written
        for ac in acceptance if ac["status"] == "JUDGMENT"]
    judgment += [i for i in sections.get("SCOPE") or [] if not re.search(r"`[^`]+`", i)]
    if dropped:
        judgment.append(compat.verify_skipped_note(dropped))
    thread = str(data.get("threadId") or "")
    if commands and thread:
        reader = activity_reader or default_activity_reader(env)
        if reader is not None:
            since = int(data.get("roundStartedAt") or data.get("startedAt") or 0)
            judgment += worker_verify_notes(commands, thread, since, reader)
    budget = max_rounds(work_dir, env)
    rnd = max(0, int(data.get("rounds", 1)) - 1)
    report: dict[str, Any] = {
        "run": tag, "thread": data.get("threadId"), "title": clip(" ".join((sections.get("OBJECTIVE") or [""])[:1]), 60),
        "round": rnd, "budget": budget, "changed": files, "dirty_excluded": len(data.get("dirty") or []),
        "checks": checks, "judgment": judgment, "mechanical": "FAIL" if failed else "PASS",
        "contract_missing": contract.get("missing") or [], "self": self_check,
        "queue": {"waited": queue["waited"], "held": queue["held"]},
        "contract_version": version, "acceptance": acceptance, "dod": dod_counts(acceptance),
        # PASS / ISSUES / INCONCLUSIVE (RULES.md verdicts): a check that could not run is never PASS
        "verdict": "ISSUES" if failed else ("INCONCLUSIVE" if any(ac["status"] == "INCONCLUSIVE" for ac in acceptance)
                                            else "PASS"),
    }
    if reuse is not None:
        report["reused_from"] = reuse.get("at")
    elif verify:
        report["verify_checks"] = verify_checks
    if failed and not self_check:
        thread_cap = compat.MAX_CORRECTIONS_PER_THREAD \
            if compat.effective_setting(work_dir, "contractLint", env) != "off" else None
        if rnd >= budget:
            report["budget_exhausted"] = True
        elif thread_cap is not None and rnd >= thread_cap:
            # the bridge refuses a further message on this thread: the next round is a new thread
            report["thread_limit"] = thread_cap
        else:
            report["draft"] = draft_correction(checks, rnd + 1, budget, acceptance)
    return report


# --- output ---------------------------------------------------------------------------


def render(report: dict[str, Any]) -> str:
    head = "SELF-CHECK" if report["self"] else "GATE"
    where = f"correction round {report['round']} of {report['budget']}" if report["round"] else "initial run"
    out = [f"{head}  {report['run']}  \"{report['title']}\"  ({where})", ""]
    for item in report["checks"]:
        out.append(f"[{item['status']:<4}] {item['name']:<8} {item['detail']}")
        out.extend(f"         {ln}" for ln in item["lines"])
    if report["dirty_excluded"]:
        out.append(f"note: {report['dirty_excluded']} file(s) were already modified before the worker started and are left out")
    if report.get("reused_from"):
        at = time.strftime("%H:%M", time.localtime(report["reused_from"] / 1000))
        out.append(f"note: VERIFY not run again: these are the results of {at}, on exactly this code")
    queue = report.get("queue") or {}
    if queue.get("waited", 0) >= 1:
        how = "then ran" if queue.get("held") else "then ran without the queue"
        out.append(f"note: waited {queue['waited']:.0f}s for another gate's VERIFY, {how}")
    if report["contract_missing"]:
        out.append("note: the contract has no " + ", ".join(report["contract_missing"]) + "; those parts are not checked")
    acceptance = report.get("acceptance") or []
    if acceptance:
        dod = report.get("dod") or {}
        out += ["", f"DoD (ACCEPTANCE -> PROOF): {dod.get('passed', 0)}/{dod.get('total', len(acceptance))} pass"
                    + (f", {dod['failed']} fail" if dod.get("failed") else "")
                    + (f", {dod['inconclusive']} inconclusive" if dod.get("inconclusive") else "")
                    + (f", {dod['judgment']} for you" if dod.get("judgment") else "")]
        for ac in acceptance:
            out.append(f"  [{ac['status']:<12}] {ac['n']}. {clip(ac['text'], 80)}")
            if ac["detail"]:
                out.append(f"                 {clip(ac['detail'], 120)}")
        out += ["", "JUDGMENT (you decide, from the diff):"] + [f"  - {clip(j, 140)}" for j in report["judgment"]]
    out += ["", f"MECHANICAL: {report['mechanical']}" + ("" if report["mechanical"] == "PASS" else "  -> do not accept")]
    if report.get("verdict") == "INCONCLUSIVE":
        out.append("VERDICT: INCONCLUSIVE  -> a proof could not run; that is not a pass (accept needs --override)")
    if report.get("budget_exhausted"):
        out.append("BUDGET EXHAUSTED: stop and report to the user what was tried, what fails, and what decision you need.")
    elif report.get("thread_limit"):
        out.append(f"THREAD LIMIT: {report['thread_limit']} corrections were sent on this thread; start a new thread with "
                   "a full contract that includes what you learned (the bridge refuses another message here).")
    elif report.get("draft"):
        out += ["", "--- draft correction (edit, then send to the same thread) ---", report["draft"]]
    return "\n".join(out) + "\n"


# --- verdict --------------------------------------------------------------------------


def store_last_gate(path: Path, report: Mapping[str, Any], code: str | None = None) -> None:
    """Keep the latest gate result in the record, so ``zcrew contract`` and the mod's
    contract viewer show each criterion's verdict without running the gate again.
    ``code`` is the fingerprint of the code VERIFY ran on, when it did not change meanwhile."""
    last = {
        "at": int(time.time() * 1000), "round": report.get("round", 0), "run": report.get("run"),
        "mechanical": report.get("mechanical"), "verdict": report.get("verdict"),
        "dod": report.get("dod"), "acceptance": report.get("acceptance") or [],
    }
    if code and isinstance(report.get("verify_checks"), list):
        last.update(code=code, verify=report["verify_checks"])
    try:
        _compat().update_record(path, lambda data: data.update(lastGate=last))
    except (OSError, ValueError):
        pass  # the record is a convenience copy; the report itself is already out


def record_verdict(path: Path, rnd: int, verdict: str, note: str, mechanical: str,
                   override: str | None) -> None:
    entry: dict[str, Any] = {  # the round that was judged, even if another one started since
        "at": int(time.time() * 1000), "round": rnd,
        "verdict": verdict, "mechanical": mechanical, "note": note,
    }
    if override:
        entry["override"] = override
    try:
        _compat().update_record(path, lambda data: data.setdefault("verdicts", []).append(entry))
    except (OSError, ValueError) as exc:
        raise GateError(f"the verdict was NOT recorded, run the command again: {exc}") from exc


def refuse_earlier_run(data: Mapping[str, Any], ident: str | None) -> None:
    """Every round shares one record, so deciding on run 1 by its id (or a short form of it)
    would settle the correction. A Codex base id is a prefix of its rounds' ids and keeps
    meaning the latest one."""
    ids = [str(r) for r in data.get("runIds") or []]
    earlier = [n for n, r in enumerate(ids[:-1], 1) if ident and r.startswith(ident)]
    if earlier and not ids[-1].startswith(str(ident)):
        raise GateError(f"{ident} is round {earlier[0]} of a thread now at round {len(ids)}; "
                        f"to decide on the latest round use {ids[-1]}")


def run(args: Any, *, env: Mapping[str, str] | None = None, out: Any = None, runner: Runner = subprocess.run) -> int:
    env = os.environ if env is None else env
    out = sys.stdout if out is None else out
    cwd = os.getcwd()
    try:
        deciding = args.accept is not None or args.reject is not None
        if deciding and args.self_check:
            raise GateError("--self records nothing; leave it out to --accept or --reject")
        path, data = resolve_record(env, args.ident, cwd)
        if deciding:
            refuse_earlier_run(data, args.ident)
        work_dir, base = data.get("cwd") or cwd, getattr(args, "base", None)
        code = code_fingerprint(data, work_dir, base, runner)
        known = reusable_result(data, code, int(time.time() * 1000))
        # a decision takes the results over; a failed one is tried again (the machine may have been
        # the problem) unless the commander overrides or rejects anyway
        reuse = known if known and deciding and (
            args.no_verify or args.reject is not None or args.override or known.get("verdict") == "PASS") else None
        report = build_report(
            data, cwd=cwd, env=env, verify=not args.no_verify, self_check=args.self_check,
            timeout=args.verify_timeout, run=runner,
            queue_wait=0 if getattr(args, "no_queue", False) else QUEUE_WAIT_SECONDS,
            base_override=base, reuse=reuse,
        )
        # results of this very code are not replaced by a look that ran nothing
        if not args.self_check and reuse is None and not (known and args.no_verify):
            after = code_fingerprint(data, work_dir, base, runner) if code and not args.no_verify else None
            unchanged = after is not None and after == code
            if after is not None and not unchanged:
                sys.stderr.write("zcrew: files changed while VERIFY ran (by VERIFY itself, or by someone else): "
                                 "check that these results are for the code you mean\n")
            store_last_gate(path, report, code if unchanged else None)
        report.pop("verify_checks", None)  # kept in the record only; "checks" already lists them
        if deciding:
            verdict = "accept" if args.accept is not None else "reject"
            if verdict == "accept" and report["mechanical"] == "FAIL" and not args.override:
                raise GateError("the mechanical check FAILED; fix it, or accept anyway with --override \"reason\"")
            if verdict == "accept" and report.get("verdict") == "INCONCLUSIVE" and not args.override:
                raise GateError("some acceptance criteria are INCONCLUSIVE (their proof could not run); make the proof "
                                "runnable, or accept anyway with --override \"reason\"")
            if reuse is not None and code_fingerprint(data, work_dir, base, runner) != code:
                raise GateError("the code changed while deciding; look at the change and run the command again")
            record_verdict(path, report["round"], verdict, (args.accept if verdict == "accept" else args.reject) or "",
                           report["mechanical"], args.override)
            report["recorded"] = verdict
    except GateError as exc:
        sys.stderr.write(f"zcrew: {exc}\n")
        return 2
    if args.json:
        out.write(json.dumps(report, indent=2) + "\n")
    else:
        out.write(render(report))
        if report.get("recorded"):
            out.write(f"recorded: {report['recorded']}\n")
    return 0 if report["mechanical"] == "PASS" else 1
