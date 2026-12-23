"""zcrew quota - how much quota each worker (GLM, Codex, agy) has left, and when it resets.

    zcrew quota [--json]

Three workers, three sources, all read-only:

- GLM: Z.ai's quota API (zcode_quota.fetch_api; the plan's key comes from
  $ZCODE_BIGMODEL_USAGE_API_KEY / $BIGMODEL_USAGE_API_KEY). Without a key, or
  when the call fails, the newest "Usage limit reached" message in ZCode's own
  database (zcode_quota.local_estimate) still tells when a hit limit resets.
- Codex: no network. Codex writes the limits it was given into its session
  files, ``$CODEX_HOME/sessions/YYYY/MM/DD/rollout-*.jsonl`` (default
  ``~/.codex``), one JSON object per line. Those files reach many MB and there
  are thousands, so only the newest few are opened and each is read from its
  end in blocks; the entry with the newest ``timestamp`` wins. A window whose
  reset time has passed says nothing about now and is dropped.
- agy: asking it would spend quota, so it is never run. Its gate records
  (``zcrew ag``) keep the last "quota reached ... Resets in 5h22m51s" error:
  out until that reset, unknown after it or once a later agy run finished.

``--json`` prints ``{"at": <epoch ms>, "workers": [glm, codex, agy]}`` with,
per worker, ``state`` (ok / out / unknown), the window with the least left
repeated at the top (``remaining_pct``, ``window``, ``reset_ms``), every
window, ``read_ms`` (when the number was true at its source) and ``note``
(no_key / key_refused / unreachable / no_data / stale, or null).

One worker's broken source (corrupt line, missing folder, unreadable database)
leaves only that worker ``unknown``; the command still exits 0. No error text
carries the API key: zcode_quota raises generic QuotaError messages only.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import Any, Iterator, Mapping, Sequence

HERE = Path(__file__).resolve().parent

WORKER_IDS = ("glm", "codex", "agy")
# window ids, in the order they are reported
WINDOW_ORDER = {"5h": 0, "week": 1}
# Codex names a window by its length in minutes
CODEX_WINDOW_MINUTES = {300: "5h", 10080: "week"}

NEWEST_FILES = 5                    # Codex session files opened, newest by modification time
TAIL_BYTES = 1024 * 1024            # bytes read from a file's end, at most
BLOCK_BYTES = 128 * 1024            # ... in blocks of this size
MAX_LINE_BYTES = 4 * 1024 * 1024    # a longer line is skipped, not held in memory

OK, OUT, UNKNOWN = "ok", "out", "unknown"
NO_KEY, KEY_REFUSED, UNREACHABLE, NO_DATA, STALE = (
    "no_key", "key_refused", "unreachable", "no_data", "stale")

# QuotaError messages that mean Z.ai did not accept the key
REFUSED_MESSAGES = frozenset({"key refused", "HTTP 401", "HTTP 403"})

# "Individual quota reached. ... Resets in 5h22m51s."
RESETS_IN_RE = re.compile(r"Resets in (?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", re.IGNORECASE)
# an agy round that reached its end: the worker answered, so quota was available
FINISHED_STATUSES = frozenset({"completed", "blocked"})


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


# --- records ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Window:
    id: str
    remaining_pct: float | None
    reset_ms: int | None


@dataclass(frozen=True)
class WorkerQuota:
    id: str
    state: str
    remaining_pct: float | None = None
    window: str | None = None
    reset_ms: int | None = None
    read_ms: int | None = None
    note: str | None = None
    windows: tuple[Window, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "state": self.state,
            "remaining_pct": self.remaining_pct, "window": self.window, "reset_ms": self.reset_ms,
            "read_ms": self.read_ms, "note": self.note,
            "windows": [{"id": w.id, "remaining_pct": w.remaining_pct, "reset_ms": w.reset_ms}
                        for w in self.windows],
        }


@dataclass(frozen=True)
class CodexEntry:
    at_ms: int
    windows: tuple[Window, ...]     # empty: every window's reset has passed


def unknown(worker: str, note: str) -> WorkerQuota:
    return WorkerQuota(worker, UNKNOWN, note=note)


def from_windows(worker: str, windows: Sequence[Window], read_ms: int) -> WorkerQuota:
    """ok, or out when the window with the least left is empty; that window is
    repeated at the top (it is the one that stops the worker)."""
    least = min((w for w in windows if w.remaining_pct is not None),
                key=lambda w: (w.remaining_pct, -(w.reset_ms or 0)), default=None)  # both empty: the later reset
    if least is None:
        return unknown(worker, NO_DATA)
    empty = least.remaining_pct <= 0
    return WorkerQuota(worker, OUT if empty else OK, remaining_pct=least.remaining_pct,
                       window=least.id, reset_ms=least.reset_ms, read_ms=read_ms,
                       windows=tuple(windows))


def limited(worker: str, reset_ms: int, read_ms: int | None, note: str | None = None) -> WorkerQuota:
    """out until the reset a limit error named; which window it was is not known."""
    return WorkerQuota(worker, OUT, remaining_pct=0.0, reset_ms=reset_ms, read_ms=read_ms, note=note)


# --- GLM ------------------------------------------------------------------------------------


def glm(env: Mapping[str, str], zq: ModuleType, db_path: Any, now_ms: int,
        opener: Any = None) -> WorkerQuota:
    note = None
    api = None
    if zq.api_key(env) is None:
        note = NO_KEY
    else:
        try:
            api = zq.fetch_api(env, opener=opener)
        except zq.QuotaError as exc:
            note = KEY_REFUSED if str(exc) in REFUSED_MESSAGES else UNREACHABLE
        except Exception:
            note = UNREACHABLE  # any other failure: its text is not trusted to be key-free
    if api is not None:
        windows = [Window(w["id"], w["remaining_pct"], w["reset_ms"])
                   for w in api["windows"] if w["id"] in WINDOW_ORDER]
        return from_windows("glm", sorted(windows, key=lambda w: WINDOW_ORDER[w.id]), now_ms)
    estimate = zq.local_estimate(db_path, now_ms)
    if estimate["limited"]:
        return limited("glm", estimate["limit_reset_ms"], None, note)
    return unknown("glm", note)


# --- Codex ---------------------------------------------------------------------------------


def codex_home(env: Mapping[str, str]) -> Path:
    explicit = (env.get("CODEX_HOME") or "").strip()
    return Path(explicit).expanduser() if explicit else Path.home() / ".codex"


def newest_rollouts(sessions: Path, count: int = NEWEST_FILES) -> list[Path]:
    """The ``count`` newest ``YYYY/MM/DD/rollout-*.jsonl`` files by modification time."""
    try:
        files = [p for p in sessions.glob("*/*/*/rollout-*.jsonl") if p.is_file()]
        return sorted(files, key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True)[:count]
    except OSError:
        return []


def tail_lines(path: Path, tail: int = TAIL_BYTES, block: int = BLOCK_BYTES,
               max_line: int = MAX_LINE_BYTES) -> Iterator[bytes]:
    """Whole lines from the end of ``path``, newest first, reading at most ``tail``
    bytes in blocks of ``block``; never the whole file. A line whose head lies
    before the tail, or that is longer than ``max_line``, is left out."""
    with path.open("rb") as fh:
        def whole(segment: bytes) -> Iterator[bytes]:
            if segment.strip() and len(segment) <= max_line:
                yield segment

        end = os.fstat(fh.fileno()).st_size
        stop = max(0, end - tail)
        pending = b""      # right-hand part of a line whose left part lies further back
        headless = False   # that line is longer than max_line: drop it once it is complete
        while end > stop:
            start = max(stop, end - block)
            fh.seek(start)
            parts = fh.read(end - start).split(b"\n")
            end = start
            if len(parts) == 1:
                pending = parts[0] + pending
            else:
                if not headless:
                    yield from whole(parts[-1] + pending)
                headless = False
                for segment in reversed(parts[1:-1]):
                    yield from whole(segment)
                pending = parts[0]
            if len(pending) > max_line:
                pending, headless = b"", True
            if start == 0:
                if not headless:
                    yield from whole(pending)
                return


def find_rate_limits(node: Any) -> dict[str, Any] | None:
    """The first ``rate_limits`` object anywhere inside a parsed line's payload."""
    if isinstance(node, dict):
        limits = node.get("rate_limits")
        if isinstance(limits, dict):
            return limits
        children = node.values()
    elif isinstance(node, list):
        children = node
    else:
        return None
    for child in children:
        found = find_rate_limits(child)
        if found is not None:
            return found
    return None


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _ms(value: Any) -> int | None:
    number = _number(value)
    return None if number is None else int(number)


