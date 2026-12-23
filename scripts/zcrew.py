#!/usr/bin/env python3
"""zcrew - command line front end for the Claude Commander -> ZCode kit.

    zcrew enable  [DIR] [--commander claude|codex|both] [--force] [--with-project-config] [--with-templates]
    zcrew disable [DIR] [--commander claude|codex|both]
    zcrew status  [DIR]
    zcrew config  [--project DIR]
    zcrew doctor
    zcrew context [DIR] [--session ID|PATH] [--top N] [--json] [--commander claude|codex]
    zcrew runs   [DIR] [--limit N] [--all] [--json]
    zcrew show   SESSION [--json] [--last N]
    zcrew stats  [DIR] [--days N] [--limit N] [--all] [--json]
    zcrew capacity [--days N] [--json] [--apply [--limit N] [--target PCT]]
    zcrew quota   [--json]
    zcrew worktree list [DIR] | add TASK [--base REF] | clean [NAME ...] [--yes] [--drop-ignored]
    zcrew gate   [RUN|THREAD] [--self] [--no-verify] [--no-queue] [--accept NOTE | --reject NOTE] [--override REASON] [--json]
    zcrew lint   [FILE|-] [--run RUN|THREAD] [--json]
    zcrew contract [RUN|THREAD] [--round N] [--json]
    zcrew watch  [DIR] [--all] [--interval SECONDS] [--since MINUTES]
    zcrew dashboard [DIR] [--all] [--port N] [--no-open]
    zcrew update  [--commander auto|claude|codex|both]
    zcrew uninstall [--keep-config] [--yes]
    zcrew version

Layout written by get.ps1 (ZCREW_HOME defaults to ~/.zcrew):

    ZCREW_HOME/src/          git checkout of the kit (this file is src/scripts/zcrew.py)
    ZCREW_HOME/bin/zcrew.cmd shim on the user PATH

Internal names are unchanged: MCP server ``zcode_executor``, runtime files in
``~/.zcode-commander``, policy in ``~/.claude/zcode-commander/COMMANDER.md``.

Environment switches (mainly for sandboxed testing):
    ZCREW_HOME      override the install root (default: derived from this file)
    ZCREW_NO_PATH=1 never modify the user PATH in the registry
    ZCREW_SKIP_MCP=1 pass -SkipMcpRegistration to install.ps1 / uninstall.ps1
    ZCREW_COMMANDER  auto|claude|codex|both: which commander CLIs install.ps1
                     registers the MCP server with (default auto = every one on PATH)
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import ntpath
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Mapping, NamedTuple, Sequence

HERE = Path(__file__).resolve().parent
PROG = "zcrew"
INSTALL_COMMANDERS = ("auto", "claude", "codex", "both")
ENABLE_COMMANDERS = ("claude", "codex", "both")

Runner = Callable[..., "subprocess.CompletedProcess[Any]"]


# --- paths --------------------------------------------------------------------


class ZcrewPaths(NamedTuple):
    home: Path
    src: Path
    scripts: Path
    bin: Path
    derived_home: Path


def resolve_paths(script: Path | None = None, env: Mapping[str, str] | None = None) -> ZcrewPaths:
    """src is always the checkout this script lives in; home comes from
    ZCREW_HOME when set, otherwise it is the parent of that checkout."""
    env = os.environ if env is None else env
    scripts = Path(script or __file__).resolve().parent
    src = scripts.parent
    derived = src.parent
    explicit = (env.get("ZCREW_HOME") or "").strip()
    home = Path(explicit).expanduser().resolve() if explicit else derived
    return ZcrewPaths(home=home, src=src, scripts=scripts, bin=home / "bin", derived_home=derived)


def read_version(src: Path) -> str:
    try:
        data = json.loads((Path(src) / "manifest.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return "unknown"
    version = data.get("version") if isinstance(data, dict) else None
    return str(version) if version else "unknown"


def env_flag(env: Mapping[str, str], name: str) -> bool:
    return (env.get(name) or "").strip().lower() in ("1", "true", "yes", "on")


# --- ZCode CLI config bootstrap decision ----------------------------------------


def needs_cli_bootstrap(config_path: Path) -> bool:
    """True when ~/.zcode/cli/config.json is missing, unreadable, or has no
    non-empty model.main. Only then should install.ps1 get -EnsureZCodeCliConfig:
    running it again on a configured CLI renames the provider to '...-1'."""
    path = Path(config_path)
    if not path.is_file():
        return True
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return True
    model = data.get("model") if isinstance(data, dict) else None
    main = model.get("main") if isinstance(model, dict) else None
    return not (isinstance(main, str) and main.strip())


def bootstrap_decision(home: Path) -> str:
    """'needed', 'not-needed', or 'desktop-missing' (bootstrap needed but the
    ZCode Desktop config it copies from does not exist yet)."""
    home = Path(home)
    if not needs_cli_bootstrap(home / ".zcode" / "cli" / "config.json"):
        return "not-needed"
    if not (home / ".zcode" / "v2" / "config.json").is_file():
        return "desktop-missing"
    return "needed"


def resolve_install_commander(explicit: str | None, env: Mapping[str, str]) -> str:
    """--commander, else ZCREW_COMMANDER, else auto. ValueError when invalid."""
    value = (explicit or env.get("ZCREW_COMMANDER") or "auto").strip().lower() or "auto"
    if value not in INSTALL_COMMANDERS:
        raise ValueError(f"ZCREW_COMMANDER={value!r} is not one of: {', '.join(INSTALL_COMMANDERS)}")
    return value


def install_args(install_ps1: Path, decision: str, env: Mapping[str, str], commander: str = "auto") -> list[str]:
    argv = [
        "powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(install_ps1),
        "-Commander", commander, "-SkipDoctor",
    ]
    if decision == "needed":
        argv.append("-EnsureZCodeCliConfig")
    if env_flag(env, "ZCREW_SKIP_MCP"):
        argv.append("-SkipMcpRegistration")
    return argv


def uninstall_args(uninstall_ps1: Path, keep_config: bool, env: Mapping[str, str]) -> list[str]:
    argv = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(uninstall_ps1)]
    if not keep_config:
        argv.append("-RemoveBridge")
    if env_flag(env, "ZCREW_SKIP_MCP"):
        argv.append("-SkipMcpRegistration")
    return argv


# --- PATH string helpers (pure) -------------------------------------------------


def _norm_entry(entry: str) -> str:
    # ntpath, not os.path: these are Windows PATH strings (%VAR%) on every platform the tests run on
    value = ntpath.expandvars(entry.strip().strip('"').strip())
    value = value.replace("/", "\\").rstrip("\\")
    return value.casefold()


def _split_path(value: str) -> list[str]:
    return [part for part in (value or "").split(";") if part.strip()]


def path_contains(value: str, entry: str) -> bool:
    target = _norm_entry(entry)
    return any(_norm_entry(part) == target for part in _split_path(value))


def path_add(value: str, entry: str) -> tuple[str, bool]:
    """Append entry unless an equivalent one is present. Empty segments are
    dropped only when something changes, so an untouched PATH is returned as is."""
    if path_contains(value, entry):
        return value, False
    return ";".join([*_split_path(value), entry]), True


def path_remove(value: str, entry: str) -> tuple[str, bool]:
    target = _norm_entry(entry)
    parts = _split_path(value)
    kept = [part for part in parts if _norm_entry(part) != target]
    if len(kept) == len(parts):
        return value, False
    return ";".join(kept), True


# --- user PATH in the registry (HKCU\Environment, same store as [Environment]) ----


def read_user_path() -> tuple[str, int]:
    """Raw (unexpanded) user PATH and its registry type."""
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
        try:
            value, kind = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            return "", winreg.REG_EXPAND_SZ
    return str(value or ""), kind


def write_user_path(value: str, kind: int) -> None:
    """Writes keep REG_EXPAND_SZ so entries like %USERPROFILE%\\bin survive,
    then broadcast WM_SETTINGCHANGE so new Explorer-launched shells see it."""
    import ctypes
    import winreg

    if kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
        kind = winreg.REG_EXPAND_SZ
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "Path", 0, kind, value)
    result = ctypes.c_ulong()
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002, 5000, ctypes.byref(result))


def update_user_path(
    entry: str,
    add: bool,
    env: Mapping[str, str],
    read: Callable[[], tuple[str, int]] = read_user_path,
    write: Callable[[str, int], None] = write_user_path,
) -> str:
    if env_flag(env, "ZCREW_NO_PATH"):
        return f"ZCREW_NO_PATH=1: user PATH not modified (would {'add' if add else 'remove'} {entry})"
    current, kind = read()
    new, changed = (path_add if add else path_remove)(current, entry)
    if not changed:
        return f"user PATH already {'contains' if add else 'lacks'} {entry} (no change)"
    write(new, kind)
    return f"{'added' if add else 'removed'} {entry} {'to' if add else 'from'} the user PATH"


# --- shim -----------------------------------------------------------------------


def shim_text(zcrew_py: Path) -> str:
    """Absolute path when it is plain ASCII; cmd.exe reads .cmd files in the OEM
    code page, so a non-ASCII profile path falls back to a %~dp0-relative one."""
    target = str(zcrew_py)
    try:
        target.encode("ascii")
    except UnicodeEncodeError:
        target = r"%~dp0..\src\scripts\zcrew.py"
    return f'@echo off\r\npython "{target}" %*\r\n'


def write_shim(paths: ZcrewPaths) -> Path:
    paths.bin.mkdir(parents=True, exist_ok=True)
    shim = paths.bin / "zcrew.cmd"
    shim.write_bytes(shim_text(paths.scripts / "zcrew.py").encode("ascii"))
    return shim


# --- helpers ----------------------------------------------------------------------


def _load_sibling(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"_zcrew_{name}", HERE / f"{name}.py")
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {name}.py next to {HERE}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations via sys.modules
    spec.loader.exec_module(module)
    return module


def _git(src: Path, *args: str, run: Runner) -> "subprocess.CompletedProcess[Any]":
    return run(["git", "-C", str(src), *args], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def _run_doctor(paths: ZcrewPaths, run: Runner) -> int:
    return run([sys.executable, str(paths.scripts / "doctor.py")]).returncode


def safe_stdio(stream: Any) -> None:
    """A Windows console or pipe often defaults to a legacy code page (cp1252);
    output can carry Thai or symbols like ≥, so replace unencodable characters
    instead of dying with UnicodeEncodeError. UTF-8 streams are left untouched."""
    encoding = (getattr(stream, "encoding", "") or "").lower().replace("-", "").replace("_", "")
    if encoding == "utf8" or not hasattr(stream, "reconfigure"):
        return
    stream.reconfigure(errors="replace")


# --- commands -----------------------------------------------------------------------


def cmd_commander(args: argparse.Namespace) -> int:
    argv: list[str] = [args.command]
    if args.command == "config":
        if args.project:
            argv += ["--project", args.project]
    else:
        argv.append(args.dir or os.getcwd())
    if args.command in ("enable", "disable") and args.commander:
        argv += ["--commander", args.commander]
    if args.command == "enable":
        argv += ["--force"] if args.force else []
        argv += ["--with-project-config"] if args.with_project_config else []
        argv += ["--with-templates"] if args.with_templates else []
    code = int(_load_sibling("commander").main(argv))
    # Codex has no zcrew mod: its Stop hook wakes the commander when workers end
    project = Path(args.dir or os.getcwd()) if args.command in ("enable", "disable") else None
    if code == 0 and project is not None:
        hook = _load_sibling("codex_hook")
        if args.command == "enable" and args.commander in ("codex", "both"):
            print(hook.install(project)[1])
        elif args.command == "disable" and args.commander in (None, "codex", "both"):
            changed, message = hook.uninstall(project)
            if changed:
                print(message)
    return code


def cmd_setup(
    paths: ZcrewPaths, env: Mapping[str, str], run: Runner, home: Path | None = None, commander: str | None = None,
) -> int:
    """install.ps1 + shim + PATH + doctor. Used by get.ps1 and by update."""
    try:
        commander = resolve_install_commander(commander, env)
    except ValueError as exc:
        print(f"{exc}; nothing was installed.")
        return 2
    decision = bootstrap_decision(home or Path.home())
    if decision == "needed":
        print(
            "ZCode CLI has no model configured: copying the Coding Plan provider (including its API key) "
            "from ZCode Desktop into ~/.zcode/cli/config.json (the old file is kept as .bak)."
        )
    elif decision == "desktop-missing":
        print(
            "[WARN] ZCode CLI has no model configured and ZCode Desktop has no config yet "
            "(~/.zcode/v2/config.json). Open ZCode Desktop, sign in with the GLM Coding Plan, "
            "then run: zcrew update"
        )
    if env_flag(env, "ZCREW_SKIP_MCP"):
        print("ZCREW_SKIP_MCP=1: Claude/Codex MCP registration is skipped.")
    code = run(install_args(paths.scripts / "install.ps1", decision, env, commander)).returncode
    if code != 0:
        print(f"install.ps1 failed (exit {code}); fix the error above and run it again.")
        return code
    shim = write_shim(paths)
    print(f"created {shim}")
    print(update_user_path(str(paths.bin), True, env))
    print("\nRunning zero-model-cost doctor...")
    doctor_code = _run_doctor(paths, run)
    print(f"doctor: {'READY' if doctor_code == 0 else 'NEEDS ATTENTION (see [FAIL] lines above)'}")
    return 0


def cmd_update(paths: ZcrewPaths, run: Runner, commander: str | None = None) -> int:
    if not (paths.src / ".git").exists():
        print(f"{paths.src} is not a git checkout; reinstall with get.ps1 to enable updates.")
        return 1
    status = _git(paths.src, "status", "--porcelain", run=run)
    if status.returncode != 0:
        print(f"git status failed in {paths.src}: {status.stderr.strip()}")
        return 1
    if status.stdout.strip():
        print(
            f"{paths.src} has local changes; refusing to update.\n"
            f"Inspect with: git -C \"{paths.src}\" status  (commit, stash or discard them, then retry)"
        )
        return 1
    for step in (("fetch", "--quiet"), ("pull", "--ff-only", "--quiet")):
        result = _git(paths.src, *step, run=run)
        if result.returncode != 0:
            print(f"git {step[0]} failed: {result.stderr.strip()}")
            return 1
    print(f"updated {paths.src} to version {read_version(paths.src)}")
    # Run setup from the freshly pulled code, not this already-loaded module.
    setup = [sys.executable, str(paths.scripts / "zcrew.py"), "_setup"]
    code = run(setup + (["--commander", commander] if commander else [])).returncode
    if code == 0:
        print("\nRestart Claude Code (quit it fully) and/or Codex so they reload the zcode_executor MCP server.")
    return code


def _confirm(prompt: str) -> bool:
    if not sys.stdin or not sys.stdin.isatty():
        return False
    try:
        return input(prompt).strip().lower() in ("y", "yes")
    except EOFError:
        return False


def can_self_delete(paths: ZcrewPaths) -> bool:
    """Only the standard get.ps1 layout: ZCREW_HOME/src/scripts/zcrew.py with a
    ZCREW_HOME/bin/zcrew.cmd shim, and no ZCREW_HOME override pointing elsewhere."""
    return (
        paths.home == paths.derived_home
        and paths.src.name.lower() == "src"
        and (paths.bin / "zcrew.cmd").is_file()
    )


def self_delete_command(home: Path) -> str:
    """A raw cmd.exe command line (passed as a string, so Python does not
    backslash-escape the quotes, which cmd.exe would not understand)."""
    return f'cmd /d /s /c "ping -n 3 127.0.0.1 >nul & rmdir /s /q "{home}""'


def cmd_uninstall(
    paths: ZcrewPaths, args: argparse.Namespace, env: Mapping[str, str], run: Runner,
    confirm: Callable[[str], bool] = _confirm,
) -> int:
    what = "MCP registration and policy" if args.keep_config else "MCP registration, policy, bridge and ~/.zcode-commander"
    if not args.yes and not confirm(f"Remove zcrew ({what})? [y/N] "):
        print("aborted (nothing changed). Pass --yes to skip this question.")
        return 1
    code = run(uninstall_args(paths.scripts / "uninstall.ps1", args.keep_config, env)).returncode
    if code != 0:
        print(f"uninstall.ps1 failed (exit {code}); the zcrew files were left in place.")
        return code
    try:
        print(update_user_path(str(paths.bin), False, env))
    except OSError as exc:
        print(f"[WARN] could not update the user PATH ({exc}); remove {paths.bin} from it by hand.")
    if args.yes and can_self_delete(paths):
        # This process (and zcrew.cmd) is running from inside ZCREW_HOME, so the
        # delete runs detached after a short delay. ping is used as the delay
        # because timeout.exe refuses to run without a console.
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(
            self_delete_command(paths.home), creationflags=flags, close_fds=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        print(f"{paths.home} will be deleted in a few seconds.")
    else:
        print(
            "zcrew's own files were kept. To delete them, close this window and run in PowerShell:\n"
            f"  Remove-Item -Recurse -Force \"{paths.home}\""
        )
    print("Restart Claude Code and/or Codex so they drop the zcode_executor MCP server.")
    return 0


# --- CLI ------------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Let Claude Code or Codex command ZCode workers (GLM Coding Plan) as a crew.",
        epilog=(
            "Typical use: cd your-project; zcrew enable (or zcrew enable --with-templates for starter "
            "CLAUDE.md/AGENTS.md; add --commander codex or both for Codex); then open a new "
            "Claude Code or Codex session there."
        ),
    )
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")
    sub.required = True

    p = sub.add_parser("enable", help="turn the commander policy on for a project (default: current dir)")
    p.add_argument("dir", nargs="?", default=None, metavar="DIR")
    p.add_argument("--force", action="store_true", help="enable even if DIR is not a git repository")
    p.add_argument("--with-project-config", action="store_true", help="also create .claude/zcode-commander.json")
    p.add_argument(
        "--with-templates", action="store_true",
        help="also create starter CLAUDE.md and AGENTS.md from the zcrew templates (existing files are kept)",
    )
    p.add_argument(
        "--commander", choices=ENABLE_COMMANDERS, default=None,
        help="claude (default: CLAUDE.md import), codex (AGENTS.override.md) or both",
    )
    p = sub.add_parser("disable", help="turn the commander policy off (and remove unedited template files)")
    p.add_argument("dir", nargs="?", default=None, metavar="DIR")
    p.add_argument(
        "--commander", choices=ENABLE_COMMANDERS, default=None,
        help="remove only this commander's activation (default: everything zcrew added)",
    )
    p = sub.add_parser("status", help="show whether a project is enabled, its AGENTS.md and its effective config")
    p.add_argument("dir", nargs="?", default=None, metavar="DIR")
    p = sub.add_parser("config", help="print and validate the effective config")
    p.add_argument("--project", default=None, metavar="DIR", help="include DIR/.claude/zcode-commander.json")
    sub.add_parser("doctor", help="zero-model-cost health check of the whole setup")
    p = sub.add_parser(
        "context",
        help="report where a commander session's context went (read-only; numbers and tool names only)",
        description=(
            "Aggregate a commander session transcript: context tokens per turn and tool output per tool. "
            "Claude Code: newest ~/.claude/projects/<slug>/*.jsonl for DIR. Codex (best effort): newest "
            "rollout under $CODEX_HOME/sessions or ~/.codex/sessions whose recorded cwd is DIR; old "
            "rollouts without a recorded cwd need --session PATH. Nothing is written."
        ),
    )
    p.add_argument("dir", nargs="?", default=None, metavar="DIR")
    p.add_argument("--session", default=None, metavar="ID|PATH", help="session id (file stem) or transcript path")
    p.add_argument("--top", type=int, default=12, metavar="N", help="tool rows to show (default 12)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--commander", choices=("claude", "codex"), default="claude", help="whose transcript (default claude)")
    p = sub.add_parser("runs", help="list recent ZCode worker sessions (read-only)")
    p.add_argument("dir", nargs="?", default=None, metavar="DIR")
    p.add_argument("--limit", type=int, default=20, metavar="N", help="sessions to list (default 20)")
    p.add_argument("--all", action="store_true", help="every directory, not just DIR (default: current dir)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p = sub.add_parser("show", help="print one session's activity timeline (read-only)")
    p.add_argument("session", metavar="SESSION", help="session id or unique prefix")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--last", type=int, default=None, metavar="N",
                   help="only the newest N activity items; with --json adds whole-session counts and last_at_ms")
    p = sub.add_parser("stats", help="time, correction turns and errors of recent worker tasks (read-only)")
    p.add_argument("dir", nargs="?", default=None, metavar="DIR")
    p.add_argument("--days", type=float, default=7, metavar="N", help="look back N days (default 7)")
    p.add_argument("--limit", type=int, default=15, metavar="N", help="tasks to list in the table (default 15)")
    p.add_argument("--all", action="store_true", help="every directory, not just DIR (default: current dir)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p = sub.add_parser(
        "capacity", help="measure how many workers the Coding Plan carries at once, and set the cap (read-only by default)",
        description=(
            "Match ZCode's 1302 concurrency errors with the number of workers busy at the time to estimate the "
            "account's concurrency limit, and show the worker cap the bridge enforces (concurrencyTarget percent "
            "of concurrencyLimit, never above maxWorkers). --apply writes concurrencyLimit to "
            "~/.zcode-commander/config.json."
        ),
    )
    p.add_argument("--days", type=float, default=14, metavar="N", help="look back N days (default 14)")
    p.add_argument("--apply", action="store_true", help="write the measured limit (or --limit N) to the user config")
    p.add_argument("--limit", type=int, default=None, metavar="N", help="with --apply: use N instead of the estimate")
    p.add_argument("--target", type=int, default=None, metavar="PCT",
                   help="with --apply: also set concurrencyTarget (50-100, default 80)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p = sub.add_parser(
        "quota", help="how much quota each worker (GLM, Codex, agy) has left, and when it resets (read-only)",
        description=(
            "Show, per worker, the percent left in each window (5h, week), when it resets (local time), "
            "when the number was read, and a plain reason when it cannot be read. GLM: Z.ai's quota API "
            "(needs the plan's API key; else the last rate limit in ZCode's database). Codex: the limits "
            "in its newest session files under $CODEX_HOME/sessions. agy: never asked (a call would spend "
            "quota); out until the reset in its last recorded quota error. Nothing is written."
        ),
    )
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p = sub.add_parser("worktree", help="worktrees for parallel workers: reuse 3 slots, list them, clear the finished ones")
    actions = p.add_subparsers(dest="action", required=True)
    w = actions.add_parser("list", help="every extra worktree: size, branch, and why it must be kept (read-only)")
    w.add_argument("dir", nargs="?", default=None, metavar="DIR")
    w.add_argument("--no-size", action="store_true", help="skip measuring the folders")
    w.add_argument("--json", action="store_true", help="machine-readable output")
    w = actions.add_parser("add", help="a slot folder for TASK on a new branch zc/TASK; a finished slot is reused")
    w.add_argument("task", metavar="TASK")
    w.add_argument("--base", default=None, metavar="REF", help="start from REF (default: the current commit)")
    w.add_argument("--dir", default=None, metavar="DIR", help="the project (default: current dir)")
    w = actions.add_parser(
        "clean", help="list the worktrees that can go; with --yes delete them",
        description="Deletes only worktrees whose work is merged, with no uncommitted change, no running worker "
                    "and no ignored file besides build output. Branches are kept. Without --yes nothing is deleted.",
    )
    w.add_argument("names", nargs="*", metavar="NAME", help="only these (folder name or branch); default: all that can go")
    w.add_argument("--yes", action="store_true", help="delete them")
    w.add_argument("--drop-ignored", action="store_true",
                   help="also delete ignored files that are not build output (the list names them)")
    w.add_argument("--dir", default=None, metavar="DIR", help="the project (default: current dir)")
    w.add_argument("--json", action="store_true", help="machine-readable output")
    p = sub.add_parser("gate", help="mechanical review gate for a worker run: scope, DO NOT, tests, VERIFY")
    p.add_argument("ident", nargs="?", default=None, metavar="RUN|THREAD",
                   help="run id or thread id (prefix ok); default: newest run recorded for this folder")
    p.add_argument("--self", dest="self_check", action="store_true",
                   help="worker self-check before reporting: same checks, records nothing")
    p.add_argument("--no-verify", action="store_true", help="skip running the VERIFY commands")
    p.add_argument("--no-queue", action="store_true",
                   help="run VERIFY now instead of waiting for another gate's VERIFY to finish")
    p.add_argument("--base", default=None, metavar="REV",
                   help="diff against REV instead of the recorded base (use the recorded base when you committed "
                        "the worker's changes before running the gate)")
    p.add_argument("--verify-timeout", type=int, default=900, metavar="SECONDS",
                   help="limit per VERIFY command (default 900)")
    p.add_argument("--accept", nargs="?", const="", default=None, metavar="NOTE", help="record: you accepted this run")
    p.add_argument("--reject", nargs="?", const="", default=None, metavar="NOTE", help="record: you rejected this run")
    p.add_argument("--override", default=None, metavar="REASON", help="accept although the mechanical check failed")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p = sub.add_parser("lint", help="contract v2 check: PROMISE, TYPE, a proof per acceptance criterion (before agent-start)")
    p.add_argument("file", nargs="?", default=None, metavar="FILE", help="contract file; - or nothing reads stdin")
    p.add_argument("--run", default=None, metavar="RUN|THREAD",
                   help="for a correction: count the rounds already sent on this run's thread")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p = sub.add_parser("contract", help="what was sent to a worker, round by round, with each criterion's verdict")
    p.add_argument("ident", nargs="?", default=None, metavar="RUN|THREAD",
                   help="run id or thread id (prefix ok); default: newest run recorded for this folder")
    p.add_argument("--round", type=int, default=None, metavar="N", help="show round N's prompt (default: the latest)")
    p.add_argument("--json", action="store_true", help="machine-readable output (pure ASCII)")
    p = sub.add_parser(
        "cx", help="dispatch worker contracts to the Codex CLI (run/fix/audit/gate/status)",
        description=(
            "Worker loop for the Codex CLI plugin: run/fix send a contract to codex-companion.mjs "
            "and record every round for zcrew gate; --background enqueues and returns at once; "
            "status reconciles background jobs and reports their state. See 'zcrew cx --help'."
        ),
    )
    p.add_argument("rest", nargs=argparse.REMAINDER, metavar="COMMAND",
                   help="cx subcommand and options (run/fix/audit/gate/status)")
    p = sub.add_parser("ag", help="experimental Antigravity ACP worker (run/fix/status/gate/doctor)")
    p.add_argument("rest", nargs=argparse.REMAINDER, metavar="COMMAND")
    p = sub.add_parser(
        "codex-hook", help="Codex Stop hook that wakes the commander when ZCode workers end",
        description=(
            "stop: the hook itself (Codex runs it; JSON on stdin). install/uninstall: add or remove it in "
            "DIR/.codex/hooks.json (zcrew enable/disable --commander codex do this for you)."
        ),
    )
    p.add_argument("action", choices=("stop", "install", "uninstall"))
    p.add_argument("dir", nargs="?", default=None, metavar="DIR")
    p = sub.add_parser("watch", help="follow live worker activity (read-only; Ctrl+C to stop)")
    p.add_argument("dir", nargs="?", default=None, metavar="DIR")
    p.add_argument("--all", action="store_true", help="every directory, not just DIR (default: current dir)")
    p.add_argument("--interval", type=float, default=1.5, metavar="SECONDS", help="poll interval (default 1.5)")
    p.add_argument("--since", type=float, default=10, metavar="MINUTES", help="window of recent sessions (default 10)")
    p = sub.add_parser(
        "dashboard", help="local web dashboard of worker activity (read-only; Ctrl+C to stop)",
        description=(
            "Serve dashboard.html plus a JSON API of ZCode worker sessions on "
            "127.0.0.1 (default port 8765) and open it in a browser. Read-only; "
            "shows the sessions of DIR (default: current dir), or every directory with --all."
        ),
    )
    p.add_argument("dir", nargs="?", default=None, metavar="DIR")
    p.add_argument("--all", action="store_true", help="every directory, not just DIR (default: current dir)")
    p.add_argument("--port", type=int, default=8765, metavar="N", help="port to listen on (default 8765)")
    p.add_argument("--no-open", action="store_true", help="do not open the browser automatically")
    p = sub.add_parser("update", help="pull the latest zcrew and re-run the installer")
    p.add_argument(
        "--commander", choices=INSTALL_COMMANDERS, default=None,
        help="register the MCP server with: auto (every CLI found, default), claude, codex or both",
    )
    p = sub.add_parser("uninstall", help="remove the MCP registration, policy and PATH entry")
    p.add_argument("--keep-config", action="store_true", help="keep ~/.zcode-commander (bridge and config.json)")
    p.add_argument("--yes", "-y", action="store_true", help="do not ask for confirmation")
    sub.add_parser("version", help="print the zcrew version")
    # Internal: called by get.ps1 and by 'update' after pulling new code.
    p = sub.add_parser("_setup")
    p.add_argument("--commander", choices=INSTALL_COMMANDERS, default=None)
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    run: Runner = subprocess.run,
    paths: ZcrewPaths | None = None,
) -> int:
    env = os.environ if env is None else env
    paths = paths or resolve_paths(env=env)
    args = build_parser().parse_args(list(sys.argv[1:] if argv is None else argv))

    if args.command in ("enable", "disable", "status", "config"):
        return cmd_commander(args)
    if args.command == "version":
        print(f"zcrew {read_version(paths.src)}")
        return 0
    if args.command == "doctor":
        return _run_doctor(paths, run)
    if args.command == "context":
        return int(_load_sibling("context_report").run(
            args.dir, session=args.session, top=args.top, as_json=args.json, commander=args.commander, env=env,
        ))
    if args.command == "dashboard":
        return int(_load_sibling("dashboard").run(args, env=env))
    if args.command in ("runs", "show", "stats", "watch"):
        return int(_load_sibling("activity_cli").run(args, env=env))
    if args.command == "gate":
        return int(_load_sibling("gate").run(args, env=env))
    if args.command == "lint":
        return int(_load_sibling("lint").run(args, env=env))
    if args.command == "contract":
        return int(_load_sibling("contract_view").run(args, env=env))
    if args.command == "cx":
        return int(_load_sibling("cx").main(args.rest, env=env))
    if args.command == "ag":
        return int(_load_sibling("ag").main(args.rest, env=env))
    if args.command == "capacity":
        return int(_load_sibling("capacity").run(args, env=env))
    if args.command == "quota":
        return int(_load_sibling("worker_quota").run(args, env=env))
    if args.command == "worktree":
        return int(_load_sibling("worktree").run(args, env=env))
    if args.command == "codex-hook":
        return int(_load_sibling("codex_hook").run(args, env=env))
    if args.command == "update":
        return cmd_update(paths, run, args.commander)
    if args.command == "uninstall":
        return cmd_uninstall(paths, args, env, run)
    if args.command == "_setup":
        return cmd_setup(paths, env, run, commander=args.commander)
    raise AssertionError(args.command)


if __name__ == "__main__":
    # Line-buffer so our messages stay in order with child process output
    # when stdout is a pipe (get.ps1 pipes it through Out-Host); safe_stdio
    # first so a cp1252 console or pipe never dies on a Thai title or a ≥.
    safe_stdio(sys.stdout)
    safe_stdio(sys.stderr)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    raise SystemExit(main())
