#!/usr/bin/env python3
"""Compatibility shim that runs upstream coder-mcp-bridge server.py unchanged.

ZCode >= 3.14 app-server validates session/create strictly and rejects the
``runtimeModel`` key the bridge derives from ~/.zcode/cli/config.json. The
app-server resolves providers itself, so the shim disables that derivation;
the explicit ``model`` and ``thoughtLevel`` params still reach ZCode.

ZCode >= 3.12 also builds its model registry from an ACCOUNT snapshot that the
desktop host pushes over ``provider/updateAccountConfig``; a headless
app-server has no host, so every ``account:*`` coding-plan model is missing
("Select a model before continuing"). The shim pushes that snapshot itself
right after spawning app-server and answers the per-request
``interaction/requestProviderRuntimeHeaders`` ask with the plan's API key.
Approach ported from zcode-acp (Apache-2.0): src/config/account-provider.ts and
answerProviderRuntimeHeaders in src/handlers/server-requests.ts.

Set ZCODE_COMMANDER_RUNTIME_MODEL=on to restore upstream runtimeModel
behaviour; set ZCODE_COMMANDER_ACCOUNT_PROVIDER=off to disable the account
provider push and runtime-headers answer.

Run snapshots returned by agent-start/wait/observe/control/close/recover are
compacted (timestamps, resource paths, permission policy and empty sections
dropped) to save commander context; set ZCODE_COMMANDER_COMPACT=off to restore
upstream output exactly. A snapshot that ended failed/timed_out (from
agent-start/wait/observe) also carries a ``failure`` object (kind, message,
advice, resetsAt) naming the cause - taken from the snapshot's own error or,
when that is opaque ("Model request failed."), the newest model error ZCode
logged for the session.

Run hooks (``patch_run_hooks``) add two things around agent-start/agent-close:

- Time box: a run that is still working after ``wrapUpSeconds`` (config; 0 turns
  it off; capped below the run's own timeout) gets one ``interrupt`` asking the
  worker to stop and write its REPORT, instead of being cancelled with nothing
  to show. A ``TIMEBOX: 40m`` anywhere in the prompt overrides the default;
  the agent-start result reports the one in effect as ``gate.timebox``.
- Gate (mode ``gateMode``: ``warn`` or ``off``): the first agent-start of a thread
  records its worker contract (SCOPE, DO NOT, VERIFY, ...) and the git state to
  ~/.zcode-commander/gate/ for ``zcrew gate``; the result carries ``gate`` hints,
  and agent-close records "closed" (and warns) while the round has no gate verdict. Nothing is blocked.
Set ZCODE_COMMANDER_RUN_HOOKS=off to disable both.

Worker slots (``patch_worker_slots``) cap running workers machine-wide, across
every commander's bridge: ``concurrencyTarget`` percent of the account's
measured ``concurrencyLimit`` (``zcrew capacity``), never above ``maxWorkers``,
one lower for 10 min after a 1302 concurrency error. Runs over the cap stay
queued. Set ZCODE_COMMANDER_WORKER_SLOTS=off to disable.
"""

from __future__ import annotations

import calendar
import contextlib
import hashlib
import json
import os
import re
import runpy
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, NamedTuple

BUILTIN_PROVIDER_ENV = "ZCODE_BUILTIN_PROVIDER_CONFIG_FILE"
UPDATE_ACCOUNT_METHOD = "provider/updateAccountConfig"
RUNTIME_HEADERS_METHOD = "interaction/requestProviderRuntimeHeaders"
METHOD_NOT_FOUND = -32601
PUSH_TIMEOUT_SECONDS = 60
HEADERS_UNAVAILABLE = (
    "The headless ZCode bridge can only serve API keys for an entitled GLM "
    "individual Coding Plan; Start/team/off-peak plans need the ZCode desktop app."
)


def default_zcode_v2_dir() -> Path:
    return Path.home() / ".zcode" / "v2"


def runtime_model_enabled(env: Mapping[str, str]) -> bool:
    return env.get("ZCODE_COMMANDER_RUNTIME_MODEL", "off").strip().lower() in {"1", "on", "true", "yes"}


def account_provider_enabled(env: Mapping[str, str]) -> bool:
    return env.get("ZCODE_COMMANDER_ACCOUNT_PROVIDER", "on").strip().lower() not in {"0", "off", "false", "no"}


# --- pure helpers -----------------------------------------------------------


def _read_json(path: Path) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def builtin_table_path(env: Mapping[str, str]) -> str | None:
    """The provider-table path exactly as handed to the app-server spawn env."""
    value = (env.get(BUILTIN_PROVIDER_ENV) or "").strip()
    return value or None


def read_builtin_table(path: str | None) -> dict | None:
    if not path:
        return None
    table = _read_json(Path(path))
    return table if isinstance(table, dict) else None


def builtin_revision(path: str, revision: Any) -> str:
    """``zcode-builtin:<revision>:<sha256(resolved PATH)>`` - the hash covers the
    path string (Node ``path.resolve``), not the file bytes."""
    digest = hashlib.sha256(os.path.abspath(path).encode("utf-8")).hexdigest()
    return "zcode-builtin:%s:%s" % (0 if revision is None else revision, digest)


def account_rules(table: dict | None) -> list[dict]:
    rules = (((table or {}).get("config") or {}).get("providerConfigRules") or {}).get("providerRules") or []
    return [
        r for r in rules
        if isinstance(r, dict) and ((r.get("config") or {}).get("access") or {}).get("type") == "zhipu-account"
    ]


def _find_rule(table: dict | None, provider_id: str) -> dict | None:
    for rule in account_rules(table):
        if rule.get("providerId") == provider_id:
            return rule
    return None


def legacy_provider_id(table: dict | None, account_id: str) -> str:
    """``account:zai-individual-coding-plan`` -> ``builtin:zai-coding-plan``."""
    if not account_id.startswith("account:"):
        return account_id
    access = ((_find_rule(table, account_id) or {}).get("config") or {}).get("access") or {}
    family, mode = access.get("accountType"), access.get("mode")
    if not family or not mode:
        return account_id
    plan = "coding-plan" if mode == "individual-coding-plan" else mode
    return "builtin:%s-%s" % (family, plan)


def account_provider_id(table: dict | None, legacy_id: str) -> str:
    """``builtin:zai-coding-plan`` -> ``account:zai-individual-coding-plan``."""
    if not legacy_id.startswith("builtin:"):
        return legacy_id
    slug = legacy_id[len("builtin:"):]
    dash = slug.find("-")
    if dash <= 0:
        return legacy_id
    family, plan = slug[:dash], slug[dash + 1:]
    if plan == "coding-plan":
        plan = "individual-coding-plan"
    for rule in account_rules(table):
        access = (rule.get("config") or {}).get("access") or {}
        if access.get("accountType") == family and access.get("mode") == plan:
            return rule.get("providerId") or legacy_id
    return legacy_id


def _legacy_providers(v2_dir: Path) -> dict:
    cfg = _read_json(Path(v2_dir) / "config.json")
    providers = (cfg or {}).get("provider") if isinstance(cfg, dict) else None
    return providers if isinstance(providers, dict) else {}


def entitled_legacy_ids(v2_dir: Path) -> set[str]:
    """Plans the user holds, as legacy ``builtin:*`` ids.

    Union of coding-plan-cache.json ``available`` items and config.json enabled
    builtin providers with an apiKey; setting.json's selection record is only a
    last resort when both are empty (it is a pick, not an entitlement).
    """
    v2_dir = Path(v2_dir)
    out: set[str] = set()
    cache = _read_json(v2_dir / "coding-plan-cache.json")
    items = ((cache or {}).get("entryStatus") or {}).get("items") if isinstance(cache, dict) else None
    for pid, entry in (items or {}).items():
        if isinstance(entry, dict) and entry.get("status") == "available":
            out.add(pid)
    for pid, provider in _legacy_providers(v2_dir).items():
        if not pid.startswith("builtin:") or not isinstance(provider, dict):
            continue
        if provider.get("enabled") is True and (provider.get("options") or {}).get("apiKey"):
            out.add(pid)
    if out:
        return out
    setting = _read_json(v2_dir / "setting.json")
    selected = (setting or {}).get("modelProviderFamilySelectedKeys") if isinstance(setting, dict) else None
    for value in (selected or {}).values():
        if isinstance(value, str) and "builtin:" in value:
            candidate = value[value.index("builtin:"):]
            if candidate:
                out.add(candidate)
    return out


def build_account_payload(
    table_path: str | None, v2_dir: Path, now_ms: Callable[[], int] | None = None
) -> dict | None:
    """The ``provider/updateAccountConfig`` payload, or None if nothing to push."""
    table = read_builtin_table(table_path)
    rules = account_rules(table)
    if not table_path or not rules:
        return None
    entitled_ids = entitled_legacy_ids(v2_dir)
    providers: dict[str, dict] = {}
    states: dict[str, dict] = {}
    for rule in rules:
        pid = rule.get("providerId")
        if not pid:
            continue
        entitled = legacy_provider_id(table, pid) in entitled_ids
        providers[pid] = {
            "builtinModelIds": list((rule.get("config") or {}).get("builtinModelIds") or []),
            "access": {"type": "zhipu-account", "entitled": entitled},
        }
        states[pid] = {
            "availability": "available" if entitled else "unavailable",
            "entitled": entitled,
            "current": entitled,
        }
    stamp = (now_ms or (lambda: int(time.time() * 1000)))()
    return {
        "revision": "account:bridge:%d" % stamp,
        "basedOnZCodeBuiltinRevision": builtin_revision(table_path, table.get("revision")),
        "providers": providers,
        "states": states,
    }