def codex_windows(limits: Mapping[str, Any]) -> list[Window]:
    """Windows of a ``rate_limits`` object in known lengths; an entry whose windows
    are null (limit_id "premium") has none. A window that comes twice keeps the
    one with less left."""
    out: dict[str, Window] = {}
    if limits.get("limit_id") not in (None, "codex"):
        return []  # another bucket than the one Codex runs on
    for value in limits.values():
        if not isinstance(value, dict):
            continue
        window_id = CODEX_WINDOW_MINUTES.get(_number(value.get("window_minutes")))
        used, resets = _number(value.get("used_percent")), _number(value.get("resets_at"))
        if window_id is None or used is None or resets is None:
            continue
        window = Window(window_id, min(100.0, max(0.0, 100.0 - float(used))), int(resets) * 1000)
        if window_id not in out or window.remaining_pct < out[window_id].remaining_pct:
            out[window_id] = window
    return [out[window_id] for window_id in sorted(out, key=WINDOW_ORDER.__getitem__)]


EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def epoch_ms(timestamp: Any) -> int | None:
    """An ISO 8601 timestamp (Codex writes UTC with a Z) as epoch ms; a naive
    one is taken as UTC. Whole-millisecond arithmetic: no float rounding."""
    try:
        parsed = datetime.fromisoformat(str(timestamp))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    delta = parsed - EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1000 + delta.microseconds // 1000


