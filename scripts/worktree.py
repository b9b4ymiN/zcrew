"""zcrew worktree - reuse a few worktrees for parallel workers, and clear the finished ones.

    zcrew worktree list  [DIR] [--no-size] [--json]
    zcrew worktree add   TASK [--base REF] [--dir DIR]
    zcrew worktree clean [NAME ...] [--yes] [--drop-ignored] [--dir DIR] [--json]

``add`` gives a task one of SLOTS folders next to the project, ``<repo>-zc-1`` to
``-3``, on a new branch ``zc/TASK``. A slot whose last task is merged is used again
with its ignored files (build output) in place, so there are never more build
folders than slots, and the next build starts warm.

``clean`` lists what it would delete; only ``--yes`` deletes. A worktree is deleted
only when nothing in it can be lost: no uncommitted or hidden change, every commit
merged or held by a branch, no worker running or waiting for review in it, no git
operation half done, not locked, no submodules, no file in use (Windows), and no
ignored file that is not known build output (an ``.env``, a database; see
DISPOSABLE). Nothing overrides these except ``--drop-ignored`` for the last one.
What cannot be determined counts as a reason to keep. Every check runs again right
before each delete, git itself is never forced, and branches are never deleted.
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Iterable, Iterator, Mapping

HERE = Path(__file__).resolve().parent
SLOTS = 3
TASK_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,60}$")
# a cx/ag run that never recorded its end stops counting as running after this
OPEN_RUN_MAX_MS = 24 * 60 * 60 * 1000
# a bridge that has not reported for this long is dead, and so are its leases
DEAD_BRIDGE_MS = 30 * 60 * 1000
GIT_TIMEOUT_S = 15 * 60  # a hook or filter that hangs must not hold the slots for ever

# a run without a verdict keeps its folder this long
UNDECIDED_MAX_MS = 7 * 24 * 60 * 60 * 1000

# ignored entries any build or test run makes again, by name. Not here, because people also
# keep files of their own in them: bin, build, out, obj, venv
DISPOSABLE = frozenset({
    "target", "node_modules", "dist", "coverage", "htmlcov",
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".nox",
    ".next", ".nuxt", ".svelte-kit", ".turbo", ".vite", ".parcel-cache", ".gradle", ".codegraph",
    ".coverage", ".eslintcache",
})
DISPOSABLE_SUFFIXES = (".pyc", ".tsbuildinfo", ".egg-info")
OPERATIONS = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG", "rebase-merge", "rebase-apply")

# they would make git answer for another repository than the one asked about
REPO_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
             "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_PREFIX", "GIT_CEILING_DIRECTORIES")

EMPTY = "no commits yet (a task may be about to use it); name it to clean it"


class WorktreeError(Exception):
    pass


def _load(name: str) -> ModuleType:
    key = f"_zcrew_{name}"
    if key in sys.modules:
        return sys.modules[key]
    spec = importlib.util.spec_from_file_location(key, HERE / f"{name}.py")
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {name}.py next to {HERE}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    spec.loader.exec_module(module)
    return module


# --- git --------------------------------------------------------------------------------


def git(cwd: str | Path, *args: str, ok: tuple[int, ...] = (0,)) -> subprocess.CompletedProcess[str]:
    env = {key: value for key, value in os.environ.items() if key.upper() not in REPO_VARS}
    try:
        done = subprocess.run(
            ["git", "-C", str(cwd), *args], capture_output=True, encoding="utf-8", errors="surrogateescape",
            env={**env, "GIT_OPTIONAL_LOCKS": "0"}, check=False, timeout=GIT_TIMEOUT_S)
    except subprocess.TimeoutExpired as exc:
        raise WorktreeError(f"git {args[0]} took longer than {GIT_TIMEOUT_S // 60} min and was stopped") from exc
    except OSError as exc:
        raise WorktreeError(f"git could not run: {exc}") from exc
    if done.returncode not in ok:
        raise WorktreeError(f"git {args[0]} failed: {(done.stderr or done.stdout).strip()[:300]}")
    return done


@dataclass
class Worktree:
    path: Path
    head: str | None = None
    branch: str | None = None
    locked: bool = False
    missing: bool = False
    keep: list[str] = field(default_factory=list)      # reasons it must not be deleted
    empty: bool = False                                # on its branch's first commit still
    ignored: list[str] = field(default_factory=list)   # ignored entries that are not build output
    build: list[str] = field(default_factory=list)     # ignored entries that are
    size: int | None = None

    @property
    def name(self) -> str:
        return self.path.name

    def blockers(self, *, named: bool = False, drop_ignored: bool = False) -> list[str]:
        out = list(self.keep)
        if self.empty and not named:
            out.append(EMPTY)
        if self.ignored and not drop_ignored:
            shown = ", ".join(self.ignored[:4]) + (f" and {len(self.ignored) - 4} more" if len(self.ignored) > 4 else "")
            out.append(f"ignored files that are not build output: {shown} (look, then --drop-ignored)")
        return out

    def to_dict(self, blockers: list[str]) -> dict[str, Any]:
        return {"name": self.name, "path": str(self.path), "branch": self.branch, "size": self.size,
                "can_clean": not blockers, "keep": blockers}


def worktrees(project: str | Path) -> list[Worktree]:
    """Every worktree of the repository; the main one is first."""
    out: list[Worktree] = []
    for block in git(project, "worktree", "list", "--porcelain", "-z").stdout.split("\0\0"):
        lines = [line for line in block.split("\0") if line]
        if not lines or not lines[0].startswith("worktree "):
            continue
        tree = Worktree(Path(lines[0][len("worktree "):]))
        for line in lines[1:]:
            key, _, value = line.partition(" ")
            if key == "HEAD":
                tree.head = value
            elif key == "branch":
                tree.branch = value.removeprefix("refs/heads/")
            elif key == "locked":
                tree.locked = True
        tree.missing = not tree.path.is_dir()
        out.append(tree)
    if not out:
        raise WorktreeError("git lists no worktree here")
    return out


def merge_targets(project: str | Path, main: Worktree) -> list[str]:
    """What a finished task is merged into: the default branch, or what the main checkout is on."""
    out = []
    default = git(project, "symbolic-ref", "-q", "refs/remotes/origin/HEAD", ok=(0, 1, 128)).stdout.strip()
    for ref in ([default] if default else ["refs/heads/main", "refs/heads/master"]):
        found = git(project, "rev-parse", "-q", "--verify", f"{ref}^{{commit}}", ok=(0, 1, 128))
        if found.returncode == 0:
            out.append(found.stdout.strip())
    if main.head:
        out.append(main.head)
    return out


# --- what is in a worktree ----------------------------------------------------------------


def is_link(path: Path) -> bool:
    """A symbolic link or a Windows junction: removing it must never reach its target."""
    try:
        os.readlink(path)  # reads junctions too
        return True
    except (OSError, ValueError):
        return False


def disposable(rel: str) -> bool:
    name = rel.rstrip("/").rsplit("/", 1)[-1]
    return name in DISPOSABLE or name.endswith(DISPOSABLE_SUFFIXES)


def holds_repository(path: Path, depth: int = 2) -> bool:
    """A git repository of its own near the top of an ignored folder: somebody's work, not output."""
    if is_link(path) or not path.is_dir():
        return False
    if (path / ".git").exists() or ((path / "HEAD").is_file() and (path / "objects").is_dir() and (path / "refs").is_dir()):
        return True
    return depth > 0 and any(holds_repository(child, depth - 1) for child in path.iterdir())