def request_auth_for(table_path: str | None, v2_dir: Path, provider_id: str | None) -> dict | None:
    """``{"apiKey": ...}`` for an entitled individual coding plan, else None."""
    if not provider_id or not provider_id.startswith("account:"):
        return None
    table = read_builtin_table(table_path)
    rule = _find_rule(table, provider_id)
    if (((rule or {}).get("config") or {}).get("access") or {}).get("mode") != "individual-coding-plan":
        return None
    legacy = legacy_provider_id(table, provider_id)
    if legacy == provider_id or legacy not in entitled_legacy_ids(v2_dir):
        return None
    provider = _legacy_providers(v2_dir).get(legacy) or {}
    key = ((provider.get("options") or {}).get("apiKey") or "").strip() if isinstance(provider, dict) else ""
    return {"apiKey": key} if key else None


def runtime_headers_result(table_path: str | None, v2_dir: Path, params: Mapping[str, Any] | None) -> dict:
    params = params or {}
    selection = params.get("modelSelection") if isinstance(params.get("modelSelection"), dict) else {}
    provider_id = selection.get("providerId") or params.get("providerId")
    auth = request_auth_for(table_path, v2_dir, provider_id)
    if auth:
        return {"headersApplied": True, "requestAuth": auth}
    return {"headersApplied": False, "errorMessage": HEADERS_UNAVAILABLE}


MODEL_METHODS = ("session/create", "session/setModel")


def default_reasoning_level(env: Mapping[str, str]) -> str:
    return (env.get("ZCODE_COMMANDER_DEFAULT_REASONING") or "max").strip() or "max"


def with_reasoning_level(method: str, params: Any, default_level: str) -> Any:
    """ZCode 3.14 rejects an object ``model`` without ``options.reasoningLevel``
    for level-bearing models; the bridge's MCP schema cannot pass options, so
    derive it from ``thoughtLevel`` (else the default). Returns new params."""
    if method not in MODEL_METHODS or not isinstance(params, dict):
        return params
    model = params.get("model")
    if not isinstance(model, dict) or (model.get("options") or {}).get("reasoningLevel"):
        return params
    level = params.get("thoughtLevel") or default_level
    options = {**(model.get("options") or {}), "reasoningLevel": level}
    return {**params, "model": {**model, "options": options}}


# --- patches on ZCodeProtocolClient -----------------------------------------

_LOCK_GUARD = threading.Lock()


def _instance_push_lock(client: Any) -> threading.RLock:
    with _LOCK_GUARD:
        lock = client.__dict__.get("_commander_push_lock")
        if lock is None:
            lock = threading.RLock()
            client.__dict__["_commander_push_lock"] = lock
        return lock


def _log(client: Any, message: str) -> None:
    logger = getattr(client, "logger", None)
    if callable(logger):
        try:
            logger(message)
        except Exception:  # noqa: BLE001 - logging must never break transport
            pass


def push_account_config(client: Any, table_path: str | None, v2_dir: Path) -> bool:
    payload = build_account_payload(table_path, v2_dir)
    if payload is None:
        _log(client, "account-provider: no zhipu-account providers to push (table missing?)")
        return False
    try:
        result = client.request(UPDATE_ACCOUNT_METHOD, payload, timeout=PUSH_TIMEOUT_SECONDS) or {}
    except Exception as exc:  # noqa: BLE001 - push is best effort; logged below
        if getattr(exc, "code", None) == METHOD_NOT_FOUND:
            _log(client, "account-provider: app-server has no %s (old ZCode) - skipped" % UPDATE_ACCOUNT_METHOD)
        else:
            _log(client, "account-provider: push failed: %s" % exc)
        return False
    entitled = sum(1 for s in payload["states"].values() if s["entitled"])
    _log(
        client,
        "account-provider: pushed %s provider(s), %d entitled (%s)"
        % (result.get("providerCount", len(payload["providers"])), entitled, result.get("status", "ok")),
    )
    return True


def patch_protocol_client(
    cls: Any, env: Mapping[str, str], v2_dir: Path | None = None
) -> None:
    """Wrap ``start`` (push account snapshot once per new app-server process)
    and ``_handle_server_request`` (answer provider runtime headers)."""
    if getattr(cls, "_commander_account_patched", False):
        return
    v2 = Path(v2_dir) if v2_dir is not None else default_zcode_v2_dir()
    table_path = builtin_table_path(env)
    original_start = cls.start
    original_handle = cls._handle_server_request
    original_request = cls.request
    reasoning_default = default_reasoning_level(env)

    def start(self: Any) -> Any:
        # RLock: the push's request() re-enters start() on this thread, and
        # other threads wait here so session/create cannot overtake the push.
        with _instance_push_lock(self):
            with self._state_lock:
                before = self._proc
            outcome = original_start(self)
            with self._state_lock:
                after = self._proc
            if after is not None and after is not before and self.__dict__.get("_commander_pushed_proc") is not after:
                self.__dict__["_commander_pushed_proc"] = after
                push_account_config(self, table_path, v2)
            return outcome

    def _handle_server_request(self: Any, message: Any) -> Any:
        if isinstance(message, dict) and message.get("method") == RUNTIME_HEADERS_METHOD:
            result = runtime_headers_result(table_path, v2, message.get("params") or {})
            _log(self, "account-provider: runtime headers requested, applied=%s" % result["headersApplied"])
            self._send({"id": message.get("id"), "result": result})
            return None
        return original_handle(self, message)

    def request(self: Any, method: str, params: Any = None, timeout: Any = 30) -> Any:
        return original_request(self, method, with_reasoning_level(method, params, reasoning_default), timeout=timeout)

    cls.start = start
    cls.request = request
    cls._handle_server_request = _handle_server_request
    cls._commander_account_patched = True


# --- compact run snapshots ----------------------------------------------------
#
# Upstream server.py serializes each tool result twice: ``content[0].text`` is
# the JSON string and ``structuredContent`` is the same dict. The commander
# model sees one of them (Claude Code: the text; structuredContent goes to
# transcript metadata), so the cost is the snapshot itself. We compact the dict
# that BackendManager returns, before server.py serializes it, so both copies
# shrink together and stay identical; required runId/status/revision remain.

COMPACT_TOOLS = {
    "agent-start": "start",
    "agent-wait": "wait",
    "agent-observe": "observe",
    "agent-control": "control",
    "agent-close": "close_run",
    "agent-recover": "recover",
}
DETAIL_MAX_CHARS = 300
_ERRORISH = re.compile(r"error|warning|fail|blocked|reason(?!ing)", re.IGNORECASE)
_DROP_KEYS = {
    "createdAtMs", "startedAtMs", "finishedAtMs", "resources", "native",
    "sessionUsage", "permissionPolicy", "backend",
}
_USAGE_KEYS = ("totalTokens", "modelRequests")  # + modelErrors when non-zero (error-ish)


def compact_output_enabled(env: Mapping[str, str]) -> bool:
    return env.get("ZCODE_COMMANDER_COMPACT", "on").strip().lower() not in {"0", "off", "false", "no"}


def _is_errorish(key: Any) -> bool:
    return bool(_ERRORISH.search(str(key)))


def _empty(value: Any) -> bool:
    return value is None or (isinstance(value, (list, dict, str)) and not value)


def _errorish_items(section: Any) -> dict:
    if not isinstance(section, dict):
        return {}
    return {k: v for k, v in section.items() if _is_errorish(k) and not _empty(v) and v is not False and v != 0}


def _truncate(value: Any, limit: int = DETAIL_MAX_CHARS) -> Any:
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + "...[+%d chars]" % (len(value) - limit)
    if isinstance(value, dict):
        return {k: _truncate(v, limit) for k, v in value.items()}
    if isinstance(value, list):
        return [_truncate(v, limit) for v in value]
    return value


def _compact_model(model: Any) -> dict:
    if not isinstance(model, dict):
        return {}
    inner = model.get("model") if isinstance(model.get("model"), dict) else {}
    out = {
        "modelId": inner.get("modelId") if inner else model.get("modelId"),
        "thoughtLevel": model.get("thoughtLevel"),
        "status": model.get("status"),
    }
    if model.get("reasoningActive") is True:
        out["reasoningActive"] = True
    out.update(_errorish_items(model))
    return {k: v for k, v in out.items() if not _empty(v)}


def _compact_event(event: Any) -> Any:
    if not isinstance(event, dict):
        return _truncate(event)
    out = {k: v for k, v in event.items() if k != "atMs"}
    if "detail" in out:
        out["detail"] = _truncate(out["detail"])
    return out


def _tool_names(tools: Any) -> list:
    names = []
    for tool in tools if isinstance(tools, list) else []:
        name = tool.get("name") if isinstance(tool, dict) else tool
        if name:
            names.append(name)
    return names


def is_run_snapshot(data: Any) -> bool:
    return isinstance(data, dict) and all(k in data for k in ("runId", "status", "revision"))