def newest_entry(path: Path, now_ms: int) -> CodexEntry | None:
    """The last line of the file's tail that carries usable rate limits (the lines
    are appended in time order). Windows whose reset has passed are dropped, so
    the entry comes back empty when nothing is known since then; None when the
    file has no such line in its tail."""
    try:
        for raw in tail_lines(path):
            try:
                obj = json.loads(raw)
            except ValueError:
                continue  # a corrupt or half-written line
            at = epoch_ms(obj.get("timestamp")) if isinstance(obj, dict) else None
            limits = find_rate_limits(obj.get("payload")) if at is not None else None
            if limits is None:
                continue
            windows = codex_windows(limits)
            if windows:
                return CodexEntry(at, tuple(w for w in windows if w.reset_ms > now_ms))
    except OSError:
        pass  # missing or unreadable file
    return None


def codex(env: Mapping[str, str], now_ms: int) -> WorkerQuota:
    newest: CodexEntry | None = None
    for path in newest_rollouts(codex_home(env) / "sessions"):
        entry = newest_entry(path, now_ms)
        if entry is not None and (newest is None or entry.at_ms > newest.at_ms):
            newest = entry
    if newest is None:
        return unknown("codex", NO_DATA)
    if not newest.windows:
        return unknown("codex", STALE)
    return from_windows("codex", newest.windows, newest.at_ms)


# --- agy -----------------------------------------------------------------------------------


def resets_in_ms(text: Any) -> int | None:
    """``Resets in 5h22m51s`` (days, hours, minutes, seconds in any combination) as a duration in ms."""
    found = RESETS_IN_RE.search(str(text or ""))
    if not found or not any(found.groups()):
        return None
    days, hours, minutes, seconds = (int(group) if group else 0 for group in found.groups())
    return (((days * 24 + hours) * 60 + minutes) * 60 + seconds) * 1000