def _same(a: str | Path, b: str | Path) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def _inside(path: str | Path, root: str | Path) -> bool:
    p, r = (os.path.normcase(os.path.realpath(x)) for x in (path, root))
    return p == r or p.startswith(r.rstrip(os.sep) + os.sep)


def _decided_at(data: Mapping[str, Any]) -> int:
    """When the verdict of the record's last round was given (the entry current_verdict reads);
    0 when that is not known. A late verdict on an earlier round has its own time."""
    last = max(0, int(data.get("rounds") or 1) - 1)
    for entry in reversed(data.get("verdicts") or []):
        if isinstance(entry, dict) and entry.get("verdict") and entry.get("round", last) == last:
            return int(entry.get("at") or 0)
    return 0


def _started_at(data: Mapping[str, Any]) -> int:
    return int(data.get("roundStartedAt") or data.get("startedAt") or 0)


def _folder(data: Mapping[str, Any]) -> str:
    return os.path.normcase(os.path.realpath(str(data["cwd"])))


def running(env: Mapping[str, str], path: Path, now_ms: int) -> str | None:
    """Why a worker counts as running in ``path``, or None. Not being able to tell counts."""
    compat, activity, capacity = _load("bridge_compat"), _load("zcode_activity"), _load("capacity")
    lease_db = capacity.lease_db_path(env)
    if Path(lease_db).is_file():
        wanted = str(path).replace("\\", "/").rstrip("/").lower()
        try:
            conn = activity.connect(lease_db)
            try:
                owners = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'bridge_owner'").fetchone()
                query = "SELECT DISTINCT resource_key FROM resource_lease"
                if owners:
                    query += f""" WHERE owner_id NOT IN
                        (SELECT owner_id FROM bridge_owner WHERE heartbeat_ms < {now_ms - DEAD_BRIDGE_MS:d})"""
                keys = [str(row[0]).replace("\\", "/").lower() for row in conn.execute(query)]
            finally:
                conn.close()
        except (activity.ActivityError, sqlite3.Error):
            return "cannot tell whether a worker runs in it (the bridge's lease database is unreadable)"
        if any(re.search(re.escape(wanted) + r"(/|$)", key) for key in keys):
            return "a worker holds it"
    db = activity.default_db_path(env)
    if Path(db).is_file():
        try:
            sessions = activity.list_sessions(db, cwd=str(path), limit=10, now_ms=now_ms)
        except (activity.ActivityError, sqlite3.Error):
            return "cannot tell whether a worker runs in it (ZCode's database is unreadable)"
        if any(s.status == "running" for s in sessions):
            return "a ZCode worker is running in it"
    records = [data for data in map(compat._read_json, compat.record_files(env))
               if data is not None and data.get("cwd") and _inside(str(data["cwd"]), path)]
    accepted = [(_folder(data), _started_at(data), _decided_at(data)) for data in records
                if compat.current_verdict(data) == "accept"]
    for data in records:
        started = _started_at(data)
        # a correction may be on the way, unless a run that started later in the same folder
        # (a worktree can hold tasks in several) was accepted later
        sent_back = _decided_at(data) or started
        replaced = any(folder == _folder(data) and begun > started and at > sent_back for folder, begun, at in accepted)
        if compat.current_verdict(data) == "reject" and not replaced and now_ms - sent_back < UNDECIDED_MAX_MS:
            return f"run {(data.get('runIds') or ['?'])[-1]} was sent back and is not accepted yet"
        if compat.current_verdict(data) is None and now_ms - int(started) < UNDECIDED_MAX_MS:
            run = (data.get("runIds") or ["?"])[-1]
            meta = data.get("codex") or data.get("antigravity") or {}
            if meta.get("endedAt") is not None or not meta:
                return f"run {run} has no verdict yet (zcrew gate {run} --accept or --reject)"
        meta = data.get("codex") or data.get("antigravity")
        if not isinstance(meta, dict):
            continue
        # a background correction still carries the exit code of the round before
        ended = meta.get("endedAt") is not None or (meta.get("lastExit") is not None and not meta.get("background")) \
            or meta.get("status") in ("completed", "failed", "blocked", "cancelled")
        if not ended and now_ms - int(started) < OPEN_RUN_MAX_MS:
            return f"run {(data.get('runIds') or ['?'])[-1]} has not ended"
    return None