def compact_snapshot(tool_name: str, data: Any) -> Any:
    """Compact one run snapshot for the commander; anything else passes through."""
    if tool_name not in COMPACT_TOOLS or not is_run_snapshot(data):
        return data
    out: dict = {}
    for key, value in data.items():
        if key in ("runId", "status", "revision", "result", "resultTruncated", "changed"):
            out[key] = value
        elif key in _DROP_KEYS:
            if key == "sessionUsage" and isinstance(value, dict) and value.get("totalTokens") is not None:
                out["sessionTokens"] = value["totalTokens"]
            elif _is_errorish(key) and not _empty(value):
                out[key] = value
        elif key == "model":
            model = _compact_model(value)
            if model:
                out[key] = model
        elif key == "usage":
            if isinstance(value, dict):
                usage = {k: value[k] for k in _USAGE_KEYS if value.get(k) is not None}
                usage.update(_errorish_items(value))
                if usage:
                    out[key] = usage
            elif not _empty(value):
                out[key] = value
        elif key == "counts":
            if isinstance(value, dict):
                counts = {k: v for k, v in value.items() if v != 0 and not _empty(v)}
                if counts:
                    out[key] = counts
            elif not _empty(value):
                out[key] = value
        elif key == "activeTools":
            names = _tool_names(value)
            if names:
                out[key] = names
        elif key == "lastCheckpoint":
            if isinstance(value, dict) and value.get("fileCount") is not None:
                out[key] = {"fileCount": value["fileCount"]}
        elif key == "resourceLease":
            if isinstance(value, dict) and (value.get("acquired") is False or value.get("blockers")):
                out[key] = {k: v for k, v in value.items() if k != "scope"}
        elif key == "subagents":
            if isinstance(value, dict):
                sub = {"running": value["running"]} if value.get("running") else {}
                sub.update(_errorish_items(value))
                if sub:
                    out[key] = sub
            elif not _empty(value):
                out[key] = value
        elif key == "context":
            if isinstance(value, dict):
                ctx = {}
                ratio = value.get("usedRatio")
                if isinstance(ratio, (int, float)) and ratio > 0:
                    ctx["usedRatio"] = ratio
                ctx.update(_errorish_items(value))
                if ctx:
                    out[key] = ctx
            elif not _empty(value):
                out[key] = value
        elif key == "events":
            if isinstance(value, list):
                out[key] = [_compact_event(e) for e in value]
            else:
                out[key] = value
        elif key == "eventsDropped":
            if value:
                out[key] = value
        elif not _empty(value):
            out[key] = value
    return out


# --- failure classification: why a run ended failed/timed_out -------------------
#
# A failed run often reports only an opaque error ("Model request failed.",
# "failed after 0 min"). The z.ai error codes say what to do (1308-1321: the GLM
# quota is used up until a server-stated reset time; 1302: too many workers;
# 1234 / 5xx: z.ai side), and when the snapshot's own error carries none of
# them, ZCode's db still has the real model error for that session. Every
# failed/timed_out snapshot from agent-start/wait/observe gets a small
# ``failure`` object so any commander can act without digging.

FAILURE_STATUSES = frozenset({"failed", "timed_out"})
FAILURE_TOOLS = frozenset({"agent-start", "agent-wait", "agent-observe"})
FAILURE_MESSAGE_MAX_CHARS = 160
QUOTA_RESET_SERVER_OFFSET_SECONDS = 8 * 3600  # z.ai reset times are UTC+8 server time
_NETWORK_RE = re.compile(r"\b1234\b|network failure|bad gateway|server error", re.IGNORECASE)
_MODEL_TIMEOUT_RE = re.compile(r"timed out", re.IGNORECASE)
_APP_SERVER_EXITED_RE = re.compile(r"app-server exited", re.IGNORECASE)
_RUN_LOST_RE = re.compile(r"session not found", re.IGNORECASE)
_REQUEST_ID_TAIL_RE = re.compile(r"\s*\[[0-9a-f]{8,}\]\s*$", re.IGNORECASE)
_RESET_AT_RE = re.compile(r"reset at (\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2}):(\d{2})", re.IGNORECASE)
FAILURE_ADVICE = {
    "quota": "GLM usage quota is used up{resets}. Tell the user now: they can reset it; "
             "a restart before then fails again.",
    "concurrency": "Too many workers at once (1302); restart this task when a slot frees.",
    "overload": "z.ai side error; restarting the task usually works.",
    "network": "z.ai side error; restarting the task usually works.",
    "model_timeout": "The model request timed out; restarting the task usually works.",
    "app_server_exited": "The ZCode app-server died; check the worktree for partial work, "
                         "then restart the task.",
    "run_lost": "The bridge no longer knows this run (bridge restart); check the worktree, "
                "then start a new run.",
    "timed_out": "The run hit its time limit; check the worktree for partial work, "
                 "then continue or restart it.",
    "other": "Check agent-observe for details.",
}


def _failure_kind(text: str) -> str | None:
    """The specific cause an error text carries, or None when it carries none."""
    if _USAGE_LIMIT_RE.search(text):
        return "quota"
    if _CONCURRENCY_RE.search(text):
        return "concurrency"
    if _OVERLOAD_RE.search(text):
        return "overload"
    if _NETWORK_RE.search(text):
        return "network"
    if _MODEL_TIMEOUT_RE.search(text):
        return "model_timeout"
    if _APP_SERVER_EXITED_RE.search(text):
        return "app_server_exited"
    if _RUN_LOST_RE.search(text):
        return "run_lost"
    return None


def _failure_message(text: str) -> str:
    """The first meaningful line, its trailing ``[<request id>]`` noise removed,
    capped at 160 chars."""
    line = next((part.strip() for part in (text or "").splitlines() if part.strip()), "")
    stripped = _REQUEST_ID_TAIL_RE.sub("", line).rstrip()
    while stripped != line:
        line, stripped = stripped, _REQUEST_ID_TAIL_RE.sub("", stripped).rstrip()
    if len(line) > FAILURE_MESSAGE_MAX_CHARS:
        line = line[:FAILURE_MESSAGE_MAX_CHARS] + "..."
    return line


def _quota_resets_at(text: str, now: float | None = None) -> str | None:
    """``reset at YYYY-MM-DD HH:MM:SS`` (z.ai server time, UTC+8) as local
    ``HH:MM``, with the date prefixed when that day is not today, local."""
    found = _RESET_AT_RE.search(text or "")
    if not found:
        return None
    try:
        epoch = calendar.timegm(tuple(int(g) for g in found.groups())) - QUOTA_RESET_SERVER_OFFSET_SECONDS
        local = time.localtime(epoch)
        today = time.localtime(time.time() if now is None else now)
        stamp = time.strftime("%H:%M", local)
    except (OverflowError, ValueError):
        return None
    if local[:3] == today[:3]:
        return stamp
    return time.strftime("%Y-%m-%d %H:%M", local)


def classify_failure(status: str, error: str | None, usage_error: str | None,
                     now: float | None = None) -> dict | None:
    """Classify why a run ended; None unless the status is failed/timed_out.

    ``error`` is the snapshot's own error text; ``usage_error`` (the newest
    ``model_usage.error_message`` of the session) is consulted only when that
    text carries no recognisable cause.
    """
    if status not in FAILURE_STATUSES:
        return None
    text = str(error or "")
    kind = _failure_kind(text)
    if kind is None:
        fallback = str(usage_error or "")
        kind = _failure_kind(fallback)
        if kind is not None:
            text = fallback
    if kind is None:
        kind = "timed_out" if status == "timed_out" else "other"
    failure = {
        "kind": kind,
        "message": _failure_message(text) or ("Run timed out." if kind == "timed_out" else "Run failed."),
        "advice": FAILURE_ADVICE[kind],
    }
    if kind == "quota":
        resets_at = _quota_resets_at(text, now)
        failure["advice"] = FAILURE_ADVICE["quota"].replace(
            "{resets}", " (resets %s)" % resets_at if resets_at else "")
        if resets_at:
            failure["resetsAt"] = resets_at
    return failure


