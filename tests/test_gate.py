from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"_script_{name}", SCRIPTS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations via sys.modules
    spec.loader.exec_module(module)
    return module


gate = _load("gate")
compat = gate._compat()

PY = f'"{sys.executable}"'
GIT_ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
}


def contract(verify: list[str], scope: list[str] | None = None, do_not: list[str] | None = None) -> dict:
    scope = ["src/hero/**"] if scope is None else scope
    do_not = ["package.json", "migrations/"] if do_not is None else do_not
    return {
        "sections": {
            "OBJECTIVE": ["Add the hero section."],
            "SCOPE": [f"`{p}`" for p in scope] + ["tests for Hero when needed"],
            "DO NOT": [f"touch `{p}`" for p in do_not],
            "ACCEPTANCE CRITERIA": ["The title shows.", "Existing pages unchanged."],
            "VERIFY": [f"`{c}`" for c in verify],
        },
        "missing": [], "scope": scope, "do_not": do_not, "verify": verify,
    }


class PureTests(unittest.TestCase):
    def test_patterns(self) -> None:
        cases = [
            ("src/hero/a.ts", "src/hero/**", True),
            ("src/hero/deep/a.ts", "src/hero/**", True),
            ("src/hero.ts", "src/hero/**", False),
            ("src/hero/a.ts", "src/hero/*.ts", True),
            ("src/hero/deep/a.ts", "src/hero/*.ts", False),
            ("src/hero/deep/a.ts", "src/hero", True),  # no wildcard: everything under it
            ("src/hero/deep/a.ts", "src/hero/", True),
            ("src/heroes/a.ts", "src/hero", False),
            ("package.json", "package.json", True),
            ("web/package.json", "package.json", False),
            ("src\\hero\\a.ts", "src/hero/**", True),
            ("src/hero/a.ts", "./src/hero/**", True),
            ("a1.ts", "a?.ts", True),
        ]
        for path, pattern, expected in cases:
            self.assertEqual(gate.matches_any(path, [pattern]), expected, (path, pattern))

    def test_test_paths(self) -> None:
        for path in ("tests/test_x.py", "src/a.test.ts", "src/a.spec.tsx", "pkg/foo_test.go", "A/FooTests.cs",
                     "web/__tests__/a.js", "test_thing.py"):
            self.assertTrue(gate.is_test_path(path), path)
        for path in ("src/contest.py", "src/hero/Hero.tsx", "latest.py"):
            self.assertFalse(gate.is_test_path(path), path)

    def test_scan_test_diff(self) -> None:
        diff = (
            "diff --git a/tests/test_a.py b/tests/test_a.py\n--- a/tests/test_a.py\n+++ b/tests/test_a.py\n@@ -1,3 +1,2 @@\n"
            "-    def test_old(self):\n-        self.assertEqual(1, 1)\n-    helper = 3\n"
            "+    @unittest.skip('later')\n+    def test_new(self):\n"
            "diff --git a/src/a.test.ts b/src/a.test.ts\n--- a/src/a.test.ts\n+++ b/src/a.test.ts\n@@ -2 +2 @@\n"
            "-  it('works', () => {\n+  it.skip('works', () => {\n"
        )
        found = gate.scan_test_diff(diff)
        self.assertEqual(found["tests/test_a.py"], {"removed": 1, "skips": 1})
        self.assertEqual(found["src/a.test.ts"], {"removed": 1, "skips": 1})

    def test_failing_lines_prefers_errorish_then_tail(self) -> None:
        out = "ok 1\nok 2\nFAIL src/a.test.ts renders\nExpected 1 received 2\nok 3\n"
        self.assertEqual(gate.failing_lines(out), ["FAIL src/a.test.ts renders", "Expected 1 received 2"])
        self.assertEqual(gate.failing_lines("a\nb\nc\n", limit=2), ["b", "c"])
        self.assertEqual(len(gate.failing_lines("error " + "x" * 400)[0]), gate.LINE_CLIP)

    def test_draft_correction(self) -> None:
        checks = [gate.check("scope", "PASS", "fine"),
                  gate.check("verify", "FAIL", "npm test -> exit 1", ["FAIL Hero renders"]),
                  gate.check("tests", "WARN", "check these", ["a.test.ts: 1 removed"])]
        draft = gate.draft_correction(checks, 2, 4)
        self.assertIn("REVIEW RESULT: FAIL (correction round 2 of 4)", draft)
        self.assertIn("- verify: npm test -> exit 1", draft)
        self.assertIn("    FAIL Hero renders", draft)
        self.assertNotIn("scope", draft)