def inspect(tree: Worktree, targets: Iterable[str], env: Mapping[str, str], cwd: str | Path, now_ms: int) -> Worktree:
    """Fill in why ``tree`` must be kept. An error while looking is a reason itself."""
    tree.keep, tree.ignored, tree.build, tree.empty = [], [], [], False
    if is_link(tree.path):
        tree.keep.append("its path is a link to another folder")
        return tree
    if tree.missing:
        tree.keep.append("its folder is gone (git worktree prune forgets it)")
        return tree
    try:
        _inspect(tree, targets, env, cwd, now_ms)
    except (WorktreeError, OSError, ValueError) as exc:
        tree.keep.append(f"could not be checked: {exc}")
    return tree


def _inspect(tree: Worktree, targets: Iterable[str], env: Mapping[str, str], cwd: str | Path, now_ms: int) -> None:
    if tree.locked:
        tree.keep.append("locked")
    if _inside(cwd, tree.path):
        tree.keep.append("you are in it")
    top = git(tree.path, "rev-parse", "--show-toplevel").stdout.strip()
    if not _same(top, tree.path):  # a damaged .git file: git would answer for another repository
        raise WorktreeError(f"git sees {top} there")
    tree.head = git(tree.path, "rev-parse", "HEAD").stdout.strip()
    changed = 0
    entries = git(tree.path, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=normal",
                  "--ignored=traditional", "--ignore-submodules=none").stdout
    for entry in filter(None, entries.split("\0")):
        if entry.startswith("!! "):
            output = disposable(entry[3:]) and not holds_repository(tree.path / entry[3:].rstrip("/"))
            (tree.build if output else tree.ignored).append(entry[3:])
        else:
            changed += 1
    if changed:
        tree.keep.append(f"{changed} uncommitted change(s)")
    # git status is told not to look at these
    hidden = [line for line in git(tree.path, "ls-files", "-v", "-z").stdout.split("\0")
              if line and (line[0].islower() or line[0] == "S")]
    if hidden:
        tree.keep.append(f"{len(hidden)} file(s) whose changes git is told to ignore (assume-unchanged)")
    if any(line.startswith("160000 ") for line in git(tree.path, "ls-files", "-s", "-z").stdout.split("\0")):
        tree.keep.append("submodules")
    git_dir = Path(git(tree.path, "rev-parse", "--absolute-git-dir").stdout.strip())
    busy = [name for name in OPERATIONS if (git_dir / name).exists()]
    if busy:
        tree.keep.append(f"a git operation is half done ({busy[0]})")
    if not any(git(tree.path, "merge-base", "--is-ancestor", tree.head, target, ok=(0, 1)).returncode == 0
               for target in targets):
        tree.keep.append("commits that are not merged")
    if tree.branch:
        first = git(tree.path, "reflog", "show", "--format=%H", f"refs/heads/{tree.branch}").stdout.split()
        tree.empty = not first or first[-1] == tree.head
    lost = only_here(tree.path)
    if lost:
        tree.keep.append(f"commits no branch holds ({lost[0][:9]}); give them a branch")
    worker = running(env, tree.path, now_ms)
    if worker:
        tree.keep.append(worker)