def latest_usage_error(db_path: Path, session_id: str) -> str | None:
    """The newest non-empty ``model_usage.error_message`` for a session
    (read-only); None on any db problem, so the tool result never breaks."""
    import sqlite3
    from urllib.parse import quote

    if not session_id:
        return None
    try:
        uri = "file:" + quote(Path(db_path).resolve().as_posix(), safe="/:") + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
    except (OSError, sqlite3.Error):
        return None
    try:
        row = conn.execute(
            "SELECT error_message FROM model_usage WHERE session_id = ?"
            " AND COALESCE(error_message, '') != ''"
            " ORDER BY started_at DESC LIMIT 1", (session_id,),
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    return str(row[0]) if row else None


def annotate_failure(tool_name: str, result: Any, env: Mapping[str, str], *,
                     db_path: Path | None = None, now: float | None = None) -> Any:
    """Add ``failure`` to a failed/timed_out run snapshot of agent-start/wait/observe.

    The db lookup runs only when the snapshot's own error carries no recognisable
    cause. Best effort: on any problem the result comes back unchanged.
    """
    try:
        if tool_name not in FAILURE_TOOLS or not is_run_snapshot(result) \
                or result.get("status") not in FAILURE_STATUSES:
            return result
        error = result.get("error")
        usage_error = None
        if _failure_kind(str(error or "")) is None and result.get("threadId"):
            usage_error = latest_usage_error(
                db_path if db_path is not None else zcode_db_path(env), str(result["threadId"]))
        failure = classify_failure(str(result["status"]), str(error) if error else None, usage_error, now)
        if failure is not None:
            result["failure"] = failure
    except Exception:  # noqa: BLE001 - the snapshot must survive this annotation
        pass
    return result


def patch_backend_manager(cls: Any) -> None:
    """Wrap the BackendManager methods server.py calls per tool, so the dict
    it serializes (text and structuredContent alike) is already compact."""
    if getattr(cls, "_commander_compact_patched", False):
        return

    def compacting(tool_name: str, original: Callable[..., Any]) -> Callable[..., Any]:
        def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
            result = original(self, *args, **kwargs)
            try:
                if tool_name != "agent-close":
                    note_snapshot(result, os.environ)
            except Exception:  # noqa: BLE001 - bookkeeping must never lose a result
                pass
            try:
                result = annotate_failure(tool_name, result, os.environ)
            except Exception:  # noqa: BLE001 - annotation must never lose a result
                pass
            try:
                return compact_snapshot(tool_name, result)
            except Exception:  # noqa: BLE001 - compaction must never lose a result
                return result

        wrapper.__name__ = original.__name__
        wrapper.__wrapped__ = original  # type: ignore[attr-defined]
        return wrapper

    for tool_name, method_name in COMPACT_TOOLS.items():
        original = getattr(cls, method_name, None)
        if callable(original):
            setattr(cls, method_name, compacting(tool_name, original))
    cls._commander_compact_patched = True


# --- run hooks: time box and gate records --------------------------------------
#
# State lives in plain JSON files, one per thread (or run, until its thread id
# is known), so ``zcrew gate`` (a separate process) can read what the bridge saw.

TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled", "timed_out", "closed"})
RUN_HOOKS_DEFAULTS = {"wrapUpSeconds": 1200, "gateMode": "warn", "contractLint": "block"}
GATE_MODES = ("off", "warn")
# contract v2 lint at agent-start: off, warn (hint only) or block (the run is refused)
LINT_MODES = ("off", "warn", "block")
SETTING_CHOICES = {"gateMode": GATE_MODES, "contractLint": LINT_MODES}
WRAP_UP_MARK = "[zcrew:wrap-up]"
WRAP_UP_MIN_SECONDS = 60
TIMEBOX_UNITS = {"s": 1, "m": 60, "h": 3600}
WRAP_UP_GRACE_SECONDS = 120  # the report needs time before the hard timeout
WRAP_UP_POLL_SECONDS = 10.0
BRIDGE_TIMEOUT_ENVS = ("AGENT_MCP_TIMEOUT", "ZCODE_MCP_TIMEOUT")
BRIDGE_TIMEOUT_DEFAULT = 900
# Longer names first: the regex alternation takes the first that matches.
SECTION_NAMES = ("OBJECTIVE", "CONTEXT", "PROMISES", "PROMISE", "CHANGE TYPE", "TYPE", "SCOPE", "DO NOT",
                 "ACCEPTANCE CRITERIA", "VERIFY", "REPORT")
SECTION_ALIASES = {"PROMISES": "PROMISE", "CHANGE TYPE": "TYPE"}
REQUIRED_SECTIONS = ("OBJECTIVE", "SCOPE", "DO NOT", "ACCEPTANCE CRITERIA", "VERIFY")
# Contract v2 (RULES.md: close from what was promised): every contract names its promise
# and change type, and every acceptance criterion names its proof.
REQUIRED_SECTIONS_V2 = ("OBJECTIVE", "PROMISE", "TYPE", "SCOPE", "DO NOT", "ACCEPTANCE CRITERIA", "VERIFY")
CHANGE_TYPES = ("feature", "bug", "refactor", "perf", "storage", "docs", "config", "test", "chore")
# evidence each change type must name somewhere in its acceptance criteria (RULES.md DoD 2)
TYPE_EVIDENCE = {
    "bug": (re.compile(r"repro|reproduc|fails? before|before (the )?fix|failing test", re.IGNORECASE),
            "a bug fix needs a repro: a check that fails before the fix and passes after"),
    "feature": (re.compile(r"unchanged|still|must not change|does not change|regression|existing", re.IGNORECASE),
                "a feature needs the behaviour shown plus what must not change, unchanged"),
    "refactor": (re.compile(r"pin|identical|unchanged|same output|byte-for-byte", re.IGNORECASE),
                 "a refactor needs the output pinned before and proven identical after"),
    "perf": (re.compile(r"before.*after|baseline|runs?\b.*range|p\d\d", re.IGNORECASE),
             "a perf change needs before/after numbers with run count and range"),
    "storage": (re.compile(r"read[- ]?back|reads? (it |the value )?back|round[- ]?trip", re.IGNORECASE),
                "a storage change needs the value read back"),
}
MAX_CORRECTIONS_PER_THREAD = 2  # COMMANDER.md: past 2 correction rounds, start a new thread
PROMPT_MAX_CHARS = 64_000  # one stored prompt; longer ones are cut and marked truncated
# a heading on its own line, or ``NAME: text`` with the first item inline; a note in
# parentheses after the name ("SCOPE (may change)") is allowed and dropped
_SECTION_RE = re.compile(
    r"^\s*(?:#{1,6}\s*)?\**(%s)\**(?:\s*\([^)\n]*\))?\**\s*(?::\s*\**\s*(.*?))?\s*$" % "|".join(SECTION_NAMES))
# a line that starts like a heading but is not one: reported when its section ends up missing
_NEAR_MISS_RE = re.compile(r"^\s*(?:#{1,6}\s*)?\**(%s)\b" % "|".join(SECTION_NAMES))
_BULLET_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*\S)\s*$")
_BACKTICK_RE = re.compile(r"`([^`\n]+)`")
# Case-sensitive on purpose: prose such as "timebox: 5" must not set a time box. The unit may be
# lower or upper case; no unit means minutes.
_TIMEBOX_RE = re.compile(
    r"(?<![\w-])TIMEBOX\s*:\s*(\d+)\s*(?i:(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h))?(?!\w)")
_TIMEBOX_WORD_RE = re.compile(r"\bTIMEBOX\b", re.IGNORECASE)
WRAP_UP_PROMPT = (
    WRAP_UP_MARK + " Time is almost up. Stop experimenting now and write your REPORT: what you changed, "
    "what you measured or verified (real command results), what is unfinished, and what you recommend "
    "next. Do not start new work."
)
TIMEBOX_NOTICE = (
    "\n\n[zcrew] Time box: about %d minutes (wrap-up near %s local time). Run the VERIFY commands "
    "before then. If this task is open-ended (tuning, measuring, investigating), try at most 3 "
    "approaches, then stop and write the REPORT with your numbers. "
    "If you are told to wrap up, stop and report immediately."
)


def run_hooks_enabled(env: Mapping[str, str]) -> bool:
    return env.get("ZCODE_COMMANDER_RUN_HOOKS", "on").strip().lower() not in {"0", "off", "false", "no"}


def state_dir(env: Mapping[str, str]) -> Path:
    explicit = (env.get("ZCODE_COMMANDER_STATE") or "").strip()
    base = Path(explicit) if explicit else Path.home() / ".zcode-commander"
    return base / "gate"


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def effective_setting(cwd: str | None, key: str, env: Mapping[str, str]) -> Any:
    """Project ``.claude/zcode-commander.json`` over user ``~/.zcode-commander/config.json``
    over the default; a wrong type falls back to the default."""
    default = RUN_HOOKS_DEFAULTS[key]
    home = Path(env.get("USERPROFILE") or env.get("HOME") or Path.home())
    paths = [Path(cwd) / ".claude" / "zcode-commander.json"] if cwd else []
    paths.append(home / ".zcode-commander" / "config.json")
    for path in paths:
        value = (_read_json(path) or {}).get(key)
        if isinstance(default, int) and isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
        if isinstance(default, str) and value in SETTING_CHOICES.get(key, ()):
            return value
    return default


def _timebox_values(prompt: str) -> list[int]:
    """Every ``TIMEBOX: 40m`` in the prompt, in seconds, in order of appearance."""
    return [int(m.group(1)) * TIMEBOX_UNITS[(m.group(2) or "m")[0].lower()]
            for m in _TIMEBOX_RE.finditer(prompt or "")]


def parse_timebox(prompt: str) -> int | None:
    """Seconds from the first ``TIMEBOX: 40m`` anywhere in the prompt, else None."""
    values = _timebox_values(prompt)
    return values[0] if values else None


EXECUTABLE_SUFFIXES = (".sh", ".cmd", ".bat", ".ps1", ".exe")
POSIX_ONLY_WORDS = frozenset(
    {"rm", "cp", "mv", "test", "[", "touch", "export", "sed", "head", "tail",
     "grep", "cat", "ls", "mkdir", "which", "sh", "bash"}
)
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def is_verify_command(item: str) -> bool:
    """True when a backticked VERIFY item is a command to run, not a file name.

    Contracts name files in VERIFY prose ("delete `.next` first"), and those must
    never be executed. Only a single token can be a file name: anything with
    whitespace is a command line, and a bare word (``pytest``, ``make``) is a
    command. A lone token is a path when it starts with a dot (but not ``./x``
    or ``.\\x``), or contains ``.`` / ``/`` / ``\\`` without an executable suffix
    (``src/app/page.tsx``, ``package-lock.json``).
    """
    token = (item or "").strip()
    if not token:
        return False
    if any(ch.isspace() for ch in token):
        return True
    if token.startswith(("./", ".\\")):
        return True
    if token.startswith("."):
        return False
    if ("." in token or "/" in token or "\\" in token) and not token.lower().endswith(EXECUTABLE_SUFFIXES):
        return False
    return True


