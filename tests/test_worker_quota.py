from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest import mock

from test_zcode_activity import Fixture
from test_zcode_quota import MODEL_USAGE_SQL, SENTINEL, BombedOpener, FakeOpener, beijing_ms, envelope_body

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"

# The contract's example answer, at its example "now".
EXAMPLE_AT = 1_798_000_000_000
NOW = EXAMPLE_AT
EXAMPLE = {
    "at": EXAMPLE_AT,
    "workers": [
        {"id": "glm", "state": "ok", "remaining_pct": 62.0, "window": "5h", "reset_ms": 1_798_000_588_000,
         "read_ms": EXAMPLE_AT, "note": None,
         "windows": [{"id": "5h", "remaining_pct": 62.0, "reset_ms": 1_798_000_588_000},
                     {"id": "week", "remaining_pct": 80.0, "reset_ms": 1_798_344_298_000}]},
        {"id": "codex", "state": "ok", "remaining_pct": 58.0, "window": "week", "reset_ms": 1_798_344_298_000,
         "read_ms": 1_797_999_000_000, "note": None,
         "windows": [{"id": "5h", "remaining_pct": 78.0, "reset_ms": 1_798_000_588_000},
                     {"id": "week", "remaining_pct": 58.0, "reset_ms": 1_798_344_298_000}]},
        {"id": "agy", "state": "unknown", "remaining_pct": None, "window": None, "reset_ms": None,
         "read_ms": None, "note": "no_data", "windows": []},
    ],
}
EXAMPLE_READ_MS = EXAMPLE["workers"][1]["read_ms"]
FIVE_RESET_MS = 1_798_000_588_000
WEEK_RESET_MS = 1_798_344_298_000

HOUR = 3_600_000
DAY = 24 * HOUR
MINUTE = 60_000

# Z.ai's answer for the example: 38% of the 5h window and 20% of the week used.
GLM_ENVELOPE = {
    "code": 200, "success": True,
    "data": {"level": "Individual", "limits": [
        {"type": "TOKENS_LIMIT", "unit": 6, "percentage": 20, "nextResetTime": WEEK_RESET_MS},
        {"type": "CREDIT_LIMIT", "unit": 3, "percentage": 38, "nextResetTime": FIVE_RESET_MS},
        {"type": "WEIRD_LIMIT", "percentage": 1, "nextResetTime": EXAMPLE_AT},  # id "other": left out
    ]},
}
REFUSED_BODY = {"code": 1000, "msg": "invalid api key " + SENTINEL, "success": False}

KEY_ENV = {"ZCODE_BIGMODEL_USAGE_API_KEY": SENTINEL}


def _load(name: str) -> ModuleType:
    key = f"_zcrew_{name}"
    if key in sys.modules:
        return sys.modules[key]
    spec = importlib.util.spec_from_file_location(key, SCRIPTS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    spec.loader.exec_module(module)
    return module


wq = _load("worker_quota")
zq = _load("zcode_quota")
zcrew = _load("zcrew")


# --- fixture pieces -----------------------------------------------------------------------


def iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def local(ms: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ms / 1000))