def agy(env: Mapping[str, str], compat: ModuleType, now_ms: int) -> WorkerQuota:
    """Out until the reset in the newest quota error of the gate records, unless
    an agy round finished after that error; unknown afterwards (nothing is
    known since). agy itself is never asked: a call would spend quota."""
    quota: tuple[int, int] | None = None  # (when the error was seen, when it resets), newest first
    ran_after: int | None = None          # when the newest finished round ended
    for path in compat.record_files(env):
        data = compat._read_json(path)
        if not isinstance(data, dict) or data.get("worker") != "antigravity":
            continue
        meta = data.get("antigravity")
        meta = meta if isinstance(meta, dict) else {}
        # a failed round has no endedAt, and an older one's may still be there:
        # the error was seen at the newest time the record tells
        seen = max((t for t in (_ms(meta.get("endedAt")), _ms(data.get("roundStartedAt")),
                               _ms(data.get("startedAt"))) if t is not None), default=None)
        if seen is None:
            continue
        limit = meta.get("limit") if isinstance(meta.get("limit"), dict) else {}
        for at, text in ((_ms(limit.get("at")), limit.get("error")), (seen, meta.get("error"))):
            duration = resets_in_ms(text)
            if at is not None and duration is not None and (quota is None or at > quota[0]):
                quota = (at, at + duration)
        if meta.get("status") in FINISHED_STATUSES:
            ran_after = max(ran_after or 0, seen)
    if quota is None or (ran_after is not None and ran_after > quota[0]):
        return unknown("agy", NO_DATA)
    seen, reset = quota
    if reset <= now_ms:
        return unknown("agy", STALE)
    return limited("agy", reset, seen)


# --- output --------------------------------------------------------------------------------


REASONS = {
    NO_KEY: "no Z.ai API key is configured (ZCODE_BIGMODEL_USAGE_API_KEY)",
    KEY_REFUSED: "Z.ai refused the API key",
    UNREACHABLE: "Z.ai could not be reached (timeout, network error or an unreadable answer)",
    NO_DATA: "no quota data was found",
    STALE: "the newest numbers are older than their reset time, so nothing is known about now",
}


def _local(ms: int | None) -> str:
    return "-" if ms is None else time.strftime("%Y-%m-%d %H:%M", time.localtime(ms / 1000))


def render_line(worker: Mapping[str, Any]) -> str:
    """One worker as one plain line (local time)."""
    head = f"{worker['id']:<5}  "
    note = worker["note"] or ""
    if worker["state"] == UNKNOWN:
        return head + "unknown  " + REASONS.get(note, "its quota could not be read")
    read = "read time unknown" if worker["read_ms"] is None else f"read {_local(worker['read_ms'])}"
    if worker["windows"]:
        parts = []
        for window in worker["windows"]:
            share = "an unknown share" if window["remaining_pct"] is None else f"{window['remaining_pct']:g}%"
            parts.append(f"{share} left in the {window['id']} window, resets {_local(window['reset_ms'])}")
        lead = "out of quota: " if worker["state"] == OUT else ""
        line = head + lead + " · ".join(parts) + f" · {read}"
    else:
        line = head + f"out of quota until {_local(worker['reset_ms'])}"
        line += f" (quota error recorded {_local(worker['read_ms'])})" if worker["read_ms"] else " (from a quota error)"
    if note:  # a limit is on record, but the live numbers are missing
        line += f" · live numbers unavailable: {REASONS.get(note, note)}"
    return line


def collect(env: Mapping[str, str], now_ms: int, opener: Any = None) -> dict[str, Any]:
    """The report: every worker, in order, whatever the others' sources look like."""
    compat = _load("bridge_compat")
    zq = _load("zcode_quota")
    readers = {
        "glm": lambda: glm(env, zq, _load("zcode_activity").default_db_path(env), now_ms, opener),
        "codex": lambda: codex(env, now_ms),
        "agy": lambda: agy(env, compat, now_ms),
    }
    workers = []
    for worker in WORKER_IDS:
        try:
            quota = readers[worker]()
        except Exception as exc:
            # one worker's broken source must not stop the others; the class name
            # is safe to print, an arbitrary message is not
            print(f"zcrew: {worker}: its quota could not be read ({type(exc).__name__})", file=sys.stderr)
            quota = unknown(worker, NO_DATA)
        workers.append(quota.to_dict())
    return {"at": now_ms, "workers": workers}


def run(args: Any, *, env: Mapping[str, str] | None = None, out: Any = None,
        now_ms: int | None = None, opener: Any = None) -> int:
    env = os.environ if env is None else env
    out = out or sys.stdout
    now = int(time.time() * 1000) if now_ms is None else int(now_ms)
    report = collect(env, now, opener)
    if getattr(args, "json", False):
        out.write(json.dumps(report, indent=2) + "\n")
        return 0
    for worker in report["workers"]:
        out.write(render_line(worker) + "\n")
    return 0