def needs_posix_shell(command: str) -> bool:
    """True when cmd.exe cannot run this command (POSIX-only syntax).

    Any segment (split on ``&&``, ``||``, ``;`` and ``|``) that starts with an
    env assignment (``PORT=4541 npm test``) or a POSIX-only word (``rm``,
    ``test``, ``export``, ...) needs a POSIX shell, as does ``$(...)`` command
    substitution. Commands cmd.exe already runs (``npm ...``, ``git ...``,
    ``node -e "..."``, ``cd x && npm run y``) stay False.
    """
    text = command or ""
    if "$(" in text:
        return True
    for segment in re.split(r"\|\||&&|;|\|", text):
        words = segment.split()
        if words and (words[0] in POSIX_ONLY_WORDS or _ENV_ASSIGN_RE.match(words[0])):
            return True
    return False


def verify_skipped_note(items: list[str]) -> str:
    return "VERIFY items not run (they look like file names, not commands): %s" % ", ".join(items)


def parse_contract(prompt: str) -> dict:
    """Split a worker contract into its sections.

    Returns ``sections`` (name -> bullet list; free text counts as one item),
    ``missing`` (required sections absent or empty), ``near_misses`` (for a missing
    section, the first line that looked like its heading), ``scope`` / ``do_not``
    (backticked path patterns) and ``verify`` (backticked commands; items that
    look like file names are moved to ``verify_skipped`` so they are never run).
    Items without backticks stay in ``sections`` for the reviewer's judgment.
    """
    sections: dict[str, list[str]] = {}
    near: dict[str, str] = {}
    current: str | None = None
    for line in (prompt or "").splitlines():
        head = _SECTION_RE.match(line)
        if not head:
            miss = _NEAR_MISS_RE.match(line)
            if miss:
                near.setdefault(SECTION_ALIASES.get(miss.group(1), miss.group(1)), line.strip())
        if head:
            current = SECTION_ALIASES.get(head.group(1), head.group(1))
            sections.setdefault(current, [])
            if head.group(2):
                sections[current].append(head.group(2))
            continue
        if current is None or not line.strip():
            continue
        bullet = _BULLET_RE.match(line)
        sections[current].append(bullet.group(1) if bullet else line.strip())
    def ticked(name: str) -> list[str]:
        return [t.strip() for item in sections.get(name, []) for t in _BACKTICK_RE.findall(item) if t.strip()]

    def pathlike(tokens: list[str]) -> list[str]:
        return [t for t in tokens if re.search(r"[/\\*.]", t) and " " not in t]

    missing = [n for n in REQUIRED_SECTIONS if not sections.get(n)]
    verify_items = ticked("VERIFY")
    return {
        "sections": sections,
        "missing": missing,
        "near_misses": {n: near[n] for n in missing if n in near},
        "scope": pathlike(ticked("SCOPE")),
        "do_not": pathlike(ticked("DO NOT")),
        "verify": [c for c in verify_items if is_verify_command(c)],
        "verify_skipped": [c for c in verify_items if not is_verify_command(c)],
        "version": 2 if sections.get("PROMISE") else 1,
        "promise": list(sections.get("PROMISE") or []),
        "type": change_type(sections.get("TYPE") or []),
        "acceptance": parse_acceptance(sections.get("ACCEPTANCE CRITERIA") or []),
    }


# --- contract v2: acceptance criteria with proof, and the lint ---------------------
#
# An acceptance criterion names how it is proven after ``proof:``:
#   1. B cannot rename A's file - proof: test ws_rename_denied
#   2. The app restarts and the file is still there - proof: `python -m unittest -k restart`
#   3. No test removed or skipped - proof: gate tests
#   4. The dashboard shows the new total - proof: read back on /api/sessions
# ``test NAME`` is a test that must exist in the code and pass in VERIFY's output, a
# `backticked` command is run by zcrew gate, ``gate CHECK`` takes that gate check's
# result, and anything else is evidence the reviewer judges.

_PROOF_SPLIT_RE = re.compile(r"\s*(?:[-\u2013\u2014|]|->|\u2192)?\s*\bproof\s*:\s*", re.IGNORECASE)
# One proof token at a time, left to right: ``test `NAME` ``, `` `test NAME` ``, any other
# `` `command` ``, or a bare ``test NAME`` whose NAME looks like a test id
# (``ws_rename_denied``, ``Suite.test_x``, ``tests/x.py::test_y``, ``RenameDenied``), so
# prose such as "the test passes" names no test.
_PROOF_TOKEN_RE = re.compile(
    r"(?i:(?<![\w-])test)\s+`(?P<t1>[^`\n]+)`"
    r"|`\s*(?i:test)\s+(?P<t2>[^`\n]+)`"
    r"|`(?P<cmd>[^`\n]+)`"
    r"|(?i:(?<![\w-])test)\s+(?P<t3>[A-Za-z_][\w.:/\[\]-]*)")
_TEST_ID_RE = re.compile(r"[_.:/\d]|[a-z][A-Z]")


def is_proof_command(item: str) -> bool:
    """A backticked span in a proof that zcrew gate runs: a command line (``npm test``,
    ``./check.sh``), never one bare word. In VERIFY a bare word is a command (``pytest``),
    but a proof is prose, and `` `true` `` or `` `total` `` there is a value, not a program."""
    token = (item or "").strip()
    return is_verify_command(token) and (any(ch.isspace() for ch in token) or token.startswith(("./", ".\\")))


def proof_items(proof: str) -> tuple[list[str], list[str]]:
    """(test names, commands to run) named in one proof."""
    tests: list[str] = []
    commands: list[str] = []
    for m in _PROOF_TOKEN_RE.finditer(proof or ""):
        name = (m.group("t1") or m.group("t2") or "").strip()
        bare = (m.group("t3") or "").rstrip(".,;")
        if name:
            tests.append(name)
        elif bare and _TEST_ID_RE.search(bare):
            tests.append(bare)
        elif m.group("cmd") and is_proof_command(m.group("cmd").strip()):
            commands.append(m.group("cmd").strip())
    return list(dict.fromkeys(tests)), list(dict.fromkeys(commands))
_PROOF_GATE_RE = re.compile(r"(?<![\w-])gate\s+(scope|do-not|tests|verify|history)\b", re.IGNORECASE)
_PROMISE_NONE_RE = re.compile(r"^none\b\s*(?:[-:\u2013\u2014(]\s*)?(.*)$", re.IGNORECASE)


def change_type(items: list[str]) -> str | None:
    """The contract's TYPE as one lower-case word, or None when absent."""
    text = " ".join(items).strip().strip("`*").lower()
    word = re.split(r"[\s,;(]", text, maxsplit=1)[0] if text else ""
    return word or None


def parse_acceptance(items: list[str]) -> list[dict]:
    """Each acceptance criterion with its proof split out.

    ``n`` is its 1-based position, ``proof`` the text after ``proof:`` ("" when
    none), ``tests`` the named tests, ``commands`` the backticked commands to run,
    ``gate`` the gate checks it leans on. A criterion with a proof but none of those
    is ``judgment`` evidence."""
    out: list[dict] = []
    for n, item in enumerate(items, 1):
        parts = _PROOF_SPLIT_RE.split(item, maxsplit=1)
        text = parts[0].strip()
        proof = parts[1].strip() if len(parts) > 1 else ""
        tests, commands = proof_items(proof)
        gates = sorted({m.group(1).lower() for m in _PROOF_GATE_RE.finditer(proof)})
        kind = "none" if not proof else ("machine" if tests or commands or gates else "judgment")
        out.append({"n": n, "text": text, "proof": proof, "tests": tests, "commands": commands,
                    "gate": gates, "kind": kind})
    return out


def is_correction(prompt: str) -> bool:
    """A correction round on an existing thread ("REVIEW RESULT: FAIL ...")."""
    return bool(re.match(r"\s*REVIEW RESULT\b", prompt or "", re.IGNORECASE))


def lint_contract(prompt: str, *, corrections_so_far: int | None = None,
                  max_corrections: int = MAX_CORRECTIONS_PER_THREAD, follow_up: bool = False) -> dict:
    """Contract v2 check before a worker gets the contract (``zcrew lint``, agent-start).

    Returns ``ok``, ``errors`` (the contract is not sent while any stand),
    ``warnings``, ``kind`` (``contract`` or ``correction``) and the parsed
    ``contract``. A correction only checks the round budget: past
    ``max_corrections`` the thread must be replaced by a new one with a full contract.
    """
    errors: list[str] = []
    warnings: list[str] = []
    if follow_up or is_correction(prompt):
        if corrections_so_far is not None and corrections_so_far >= max_corrections:
            errors.append(
                "this would be correction %d on one thread; after %d, start a new thread with a full "
                "contract that includes what you learned" % (corrections_so_far + 1, max_corrections))
        return {"ok": not errors, "errors": errors, "warnings": warnings, "kind": "correction", "contract": None}
    contract = parse_contract(prompt)
    sections = contract["sections"]
    for name in REQUIRED_SECTIONS_V2:
        if not sections.get(name):
            hint = contract["near_misses"].get(name)
            errors.append("missing %s%s" % (name, ' (heading not recognised: "%s")' % hint if hint else ""))
    promise = contract["promise"]
    if promise:
        none = _PROMISE_NONE_RE.match(" ".join(promise).strip())
        if none and len(none.group(1).strip()) < 3:
            errors.append("PROMISE is none without a reason: write \"none - <why this task serves no promise>\"")
    kind = contract["type"]
    if sections.get("TYPE") and kind not in CHANGE_TYPES:
        errors.append("TYPE %r is not one of: %s" % (kind, ", ".join(CHANGE_TYPES)))
    criteria = contract["acceptance"]
    for ac in criteria:
        if ac["kind"] == "none":
            errors.append("acceptance criterion %d has no proof: end it with \"- proof: test <name>\", "
                          "a `command`, \"gate <check>\" or the value to read back" % ac["n"])
        single = [t.strip() for t in _BACKTICK_RE.findall(ac["proof"])
                  if t.strip() and not any(ch.isspace() for ch in t.strip()) and is_verify_command(t.strip())
                  and not re.match(r"(?i)^test\b", t.strip()) and t.strip() not in ac["tests"]]
        if single:
            warnings.append("acceptance criterion %d: `%s` is one word, so it is read as a value, not run; write the "
                            "whole command (`npm test -- x`) or \"test NAME\"" % (ac["n"], single[0]))
        if ac["kind"] == "judgment":
            warnings.append("acceptance criterion %d is proven by judgment only (%s); the reviewer decides it"
                            % (ac["n"], ac["proof"][:60]))
    if kind in TYPE_EVIDENCE and criteria:
        pattern, need = TYPE_EVIDENCE[kind]
        if not any(pattern.search(ac["text"] + " " + ac["proof"]) for ac in criteria):
            errors.append("TYPE %s: %s (no acceptance criterion says so)" % (kind, need))
    if sections.get("SCOPE") and not contract["scope"]:
        errors.append("SCOPE has no `backticked` path, so zcrew gate cannot check it")
    if sections.get("VERIFY") and not contract["verify"]:
        errors.append("VERIFY has no `backticked` command, so zcrew gate cannot run it")
    if contract["verify_skipped"]:
        warnings.append(verify_skipped_note(contract["verify_skipped"]))
    return {"ok": not errors, "errors": errors, "warnings": warnings, "kind": "contract", "contract": contract}