def only_here(path: Path) -> list[str]:
    """Commits only this worktree's own HEAD log remembers, e.g. made on a detached HEAD.
    An amended commit is not one: its branch's log keeps it, and branches stay."""
    seen = set(git(path, "reflog", "show", "--format=%H", "HEAD").stdout.split())
    for branch in git(path, "for-each-ref", "--format=%(refname)", "refs/heads").stdout.split("\n"):
        if not seen:
            return []
        if branch:
            seen -= set(git(path, "reflog", "show", "--format=%H", branch).stdout.split())
    if not seen:
        return []
    return git(path, "rev-list", "--ignore-missing", *sorted(seen), "--not", "--all").stdout.split()


def folder_size(path: Path) -> int:
    """Bytes under ``path``; links and junctions are not followed, unreadable entries are left out."""
    total, stack = 0, [str(path)]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                        if stat.S_ISDIR(info.st_mode):
                            if not (getattr(info, "st_file_attributes", 0) & 0x400):  # a junction is a reparse point
                                stack.append(entry.path)
                        else:
                            total += info.st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def survey(project: str | Path, env: Mapping[str, str], cwd: str | Path, *, sizes: bool,
           now_ms: int | None = None) -> tuple[Worktree, list[Worktree]]:
    now = int(time.time() * 1000) if now_ms is None else now_ms
    main, *extra = worktrees(project)
    targets = merge_targets(project, main)
    for name in ("bridge_compat", "zcode_activity", "capacity"):
        _load(name)  # before the threads: two of them must not import one module at once
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda tree: inspect(tree, targets, env, cwd, now), extra))
        if sizes:
            for tree, size in zip(extra, pool.map(lambda tree: None if tree.missing else folder_size(tree.path), extra)):
                tree.size = size
    return main, extra


# --- add ----------------------------------------------------------------------------------


def add(project: str | Path, task: str, *, base: str | None, env: Mapping[str, str], cwd: str | Path,
        now_ms: int | None = None) -> tuple[Path, str | None]:
    """A slot on a new branch ``zc/TASK``; returns its path and the branch it held before, if any."""
    if not TASK_RE.match(task) or git(project, "check-ref-format", f"refs/heads/zc/{task}", ok=(0, 1)).returncode:
        raise WorktreeError(f"task {task!r}: use letters, digits, '-', '_' or '.'")
    start = git(project, "rev-parse", "--verify", f"{base or 'HEAD'}^{{commit}}").stdout.strip()
    branch = f"zc/{task}"
    if git(project, "rev-parse", "-q", "--verify", f"refs/heads/{branch}", ok=(0, 1)).returncode == 0:
        raise WorktreeError(f"branch {branch} already exists; choose another task name")
    now = int(time.time() * 1000) if now_ms is None else now_ms
    with slots_lock(project):  # two commanders, one slot
        return _add(project, start, branch, env, cwd, now)