def window(used: float, minutes: int, resets_at_ms: int) -> dict[str, Any]:
    return {"used_percent": used, "window_minutes": minutes, "resets_at": resets_at_ms // 1000}


def codex_line(at_ms: int, five: dict[str, Any] | None, week: dict[str, Any] | None,
               limit_id: str = "codex") -> str:
    """A rollout line as Codex writes it after a model answer: the token count
    event that carries the limits it was given."""
    return json.dumps({
        "timestamp": iso(at_ms), "type": "event_msg",
        "payload": {"type": "token_count",
                    "info": {"total_token_usage": {"total_tokens": 12},
                             "rate_limits": {"limit_id": limit_id, "primary": five, "secondary": week}}},
    })


def pad_line(size: int) -> str:
    """A long line without limits, like a big tool output."""
    return json.dumps({"timestamp": iso(NOW), "type": "response_item", "payload": {"output": "x" * size}})


def agy_record(seen_ms: int, error: str | None, status: str = "failed", ended_ms: int | None = None) -> dict[str, Any]:
    """A gate record as zcrew ag writes it; a failed round has no endedAt."""
    meta: dict[str, Any] = {"status": status}
    if error is not None:
        meta["error"] = error
    if ended_ms is not None:
        meta["endedAt"] = ended_ms
    return {"worker": "antigravity", "startedAt": seen_ms, "roundStartedAt": seen_ms, "antigravity": meta}


class Home:
    """A fixture home: the Codex sessions, the agy gate records and the ZCode
    database, each where its worker looks for it."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.sessions = root / ".codex" / "sessions"
        self.gate = root / "zcode-commander" / "gate"
        (root / "zcode").mkdir()
        self.db = Fixture(root / "zcode")
        self.env = {"CODEX_HOME": str(root / ".codex"),
                    "ZCODE_COMMANDER_STATE": str(root / "zcode-commander"),
                    "ZCREW_ZCODE_DB": str(self.db.path),
                    "USERPROFILE": str(root), "HOME": str(root)}

    def rollout(self, name: str, lines: list[str], mtime: int | None = None, date: str = "2026/12/24") -> Path:
        path = self.sessions / date / f"rollout-{name}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def clear_sessions(self) -> None:
        if self.sessions.exists():
            for child in sorted(self.sessions.rglob("*"), reverse=True):
                child.unlink() if child.is_file() else child.rmdir()
            self.sessions.rmdir()

    def record(self, name: str, data: Any) -> Path:
        self.gate.mkdir(parents=True, exist_ok=True)
        path = self.gate / f"{name}.json"
        path.write_bytes(json.dumps(data).encode("utf-8"))
        return path

    def limit_db(self, reset_ms: int) -> None:
        """A model_usage table whose newest rate limit resets at reset_ms."""
        stamp = datetime.fromtimestamp(reset_ms / 1000, tz=timezone(timedelta(hours=8)))
        message = f"[x][Usage limit reached for 5 hour. Your limit will reset at {stamp:%Y-%m-%d %H:%M:%S}][y]"
        conn = sqlite3.connect(self.db.path)
        try:
            with conn:
                conn.executescript(MODEL_USAGE_SQL)
                conn.execute(
                    "INSERT INTO model_usage (id, started_at, provider_id, status, error_type, error_message)"
                    " VALUES ('mu_1', ?, 'account:zai-individual-coding-plan', 'error', 'rate_limited', ?)",
                    (NOW - MINUTE, message))
        finally:
            conn.close()


class QuotaCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Home(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def run_quota(self, *, as_json: bool = True, opener: Any = None, env: dict[str, str] | None = None,
                  now: int = NOW) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        args = SimpleNamespace(json=as_json)
        with contextlib.redirect_stderr(err):
            code = wq.run(args, env={**self.home.env, **(env or {})}, out=out, now_ms=now, opener=opener)
        return code, out.getvalue(), err.getvalue()

    def report(self, **kwargs: Any) -> dict[str, Any]:
        code, out, err = self.run_quota(**kwargs)
        self.assertEqual((code, err), (0, ""))
        return json.loads(out)

    def worker(self, report: dict[str, Any], worker_id: str) -> dict[str, Any]:
        found = [w for w in report["workers"] if w["id"] == worker_id]
        self.assertEqual(len(found), 1)
        return found[0]

    def write_example_codex(self) -> None:
        self.home.rollout("example", [
            codex_line(NOW - 4 * HOUR, window(90, 300, NOW - 3 * HOUR), window(95, 10080, NOW + DAY)),
            codex_line(EXAMPLE_READ_MS, window(22, 300, FIVE_RESET_MS), window(42, 10080, WEEK_RESET_MS)),
        ])


# --- acceptance criterion 1: the JSON shape, the newest entry, the least window ---------------


class JsonShapeTest(QuotaCase):
    def test_json_shape_and_least_window(self) -> None:
        # Through the real command (no key: GLM is unknown and no network is
        # touched; agy has no records). The entry with the newest timestamp
        # wins, although another file was modified later, and it sits behind
        # 3 MB of other lines.
        t0 = int(time.time()) * 1000  # whole seconds: iso() below drops the milliseconds
        five, week = window(22, 300, t0 + HOUR), window(42, 10080, t0 + DAY)
        self.home.rollout("touched-later", [
            codex_line(t0 - 2 * HOUR, window(10, 300, t0 + HOUR), window(5, 10080, t0 + DAY)),
            "not json at all", "",
        ], mtime=1_600_000_002)
        self.home.rollout("newest-entry", [
            "{",
            codex_line(t0 - 3 * HOUR, window(99, 300, t0 + HOUR), window(99, 10080, t0 + DAY)),
            pad_line(3_000_000),
            codex_line(t0 - 10 * MINUTE, five, week),
        ], mtime=1_600_000_001)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = zcrew.main(["quota", "--json"], env=self.home.env)
        self.assertEqual((code, err.getvalue()), (0, ""))
        report = json.loads(out.getvalue())
        self.assertEqual(list(report), ["at", "workers"])
        self.assertTrue(t0 <= report["at"] <= t0 + 60_000)
        self.assertEqual([w["id"] for w in report["workers"]], ["glm", "codex", "agy"])
        glm, codex, agy = report["workers"]
        for worker in (glm, codex, agy):
            self.assertEqual(list(worker), ["id", "state", "remaining_pct", "window", "reset_ms",
                                            "read_ms", "note", "windows"])
            for entry in worker["windows"]:
                self.assertEqual(list(entry), ["id", "remaining_pct", "reset_ms"])
        self.assertEqual(glm, EXAMPLE["workers"][0] | {"state": "unknown", "remaining_pct": None,
                                                        "window": None, "reset_ms": None, "read_ms": None,
                                                        "note": "no_key", "windows": []})
        # least left: the week window (58%), repeated at the top
        self.assertEqual(codex, {"id": "codex", "state": "ok", "remaining_pct": 58.0, "window": "week",
                                 "reset_ms": t0 + DAY, "read_ms": t0 - 10 * MINUTE, "note": None,
                                 "windows": [{"id": "5h", "remaining_pct": 78.0, "reset_ms": t0 + HOUR},
                                             {"id": "week", "remaining_pct": 58.0, "reset_ms": t0 + DAY}]})
        self.assertEqual(agy, EXAMPLE["workers"][2])

        # GLM with a key (injected opener): the window with the least left is
        # repeated at the top (here the 5h window), "other" windows are left
        # out. The whole answer equals the contract's example.
        self.home.clear_sessions()
        self.write_example_codex()
        report = self.report(opener=FakeOpener(envelope_body(GLM_ENVELOPE)), env=KEY_ENV)
        self.assertEqual(report, EXAMPLE)

    def test_least_window_is_the_emptier_one_and_makes_out(self) -> None:
        self.home.rollout("a", [codex_line(NOW - MINUTE, window(100.0, 300, FIVE_RESET_MS),
                                           window(10, 10080, WEEK_RESET_MS))])
        codex = self.worker(self.report(), "codex")
        self.assertEqual(codex["state"], "out")
        self.assertEqual((codex["remaining_pct"], codex["window"], codex["reset_ms"]),
                         (0.0, "5h", FIVE_RESET_MS))
        self.assertEqual([w["remaining_pct"] for w in codex["windows"]], [0.0, 90.0])
        self.assertEqual((codex["note"], codex["read_ms"]), (None, NOW - MINUTE))
        # GLM: only "5h"/"week" ids, and an empty window means out as well
        used_up = {"data": {"limits": [{"type": "CREDIT_LIMIT", "unit": 3, "percentage": 100,
                                        "nextResetTime": FIVE_RESET_MS}]}}
        glm = self.worker(self.report(opener=FakeOpener(envelope_body(used_up)), env=KEY_ENV), "glm")
        self.assertEqual(glm, EXAMPLE["workers"][0] | {
            "state": "out", "remaining_pct": 0.0, "reset_ms": FIVE_RESET_MS,
            "windows": [{"id": "5h", "remaining_pct": 0.0, "reset_ms": FIVE_RESET_MS}]})
        # an answer without any usable window is no data
        empty = self.worker(self.report(opener=FakeOpener(envelope_body({"data": {"limits": []}})),
                                        env=KEY_ENV), "glm")
        self.assertEqual((empty["state"], empty["note"], empty["windows"]), ("unknown", "no_data", []))


# --- acceptance criterion 2: expired and premium Codex entries --------------------------------


class CodexEntryTest(QuotaCase):
    def test_codex_expired_and_premium_entries(self) -> None:
        # a window whose reset has passed is dropped; the other one stands
        self.home.rollout("a", [codex_line(NOW - HOUR, window(10, 300, NOW - 1000), window(10, 10080, NOW + DAY))])
        codex = self.worker(self.report(), "codex")
        self.assertEqual(codex["state"], "ok")
        self.assertEqual(codex["windows"], [{"id": "week", "remaining_pct": 90.0, "reset_ms": NOW + DAY}])
        self.assertEqual((codex["window"], codex["remaining_pct"], codex["reset_ms"], codex["read_ms"]),
                         ("week", 90.0, NOW + DAY, NOW - HOUR))

        # nothing is left once every window's reset has passed: unknown, stale;
        # that entry has the newest timestamp, so it wins over older valid ones
        self.home.rollout("b", [codex_line(NOW - 1000, window(50, 300, NOW - 500), window(50, 10080, NOW - 1))])
        self.home.rollout("c", [codex_line(NOW - DAY, window(50, 300, NOW + HOUR), window(50, 10080, NOW + DAY))])
        codex = self.worker(self.report(), "codex")
        self.assertEqual(codex, {"id": "codex", "state": "unknown", "remaining_pct": None, "window": None,
                                 "reset_ms": None, "read_ms": None, "note": "stale", "windows": []})
        self.home.clear_sessions()

        # a "premium" entry has null windows and is skipped, as is one with an
        # unknown window length: the older codex entry is used
        older = NOW - 2 * HOUR
        self.home.rollout("d", [
            codex_line(older, window(30, 300, FIVE_RESET_MS), window(40, 10080, WEEK_RESET_MS)),
            codex_line(NOW - 90 * MINUTE, window(1, 60, NOW + HOUR), window(1, 1440, NOW + DAY)),
            codex_line(NOW - HOUR, None, None, limit_id="premium"),
        ])
        codex = self.worker(self.report(), "codex")
        self.assertEqual(codex["state"], "ok")
        self.assertEqual(codex["read_ms"], older)
        self.assertEqual([w["id"] for w in codex["windows"]], ["5h", "week"])
        self.assertEqual((codex["window"], codex["remaining_pct"]), ("week", 60.0))

        # premium entries only: there is nothing to go by
        self.home.clear_sessions()
        self.home.rollout("e", [codex_line(NOW - HOUR, None, None, limit_id="premium"),
                                codex_line(NOW - 2 * HOUR, None, None, limit_id="premium")])
        codex = self.worker(self.report(), "codex")
        self.assertEqual(codex, EXAMPLE["workers"][2] | {"id": "codex"})

    def test_newest_files_only_and_home_override(self) -> None:
        self.assertEqual(wq.codex_home({}), Path.home() / ".codex")
        self.assertEqual(wq.codex_home({"CODEX_HOME": " "}), Path.home() / ".codex")
        self.assertEqual(wq.codex_home({"CODEX_HOME": str(self.home.root)}), self.home.root)
        # seven files: only the five newest by modification time are looked at
        for i in range(7):
            self.home.rollout(f"f{i}", [codex_line(NOW - (10 - i) * HOUR, window(i, 300, FIVE_RESET_MS),
                                                 window(0, 10080, WEEK_RESET_MS))], mtime=1_600_000_000 + i)
        # the file with the newest entry is the oldest by modification time:
        # beyond the newest five, so never read (f6 is: read NOW - 4h)
        self.home.rollout("notes", [codex_line(NOW, window(0, 300, FIVE_RESET_MS), window(0, 10080, WEEK_RESET_MS))],
                          mtime=1_500_000_000)
        (self.home.sessions / "2026" / "12" / "24" / "other.log").write_bytes(b"{}\n")
        newest = wq.newest_rollouts(self.home.sessions)
        self.assertEqual([p.name for p in newest],
                         ["rollout-f6.jsonl", "rollout-f5.jsonl", "rollout-f4.jsonl", "rollout-f3.jsonl",
                          "rollout-f2.jsonl"])
        self.assertEqual(wq.newest_rollouts(self.home.sessions / "missing"), [])
        self.assertEqual(self.worker(self.report(), "codex")["read_ms"], NOW - 4 * HOUR)
        self.assertEqual(wq.newest_rollouts(self.home.sessions, count=1)[0].name, "rollout-f6.jsonl")


# --- acceptance criterion 3: a refused key ------------------------------------------------------


class RefusedKeyTest(QuotaCase):
    def test_refused_key_is_named_and_never_printed(self) -> None:
        code, out, err = self.run_quota(opener=FakeOpener(envelope_body(REFUSED_BODY)), env=KEY_ENV)
        self.assertEqual(code, 0)
        glm = json.loads(out)["workers"][0]
        self.assertEqual((glm["state"], glm["note"]), ("unknown", "key_refused"))
        self.assertNotIn(SENTINEL, out + err)
        openers = [
            FakeOpener(envelope_body(REFUSED_BODY | {"code": 1004})),
            FakeOpener(error=urllib.error.HTTPError("https://q", 401, SENTINEL, None, None)),
            FakeOpener(error=urllib.error.HTTPError("https://q", 403, SENTINEL, None, None)),
        ]
        for name in KEY_ENV | {"BIGMODEL_USAGE_API_KEY": SENTINEL}:
            for i, opener in enumerate(openers):
                with self.subTest(key_env=name, case=i):
                    code, out, err = self.run_quota(as_json=False, opener=opener, env={name: SENTINEL})
                    self.assertEqual(code, 0)
                    glm_line = out.splitlines()[0]
                    self.assertIn("unknown", glm_line)
                    self.assertIn("Z.ai refused the API key", glm_line)
                    self.assertNotIn(SENTINEL, out + err)

        # the same while the database says a limit was hit: out, still key_refused
        reset = beijing_ms(2027, 1, 16, 0, 0, 0)
        self.home.limit_db(reset)
        opener = FakeOpener(envelope_body(REFUSED_BODY))
        code, out, err = self.run_quota(opener=opener, env=KEY_ENV)
        self.assertEqual(code, 0)
        glm = json.loads(out)["workers"][0]
        self.assertEqual(glm, {"id": "glm", "state": "out", "remaining_pct": 0.0, "window": None,
                               "reset_ms": reset, "read_ms": None, "note": "key_refused",
                               "windows": []})
        self.assertNotIn(SENTINEL, out + err)
        code, out, err = self.run_quota(as_json=False, opener=opener, env=KEY_ENV)
        glm_line = out.splitlines()[0]
        self.assertIn("out of quota", glm_line)
        self.assertIn(local(reset), glm_line)
        self.assertIn("Z.ai refused the API key", glm_line)
        self.assertNotIn(SENTINEL, out + err)


class GlmFallbackTest(QuotaCase):
    def test_no_key_or_failed_call_stays_off_the_network_unasked(self) -> None:
        # no key: unknown with no_key, and the opener is never used
        glm = self.worker(self.report(opener=BombedOpener()), "glm")
        self.assertEqual((glm["state"], glm["note"]), ("unknown", "no_key"))
        # a failed call: unreachable for everything but a refused key
        for i, opener in enumerate([FakeOpener(error=TimeoutError("timed out " + SENTINEL)),
                                    FakeOpener(error=urllib.error.URLError(SENTINEL)),
                                    FakeOpener(b"<html>" + SENTINEL.encode()),
                                    FakeOpener(envelope_body({"code": 500, "msg": SENTINEL})),
                                    FakeOpener(error=OSError(SENTINEL))]):
            with self.subTest(case=i):
                code, out, err = self.run_quota(opener=opener, env=KEY_ENV)
                glm = json.loads(out)["workers"][0]
                self.assertEqual((glm["state"], glm["note"]), ("unknown", "unreachable"))
                self.assertNotIn(SENTINEL, out + err)

    def test_failed_call_is_out_when_the_database_says_limited(self) -> None:
        reset = beijing_ms(2027, 1, 16, 0, 0, 0)
        self.home.limit_db(reset)
        # the limit is on record and still ahead: out until it resets, whichever source failed
        for env, opener, note in (({}, BombedOpener(), "no_key"),
                                  (KEY_ENV, FakeOpener(error=TimeoutError("x")), "unreachable")):
            with self.subTest(note=note):
                glm = self.worker(self.report(opener=opener, env=env), "glm")
                self.assertEqual((glm["state"], glm["note"], glm["remaining_pct"], glm["reset_ms"],
                                  glm["window"], glm["read_ms"]),
                                 ("out", note, 0.0, reset, None, None))
        # the live answer wins over the record
        glm = self.worker(self.report(opener=FakeOpener(envelope_body(GLM_ENVELOPE)), env=KEY_ENV), "glm")
        self.assertEqual(glm, EXAMPLE["workers"][0])
        # a reset that has passed no longer means out
        glm = self.worker(self.report(opener=BombedOpener(), now=reset), "glm")
        self.assertEqual((glm["state"], glm["note"], glm["reset_ms"]), ("unknown", "no_key", None))


# --- acceptance criterion 4: agy ------------------------------------------------------------------


class AgyTest(QuotaCase):
    def test_agy_out_until_reset(self) -> None:
        seen = NOW - HOUR
        self.home.record("agy_20261223001_abc", agy_record(
            seen, "Individual quota reached. Upgrade or wait. Resets in 5h22m51s."))
        reset = seen + 5 * HOUR + 22 * MINUTE + 51_000
        agy = self.worker(self.report(), "agy")
        self.assertEqual(agy, {"id": "agy", "state": "out", "remaining_pct": 0.0, "window": None,
                               "reset_ms": reset, "read_ms": seen, "note": None, "windows": []})
        # one ms before the reset it is still out
        self.assertEqual(self.worker(self.report(now=reset - 1), "agy")["state"], "out")
        # unknown once the reset has passed (nothing is known since then)
        agy = self.worker(self.report(now=reset), "agy")
        self.assertEqual((agy["state"], agy["note"], agy["reset_ms"]), ("unknown", "stale", None))

        # a later agy run completed: not out any more
        self.home.record("agy_20261223002_def", agy_record(NOW - 40 * MINUTE, None, status="completed",
                                                           ended_ms=NOW - 30 * MINUTE))
        agy = self.worker(self.report(), "agy")
        self.assertEqual((agy["state"], agy["note"], agy["reset_ms"]), ("unknown", "no_data", None))
        # a completed run from before the error does not clear it
        self.home.record("agy_20261223002_def", agy_record(seen - HOUR, None, status="completed",
                                                           ended_ms=seen - 30 * MINUTE))
        self.assertEqual(self.worker(self.report(), "agy")["state"], "out")
        # a newer error wins over an older one
        newer = seen + 10 * MINUTE
        self.home.record("agy_20261223003_ghi", agy_record(newer, "Weekly quota reached. Resets in 2d3h."))
        agy = self.worker(self.report(), "agy")
        self.assertEqual((agy["state"], agy["read_ms"], agy["reset_ms"]),
                         ("out", newer, newer + 2 * DAY + 3 * HOUR))

    def test_agy_error_time_and_blocked_round(self) -> None:
        # the error is dated by the record's newest time: a correction round
        # reuses the record, so an older endedAt may still be in it
        ended, started = NOW - 5 * HOUR, NOW - HOUR
        self.home.record("agy_a", agy_record(started, "Individual quota reached. Resets in 2h.", ended_ms=ended))
        agy = self.worker(self.report(), "agy")
        self.assertEqual((agy["read_ms"], agy["reset_ms"]), (started, started + 2 * HOUR))
        # a round that ended blocked also shows quota was there after the error
        self.home.record("agy_b", agy_record(NOW - 20 * MINUTE, None, status="blocked", ended_ms=NOW - 10 * MINUTE))
        self.assertEqual(self.worker(self.report(), "agy")["state"], "unknown")
        # a cancelled round says nothing
        self.home.record("agy_b", agy_record(NOW - 20 * MINUTE, None, status="cancelled", ended_ms=NOW - MINUTE))
        self.assertEqual(self.worker(self.report(), "agy")["state"], "out")

    def test_agy_without_usable_records_is_unknown(self) -> None:
        self.assertEqual(self.worker(self.report(), "agy"), EXAMPLE["workers"][2])
        self.home.gate.mkdir(parents=True)
        (self.home.gate / "broken.json").write_bytes(b"{not json")
        self.home.record("glm_run", {"worker": "glm", "roundStartedAt": NOW, "runIds": ["r1"]})
        self.home.record("no_meta", {"worker": "antigravity", "roundStartedAt": NOW})
        self.home.record("other_error", agy_record(NOW - HOUR, "Network error: connection reset."))
        self.home.record("no_times", {"worker": "antigravity",
                                      "antigravity": {"status": "failed", "error": "quota. Resets in 5m."}})
        self.assertEqual(self.worker(self.report(), "agy"), EXAMPLE["workers"][2])
        for text, expected in (("Resets in 5h22m51s.", 5 * HOUR + 22 * MINUTE + 51_000),
                               ("resets in 2d3h4m5s", 2 * DAY + 3 * HOUR + 4 * MINUTE + 5000),
                               ("Resets in 45s", 45_000), ("Resets in 30m", 30 * MINUTE),
                               ("Resets in ", None), ("Resets tomorrow", None), (None, None)):
            with self.subTest(text=text):
                self.assertEqual(wq.resets_in_ms(text), expected)


# --- acceptance criterion 5: one broken source leaves only its worker unknown ---------------------


class ReviewFindingsTest(QuotaCase):
    def test_both_windows_empty_waits_for_the_later_reset(self) -> None:
        quota = wq.from_windows("codex", [wq.Window("5h", 0.0, FIVE_RESET_MS), wq.Window("week", 0.0, WEEK_RESET_MS)], NOW)
        self.assertEqual((quota.state, quota.window, quota.reset_ms), ("out", "week", WEEK_RESET_MS))

    def test_a_bad_database_setting_stops_only_glm(self) -> None:
        self.write_example_codex()
        code, out, _ = self.run_quota(env={"ZCREW_ZCODE_DB": "~no_such_user_zz/db.sqlite"})
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertEqual(self.worker(report, "glm")["state"], "unknown")
        self.assertEqual(self.worker(report, "codex")["state"], "ok")

    def test_another_limit_id_is_not_codex(self) -> None:
        window = {"used_percent": 90.0, "window_minutes": 300, "resets_at": 1}
        self.assertEqual(wq.codex_windows({"limit_id": "other_model", "primary": window}), [])
        self.assertEqual(len(wq.codex_windows({"limit_id": "codex", "primary": window})), 1)
        self.assertEqual(len(wq.codex_windows({"primary": window})), 1)  # older sessions name none

    def test_agy_limit_outlives_a_failed_correction(self) -> None:
        record = agy_record(NOW - 10 * MINUTE, "timeout", ended_ms=NOW - 5 * MINUTE)
        record["antigravity"]["limit"] = {"at": NOW - HOUR, "error": "Individual quota reached. Resets in 5h."}
        self.home.record("agy_1", record)
        agy = self.worker(self.report(), "agy")
        self.assertEqual((agy["state"], agy["reset_ms"], agy["read_ms"]), ("out", NOW + 4 * HOUR, NOW - HOUR))


class BrokenSourceTest(QuotaCase):
    def test_broken_source_is_unknown_only_for_that_worker(self) -> None:
        self.write_example_codex()
        self.home.record("agy_a", agy_record(NOW - HOUR, "Individual quota reached. Resets in 5h."))

        # corrupt lines and a half-written last line among good ones: skipped
        path = self.home.rollout("dirty", [])
        path.write_bytes(
            b'\xff\xfe{"timestamp": "nope", "payload": [1, 2, {"rate_limits": 5}]}\n'
            b'{"timestamp": [1], "payload": null}\n'
            + codex_line(NOW - 30 * MINUTE, window(5, 300, FIVE_RESET_MS), window(5, 10080, WEEK_RESET_MS)).encode()
            + b"\n"
            + codex_line(NOW - 1000, window(1, 300, FIVE_RESET_MS), window(1, 10080, WEEK_RESET_MS)).encode()[:40])
        report = self.report()
        self.assertEqual([w["id"] for w in report["workers"]], ["glm", "codex", "agy"])
        self.assertEqual(self.worker(report, "codex"), EXAMPLE["workers"][1])
        self.assertEqual(self.worker(report, "agy")["state"], "out")
        self.assertEqual(self.worker(report, "glm")["note"], "no_key")

        # a file that is not text at all, then a missing folder
        path.write_bytes(b"\x00\x01\x02" * 100)
        self.assertEqual(self.worker(self.report(), "codex"), EXAMPLE["workers"][1])
        self.home.clear_sessions()
        report = self.report()
        codex = self.worker(report, "codex")
        self.assertEqual((codex["state"], codex["note"], codex["windows"]), ("unknown", "no_data", []))
        self.assertEqual(self.worker(report, "agy")["state"], "out")
        self.assertEqual(self.worker(report, "glm")["note"], "no_key")

        # an unreadable database: GLM is not stopped by it either (a refused key on top)
        self.home.db.path.write_bytes(b"this is not a sqlite database" * 100)
        report = self.report(opener=FakeOpener(envelope_body(REFUSED_BODY)), env=KEY_ENV)
        glm = self.worker(report, "glm")
        self.assertEqual((glm["state"], glm["note"]), ("unknown", "key_refused"))
        self.assertEqual(self.worker(report, "codex")["note"], "no_data")
        self.assertEqual(self.worker(report, "agy")["state"], "out")

        # an unexpected failure in one reader: that worker is unknown, the
        # others are still reported, exit code 0, and only the class is printed
        with mock.patch.object(wq, "codex", side_effect=RuntimeError(SENTINEL)):
            code, out, err = self.run_quota()
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertEqual(self.worker(report, "codex")["note"], "no_data")
        self.assertEqual(self.worker(report, "glm")["note"], "no_key")
        self.assertEqual(self.worker(report, "agy")["state"], "out")
        self.assertEqual(err, "zcrew: codex: its quota could not be read (RuntimeError)\n")
        self.assertNotIn(SENTINEL, out + err)


# --- acceptance criterion 6: plain output ---------------------------------------------------------


class PlainOutputTest(QuotaCase):
    def test_plain_output_lines(self) -> None:
        self.write_example_codex()
        seen = NOW - HOUR
        self.home.record("agy_a", agy_record(seen, "Individual quota reached. Resets in 5h22m51s."))
        reset = seen + 5 * HOUR + 22 * MINUTE + 51_000

        code, out, err = self.run_quota(as_json=False, opener=FakeOpener(envelope_body(GLM_ENVELOPE)), env=KEY_ENV)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out.count("\n"), 3)
        glm, codex, agy = out.splitlines()
        self.assertTrue(glm.startswith("glm "), glm)
        self.assertIn("62% left in the 5h window", glm)
        self.assertIn("80% left in the week window", glm)
        self.assertIn(f"resets {local(FIVE_RESET_MS)}", glm)
        self.assertIn(f"resets {local(WEEK_RESET_MS)}", glm)
        self.assertIn(f"read {local(NOW)}", glm)
        self.assertNotIn("unknown", glm)
        self.assertTrue(codex.startswith("codex "), codex)
        self.assertIn("58% left in the week window", codex)
        self.assertIn("78% left in the 5h window", codex)
        self.assertIn(f"resets {local(WEEK_RESET_MS)}", codex)
        self.assertIn(f"read {local(EXAMPLE_READ_MS)}", codex)
        self.assertNotIn("unknown", codex)
        self.assertTrue(agy.startswith("agy "), agy)
        self.assertIn(f"out of quota until {local(reset)}", agy)
        self.assertIn(f"recorded {local(seen)}", agy)

        # unknown: a short plain reason on the worker's line, one line per worker
        code, out, err = self.run_quota(as_json=False)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out.count("\n"), 3)
        glm, codex, agy = out.splitlines()
        self.assertIn("unknown", glm)
        self.assertIn("no Z.ai API key is configured", glm)
        self.assertNotIn("unknown", codex)
        self.assertIn("out of quota", agy)  # a limit is on record, there are no live numbers
        code, out, err = self.run_quota(as_json=False, opener=BombedOpener(), env={
            **KEY_ENV, "ZCODE_BIGMODEL_USAGE_QUOTA_URL": "http://example.com/q"})  # refused before any network
        self.assertIn("could not be reached", out.splitlines()[0])
        self.home.clear_sessions()
        (self.home.gate / "agy_a.json").unlink()
        glm, codex, agy = self.run_quota(as_json=False)[1].splitlines()
        self.assertIn("unknown", glm)
        self.assertTrue(codex.startswith("codex "), codex)
        self.assertIn("unknown", codex)
        self.assertIn("no quota data was found", codex)
        self.assertTrue(agy.startswith("agy "), agy)
        self.assertIn("unknown", agy)
        self.assertIn("no quota data was found", agy)
        # numbers older than their reset say so
        self.home.rollout("stale", [codex_line(NOW - HOUR, window(1, 300, NOW - 1000), window(1, 10080, NOW - 500))])
        codex = self.run_quota(as_json=False)[1].splitlines()[1]
        self.assertIn("unknown", codex)
        self.assertIn("older than their reset time", codex)


# --- the tail reader -------------------------------------------------------------------------------


class TailLinesTest(QuotaCase):
    def test_tail_lines_reads_from_the_end_in_blocks(self) -> None:
        path = self.home.root / "lines.jsonl"
        lines = [b'{"a":1}', b"", b'{"long": "' + b"x" * 5000 + b'"}', b"  ", b"{not json", b'{"last":true}']
        path.write_bytes(b"\n".join(lines) + b"\n")
        expected = [line for line in reversed(lines) if line.strip()]
        for block in (1, 2, 3, 7, 64, 4096):
            with self.subTest(block=block):
                self.assertEqual(list(wq.tail_lines(path, block=block, tail=10 ** 6)), expected)
        # without a trailing newline the last line is complete all the same
        path.write_bytes(b"\n".join(lines))
        self.assertEqual(list(wq.tail_lines(path, block=5, tail=10 ** 6)), expected)
        # a tail shorter than the file: a line it cuts into is not reported
        starts, offset = [], 0
        for line in lines:
            starts.append(offset)
            offset += len(line) + 1
        whole = offset - 1
        for tail in range(1, whole + 1, 7):
            cut = [line for line, start in zip(reversed(lines), reversed(starts))
                   if line.strip() and start >= whole - tail]
            for block in (3, 64, 4096):
                with self.subTest(tail=tail, block=block):
                    self.assertEqual(list(wq.tail_lines(path, tail=tail, block=block)), cut)
        # a line longer than max_line is dropped; the lines around it are kept
        self.assertEqual(list(wq.tail_lines(path, max_line=100)),
                         [line for line in expected if len(line) <= 100])
        # an empty file, and one that is missing
        empty = self.home.root / "empty.jsonl"
        empty.write_bytes(b"")
        self.assertEqual(list(wq.tail_lines(empty)), [])
        with self.assertRaises(OSError):
            list(wq.tail_lines(self.home.root / "missing.jsonl"))


# --- helpers ------------------------------------------------------------------------------------------


class HelpersTest(QuotaCase):
    def test_epoch_ms_and_rate_limits_lookup(self) -> None:
        at = EXAMPLE_READ_MS
        stamp = iso(at)                                   # 2026-12-25T04:10:00.000Z
        naive = stamp[:-(len(".000Z"))]
        plus_one = datetime.fromtimestamp(at / 1000, tz=timezone(timedelta(hours=1)))
        self.assertEqual(wq.epoch_ms(stamp), at)
        self.assertEqual(wq.epoch_ms(stamp.replace(".000Z", ".123456789Z")), at + 123)
        self.assertEqual(wq.epoch_ms(naive), at)                     # naive: taken as UTC
        self.assertEqual(wq.epoch_ms(plus_one.strftime("%Y-%m-%dT%H:%M:%S+01:00")), at)
        self.assertEqual(wq.epoch_ms("yesterday"), None)
        self.assertEqual(wq.epoch_ms(1797999000000), None)
        nested = {"type": "token_count", "info": {"rate_limits": {"limit_id": "codex", "primary": None}}}
        self.assertEqual(wq.find_rate_limits({"a": [1, {"b": nested}]}), nested["info"]["rate_limits"])
        self.assertIsNone(wq.find_rate_limits({"a": [1, {"rate_limits": None}, "Resets in 5h"]}))
        limits = {"limit_id": "codex", "primary": window(22, 300, FIVE_RESET_MS),
                  "secondary": window(150, 10080, WEEK_RESET_MS), "credits": {"window_minutes": 60}}
        self.assertEqual(wq.codex_windows(limits), [
            wq.Window("5h", 78.0, FIVE_RESET_MS), wq.Window("week", 0.0, WEEK_RESET_MS)])

    def test_quota_is_wired_into_zcrew(self) -> None:
        self.assertTrue(zcrew.build_parser().parse_args(["quota", "--json"]).json)
        self.assertFalse(zcrew.build_parser().parse_args(["quota"]).json)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), self.assertRaises(SystemExit) as ctx:
            zcrew.main(["--help"], env={})
        self.assertEqual(ctx.exception.code, 0)
        self.assertRegex(buf.getvalue(), r"\n\s+quota\s+how much quota each worker")


if __name__ == "__main__":
    unittest.main()