def lint_summary(report: Mapping[str, Any]) -> str:
    """One paragraph for the commander: why the contract was not sent."""
    return "contract v2 check failed (zcrew lint): " + "; ".join(report.get("errors") or [])


def prompt_entry(round_number: int, run_id: Any, text: str, now_ms: int) -> dict:
    """One stored prompt for the contract viewer: the commander's text as sent, cut at
    PROMPT_MAX_CHARS."""
    body = text or ""
    entry = {"round": round_number, "runId": run_id, "at": now_ms,
             "kind": "correction" if round_number > 1 else "contract",
             "text": body[:PROMPT_MAX_CHARS]}
    if len(body) > PROMPT_MAX_CHARS:
        entry["truncated"] = True
    return entry


def _git(cwd: str, *args: str) -> str | None:
    # stdin=DEVNULL: on Windows a child that inherits the bridge's stdin pipe cannot
    # start while the serve loop is blocked reading it, so agent-start hung until
    # the commander's next MCP message arrived.
    try:
        done = subprocess.run(
            ["git", "-C", cwd, *args], stdin=subprocess.DEVNULL, capture_output=True,
            text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def git_snapshot(cwd: str | None) -> dict:
    """Base commit and the files already dirty before the worker starts."""
    if not cwd:
        return {"base": None, "dirty": []}
    head = _git(cwd, "rev-parse", "HEAD")
    status = _git(cwd, "status", "--porcelain", "-uall")
    dirty = []
    for line in (status or "").splitlines():
        path = line[3:].strip().strip('"')
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        if path:
            dirty.append(path)
    return {"base": head.strip() if head else None, "dirty": dirty}


def record_files(env: Mapping[str, str]) -> list[Path]:
    folder = state_dir(env)
    try:
        return sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return []


def find_record(env: Mapping[str, str], *, thread_id: str | None = None,
                run_id: str | None = None) -> tuple[Path, dict] | None:
    for path in record_files(env):
        data = _read_json(path)
        if not data:
            continue
        if thread_id and data.get("threadId") == thread_id:
            return path, data
        if run_id and run_id in (data.get("runIds") or []):
            return path, data
    return None


# Several processes write one record: the bridge, the mod's gate, the commander's
# gate, zcrew cx / ag. A write holds the lock for milliseconds, never during a VERIFY.
# It is an OS file lock, so it goes away with a writer that dies and is never taken over.
RECORD_LOCK_WAIT_SECONDS = 5.0
_RECORD_POLL_SECONDS = 0.01


def _try_lock(fd: int) -> bool:
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, PermissionError):
        return False
    return True


@contextlib.contextmanager
def record_lock(path: Path) -> Iterator[None]:
    """Hold the lock of the record folder; OSError when another writer keeps it too long.
    The empty ``records.lock`` stays: deleting it would let two writers lock two files."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path.parent / "records.lock", os.O_CREAT | os.O_RDWR)
    try:
        deadline = time.monotonic() + RECORD_LOCK_WAIT_SECONDS
        while not _try_lock(fd):
            if time.monotonic() >= deadline:
                raise OSError("the gate record %s is locked by another writer" % path.name)
            time.sleep(_RECORD_POLL_SECONDS)
        yield
    finally:
        os.close(fd)  # releases the lock


def _retry_busy(action: Callable[[], Any]) -> Any:
    """On Windows a file someone reads or scans right now refuses a replace: try again for a while."""
    deadline = time.monotonic() + RECORD_LOCK_WAIT_SECONDS / 2
    while True:
        try:
            return action()
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(_RECORD_POLL_SECONDS)


def _write_record(path: Path, data: dict) -> None:
    tmp = path.with_name("%s.%s.tmp" % (path.stem, os.urandom(6).hex()))
    try:
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        _retry_busy(lambda: os.replace(tmp, path))
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()


def save_record(path: Path, data: dict) -> None:
    """Write a whole record: for a new one. An existing one is changed with update_record."""
    with record_lock(path):
        _write_record(path, data)


def update_record(path: Path, change: Callable[[dict], Any]) -> dict | None:
    """Apply ``change`` to the record as it is on disk now, under the lock, and return it.
    ``change`` returning False calls the write off (then None is returned)."""
    with record_lock(path):
        data = json.loads(_retry_busy(lambda: path.read_text(encoding="utf-8-sig")))
        if change(data) is False:
            return None
        _write_record(path, data)
        return data


def save_run_record(path: Path, data: dict) -> None:
    """For the worker adapters (zcrew cx / ag), which keep a record in memory while a worker
    runs: write it, but leave what the gate owns (verdicts, lastGate) as it is on disk."""
    with record_lock(path):
        disk = _retry_busy(lambda: json.loads(path.read_text(encoding="utf-8-sig"))) if path.exists() else {}
        for key in ("verdicts", "lastGate"):
            if key in disk:
                data[key] = disk[key]
        _write_record(path, data)


def current_verdict(data: Mapping[str, Any]) -> str | None:
    """The verdict of the record's last round, or None while that round waits for one.

    Every round of a thread shares one record: the ``reject`` that led to a correction
    says nothing about the correction. An entry without a ``round`` counts as current.
    """
    last_round = max(0, int(data.get("rounds") or 1) - 1)
    for entry in reversed(data.get("verdicts") or []):
        if isinstance(entry, dict) and entry.get("verdict") and entry.get("round", last_round) == last_round:
            return str(entry["verdict"])
    return None


def record_closed(path: Path, rounds: Any) -> bool:
    """agent-close on a round nobody decided: it was dropped, not accepted. ``rounds`` is the
    record's round count from before the close; a round started since is left alone."""
    def change(data: dict) -> bool | None:
        if data.get("rounds") != rounds or current_verdict(data) is not None:
            return False
        data.setdefault("verdicts", []).append({
            "at": int(time.time() * 1000), "round": max(0, int(rounds or 1) - 1),
            "verdict": "closed", "mechanical": None, "note": "closed without a verdict",
        })
        return None

    return update_record(path, change) is not None


def note_snapshot(result: Any, env: Mapping[str, str]) -> None:
    """Remember a run's thread id as soon as any snapshot shows it."""
    if not is_run_snapshot(result) or not result.get("threadId"):
        return
    found = find_record(env, run_id=result["runId"])
    if found and found[1].get("threadId") != result["threadId"]:
        update_record(found[0], lambda data: data.update(threadId=result["threadId"]))


def record_start(args: Mapping[str, Any], result: Any, env: Mapping[str, str], warnings: list[str],
                 timebox: Timebox | None = None, sent_prompt: str | None = None) -> None:
    """Write or extend the thread's gate record. ``sent_prompt`` is the commander's text
    as it wrote it (before the time-box sentence); every round's text is kept in
    ``prompts`` for ``zcrew contract`` and the mod's contract viewer."""
    if not is_run_snapshot(result):
        return
    run_id, thread_id = result["runId"], args.get("threadId")
    text = sent_prompt if sent_prompt is not None else str(args.get("prompt") or "")
    if thread_id:  # a correction: same record, next round; unknown threads predate gate records
        existing = find_record(env, thread_id=thread_id)
        if existing:
            def next_round(data: dict) -> None:
                data["rounds"] = int(data.get("rounds", 1)) + 1
                data.setdefault("runIds", []).append(run_id)
                data["roundStartedAt"] = int(time.time() * 1000)
                data.setdefault("prompts", []).append(
                    prompt_entry(data["rounds"], run_id, text, data["roundStartedAt"]))
                if timebox:
                    data["timebox"] = {"seconds": timebox.seconds, "source": timebox.source}

            update_record(existing[0], next_round)
        return
    cwd = args.get("cwd")
    contract = parse_contract(str(args.get("prompt") or ""))
    snap = git_snapshot(cwd)
    now = int(time.time() * 1000)
    save_record(state_dir(env) / ("%s.json" % run_id), {
        "runIds": [run_id], "threadId": result.get("threadId"), "cwd": cwd,
        "startedAt": now, "roundStartedAt": now, "rounds": 1, "base": snap["base"], "dirty": snap["dirty"],
        "contract": contract, "verdicts": [], "mode": "warn",
        "timebox": {"seconds": timebox.seconds, "source": timebox.source} if timebox else None,
        "prompts": [prompt_entry(1, run_id, text, now)],
    })
    if contract["missing"]:
        text = "contract is missing: %s (zcrew gate cannot check what it cannot read)" % ", ".join(contract["missing"])
        for name, line in contract["near_misses"].items():
            shown = line if len(line) <= 60 else line[:59] + "..."
            text += '; heading not recognised: "%s" - write "%s:" or "%s (note):"' % (shown, name, name)
        warnings.append(text)
    if contract["verify_skipped"]:
        warnings.append(verify_skipped_note(contract["verify_skipped"]))