class RepoFixture(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.env = {"ZCODE_COMMANDER_STATE": str(self.root / "state"), "HOME": str(self.root),
                    "USERPROFILE": str(self.root), **GIT_ENV}
        self._saved = dict(os.environ)
        os.environ.update(GIT_ENV)
        self.git("init", "-q")
        self.write("src/hero/Hero.ts", "export const hero = 1\n")
        self.write("src/hero/Hero.test.ts", "it('renders', () => {})\nit('titles', () => {})\n")
        self.write("package.json", "{}\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        self.base = self.git("rev-parse", "HEAD").strip()

    def tearDown(self) -> None:
        os.environ.clear()
        os.environ.update(self._saved)
        self._tmp.cleanup()

    def git(self, *args: str) -> str:
        return subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, text=True, check=True).stdout

    def write(self, rel: str, text: str) -> None:
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def record(self, verify: list[str], run_id: str = "run_1", thread: str | None = "sess_abcd1234",
               rounds: int = 1, dirty: list[str] | None = None, **kw: object) -> dict:
        data = {
            "runIds": [run_id], "threadId": thread, "cwd": str(self.repo), "startedAt": 1, "rounds": rounds,
            "base": self.base, "dirty": dirty or [], "contract": contract(verify, **kw), "verdicts": [],
        }
        compat.save_record(compat.state_dir(self.env) / f"{run_id}.json", data)
        return data

    def report(self, data: dict, **kw: object) -> dict:
        args = dict(cwd=str(self.repo), env=self.env, verify=True, self_check=False, timeout=60,
                    log_dir=self.root / "logs")
        args.update(kw)
        return gate.build_report(data, **args)  # type: ignore[arg-type]

    @staticmethod
    def by_name(report: dict, name: str) -> list[dict]:
        return [c for c in report["checks"] if c["name"] == name]


class BuildReportTests(RepoFixture):
    def test_clean_run_passes_and_lists_judgment(self) -> None:
        self.write("src/hero/Hero.ts", "export const hero = 2\n")
        self.write("src/hero/New.ts", "export {}\n")  # untracked files count
        report = self.report(self.record([f"{PY} -c \"print('ok')\""]))
        self.assertEqual(report["mechanical"], "PASS")
        self.assertEqual(report["changed"], ["src/hero/Hero.ts", "src/hero/New.ts"])
        self.assertEqual(self.by_name(report, "scope")[0]["status"], "PASS")
        self.assertEqual(self.by_name(report, "verify")[0]["status"], "PASS")
        self.assertEqual(report["judgment"], ["The title shows.", "Existing pages unchanged.", "tests for Hero when needed"])
        self.assertNotIn("draft", report)

    def test_scope_and_do_not_failures_list_the_files(self) -> None:
        self.write("src/other/X.ts", "x\n")
        self.write("package.json", '{"a": 1}\n')
        report = self.report(self.record([]))
        self.assertEqual(report["mechanical"], "FAIL")
        scope, do_not = self.by_name(report, "scope")[0], self.by_name(report, "do-not")[0]
        self.assertEqual((scope["status"], scope["lines"]), ("FAIL", ["package.json", "src/other/X.ts"]))
        self.assertEqual((do_not["status"], do_not["lines"]), ("FAIL", ["package.json"]))
        self.assertIn("REVIEW RESULT: FAIL (correction round 1 of 4)", report["draft"])

    def test_failing_verify_shows_failing_lines_and_keeps_the_log(self) -> None:
        cmd = f"{PY} -c \"import sys; print('ok'); print('FAIL Hero renders'); sys.exit(3)\""
        report = self.report(self.record([cmd]))
        verify = self.by_name(report, "verify")[0]
        self.assertEqual(verify["status"], "FAIL")
        self.assertIn("exit 3", verify["detail"])
        self.assertEqual(verify["lines"], ["FAIL Hero renders"])
        self.assertTrue(list((self.root / "logs").glob("run_1-verify1.log")))
        self.assertIn("FAIL Hero renders", (self.root / "logs" / "run_1-verify1.log").read_text(encoding="utf-8"))

    def test_old_records_junk_verify_items_are_not_run(self) -> None:
        # a record written before the junk filter still has file names inside verify
        report = self.report(self.record([".next", "tsconfig.tsbuildinfo", f"{PY} -c \"print('ok')\""]))
        verifies = self.by_name(report, "verify")
        self.assertEqual(len(verifies), 1)
        self.assertEqual(verifies[0]["status"], "PASS")
        self.assertIn("VERIFY items not run (they look like file names, not commands): .next, tsconfig.tsbuildinfo",
                      report["judgment"])

    def test_new_records_verify_skipped_show_in_judgment_only(self) -> None:
        data = self.record([f"{PY} -c \"print('ok')\""])
        data["contract"]["verify_skipped"] = ["results/trials.csv"]
        report = self.report(data)
        self.assertEqual(self.by_name(report, "verify")[0]["status"], "PASS")
        self.assertIn("VERIFY items not run (they look like file names, not commands): results/trials.csv",
                      report["judgment"])

    def test_verify_runs_inside_the_queue(self) -> None:
        lock = compat.state_dir(self.env) / "verify.lock"
        seen: list[bool] = []

        def runner(*args: object, **kwargs: object) -> object:
            if kwargs.get("shell"):
                seen.append(lock.exists())
                return subprocess.CompletedProcess(args, 0, "ok", "")
            return subprocess.run(*args, **kwargs)  # type: ignore[call-overload]

        report = self.report(self.record(["echo ok"]), run=runner)
        self.assertEqual(seen, [True])
        self.assertFalse(lock.exists())
        self.assertTrue(report["queue"]["held"])

    def test_queue_wait_note_in_render(self) -> None:
        report = self.report(self.record([]))
        report["queue"] = {"waited": 42.0, "held": True}
        self.assertIn("note: waited 42s for another gate's VERIFY, then ran", gate.render(report))

    def test_verify_timeout_is_a_failure(self) -> None:
        report = self.report(self.record([f"{PY} -c \"import time; time.sleep(30)\""]), timeout=1)
        verify = self.by_name(report, "verify")[0]
        self.assertEqual(verify["status"], "FAIL")
        self.assertIn("timed out after 1s", verify["detail"])

    def test_no_verify_flag_and_missing_commands(self) -> None:
        skipped = self.report(self.record([f"{PY} -c \"raise SystemExit(1)\""]), verify=False)
        self.assertEqual(self.by_name(skipped, "verify")[0]["status"], "SKIP")
        self.assertEqual(skipped["mechanical"], "PASS")
        none = self.report(self.record([]))
        self.assertEqual(self.by_name(none, "verify")[0]["status"], "SKIP")

    def test_weakened_tests_warn_but_do_not_fail(self) -> None:
        self.write("src/hero/Hero.test.ts", "it.skip('renders', () => {})\n")
        report = self.report(self.record([]))
        tests = self.by_name(report, "tests")[0]
        self.assertEqual(tests["status"], "WARN")
        self.assertIn("src/hero/Hero.test.ts: 2 test/assert line(s) removed", tests["lines"])
        self.assertIn("src/hero/Hero.test.ts: 1 skip/only marker(s) added", tests["lines"])
        self.assertEqual(report["mechanical"], "PASS")

    def test_deleted_test_file_warns(self) -> None:
        (self.repo / "src/hero/Hero.test.ts").unlink()
        tests = self.by_name(self.report(self.record([])), "tests")[0]
        self.assertEqual(tests["status"], "WARN")
        self.assertIn("deleted test file src/hero/Hero.test.ts", tests["lines"])

    def test_files_dirty_before_the_worker_are_left_out(self) -> None:
        self.write("README.md", "mine\n")
        self.write("src/hero/Hero.ts", "export const hero = 3\n")
        report = self.report(self.record([], dirty=["README.md"]))
        self.assertEqual(report["changed"], ["src/hero/Hero.ts"])
        self.assertEqual(report["dirty_excluded"], 1)
        self.assertEqual(report["mechanical"], "PASS")

    def test_no_machine_checkable_scope_is_skipped_not_passed(self) -> None:
        self.write("anything.txt", "x\n")
        report = self.report(self.record([], scope=[], do_not=[]))
        self.assertEqual(self.by_name(report, "scope")[0]["status"], "SKIP")
        self.assertEqual(self.by_name(report, "do-not")[0]["status"], "SKIP")

    def test_round_budget(self) -> None:
        self.write("src/other/X.ts", "x\n")
        (self.root / ".zcode-commander").mkdir()
        (self.root / ".zcode-commander" / "config.json").write_text('{"maxCorrectionRounds": 2}', encoding="utf-8")
        second = self.report(self.record([], rounds=2))
        self.assertEqual((second["round"], second["budget"]), (1, 2))
        self.assertIn("correction round 2 of 2", second["draft"])
        exhausted = self.report(self.record([], rounds=3))
        self.assertTrue(exhausted["budget_exhausted"])
        self.assertNotIn("draft", exhausted)

    def test_self_check_drafts_nothing(self) -> None:
        self.write("src/other/X.ts", "x\n")
        report = self.report(self.record([]), self_check=True)
        self.assertEqual(report["mechanical"], "FAIL")
        self.assertNotIn("draft", report)

    def test_record_without_base_is_an_error(self) -> None:
        data = self.record([])
        data["base"] = None
        with self.assertRaises(gate.GateError):
            self.report(data)

    def test_render_mentions_every_part(self) -> None:
        self.write("src/other/X.ts", "x\n")
        text = gate.render(self.report(self.record([])))
        self.assertIn("GATE  run_1", text)
        self.assertIn("[FAIL] scope", text)
        self.assertIn("JUDGMENT", text)
        self.assertIn("MECHANICAL: FAIL  -> do not accept", text)
        self.assertIn("draft correction", text)


class ScopeTestsWarnTests(RepoFixture):
    """Test files outside SCOPE warn on their own line instead of failing scope."""

    REAL_STRAY_TESTS = [
        "src/components/bench/copilot/composerKeys.test.ts",
        "tests/conftest.py",
        "engine/stage/test/index.test.mjs",
        "services/core/test/t09-repositories.mssql.test.ts",
    ]

    def test_only_test_files_outside_scope_warn_and_stay_pass(self) -> None:
        for rel in self.REAL_STRAY_TESTS:
            self.write(rel, "x\n")
        report = self.report(self.record([]))
        scope, stray = self.by_name(report, "scope")[0], self.by_name(report, "scope-tests")[0]
        self.assertEqual((scope["status"], stray["status"]), ("PASS", "WARN"))
        self.assertIn("4 test file(s) outside it", scope["detail"])
        self.assertIn("4 test files outside SCOPE (check they belong to this task)", stray["detail"])
        self.assertEqual(stray["lines"], sorted(self.REAL_STRAY_TESTS))
        self.assertEqual(report["mechanical"], "PASS")
        self.assertNotIn("draft", report)

    def test_mixed_outside_files_fail_scope_and_warn_about_the_tests(self) -> None:
        self.write("src/other/X.ts", "x\n")
        self.write("tests/test_new.py", "x\n")
        report = self.report(self.record([]))
        scope, stray = self.by_name(report, "scope")[0], self.by_name(report, "scope-tests")[0]
        self.assertEqual((scope["status"], scope["lines"]), ("FAIL", ["src/other/X.ts"]))
        self.assertEqual((stray["status"], stray["lines"]), ("WARN", ["tests/test_new.py"]))
        self.assertEqual(report["mechanical"], "FAIL")
        self.assertIn("- scope-tests: 1 test files outside SCOPE (check they belong to this task)", report["draft"])

    def test_test_file_matching_do_not_still_fails(self) -> None:
        self.write("tests/test_new.py", "x\n")
        report = self.report(self.record([], do_not=["tests/"]))
        self.assertEqual(self.by_name(report, "do-not")[0]["status"], "FAIL")
        self.assertEqual(self.by_name(report, "scope-tests")[0]["status"], "WARN")
        self.assertEqual(report["mechanical"], "FAIL")

    def test_no_stray_tests_no_scope_tests_check(self) -> None:
        self.write("src/hero/Hero.test.ts", "it('more', () => {})\n")
        report = self.report(self.record([]))
        self.assertEqual(self.by_name(report, "scope-tests"), [])
        self.assertEqual(self.by_name(report, "scope")[0]["status"], "PASS")


class WorkerRanVerifyTests(unittest.TestCase):
    @staticmethod
    def command(summary: str, at_ms: int = 2000) -> SimpleNamespace:
        return SimpleNamespace(kind="command", summary=summary, at_ms=at_ms)

    def test_exact_redirection_and_clipped_commands_match(self) -> None:
        ran = [
            self.command("npm run lint"),
            self.command("npm run lint 2>&1 | tail -5"),
            self.command('python -m unittest discover -s tests -p "test_gate.py" -> OK'),
            self.command("npm   run\tlint"),  # whitespace is collapsed on both sides
        ]
        verify = ["npm  run lint", "python -m unittest discover -s tests -p \"test_gate.py\""]
        self.assertEqual(gate.worker_ran_verify(verify, ran, 1000), [])

    def test_clipped_summary_matches_on_the_first_three_words(self) -> None:
        clipped = self.command("python -m unittest discover -s tests -p test_very_long_na")
        verify = ["python -m unittest discover -s tests -p test_very_long_name_file.py"]
        self.assertEqual(gate.worker_ran_verify(verify, [clipped], 1000), [])

    def test_other_commands_do_not_match(self) -> None:
        ran = [self.command("npm run build"),
               SimpleNamespace(kind="file_edit", summary="npm run lint", at_ms=2000)]
        self.assertEqual(gate.worker_ran_verify(["npm run lint"], ran, 1000), ["npm run lint"])

    def test_commands_before_since_ms_are_ignored(self) -> None:
        ran = [self.command("npm run lint", at_ms=999)]
        self.assertEqual(gate.worker_ran_verify(["npm run lint"], ran, 1000), ["npm run lint"])
        self.assertEqual(gate.worker_ran_verify(["npm run lint"], ran, 999), [])

    def test_quoted_executable_path_matches(self) -> None:
        ran = [self.command(r'"C:\X\python.exe" -m pytest -q 2>&1 | tail -5')]
        self.assertEqual(gate.worker_ran_verify([r"C:\X\python.exe -m pytest -q"], ran, 1000), [])
        forward = [self.command('"C:/X/python.exe" -m pytest -q 2>&1 | tail -3')]
        self.assertEqual(gate.worker_ran_verify([r"C:\X\python.exe -m pytest -q"], forward, 1000), [])

    def test_env_assignment_prefix_matches(self) -> None:
        ran = [self.command(r'PYTHONIOENCODING=utf-8 "C:\X\Python.EXE" -m pytest -q > /tmp/pytest.log')]
        self.assertEqual(gate.worker_ran_verify([r"c:\x\python.exe -m pytest -q"], ran, 1000), [])

    def test_unrelated_command_is_still_missing(self) -> None:
        ran = [self.command("npx biome check src")]
        self.assertEqual(gate.worker_ran_verify(["npm run lint"], ran, 1000), ["npm run lint"])

    def test_partial_mismatch_lists_only_the_missing(self) -> None:
        ran = [self.command("npm run lint")]
        self.assertEqual(gate.worker_ran_verify(["npm run lint", "npm test"], ran, 0), ["npm test"])


class WorkerVerifyJudgmentTests(RepoFixture):
    """build_report turns a worker session that never ran VERIFY into JUDGMENT lines."""

    MISSING_ALL = "the worker's session shows none of the VERIFY commands being run (check its REPORT claims)"

    @staticmethod
    def ran(*summaries: str) -> object:
        def reader(session_id: str) -> list[object]:
            return [SimpleNamespace(kind="command", summary=s, at_ms=9000) for s in summaries]

        return reader

    def verify_lines(self, report: dict) -> list[str]:
        return [j for j in report["judgment"] if "VERIFY commands being run" in j]

    def test_reader_gets_the_thread_id_and_missing_all_adds_the_line(self) -> None:
        seen: list[str] = []

        def reader(session_id: str) -> list[object]:
            seen.append(session_id)
            return [SimpleNamespace(kind="command", summary="git status", at_ms=9000)]

        report = self.report(self.record(["npm run lint", "npm test"]), activity_reader=reader, verify=False)
        self.assertEqual(seen, ["sess_abcd1234"])
        self.assertEqual(self.verify_lines(report), [self.MISSING_ALL])
        self.assertEqual(report["mechanical"], "PASS")  # a judgment line never fails the gate

    def test_some_missing_lists_only_those_commands(self) -> None:
        report = self.report(self.record(["npm run lint", "npm test"]),
                             activity_reader=self.ran("npm run lint"), verify=False)
        self.assertEqual(self.verify_lines(report),
                         ["the worker's session does not show these VERIFY commands being run: npm test"])

    def test_all_ran_or_reader_error_adds_nothing(self) -> None:
        report = self.report(self.record(["npm run lint", "npm test"]),
                             activity_reader=self.ran("npm run lint", "npm test"), verify=False)
        self.assertEqual(self.verify_lines(report), [])

        def broken(session_id: str) -> list[object]:
            raise RuntimeError("no db")

        report = self.report(self.record(["npm test"]), activity_reader=broken, verify=False)
        self.assertEqual(self.verify_lines(report), [])

    def test_since_round_start_ignores_commands_from_earlier_rounds(self) -> None:
        def reader(session_id: str) -> list[object]:
            return [SimpleNamespace(kind="command", summary="npm test", at_ms=2000)]

        late = self.record(["npm test"])
        late["roundStartedAt"] = 5000
        self.assertEqual(self.verify_lines(self.report(late, activity_reader=reader, verify=False)), [self.MISSING_ALL])
        early = self.record(["npm test"])
        early["roundStartedAt"] = 1000
        self.assertEqual(self.verify_lines(self.report(early, activity_reader=reader, verify=False)), [])

    def test_record_without_a_thread_adds_nothing(self) -> None:
        report = self.report(self.record(["npm test"], thread=None),
                             activity_reader=self.ran(), verify=False)
        self.assertEqual(self.verify_lines(report), [])


class CheckVerifyShellTests(unittest.TestCase):
    """check_verify routes POSIX-only commands through Git Bash on Windows, and
    leaves everything else exactly on the cmd.exe path (fake runner, fake finder)."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.finder_calls: list[None] = []

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def checked(self, command: str, *, os_name: str, bash: str | None,
                exit_code: int = 0) -> tuple[list[dict], list[dict]]:
        calls: list[dict] = []

        def runner(argv: object, **kwargs: object) -> object:
            calls.append({"argv": argv, **kwargs})
            return subprocess.CompletedProcess(argv, exit_code, "out", "")

        def finder() -> str | None:
            self.finder_calls.append(None)
            return bash

        real_name = os.name
        os.name = os_name  # gate reads os.name to pick the Windows bash path
        try:
            checks = gate.check_verify([command], self._tmp.name, self.root / "logs", "t1", 60,
                                       run=runner, bash_finder=finder)
        finally:
            os.name = real_name
        return checks, calls

    def test_windows_posix_command_runs_through_bash(self) -> None:
        checks, calls = self.checked("rm -rf .next", os_name="nt", bash="C:/Git/bin/bash.exe")
        self.assertEqual(calls[0]["argv"], ["C:/Git/bin/bash.exe", "-c", "rm -rf .next"])
        self.assertIs(calls[0]["shell"], False)
        self.assertEqual(calls[0]["stdin"], subprocess.DEVNULL)
        self.assertEqual(calls[0]["cwd"], self._tmp.name)
        self.assertEqual(checks[0]["status"], "PASS")
        self.assertIn("(via bash)", checks[0]["detail"])

    def test_windows_cmd_command_runs_through_shell_as_before(self) -> None:
        checks, calls = self.checked("npm test", os_name="nt", bash="C:/Git/bin/bash.exe")
        self.assertEqual(calls[0]["argv"], "npm test")
        self.assertIs(calls[0]["shell"], True)
        self.assertEqual(calls[0]["stdin"], subprocess.DEVNULL)
        self.assertEqual(self.finder_calls, [])
        self.assertEqual(checks[0]["status"], "PASS")
        self.assertNotIn("via bash", checks[0]["detail"])

    def test_windows_posix_without_bash_keeps_the_fail_and_adds_the_hint(self) -> None:
        checks, calls = self.checked("MEBJALOR_E2E_PORT=4541 npm run test:e2e", os_name="nt", bash=None, exit_code=1)
        self.assertEqual(calls[0]["argv"], "MEBJALOR_E2E_PORT=4541 npm run test:e2e")
        self.assertIs(calls[0]["shell"], True)
        self.assertEqual(checks[0]["status"], "FAIL")
        self.assertEqual(checks[0]["lines"][-1], gate.POSIX_HINT)
        self.assertIn("install Git for Windows", checks[0]["lines"][-1])

    def test_non_windows_is_unchanged(self) -> None:
        checks, calls = self.checked("rm -rf .next", os_name="posix", bash="C:/Git/bin/bash.exe")
        self.assertEqual(calls[0]["argv"], "rm -rf .next")
        self.assertIs(calls[0]["shell"], True)
        self.assertEqual(calls[0]["stdin"], subprocess.DEVNULL)
        self.assertEqual(self.finder_calls, [])
        self.assertEqual(checks[0]["status"], "PASS")
        self.assertNotIn("via bash", checks[0]["detail"])


class FindGitBashTests(unittest.TestCase):
    def test_derives_bash_from_git_exec_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core = Path(tmp) / "mingw64" / "libexec" / "git-core"
            core.mkdir(parents=True)
            bash = Path(tmp) / "bin" / "bash.exe"
            bash.parent.mkdir(parents=True)
            bash.write_bytes(b"")

            def runner(argv: object, **kwargs: object) -> object:
                return subprocess.CompletedProcess(argv, 0, str(core) + "\n", "")

            self.assertEqual(Path(gate.find_git_bash(run=runner)), bash)

    def test_program_files_fallback_when_git_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bash = Path(tmp) / "Git" / "bin" / "bash.exe"
            bash.parent.mkdir(parents=True)
            bash.write_bytes(b"")
            saved = os.environ.get("ProgramFiles")
            os.environ["ProgramFiles"] = tmp
            try:

                def runner(argv: object, **kwargs: object) -> object:
                    raise OSError("no git")

                self.assertEqual(Path(gate.find_git_bash(run=runner)), bash)
            finally:
                if saved is None:
                    os.environ.pop("ProgramFiles", None)
                else:
                    os.environ["ProgramFiles"] = saved

    def test_system32_is_never_returned(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core = Path(tmp) / "System32" / "libexec" / "git-core"
            core.mkdir(parents=True)
            bash = Path(tmp) / "System32" / "bin" / "bash.exe"
            bash.parent.mkdir(parents=True)
            bash.write_bytes(b"")
            saved = os.environ.get("ProgramFiles")
            os.environ["ProgramFiles"] = tmp  # no Git here either, so nothing else matches
            try:

                def runner(argv: object, **kwargs: object) -> object:
                    return subprocess.CompletedProcess(argv, 0, str(core) + "\n", "")

                self.assertIsNone(gate.find_git_bash(run=runner))
            finally:
                if saved is None:
                    os.environ.pop("ProgramFiles", None)
                else:
                    os.environ["ProgramFiles"] = saved


class VerifyQueueTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.lock = Path(self._tmp.name) / "q" / "verify.lock"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_takes_and_releases_the_lock(self) -> None:
        with gate.verify_queue(self.lock, 60) as q:
            self.assertTrue(self.lock.exists())
            self.assertEqual(q, {"waited": 0.0, "held": True})
        self.assertFalse(self.lock.exists())

    def test_waits_for_a_holder_then_gives_up_and_runs(self) -> None:
        self.lock.parent.mkdir(parents=True)
        self.lock.write_text("123 0", encoding="utf-8")
        now = [0.0]
        with gate.verify_queue(self.lock, 5, sleep=lambda s: now.__setitem__(0, now[0] + s),
                               clock=lambda: now[0]) as q:
            self.assertEqual(q["held"], False)
            self.assertGreaterEqual(q["waited"], 5)
        self.assertTrue(self.lock.exists())  # someone else's lock is left alone

    def test_stale_lock_is_taken_over(self) -> None:
        self.lock.parent.mkdir(parents=True)
        self.lock.write_text("123 0", encoding="utf-8")
        old = time.time() - gate.QUEUE_STALE_SECONDS - 60
        os.utime(self.lock, (old, old))
        with gate.verify_queue(self.lock, 5) as q:
            self.assertTrue(q["held"])

    def test_zero_wait_skips_the_queue(self) -> None:
        with gate.verify_queue(self.lock, 0) as q:
            self.assertEqual(q["held"], False)
        self.assertFalse(self.lock.exists())


class ResolveRecordTests(RepoFixture):
    def test_by_run_thread_prefix_and_cwd(self) -> None:
        self.record([], run_id="run_a", thread="sess_aaaa1111")
        self.record([], run_id="run_b", thread="sess_bbbb2222")
        # Both files can share one mtime tick on Windows; "newest" must not depend on write speed.
        older = compat.state_dir(self.env) / "run_a.json"
        os.utime(older, (older.stat().st_atime, older.stat().st_mtime - 10))
        for ident, expected in (("run_a", "run_a"), ("sess_bbbb2222", "run_b"), ("sess_aaaa", "run_a"), ("bbbb2", "run_b")):
            _path, data = gate.resolve_record(self.env, ident, str(self.repo))
            self.assertEqual(data["runIds"], [expected], ident)
        _path, data = gate.resolve_record(self.env, None, str(self.repo))  # newest for this folder
        self.assertEqual(data["runIds"], ["run_b"])

    def test_errors(self) -> None:
        with self.assertRaises(gate.GateError):
            gate.resolve_record(self.env, None, str(self.repo))  # no records at all
        self.record([], run_id="run_a", thread="sess_aaaa1111")
        self.record([], run_id="run_b", thread="sess_aaaa2222")
        with self.assertRaises(gate.GateError):
            gate.resolve_record(self.env, "nothing", str(self.repo))
        with self.assertRaises(gate.GateError):
            gate.resolve_record(self.env, "sess_aaaa", str(self.repo))  # ambiguous
        with self.assertRaises(gate.GateError):
            gate.resolve_record(self.env, None, str(self.root))  # no record for that folder


class RunCommandTests(RepoFixture):
    def args(self, **over: object) -> SimpleNamespace:
        base = dict(ident="run_1", self_check=False, no_verify=True, no_queue=False, verify_timeout=60,
                    accept=None, reject=None, override=None, json=False)
        base.update(over)
        return SimpleNamespace(**base)

    def call(self, **over: object) -> tuple[int, str]:
        out = io.StringIO()
        old = os.getcwd()
        os.chdir(self.repo)
        try:
            code = gate.run(self.args(**over), env=self.env, out=out)
        finally:
            os.chdir(old)
        return code, out.getvalue()

    def saved(self) -> dict:
        return json.loads((compat.state_dir(self.env) / "run_1.json").read_text(encoding="utf-8"))

    def test_pass_then_accept_records_a_verdict(self) -> None:
        self.record([])
        self.write("src/hero/Hero.ts", "export const hero = 2\n")
        code, text = self.call(accept="title checked")
        self.assertEqual(code, 0)
        self.assertIn("recorded: accept", text)
        [verdict] = self.saved()["verdicts"]
        self.assertEqual((verdict["verdict"], verdict["note"], verdict["mechanical"], verdict["round"]),
                         ("accept", "title checked", "PASS", 0))

    def test_accepting_a_failed_check_needs_an_override(self) -> None:
        self.record([])
        self.write("src/other/X.ts", "x\n")
        code, _ = self.call(accept="")
        self.assertEqual(code, 2)
        self.assertEqual(self.saved()["verdicts"], [])
        code, _ = self.call(accept="ok", override="spec allows it")
        self.assertEqual(code, 1)  # the check itself still failed
        self.assertEqual(self.saved()["verdicts"][0]["override"], "spec allows it")

    def test_reject_records_and_exit_code_follows_the_check(self) -> None:
        self.record([])
        self.write("src/other/X.ts", "x\n")
        code, text = self.call(reject="out of scope")
        self.assertEqual(code, 1)
        self.assertIn("recorded: reject", text)
        self.assertEqual(self.saved()["verdicts"][0]["verdict"], "reject")

    def test_self_check_and_plain_run_record_nothing(self) -> None:
        self.record([])
        self.call(self_check=True)
        self.call()
        self.assertEqual(self.saved()["verdicts"], [])

    def test_json_output(self) -> None:
        self.record([])
        code, text = self.call(json=True)
        data = json.loads(text)
        self.assertEqual((code, data["mechanical"], data["run"]), (0, "PASS", "run_1"))

    def test_unknown_run_exit_code_two(self) -> None:
        self.record([])
        code, _ = self.call(ident="run_zzz")
        self.assertEqual(code, 2)


class ReuseGateResultTests(RepoFixture):
    """`--accept` right after a gate must not run the same VERIFY on the same code again."""

    args, call, saved = RunCommandTests.args, RunCommandTests.call, RunCommandTests.saved

    def setUp(self) -> None:
        super().setUp()
        self.count = self.root / "count.txt"  # outside the repo: counting must not change the code
        self.fail = self.root / "fail.txt"
        script = self.root / "verify.py"
        script.write_text(
            "import pathlib, sys\n"
            f"p = pathlib.Path({str(self.count)!r})\n"
            "p.write_text((p.read_text() if p.exists() else '') + 'x')\n"
            f"sys.exit(1 if pathlib.Path({str(self.fail)!r}).exists() else 0)\n", encoding="utf-8")
        self.command = f"{PY} {script.as_posix()}"
        self.write("src/hero/Hero.ts", "export const hero = 2\n")
        self.record([self.command])

    def runs(self) -> int:
        return len(self.count.read_text()) if self.count.exists() else 0

    def test_accept_uses_the_result_of_the_same_code(self) -> None:
        self.assertEqual(self.call(no_verify=False)[0], 0)
        code, text = self.call(no_verify=False, accept="read the diff")
        self.assertEqual((code, self.runs()), (0, 1))
        self.assertIn("not run again", text)
        self.assertIn("[PASS] verify", text)
        self.assertEqual(self.saved()["verdicts"][0]["mechanical"], "PASS")

    def test_changed_code_is_checked_again(self) -> None:
        self.call(no_verify=False)
        for n, change in enumerate((
            lambda: self.write("src/hero/Hero.ts", "export const hero = 3\n"),  # tracked, uncommitted
            lambda: self.write("src/hero/New.ts", "a\n"),  # a new file
            lambda: self.write("src/hero/New.ts", "b\n"),  # same name, other content
            lambda: (self.git("add", "-A"), self.git("commit", "-q", "-m", "x")),  # another HEAD
        ), start=2):
            change()
            self.call(no_verify=False, accept="ok")
            self.assertEqual(self.runs(), n)

    def test_plain_gate_always_runs_verify(self) -> None:
        self.call(no_verify=False)
        self.call(no_verify=False)
        self.assertEqual(self.runs(), 2)

    def test_another_round_is_checked_again(self) -> None:
        self.call(no_verify=False)
        data = self.saved()
        data["rounds"] = 2
        data["runIds"].append("run_2")
        compat.save_record(compat.state_dir(self.env) / "run_1.json", data)
        self.call(ident="run_2", no_verify=False, accept="ok")
        self.assertEqual(self.runs(), 2)

    def test_a_failed_result_is_retried_unless_overridden(self) -> None:
        self.fail.write_text("x")
        self.call(no_verify=False)
        self.fail.unlink()  # the machine was the problem, not the code
        self.assertEqual(self.call(no_verify=False, accept="ok")[0], 0)
        self.assertEqual(self.runs(), 2)

    def test_an_override_uses_the_failed_result(self) -> None:
        self.fail.write_text("x")
        self.call(no_verify=False)
        code, _ = self.call(no_verify=False, accept="ok", override="flaky machine")
        self.assertEqual((code, self.runs()), (1, 1))
        self.assertEqual(self.saved()["verdicts"][0]["mechanical"], "FAIL")

    def test_no_verify_accept_keeps_the_proven_result(self) -> None:
        proof = {"n": 1, "text": "works", "proof": f"`{self.command}`", "kind": "command",
                 "commands": [self.command], "tests": [], "gate": []}
        data = self.saved()
        data["contract"].update(acceptance=[proof], version=2)
        compat.save_record(compat.state_dir(self.env) / "run_1.json", data)
        self.call(no_verify=False)
        self.assertEqual(self.saved()["lastGate"]["dod"]["passed"], 1)
        self.call(no_verify=True)  # a quick look must not turn a proven criterion into INCONCLUSIVE
        self.assertEqual(self.saved()["lastGate"]["dod"]["passed"], 1)
        code, _ = self.call(no_verify=True, accept="ok")
        self.assertEqual((code, self.runs()), (0, 1))
        self.assertEqual(self.saved()["verdicts"][0]["verdict"], "accept")

    def test_code_changed_while_verify_ran_is_not_reused(self) -> None:
        target = (self.repo / "src/hero/Hero.ts").as_posix()
        (self.root / "verify.py").write_text(
            f"import pathlib\np = pathlib.Path({str(self.count)!r})\n"
            "p.write_text((p.read_text() if p.exists() else '') + 'x')\n"
            f"pathlib.Path({target!r}).write_text('edit ' + p.read_text())\n", encoding="utf-8")
        self.call(no_verify=False)
        self.call(no_verify=False, accept="ok")
        self.assertEqual(self.runs(), 2)

    def same_code(self, change) -> bool:
        """Whether a change leaves the fingerprint as it was (None never counts as the same)."""
        before = gate.code_fingerprint(self.saved(), str(self.repo), None)
        self.assertIsNotNone(before)
        change()
        return gate.code_fingerprint(self.saved(), str(self.repo), None) == before

    def test_changes_the_plain_diff_hides_are_seen(self) -> None:
        hero = self.repo / "src/hero/Hero.ts"
        kept = hero.read_bytes()

        def stage_other_content() -> None:
            stat = hero.stat()
            hero.write_bytes(b"staged only\n")
            self.git("add", "src/hero/Hero.ts")
            hero.write_bytes(kept)
            os.utime(hero, ns=(stat.st_atime_ns, stat.st_mtime_ns))

        self.assertFalse(self.same_code(stage_other_content))
        self.git("update-index", "--assume-unchanged", "package.json")
        self.assertFalse(self.same_code(lambda: self.write("package.json", '{"hidden": true}\n')))
        self.git("config", "core.autocrlf", "true")
        test_file = self.repo / "src/hero/Hero.test.ts"
        text = test_file.read_bytes().replace(b"\r\n", b"\n")
        self.assertFalse(self.same_code(lambda: test_file.write_bytes(text if b"\r\n" in test_file.read_bytes() else text.replace(b"\n", b"\r\n"))))

    def test_a_link_pointing_elsewhere_is_seen(self) -> None:
        for name in ("a", "b"):
            self.write(f"{name}/run.txt", "same\n")
        link = self.repo / "entry"
        try:
            link.symlink_to(Path("a") / "run.txt")
        except OSError:
            self.skipTest("symlinks need a privilege on this machine")

        def retarget() -> None:
            link.unlink()
            link.symlink_to(Path("b") / "run.txt")

        self.assertFalse(self.same_code(retarget))

    def test_code_changed_during_verify_is_said(self) -> None:
        real = gate.build_report

        def edit_meanwhile(*args: object, **kw: object) -> dict:
            report = real(*args, **kw)
            self.write("src/hero/Hero.ts", "export const hero = 9\n")
            return report

        gate.build_report = edit_meanwhile
        try:
            with contextlib.redirect_stderr(io.StringIO()) as err:
                self.call(no_verify=False)
        finally:
            gate.build_report = real
        self.assertIn("changed while VERIFY ran", err.getvalue())
        self.assertNotIn("code", self.saved()["lastGate"])

    def test_what_cannot_be_read_whole_is_never_reused(self) -> None:
        nested = self.repo / "vendor"
        nested.mkdir()
        subprocess.run(["git", "init", "-q", str(nested)], check=True)
        subprocess.run(["git", "-C", str(nested), "commit", "-q", "--allow-empty", "-m", "x"], check=True)
        self.assertIsNone(gate.code_fingerprint(self.saved(), str(self.repo), None))  # untracked checkout
        self.git("add", "vendor")
        self.assertIsNone(gate.code_fingerprint(self.saved(), str(self.repo), None))  # tracked as a submodule

    def test_code_changed_while_deciding_records_nothing(self) -> None:
        self.call(no_verify=False)
        real = gate.build_report

        def edit_meanwhile(*args: object, **kw: object) -> dict:
            report = real(*args, **kw)
            self.write("src/hero/Hero.ts", "export const hero = 9\n")
            return report

        gate.build_report = edit_meanwhile
        try:
            code, _ = self.call(no_verify=False, accept="ok")
        finally:
            gate.build_report = real
        self.assertEqual((code, self.saved()["verdicts"]), (2, []))

    def test_an_earlier_run_id_does_not_settle_the_correction(self) -> None:
        compat.update_record(compat.state_dir(self.env) / "run_1.json",
                             lambda d: d.update(rounds=2, runIds=["run_1", "run_9"]))
        compat.update_record(compat.state_dir(self.env) / "run_1.json",
                             lambda d: d.update(runIds=["run_1", "run_9"]))
        self.assertEqual(self.call(accept="ok")[0], 2)
        compat.update_record(compat.state_dir(self.env) / "run_1.json",
                             lambda d: d.update(runIds=["run_1abc", "run_9"]))
        self.assertEqual(self.call(ident="run_1a", accept="ok")[0], 2)  # a short id of the earlier run
        self.assertEqual(self.saved()["verdicts"], [])
        self.assertEqual(self.call(ident="run_9", accept="ok")[0], 0)
        self.assertEqual(self.saved()["verdicts"][0]["round"], 1)

    def test_self_check_never_records_a_verdict(self) -> None:
        self.assertEqual(self.call(self_check=True, accept="ok")[0], 2)
        self.assertEqual(self.saved()["verdicts"], [])

    def test_a_verdict_recorded_while_a_gate_runs_survives(self) -> None:
        path = compat.state_dir(self.env) / "run_1.json"
        real = gate.build_report

        def slow_gate(*args: object, **kw: object) -> dict:
            gate.build_report = real
            self.call(no_verify=True, reject="wrong")  # decided while the first gate still works
            return real(*args, **kw)

        gate.build_report = slow_gate
        self.call(no_verify=False)
        self.assertEqual([v["verdict"] for v in self.saved()["verdicts"]], ["reject"])
        gate.store_last_gate(path, {"round": 0, "run": "run_1", "mechanical": "PASS"})
        self.assertEqual([v["verdict"] for v in self.saved()["verdicts"]], ["reject"])
        self.assertEqual(self.saved()["lastGate"]["mechanical"], "PASS")


class WiringTests(unittest.TestCase):
    def test_parser_accepts_gate(self) -> None:
        zcrew = _load("zcrew")
        parser = zcrew.build_parser()
        args = parser.parse_args(["gate", "sess_ab", "--self", "--no-verify", "--accept", "fine"])
        self.assertEqual((args.command, args.ident, args.self_check, args.no_verify, args.accept),
                         ("gate", "sess_ab", True, True, "fine"))
        self.assertTrue(parser.parse_args(["gate", "--no-queue"]).no_queue)
        bare = parser.parse_args(["gate", "--reject"])
        self.assertEqual((bare.ident, bare.reject, bare.accept), (None, "", None))
        self.assertEqual(zcrew._load_sibling("gate").__name__ != "", True)


if __name__ == "__main__":
    unittest.main()


class MovedHeadTests(RepoFixture):
    """Issue #2: commits added to the worker's folder after agent-start (a merge, a fast-forward)
    were counted as the worker's changes, so scope failed for files it never touched."""

    def commit_other(self, rel: str = "docs/other.md") -> None:
        self.write(rel, "from another branch\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "merged from elsewhere")

    def test_files_from_commits_after_the_base_are_not_the_workers(self) -> None:
        data = self.record([])
        self.commit_other()
        self.write("src/hero/Hero.ts", "export const hero = 2\n")
        report = self.report(data)
        self.assertEqual(report["changed"], ["src/hero/Hero.ts"])
        self.assertEqual(self.by_name(report, "scope")[0]["status"], "PASS")
        [history] = self.by_name(report, "history")
        self.assertEqual(history["status"], "WARN")
        self.assertIn("1 commits", history["detail"])
        self.assertEqual(history["lines"], ["docs/other.md"])
        self.assertEqual(report["mechanical"], "PASS")

    def test_without_new_commits_nothing_changes(self) -> None:
        data = self.record([])
        self.write("src/hero/Hero.ts", "export const hero = 2\n")
        report = self.report(data)
        self.assertEqual(self.by_name(report, "history"), [])
        self.assertEqual(report["changed"], ["src/hero/Hero.ts"])

    def test_out_of_scope_edit_still_fails_after_the_head_moved(self) -> None:
        data = self.record([])
        self.commit_other()
        self.write("package.json", '{"x": 1}\n')
        report = self.report(data)
        self.assertEqual(self.by_name(report, "do-not")[0]["status"], "FAIL")
        self.assertEqual(report["mechanical"], "FAIL")
        self.assertNotIn("history", report["draft"])  # the worker is not asked to fix the commander's commits

    def test_forced_base_restores_the_old_behaviour(self) -> None:
        data = self.record([])
        self.commit_other()
        report = self.report(data, base_override=self.base)
        self.assertEqual(report["changed"], ["docs/other.md"])
        self.assertEqual(self.by_name(report, "scope")[0]["status"], "FAIL")
        self.assertEqual(self.by_name(report, "history"), [])

    def test_base_that_is_not_an_ancestor_warns_and_keeps_the_recorded_base(self) -> None:
        self.write("src/hero/Hero.ts", "export const hero = 3\n")
        self.git("commit", "-q", "-a", "-m", "second")
        data = self.record([])
        data["base"] = self.git("rev-parse", "HEAD").strip()
        self.git("reset", "-q", "--hard", self.base)  # history rewritten: the recorded base is gone from HEAD
        self.write("src/hero/Hero.ts", "export const hero = 4\n")
        report = self.report(data)
        [history] = self.by_name(report, "history")
        self.assertEqual(history["status"], "WARN")
        self.assertIn("not an ancestor", history["detail"])
        self.assertEqual(report["changed"], ["src/hero/Hero.ts"])

    def test_cli_accepts_a_base_flag(self) -> None:
        self.record([])
        self.commit_other()
        out = io.StringIO()
        old = os.getcwd()
        os.chdir(self.repo)
        try:
            args = SimpleNamespace(ident="run_1", self_check=False, no_verify=True, no_queue=False, verify_timeout=60,
                                   accept=None, reject=None, override=None, json=True, base=self.base)
            gate.run(args, env=self.env, out=out)
        finally:
            os.chdir(old)
        self.assertEqual(json.loads(out.getvalue())["changed"], ["docs/other.md"])