@contextlib.contextmanager
def slots_lock(project: str | Path) -> Iterator[None]:
    """One add or delete at a time per repository."""
    common = Path(git(project, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip())
    lock = _load("bridge_compat").record_lock(common / "zcrew" / "slots")
    try:
        lock.__enter__()
    except OSError as exc:
        raise WorktreeError("another zcrew worktree command is at work here; try again when it is done") from exc
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


def _add(project: str | Path, start: str, branch: str, env: Mapping[str, str], cwd: str | Path,
         now: int) -> tuple[Path, str | None]:
    main, *extra = worktrees(project)
    targets = merge_targets(project, main)
    held, fresh = [], None
    for number in range(1, SLOTS + 1):
        path = main.path.parent / f"{main.path.name}-zc-{number}"
        tree = next((t for t in extra if _same(t.path, path)), None)
        if tree is None:
            if path.exists() and (not path.is_dir() or any(path.iterdir())):
                held.append(f"{path.name}: a folder git does not know is there")
            else:
                fresh = fresh or path
            continue
        reasons = inspect(tree, targets, env, cwd, now).blockers(drop_ignored=True)  # they stay: nothing is deleted
        if reasons:
            held.append(f"{path.name} ({tree.branch or 'no branch'}): {'; '.join(reasons)}")
            continue
        try:
            git(tree.path, "switch", "--no-overwrite-ignore", "--no-track", "-c", branch, start)
        except WorktreeError as exc:  # e.g. an ignored file is in the way: it stays, the next slot is tried
            held.append(f"{path.name} ({tree.branch or 'no branch'}): {exc}")
            continue
        return tree.path, tree.branch or tree.head
    if fresh is None:
        raise WorktreeError(f"all {SLOTS} slots are in use:\n  " + "\n  ".join(held)
                            + "\nmerge or finish one of them first")
    git(project, "worktree", "add", "--no-track", "-b", branch, str(fresh), start)
    return fresh, None


# --- clean --------------------------------------------------------------------------------


def _writable_retry(func: Callable[..., Any], path: str, _exc: Any) -> None:
    os.chmod(path, stat.S_IWRITE)  # git objects and some caches are read-only on Windows
    func(path)


def remove_entry(path: Path) -> None:
    """Delete one ignored entry; a link or junction goes, what it points to stays."""
    if is_link(path):
        try:
            os.unlink(path)
        except OSError:
            os.rmdir(path)  # a junction
    elif path.is_dir():
        handler = "onexc" if sys.version_info >= (3, 12) else "onerror"
        shutil.rmtree(path, **{handler: _writable_retry})
    elif path.exists():
        path.unlink()


def delete(project: str | Path, tree: Worktree) -> None:
    """Delete an inspected worktree: its ignored entries, then the rest by git, not forced."""
    aside = tree.path.with_name(tree.path.name + ".zcrew-check")
    try:  # Windows refuses to rename a folder with a file or shell in use: then nothing is deleted yet
        os.rename(tree.path, aside)
    except OSError as exc:
        raise WorktreeError(f"in use by another program ({exc.strerror or exc}); nothing was deleted") from exc
    try:  # a virus scanner may hold it for a moment
        _load("bridge_compat")._retry_busy(lambda: os.rename(aside, tree.path))
    except OSError as exc:
        raise WorktreeError(f"nothing was deleted, but the folder is now {aside}: rename it back") from exc
    for rel in [*tree.build, *tree.ignored]:
        target = tree.path / rel.rstrip("/")
        if not _inside(target.parent, tree.path):
            raise WorktreeError(f"{rel} is not inside {tree.path}")
        remove_entry(target)
    git(project, "worktree", "remove", str(tree.path))


def select(extra: list[Worktree], names: list[str]) -> list[Worktree]:
    if not names:
        return extra
    out = []
    for name in names:
        hits = [t for t in extra if name in (t.name, t.branch) or _same(t.path, name)]
        if len(hits) != 1:
            raise WorktreeError(f"{name!r} is not one of the extra worktrees: {', '.join(t.name for t in extra) or 'none'}")
        if hits[0] not in out:
            out.append(hits[0])
    return out


# --- output -------------------------------------------------------------------------------


def size_text(size: int | None) -> str:
    if size is None:
        return "-"
    return f"{size / 1e9:.1f} GB" if size >= 1e8 else f"{size / 1e6:.1f} MB"


def render(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "no extra worktrees\n"
    width = max(len(r["name"]) for r in rows)
    lines = []
    for r in sorted(rows, key=lambda r: (not r["can_clean"], -(r["size"] or 0))):
        lines.append(f"{'can go' if r['can_clean'] else 'keep  '}  {r['name']:<{width}}  {size_text(r['size']):>9}  {r['branch'] or '(no branch)'}")
        lines += [f"{'':8}{reason}" for reason in r["keep"]]
    return "\n".join(lines) + "\n"


def run(args: Any, *, env: Mapping[str, str] | None = None, out: Any = None) -> int:
    env = os.environ if env is None else env
    out = sys.stdout if out is None else out
    cwd = os.getcwd()
    project = getattr(args, "dir", None) or cwd
    try:
        if args.action == "add":
            path, before = add(project, args.task, base=args.base, env=env, cwd=cwd)
            out.write(f"{path}\nbranch zc/{args.task}" + (f", slot reused (was {before})" if before else ", new slot") + "\n")
            return 0
        if args.action == "list":
            main, extra = survey(project, env, cwd, sizes=not args.no_size)
            rows = [t.to_dict(t.blockers()) for t in extra]
            if args.json:
                out.write(json.dumps({"main": str(main.path), "worktrees": rows}, indent=2) + "\n")
                return 0
            out.write(render(rows))
            free = [r for r in rows if r["can_clean"]]
            if free:
                out.write(f"\n{len(free)} of {len(rows)} can go, {size_text(sum(r['size'] or 0 for r in free))}: zcrew worktree clean\n")
            return 0
        return clean(args, project, env, cwd, out)
    except WorktreeError as exc:
        sys.stderr.write(f"zcrew: {exc}\n")
        return 2


def clean(args: Any, project: str | Path, env: Mapping[str, str], cwd: str, out: Any) -> int:
    main, extra = survey(project, env, cwd, sizes=True)
    chosen = select(extra, args.names)
    allow = {"named": bool(args.names), "drop_ignored": args.drop_ignored}
    rows = [t.to_dict(t.blockers(**allow)) for t in chosen]
    failed = False
    for tree, row in zip(chosen, rows):
        row["deleted"] = False
        if not args.yes or not row["can_clean"]:
            continue
        try:
            with slots_lock(project):
                # the list took a while: look at this one afresh right before it goes
                now = next((t for t in worktrees(project)[1:] if t.path == tree.path), None)
                if now is None:
                    row["keep"] = ["it is no longer a worktree"]
                else:
                    inspect(now, merge_targets(project, main), env, cwd, int(time.time() * 1000))
                    row["keep"] = now.blockers(**allow)
                    if now.branch != tree.branch:
                        row["keep"].append(f"it is on another branch now ({now.branch or 'none'})")
                row["can_clean"] = not row["keep"]
                if row["can_clean"]:
                    delete(main.path, now)
                    row["deleted"] = True
        except (WorktreeError, OSError) as exc:
            failed = True
            row["error"] = str(exc)
    if args.json:
        out.write(json.dumps({"main": str(main.path), "worktrees": rows}, indent=2) + "\n")
        return 1 if failed else 0
    if not args.yes:
        out.write(render(rows))
        free = [r for r in rows if r["can_clean"]]
        if free:
            out.write(f"\nnothing deleted. --yes deletes the {len(free)} marked 'can go' "
                      f"({size_text(sum(r['size'] or 0 for r in free))}); their branches stay\n")
        return 0
    for row in rows:
        if row["deleted"]:
            out.write(f"deleted  {row['name']}  {size_text(row['size'])}  (branch {row['branch'] or '-'} kept)\n")
        elif "error" in row:
            out.write(f"FAILED   {row['name']}: {row['error']}\n")
        else:
            out.write(f"kept     {row['name']}: {'; '.join(row['keep'])}\n")
    return 1 if failed else 0