class Timebox(NamedTuple):
    """The wrap-up time box a run gets: seconds (None = no time box), where it came from, and warnings."""
    seconds: int | None
    source: str  # "contract" (TIMEBOX: in the prompt) | "config" (wrapUpSeconds) | "off"
    warnings: list[str]


def _minutes(seconds: int) -> str:
    return "%gm" % (seconds / 60)


def resolve_timebox(args: Mapping[str, Any], env: Mapping[str, str]) -> Timebox:
    timeout = args.get("timeout")
    if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
        timeout = next((int(env[k]) for k in BRIDGE_TIMEOUT_ENVS if str(env.get(k, "")).isdigit()),
                       BRIDGE_TIMEOUT_DEFAULT)
    prompt = str(args.get("prompt") or "")
    values = _timebox_values(prompt)
    warnings: list[str] = []
    if len(set(values)) > 1:
        warnings.append("several TIMEBOX values; using the first (%s)" % _minutes(values[0]))
    if values and values[0]:
        wanted, source = values[0], "contract"
    else:
        wanted, source = int(effective_setting(args.get("cwd"), "wrapUpSeconds", env)), "config"
        if not values and _TIMEBOX_WORD_RE.search(prompt):
            warnings.append("TIMEBOX found but not understood (write e.g. TIMEBOX: 60m); using wrapUpSeconds=%d"
                            % wanted)
    delay = min(wanted, timeout - WRAP_UP_GRACE_SECONDS)
    if wanted and delay >= WRAP_UP_MIN_SECONDS:
        if source == "contract" and delay < wanted:
            warnings.append("TIMEBOX %s is longer than the run timeout %s; wrap-up at %s instead (raise timeout)"
                            % (_minutes(wanted), _minutes(timeout), _minutes(delay)))
        return Timebox(delay, source, warnings)
    if source == "contract":
        warnings.append("TIMEBOX too short for this run's timeout; no time box applied")
    return Timebox(None, "off", warnings)


def wrap_up_delay(args: Mapping[str, Any], env: Mapping[str, str]) -> int | None:
    """Seconds into the run when the wrap-up interrupt fires, or None for no time box."""
    return resolve_timebox(args, env).seconds


def timebox_notice(delay: int, now: float | None = None) -> str:
    wrap_up_at = time.localtime((time.time() if now is None else now) + delay)
    return TIMEBOX_NOTICE % (max(1, delay // 60), time.strftime("%H:%M", wrap_up_at))


def watch_for_wrap_up(
    manager: Any, run_id: str, delay: int, *,
    sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
    log: Callable[[str], None] | None = None,
) -> bool:
    """Interrupt the run once, ``delay`` seconds after it starts running. True when sent."""
    running_since: float | None = None
    give_up = clock() + 86400  # never poll forever for a run that stays in a non-terminal state
    while clock() < give_up:
        try:
            snap = manager.wait(run_id, after_revision=10**9, timeout_ms=0, result_chars=0)
        except Exception:  # noqa: BLE001 - a gone run ends the watch
            return False
        status = snap.get("status") if isinstance(snap, dict) else None
        if status in TERMINAL_STATUSES or (status in ("idle", "paused") and running_since is not None):
            return False  # finished, or the turn being timed has ended
        if status == "running" and running_since is None:
            running_since = clock()
        if running_since is not None and clock() - running_since >= delay:
            try:
                manager.control(run_id, "interrupt", prompt=WRAP_UP_PROMPT, if_status="running")
            except Exception as exc:  # noqa: BLE001 - the hard timeout stays as the safety net
                if log:
                    log("run-hooks: wrap-up interrupt failed for %s: %s" % (run_id, exc))
                return False
            return True
        sleep(WRAP_UP_POLL_SECONDS)
    return False


class ContractRefused(RuntimeError):
    """agent-start refused by the contract lint; carries the upstream error's fields
    (``message``, ``code``, ``data``) so the bridge reports it as a tool error."""

    def __init__(self, message: str, data: dict | None = None) -> None:
        super().__init__(message)
        self.message, self.code, self.data = message, "contract_lint", data or {}


def refusal_error(message: str, data: dict) -> Exception:
    """The upstream ControlPlaneError when the bridge is loaded (shown to the commander as
    ``[agent-error:contract_lint] ...``), else ContractRefused."""
    try:
        import control_plane  # type: ignore[import-not-found]

        return control_plane.ControlPlaneError(message, code="contract_lint", data=data)
    except Exception:  # noqa: BLE001
        return ContractRefused(message, data)


def corrections_on(env: Mapping[str, str], thread_id: Any) -> int | None:
    """Correction rounds already sent on a thread, from its gate record (None: unknown thread)."""
    found = find_record(env, thread_id=str(thread_id)) if thread_id else None
    return max(0, int(found[1].get("rounds", 1)) - 1) if found else None


def check_start(args: Mapping[str, Any], env: Mapping[str, str], mode: str) -> dict | None:
    """The contract lint for one agent-start: None when off or the prompt is not text,
    else the lint report. A new thread's prompt gets the full v2 check; a message on
    an existing thread only the correction budget."""
    prompt = args.get("prompt")
    if mode == "off" or not isinstance(prompt, str):
        return None
    if args.get("threadId"):
        # every message on a thread is a round (the gate record counts them all), so the
        # limit applies to all of them, "REVIEW RESULT" or not
        return lint_contract(prompt, corrections_so_far=corrections_on(env, args.get("threadId")), follow_up=True)
    return lint_contract(prompt)


def patch_run_hooks(cls: Any, env: Mapping[str, str]) -> None:
    """Wrap BackendManager.start / close_run (see the module docstring). Idempotent;
    every hook is best effort and never changes what the run itself does, apart
    from the time-box sentence appended to the prompt."""
    if getattr(cls, "_commander_run_hooks_patched", False):
        return
    original_start, original_close = getattr(cls, "start", None), getattr(cls, "close_run", None)
    if not (callable(original_start) and callable(original_close)):
        return

    def start(self: Any, args: Any) -> Any:
        args = dict(args or {})
        cwd = args.get("cwd")
        mode = effective_setting(cwd, "gateMode", env)
        lint_mode = effective_setting(cwd, "contractLint", env)
        sent = args.get("prompt") if isinstance(args.get("prompt"), str) else None
        lint: dict | None = None
        try:
            lint = check_start(args, env, lint_mode)
        except Exception:  # noqa: BLE001 - a broken lint never blocks work
            lint = None
        if lint is not None and not lint["ok"] and lint_mode == "block":
            raise refusal_error(
                lint_summary(lint) + ". Fix the contract and start again (check it first with: zcrew lint FILE); "
                "contractLint \"warn\" in .claude/zcode-commander.json only reports.",
                {"errors": lint["errors"], "warnings": lint["warnings"]})
        timebox: Timebox | None = None
        delay = None
        try:
            if isinstance(args.get("prompt"), str):
                timebox = resolve_timebox(args, env)
                delay = timebox.seconds
                if delay and not args.get("threadId"):
                    args["prompt"] += timebox_notice(delay)
        except Exception:  # noqa: BLE001
            timebox, delay = None, None
        result = original_start(self, args)
        warnings: list[str] = []
        try:
            if mode != "off":
                record_start(args, result, env, warnings, timebox, sent_prompt=sent)
        except Exception:  # noqa: BLE001
            pass
        if lint is not None:
            warnings += (["contract v2: " + e for e in lint["errors"]] if not lint["ok"] else []) \
                + ["contract v2: " + w for w in lint["warnings"]]
        if is_run_snapshot(result):
            if delay:
                threading.Thread(
                    target=watch_for_wrap_up, args=(self, result["runId"], delay), daemon=True,
                ).start()
            if isinstance(result, dict) and (mode != "off" or timebox or warnings):
                hint: dict[str, Any] = {}
                if mode != "off":
                    hint["verify"] = "before accepting, run: zcrew gate %s" % result["runId"]
                    try:  # the thread's record is named after its first run: the mod reads verdicts there
                        found = find_record(env, run_id=result["runId"])
                        if found:
                            hint["record"] = found[0].stem
                    except Exception:  # noqa: BLE001
                        pass
                warnings += timebox.warnings if timebox else []
                if warnings:
                    hint["warnings"] = warnings
                if timebox:
                    hint["timebox"] = {"seconds": timebox.seconds, "source": timebox.source}
                result = {**result, "gate": hint}
        return result

    def close_run(self: Any, run_id: Any = None, *, thread_id: Any = None) -> Any:
        found = None
        with contextlib.suppress(Exception):  # read before closing: a round started meanwhile is not the closed one
            found = find_record(env, thread_id=None if run_id else thread_id, run_id=run_id)
        result = original_close(self, run_id, thread_id=thread_id)
        try:
            # closing an earlier round's run says nothing about the correction that followed it
            is_last = bool(found) and (not run_id or (found[1].get("runIds") or [None])[-1] == run_id)
            if found and is_last and effective_setting(found[1].get("cwd"), "gateMode", env) != "off" \
                    and isinstance(result, dict) and record_closed(found[0], found[1].get("rounds")):
                result = {**result, "gate": {"warnings": [
                    "no gate verdict recorded for this run, so it is recorded as closed, not accepted; if you "
                    "accepted it, run: zcrew gate %s --accept \"...\"" % (run_id or thread_id)]}}
        except Exception:  # noqa: BLE001
            pass
        return result

    cls.start, cls.close_run = start, close_run
    cls._commander_run_hooks_patched = True


# --- worker slots: one machine-wide cap on running workers ----------------------
#
# Every worker draws on the same Coding Plan account. Z.ai does not publish its
# concurrency limit and moves it with load; past it requests fail with 1302
# "Rate limit reached for requests" / "High concurrency usage of this API".
# Each commander process runs its own bridge, so the cap lives in the bridge's
# cross-process lease db: a run needs one of ``cap`` exclusive slot leases next to
# its own resources and stays queued (``resource.waiting``) until one is free. A
# crashed bridge's slots are reclaimed with its other leases.

SLOT_PREFIX = "zcrew:worker-slot:"
# key: (default, lowest, highest); read from the user config only, because the
# limit belongs to the account, not to a project
CONCURRENCY_SETTINGS = {
    "maxWorkers": (5, 1, 10),
    "concurrencyLimit": (0, 0, 50),  # 0 = not measured yet
    "concurrencyTarget": (80, 50, 100),  # percent of concurrencyLimit to use
}
BACKOFF_WINDOW_MS = 10 * 60 * 1000
CAP_CACHE_SECONDS = 5.0
LIMIT_ERROR_ROWS = 500
_USAGE_LIMIT_RE = re.compile(r"\b13(?:0[89]|1\d|2[01])\b|usage limit reached", re.IGNORECASE)
_CONCURRENCY_RE = re.compile(r"\b1302\b|concurren|rate limit reached for requests", re.IGNORECASE)
_OVERLOAD_RE = re.compile(r"\b1305\b|overloaded", re.IGNORECASE)


def worker_slots_enabled(env: Mapping[str, str]) -> bool:
    return env.get("ZCODE_COMMANDER_WORKER_SLOTS", "on").strip().lower() not in {"0", "off", "false", "no"}


def classify_limit_error(error_type: Any, message: Any) -> str | None:
    """``usage`` (5-hour/weekly quota, 1308-1321), ``concurrency`` (1302),
    ``overload`` (1305), ``rate_limited`` (unrecognised 429) or None."""
    text = str(message or "")
    if _USAGE_LIMIT_RE.search(text):
        return "usage"
    if _CONCURRENCY_RE.search(text):
        return "concurrency"
    if _OVERLOAD_RE.search(text):
        return "overload"
    return "rate_limited" if str(error_type or "") == "rate_limited" else None


def _home(env: Mapping[str, str]) -> Path:
    return Path(env.get("USERPROFILE") or env.get("HOME") or Path.home())


def concurrency_settings(env: Mapping[str, str]) -> dict[str, int]:
    """maxWorkers / concurrencyLimit / concurrencyTarget from ~/.zcode-commander/config.json;
    a missing or out-of-range value falls back to its default."""
    data = _read_json(_home(env) / ".zcode-commander" / "config.json") or {}
    out = {}
    for key, (default, low, high) in CONCURRENCY_SETTINGS.items():
        value = data.get(key)
        ok = isinstance(value, int) and not isinstance(value, bool) and low <= value <= high
        out[key] = value if ok else default
    return out


def configured_cap(settings: Mapping[str, int]) -> int:
    """``concurrencyTarget`` percent of a measured ``concurrencyLimit`` (at least 1),
    never above ``maxWorkers``; ``maxWorkers`` alone while the limit is unknown."""
    cap = settings["maxWorkers"]
    if settings["concurrencyLimit"]:
        cap = min(cap, max(1, settings["concurrencyLimit"] * settings["concurrencyTarget"] // 100))
    return cap


def zcode_db_path(env: Mapping[str, str]) -> Path:
    override = (env.get("ZCREW_ZCODE_DB") or "").strip()
    return Path(override) if override else _home(env) / ".zcode" / "cli" / "db" / "db.sqlite"


def recent_limit_errors(db_path: Path, since_ms: int) -> dict[str, int]:
    """Count of model requests per limit class since ``since_ms`` (read-only; {} when unreadable)."""
    import sqlite3
    from urllib.parse import quote

    counts: dict[str, int] = {}
    try:
        uri = "file:" + quote(Path(db_path).resolve().as_posix(), safe="/:") + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
    except (OSError, sqlite3.Error):
        return counts
    try:
        rows = conn.execute(
            "SELECT error_type, error_message FROM model_usage WHERE started_at >= ?"
            " AND (COALESCE(error_type, '') != '' OR COALESCE(error_message, '') != '')"
            " ORDER BY started_at DESC LIMIT %d" % LIMIT_ERROR_ROWS, (int(since_ms),),
        ).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        conn.close()
    for error_type, message in rows:
        kind = classify_limit_error(error_type, message)
        if kind:
            counts[kind] = counts.get(kind, 0) + 1
    return counts


def worker_cap(env: Mapping[str, str], now_ms: int | None = None) -> dict[str, Any]:
    """The cap in force now: the configured cap, one lower (never below 1) while
    the account answered 1302 in the last ``BACKOFF_WINDOW_MS``."""
    now = int(time.time() * 1000) if now_ms is None else int(now_ms)
    settings = concurrency_settings(env)
    configured = configured_cap(settings)
    errors = recent_limit_errors(zcode_db_path(env), now - BACKOFF_WINDOW_MS)
    backoff = bool(errors.get("concurrency")) and configured > 1
    return {"cap": configured - 1 if backoff else configured, "configured": configured,
            "backoff": backoff, "settings": settings}


def patch_worker_slots(cls: Any, env: Mapping[str, str], *,
                       cap_fn: Callable[[Mapping[str, str]], Mapping[str, Any]] | None = None,
                       clock: Callable[[], float] = time.monotonic) -> None:
    """Wrap ResourceLeaseStore.try_acquire so every run also takes one free worker
    slot. Idempotent. The cap is re-read every ``CAP_CACHE_SECONDS``, so a config
    change applies to queued runs without restarting the bridge; a lowered cap
    never stops a running worker, it only holds new ones back."""
    if getattr(cls, "_zcrew_slots_patched", False):
        return
    original = getattr(cls, "try_acquire", None)
    if not callable(original):
        return
    cache: dict[str, Any] = {"at": None, "cap": None}

    def current_cap() -> int:
        now = clock()
        if cache["at"] is None or now - cache["at"] >= CAP_CACHE_SECONDS:
            try:
                cache["cap"] = max(1, int((cap_fn or worker_cap)(env)["cap"]))
            except Exception:  # noqa: BLE001 - a broken config must not stop every run
                cache["cap"] = CONCURRENCY_SETTINGS["maxWorkers"][0]
            cache["at"] = now
        return int(cache["cap"])

    def try_acquire(self: Any, run_id: Any, resource_modes: Any) -> Any:
        modes = {k: v for k, v in dict(resource_modes or {}).items() if not str(k).startswith(SLOT_PREFIX)}
        blockers: list[Any] = []
        for index in range(current_cap()):
            result = original(self, run_id, {**modes, SLOT_PREFIX + str(index): "exclusive"})
            if not isinstance(result, dict) or result.get("acquired"):
                return result
            blockers = list(result.get("blockers") or [])
            # a run holding this cwd blocks every slot alike: report only that
            held = [b for b in blockers if isinstance(b, dict) and not str(b.get("key", "")).startswith(SLOT_PREFIX)]
            if held:
                return {**result, "blockers": held}
        return {"acquired": False, "blockers": blockers[:12]}

    cls.try_acquire = try_acquire
    cls._zcrew_slots_patched = True


def apply_patches(bridge_root: Path, env: Mapping[str, str]) -> list[str]:
    root = str(bridge_root)
    if root not in sys.path:
        sys.path.insert(0, root)
    applied: list[str] = []
    if not runtime_model_enabled(env):
        import control_plane

        control_plane.resolve_runtime_model = lambda *_args, **_kwargs: None
        applied.append("runtime-model-disabled")
    if account_provider_enabled(env):
        import zcode_protocol

        patch_protocol_client(zcode_protocol.ZCodeProtocolClient, env)
        applied.append("account-provider")
    if run_hooks_enabled(env):
        import backend_manager

        patch_run_hooks(backend_manager.BackendManager, env)
        applied.append("run-hooks")
    if compact_output_enabled(env):
        import backend_manager

        patch_backend_manager(backend_manager.BackendManager)
        applied.append("compact-output")
    if worker_slots_enabled(env):
        import resource_leases

        patch_worker_slots(resource_leases.ResourceLeaseStore, env)
        applied.append("worker-slots")
    return applied


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print("usage: bridge_compat.py <path/to/server.py> [args...]", file=sys.stderr)
        return 2
    server = Path(argv[1]).resolve()
    apply_patches(server.parent, os.environ)
    sys.argv = [str(server), *argv[2:]]
    runpy.run_path(str(server), run_name="__main__")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
