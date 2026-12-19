"""Contract v2: the prompt store, zcrew lint, per-criterion gate verdicts and zcrew contract."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import test_gate as tg  # RepoFixture only: no test class is imported into this module

gate = tg.gate
compat = tg.compat
lint_cli = tg._load("lint")
contract_cli = tg._load("contract_view")
PY = sys.executable

V2 = """OBJECTIVE
Stop B renaming A's files.

PROMISE
- P-041 a user keeps files that survive deleting a chat

TYPE: bug

SCOPE
- `src/hero/**`

DO NOT
- touch `package.json`

ACCEPTANCE CRITERIA
1. B cannot rename A's file; the check fails before the fix - proof: test test_rename_denied
2. Restart keeps the file - proof: `git status`
3. No test removed or skipped - proof: gate tests
4. The ADR says why - proof: docs/adr/0007 explains the choice

VERIFY
- `git status`
"""


def without(text: str, heading: str) -> str:
    """V2 minus one section (its heading and its lines up to the next blank line)."""
    out, skip = [], False
    for line in text.splitlines():
        if line.startswith(heading):
            skip = True
            continue
        if skip and not line.strip():
            skip = False
            continue
        if not skip:
            out.append(line)
    return "\n".join(out) + "\n"


class ProofParseTests(unittest.TestCase):
    def ac(self, line: str) -> dict:
        return compat.parse_acceptance([line])[0]

    def test_each_proof_form(self) -> None:
        cases = [
            ("x - proof: test ws_rename_denied", ["ws_rename_denied"], [], [], "machine"),
            ("x — proof: `cargo test ws_survive`", [], ["cargo test ws_survive"], [], "machine"),
            ("x -> proof: `test ws_a` and `npm test`", ["ws_a"], ["npm test"], [], "machine"),
            ("x proof: test `ws_b`", ["ws_b"], [], [], "machine"),
            ("x - proof: test Suite.test_a, test tests/x.py::test_b",
             ["Suite.test_a", "tests/x.py::test_b"], [], [], "machine"),
            ("x - proof: gate tests", [], [], ["tests"], "machine"),
            ("x - proof: the test passes", [], [], [], "judgment"),  # prose names no test
            ("x - proof: `docs/adr/0007.md` exists", [], [], [], "judgment"),  # a file name is never run
            ("just a criterion", [], [], [], "none"),
        ]
        for line, tests, commands, gates, kind in cases:
            ac = self.ac(line)
            self.assertEqual((ac["tests"], ac["commands"], ac["gate"], ac["kind"]), (tests, commands, gates, kind), line)

    def test_text_and_proof_are_split(self) -> None:
        ac = self.ac("The title shows - proof: test test_title")
        self.assertEqual((ac["n"], ac["text"], ac["proof"]), (1, "The title shows", "test test_title"))

    def test_parse_contract_carries_v2_fields(self) -> None:
        c = compat.parse_contract(V2)
        self.assertEqual((c["version"], c["type"], len(c["acceptance"])), (2, "bug", 4))
        self.assertEqual(c["promise"], ["P-041 a user keeps files that survive deleting a chat"])
        self.assertEqual(compat.parse_contract("PROMISES:\n- P-1\n")["promise"], ["P-1"])  # alias
        self.assertEqual(compat.parse_contract("OBJECTIVE\nx\n")["version"], 1)


class LintTests(unittest.TestCase):
    def lint(self, text: str, **kw: object) -> dict:
        return compat.lint_contract(text, **kw)  # type: ignore[arg-type]

    def test_a_full_v2_contract_passes(self) -> None:
        report = self.lint(V2)
        self.assertTrue(report["ok"], report["errors"])
        self.assertEqual(report["kind"], "contract")
        self.assertEqual(len(report["warnings"]), 1)  # AC 4: judgment only
        self.assertIn("criterion 4 is proven by judgment only", report["warnings"][0])

    def test_each_missing_section_is_an_error(self) -> None:
        for heading in ("OBJECTIVE", "PROMISE", "TYPE", "SCOPE", "DO NOT", "ACCEPTANCE CRITERIA", "VERIFY"):
            report = self.lint(without(V2, heading))
            self.assertFalse(report["ok"], heading)
            self.assertIn(f"missing {heading}", report["errors"], heading)

    def test_a_v1_contract_fails(self) -> None:
        report = self.lint("OBJECTIVE\nAdd x.\n\nSCOPE\n- `src/**`\n\nDO NOT\n- `a/`\n\n"
                           "ACCEPTANCE CRITERIA\n1. It works.\n\nVERIFY\n- `npm test`\n")
        self.assertFalse(report["ok"])
        self.assertIn("missing PROMISE", report["errors"])
        self.assertIn("missing TYPE", report["errors"])
        self.assertTrue(any("criterion 1 has no proof" in e for e in report["errors"]))

    def test_criterion_without_proof_is_an_error(self) -> None:
        text = V2.replace("4. The ADR says why - proof: docs/adr/0007 explains the choice", "4. The ADR says why")
        self.assertTrue(any("criterion 4 has no proof" in e for e in self.lint(text)["errors"]))

    def test_promise_none_needs_a_reason(self) -> None:
        bare = V2.replace("- P-041 a user keeps files that survive deleting a chat", "none")
        self.assertTrue(any("none without a reason" in e for e in self.lint(bare)["errors"]))
        reason = V2.replace("- P-041 a user keeps files that survive deleting a chat", "none - internal refactor of the gate")
        self.assertTrue(self.lint(reason)["ok"])

    def test_type_must_be_known_and_evidence_must_match(self) -> None:
        self.assertTrue(any("TYPE 'rewrite' is not one of" in e for e in self.lint(V2.replace("TYPE: bug", "TYPE: rewrite"))["errors"]))
        no_repro = V2.replace("; the check fails before the fix", "")
        self.assertTrue(any("TYPE bug: a bug fix needs a repro" in e for e in self.lint(no_repro)["errors"]))
        refactor = no_repro.replace("TYPE: bug", "TYPE: refactor")
        self.assertTrue(any("TYPE refactor" in e for e in self.lint(refactor)["errors"]))
        pinned = refactor.replace("Restart keeps the file", "Output is identical to the pinned run")
        self.assertTrue(self.lint(pinned)["ok"], self.lint(pinned)["errors"])
        self.assertTrue(self.lint(no_repro.replace("TYPE: bug", "TYPE: docs"))["ok"])  # docs needs no special evidence

    def test_scope_and_verify_need_backticks(self) -> None:
        text = V2.replace("- `src/hero/**`", "- the hero folder").replace("- `git status`\n", "- run the tests\n")
        errors = self.lint(text)["errors"]
        self.assertIn("SCOPE has no `backticked` path, so zcrew gate cannot check it", errors)
        self.assertIn("VERIFY has no `backticked` command, so zcrew gate cannot run it", errors)

    def test_corrections_check_only_the_round_budget(self) -> None:
        fix = "REVIEW RESULT: FAIL (correction round 2 of 4)\n- tests: x"
        self.assertTrue(self.lint(fix)["ok"])
        self.assertTrue(self.lint(fix, corrections_so_far=1)["ok"])
        report = self.lint(fix, corrections_so_far=2)
        self.assertFalse(report["ok"])
        self.assertEqual(report["kind"], "correction")
        self.assertIn("start a new thread with a full contract", report["errors"][0])


class _Manager:
    def __init__(self) -> None:
        self.started: list[dict] = []
        self.counter = 0

    def start(self, args: dict) -> dict:
        self.started.append(dict(args))
        self.counter += 1
        return {"runId": f"run_{self.counter}", "status": "running", "revision": 1, "threadId": "sess_t1"}

    def close_run(self, run_id=None, *, thread_id=None) -> dict:  # noqa: ANN001
        return {"runId": run_id, "status": "closed", "revision": 2}


class ContractLintHookTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.work = self.root / "repo"
        self.work.mkdir()
        self.env = {"ZCODE_COMMANDER_STATE": str(self.root / "state"), "HOME": str(self.root), "USERPROFILE": str(self.root)}
        self._saved = dict(os.environ)
        os.environ.update(self.env)
        self._thread = compat.threading
        compat.threading = SimpleNamespace(Thread=lambda **kw: type("T", (), {"start": lambda self: None})())  # type: ignore[assignment]

    def tearDown(self) -> None:
        compat.threading = self._thread  # type: ignore[assignment]
        os.environ.clear()
        os.environ.update(self._saved)
        self._tmp.cleanup()

    def config(self, **values: object) -> None:
        (self.work / ".claude").mkdir(exist_ok=True)
        (self.work / ".claude" / "zcode-commander.json").write_text(json.dumps(values), encoding="utf-8")

    def manager(self) -> _Manager:
        cls = type("Manager", (_Manager,), {})
        compat.patch_run_hooks(cls, self.env)
        return cls()

    def records(self) -> list[dict]:
        return [json.loads(p.read_text(encoding="utf-8")) for p in compat.record_files(self.env)]

    def test_block_is_the_default_and_refuses_before_the_worker_starts(self) -> None:
        m = self.manager()
        with self.assertRaises(compat.ContractRefused) as caught:
            m.start({"prompt": "OBJECTIVE\nAdd x.\n", "cwd": str(self.work), "timeout": 1800})
        self.assertEqual(m.started, [])  # never sent to the worker
        self.assertEqual(caught.exception.code, "contract_lint")
        self.assertIn("missing PROMISE", caught.exception.message)
        self.assertIn("missing PROMISE", caught.exception.data["errors"])
        self.assertEqual(self.records(), [])

    def test_a_v2_contract_starts_and_keeps_the_commanders_text(self) -> None:
        m = self.manager()
        result = m.start({"prompt": V2, "cwd": str(self.work), "timeout": 1800})
        self.assertEqual(result["runId"], "run_1")
        self.assertIn("criterion 4 is proven by judgment only", " ".join(result["gate"]["warnings"]))
        self.assertIn("[zcrew] Time box:", m.started[0]["prompt"])  # the worker got the time-box sentence
        [record] = self.records()
        [entry] = record["prompts"]
        self.assertEqual((entry["round"], entry["runId"], entry["kind"], entry["text"]), (1, "run_1", "contract", V2))
        self.assertEqual(record["contract"]["version"], 2)

    def test_corrections_are_kept_per_round_and_the_third_is_refused(self) -> None:
        m = self.manager()
        m.start({"prompt": V2, "cwd": str(self.work), "timeout": 1800})
        for n in (1, 2):
            fix = f"REVIEW RESULT: FAIL (correction round {n} of 4)\n- AC 2: still failing"
            m.start({"prompt": fix, "cwd": str(self.work), "threadId": "sess_t1", "timeout": 1800})
        [record] = self.records()
        self.assertEqual([p["round"] for p in record["prompts"]], [1, 2, 3])
        self.assertEqual(record["prompts"][2]["text"], "REVIEW RESULT: FAIL (correction round 2 of 4)\n- AC 2: still failing")
        self.assertEqual([p["kind"] for p in record["prompts"]], ["contract", "correction", "correction"])
        with self.assertRaises(compat.ContractRefused) as caught:
            m.start({"prompt": "REVIEW RESULT: FAIL (correction round 3 of 4)", "cwd": str(self.work),
                     "threadId": "sess_t1", "timeout": 1800})
        self.assertIn("correction 3 on one thread", caught.exception.message)
        self.assertEqual(len(m.started), 3)

    def test_any_follow_up_counts_toward_the_thread_limit(self) -> None:
        m = self.manager()
        m.start({"prompt": V2, "cwd": str(self.work), "timeout": 1800})
        for text in ("please also cover the empty case", "and keep the old names"):
            m.start({"prompt": text, "cwd": str(self.work), "threadId": "sess_t1", "timeout": 1800})
        with self.assertRaises(compat.ContractRefused):
            m.start({"prompt": "one more thing", "cwd": str(self.work), "threadId": "sess_t1", "timeout": 1800})
        self.assertEqual(len(m.started), 3)

    def test_warn_starts_and_reports_the_errors(self) -> None:
        self.config(contractLint="warn")
        m = self.manager()
        result = m.start({"prompt": "OBJECTIVE\nAdd x.\n", "cwd": str(self.work), "timeout": 1800})
        self.assertEqual(len(m.started), 1)
        self.assertIn("contract v2: missing PROMISE", result["gate"]["warnings"])

    def test_off_checks_nothing_but_still_keeps_prompts(self) -> None:
        self.config(contractLint="off")
        m = self.manager()
        result = m.start({"prompt": "OBJECTIVE\nAdd x.\n", "cwd": str(self.work), "timeout": 1800})
        self.assertFalse(any("contract v2" in w for w in result["gate"].get("warnings", [])))
        self.assertEqual(self.records()[0]["prompts"][0]["text"], "OBJECTIVE\nAdd x.\n")

    def test_a_bad_setting_falls_back_to_block(self) -> None:
        self.config(contractLint="maybe")
        with self.assertRaises(compat.ContractRefused):
            self.manager().start({"prompt": "OBJECTIVE\nx\n", "cwd": str(self.work), "timeout": 1800})

    def test_long_prompts_are_cut_and_marked(self) -> None:
        entry = compat.prompt_entry(1, "r", "x" * (compat.PROMPT_MAX_CHARS + 5), 0)
        self.assertEqual((len(entry["text"]), entry["truncated"]), (compat.PROMPT_MAX_CHARS, True))
        self.assertNotIn("truncated", compat.prompt_entry(2, "r", "short", 0))

    def test_the_refusal_is_the_bridge_error_when_upstream_is_loaded(self) -> None:
        fake = SimpleNamespace(ControlPlaneError=type("ControlPlaneError", (RuntimeError,), {
            "__init__": lambda self, message, code="x", data=None: (RuntimeError.__init__(self, message),
                                                                     setattr(self, "code", code))[0]}))
        sys.modules["control_plane"] = fake  # type: ignore[assignment]
        try:
            err = compat.refusal_error("no", {})
            self.assertEqual((type(err).__name__, err.code), ("ControlPlaneError", "contract_lint"))
        finally:
            del sys.modules["control_plane"]


class AcceptanceGateTests(tg.RepoFixture):
    def v2_record(self, criteria: list[str], verify: list[str] | None = None, version: int = 2) -> dict:
        verify = verify or [f'"{PY}" -c "print(1)"']
        data = self.record(verify)
        sections = data["contract"]["sections"]
        sections["ACCEPTANCE CRITERIA"] = criteria
        if version == 2:
            sections["PROMISE"] = ["P-1 the hero shows"]
        data["contract"]["acceptance"] = compat.parse_acceptance(criteria)
        data["contract"]["version"] = version
        return data

    def by_n(self, report: dict) -> dict[int, dict]:
        return {ac["n"]: ac for ac in report["acceptance"]}

    def test_each_proof_kind_gets_its_own_verdict(self) -> None:
        self.write("src/hero/test_hero.py", "def test_title():\n    pass\n")
        verify = [f'"{PY}" -c "print(\'test_title ... ok\')"']
        data = self.v2_record([
            "Title shows - proof: test test_title",
            f'Runs - proof: `"{PY}" -c "print(2)"`',
            f'Fails - proof: `"{PY}" -c "import sys; sys.exit(3)"`',
            "No skips - proof: gate tests",
            "Looks right - proof: screenshot of the hero",
            "Ghost - proof: test test_not_written_anywhere",
            "Unnamed",
        ], verify=verify)
        report = self.report(data)
        acs = self.by_n(report)
        self.assertEqual([acs[n]["status"] for n in range(1, 8)],
                         ["PASS", "PASS", "FAIL", "PASS", "JUDGMENT", "FAIL", "INCONCLUSIVE"])
        self.assertIn("not in the code", acs[6]["detail"])
        self.assertEqual(report["dod"], {"passed": 3, "failed": 2, "inconclusive": 1, "judgment": 1, "total": 7})
        self.assertEqual(report["mechanical"], "FAIL")
        self.assertEqual(report["verdict"], "ISSUES")
        [acc] = self.by_name(report, "acceptance")
        self.assertEqual(acc["status"], "FAIL")
        self.assertIn("acceptance criterion 3 FAIL", report["draft"])
        self.assertIn("acceptance criterion 7 INCONCLUSIVE", report["draft"])
        # the SCOPE note without backticks stays a judgment item, as before
        self.assertEqual(report["judgment"], ["AC 5: Looks right (proof: screenshot of the hero)",
                                              "tests for Hero when needed"])

    def test_a_test_no_output_names_is_inconclusive_not_pass(self) -> None:
        self.write("src/hero/test_hero.py", "def test_title():\n    pass\n")
        report = self.report(self.v2_record(["Title shows - proof: test test_title"]))
        [ac] = report["acceptance"]
        self.assertEqual(ac["status"], "INCONCLUSIVE")
        self.assertIn("no VERIFY output says how it went", ac["detail"])
        self.assertEqual((report["mechanical"], report["verdict"]), ("PASS", "INCONCLUSIVE"))

    def test_a_named_test_that_fails_in_verify_fails(self) -> None:
        self.write("src/hero/test_hero.py", "def test_title():\n    pass\n")
        verify = [f'"{PY}" -c "import sys; print(\'FAIL: test_title\'); sys.exit(1)"']
        report = self.report(self.v2_record(["Title shows - proof: test test_title"], verify=verify))
        self.assertEqual(report["acceptance"][0]["status"], "FAIL")

    def test_skipped_and_unmarked_lines_are_never_a_pass(self) -> None:
        # review finding: a line that only names the test, in a command that exited 0, used to count as PASS
        self.write("src/hero/test_hero.py", "def test_title():\n    pass\n")
        cases = {
            "test_title (hero.Tests.test_title) ... skipped 'no db'": "INCONCLUSIVE",
            "test hero::test_title ... ignored": "INCONCLUSIVE",
            "src/hero/test_hero.py::test_title DESELECTED": "INCONCLUSIVE",
            "?? src/hero/test_title.py": "INCONCLUSIVE",
            "test_title (hero.Tests.test_title) ... ok": "PASS",
            "src/hero/test_hero.py::test_title PASSED": "PASS",
        }
        for line, expected in cases.items():
            verify = [f'"{PY}" -c "print({line!r})"']
            report = self.report(self.v2_record(["Title shows - proof: test test_title"], verify=verify))
            self.assertEqual(report["acceptance"][0]["status"], expected, line)

    def test_a_mention_outside_tests_is_not_a_test(self) -> None:
        self.write("docs/notes.md", "we should add test_title one day\n")
        report = self.report(self.v2_record(["Title shows - proof: test test_title"]))
        self.assertEqual(report["acceptance"][0]["status"], "FAIL")
        self.assertIn("not in the code", report["acceptance"][0]["detail"])

    def test_parametrized_ids_use_the_test_name(self) -> None:
        self.assertEqual(gate.test_leaf("tests/x.py::test_y[1]"), "test_y")
        self.assertEqual(gate.test_leaf("Suite.test_x"), "test_x")
        self.assertEqual(gate.test_leaf("`ws_a`"), "ws_a")

    def test_a_one_word_proof_is_never_run(self) -> None:
        ac = compat.parse_acceptance(["Flag is on - proof: read back value `true`"])[0]
        self.assertEqual((ac["commands"], ac["kind"]), ([], "judgment"))
        report = self.report(self.v2_record(["Flag is on - proof: read back value `true`"]))
        self.assertEqual(report["acceptance"][0]["status"], "JUDGMENT")
        self.assertEqual(self.by_name(report, "proof"), [])
        lint = compat.lint_contract(V2.replace("proof: docs/adr/0007 explains the choice", "proof: `true`"))
        self.assertTrue(any("`true` is one word" in w for w in lint["warnings"]))

    def test_after_two_corrections_the_gate_asks_for_a_new_thread(self) -> None:
        data = self.v2_record([f'Fails - proof: `"{PY}" -c "import sys; sys.exit(1)"`'])
        data["rounds"] = 3  # the contract and two corrections
        report = self.report(data)
        self.assertEqual(report.get("thread_limit"), 2)
        self.assertNotIn("draft", report)
        self.assertIn("THREAD LIMIT", gate.render(report))
        self.assertIn("draft", self.report({**data, "rounds": 2}))  # one correction so far: a draft as before

    def test_a_command_that_cannot_run_is_inconclusive(self) -> None:
        report = self.report(self.v2_record([f'Runs - proof: `"{PY}" -c "print(1)"`']), verify=False)
        self.assertEqual(report["acceptance"][0]["status"], "INCONCLUSIVE")
        self.assertIn("--no-verify", report["acceptance"][0]["detail"])

    def test_a_proof_command_already_in_verify_runs_once(self) -> None:
        command = f'"{PY}" -c "print(1)"'
        report = self.report(self.v2_record([f"Runs - proof: `{command}`"], verify=[command]))
        self.assertEqual(report["acceptance"][0]["status"], "PASS")
        self.assertEqual(self.by_name(report, "proof"), [])  # no second run

    def test_v1_criteria_stay_judgment_and_keep_their_wording(self) -> None:
        report = self.report(self.record([]))
        self.assertEqual([ac["status"] for ac in report["acceptance"]], ["JUDGMENT", "JUDGMENT"])
        self.assertEqual(report["verdict"], "PASS")
        self.assertEqual(report["judgment"][:2], ["The title shows.", "Existing pages unchanged."])

    def test_render_lists_the_dod(self) -> None:
        report = self.report(self.v2_record(["Title shows - proof: test test_nowhere"]))
        text = gate.render(report)
        self.assertIn("DoD (ACCEPTANCE -> PROOF): 0/1 pass, 1 fail", text)
        self.assertIn("[FAIL        ] 1. Title shows", text)


class GateRunV2Tests(tg.RepoFixture):
    def args(self, **over: object) -> SimpleNamespace:
        base = dict(ident="run_1", self_check=False, no_verify=True, no_queue=False, verify_timeout=60,
                    accept=None, reject=None, override=None, json=False)
        base.update(over)
        return SimpleNamespace(**base)

    def call(self, **over: object) -> int:
        old = os.getcwd()
        os.chdir(self.repo)
        try:
            return gate.run(self.args(**over), env=self.env, out=io.StringIO())
        finally:
            os.chdir(old)

    def saved(self) -> dict:
        return json.loads((compat.state_dir(self.env) / "run_1.json").read_text(encoding="utf-8"))

    def inconclusive_record(self) -> None:
        data = self.record([])
        data["contract"]["sections"]["PROMISE"] = ["P-1"]
        data["contract"]["acceptance"] = compat.parse_acceptance([f'Runs - proof: `"{PY}" -c "print(1)"`'])
        data["contract"]["version"] = 2
        compat.save_record(compat.state_dir(self.env) / "run_1.json", data)

    def test_inconclusive_needs_an_override_to_accept(self) -> None:
        self.inconclusive_record()
        self.assertEqual(self.call(accept="looks fine"), 2)  # --no-verify: the proof never ran
        self.assertEqual(self.saved()["verdicts"], [])
        self.call(accept="ran it by hand", override="checked locally")
        self.assertEqual(self.saved()["verdicts"][0]["override"], "checked locally")

    def test_gate_keeps_its_last_result_for_the_viewer(self) -> None:
        self.inconclusive_record()
        self.call()
        last = self.saved()["lastGate"]
        self.assertEqual((last["verdict"], last["dod"]["inconclusive"], last["acceptance"][0]["status"]),
                         ("INCONCLUSIVE", 1, "INCONCLUSIVE"))

    def test_self_check_keeps_nothing(self) -> None:
        self.inconclusive_record()
        self.call(self_check=True)
        self.assertNotIn("lastGate", self.saved())


class LintCliTests(unittest.TestCase):
    def run_lint(self, text: str, *, as_json: bool = False) -> tuple[int, str]:
        out = io.StringIO()
        args = SimpleNamespace(file="-", run=None, json=as_json)
        return lint_cli.run(args, env={}, out=out, stdin=io.StringIO(text)), out.getvalue()

    def test_pass_and_fail_exit_codes(self) -> None:
        code, text = self.run_lint(V2)
        self.assertEqual(code, 0)
        self.assertIn("LINT: PASS", text)
        code, text = self.run_lint("OBJECTIVE\nx\n")
        self.assertEqual(code, 1)
        self.assertIn("[FAIL] missing PROMISE", text)
        self.assertIn("LINT: FAIL", text)

    def test_json(self) -> None:
        code, text = self.run_lint(V2, as_json=True)
        data = json.loads(text)
        self.assertEqual((code, data["ok"], len(data["contract"]["acceptance"])), (0, True, 4))

    def test_missing_file_is_a_usage_error(self) -> None:
        args = SimpleNamespace(file=str(Path(tempfile.gettempdir()) / "no-such-contract.md"), run=None, json=False)
        self.assertEqual(lint_cli.run(args, env={}, out=io.StringIO()), 2)

    def test_the_cli_entry_point(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "c.md"
            path.write_text(V2, encoding="utf-8")
            done = subprocess.run([PY, str(tg.SCRIPTS / "zcrew.py"), "lint", str(path)],
                                  capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("LINT: PASS", done.stdout)


class ContractViewTests(tg.RepoFixture):
    def stored(self) -> dict:
        data = self.record([])
        data["contract"] = compat.parse_contract(V2)
        data["prompts"] = [compat.prompt_entry(1, "run_1", V2, 10),
                           compat.prompt_entry(2, "run_2", "REVIEW RESULT: FAIL (correction round 1 of 4)\n- AC 1", 20)]
        data["runIds"] = ["run_1", "run_2"]
        data["rounds"] = 2
        data["lastGate"] = {"at": 30, "round": 1, "run": "run_2", "mechanical": "PASS", "verdict": "PASS",
                            "dod": {"passed": 1, "failed": 0, "inconclusive": 0, "judgment": 3, "total": 4},
                            "acceptance": [{"n": 1, "status": "PASS", "detail": "test test_rename_denied passed"}]}
        compat.save_record(compat.state_dir(self.env) / "run_1.json", data)
        return data

    def test_view_carries_rounds_criteria_and_last_gate(self) -> None:
        v = contract_cli.view(self.stored())
        self.assertEqual([r["round"] for r in v["rounds"]], [1, 2])
        self.assertEqual(v["rounds"][1]["kind"], "correction")
        self.assertEqual((v["type"], v["version"], v["promise"][0][:5]), ("bug", 2, "P-041"))
        self.assertEqual(v["acceptance"][0]["status"], "PASS")
        self.assertIsNone(v["acceptance"][1]["status"])  # not gated
        self.assertEqual(v["lastGate"]["dod"]["total"], 4)

    def test_render_shows_the_chosen_round(self) -> None:
        v = contract_cli.view(self.stored())
        text = contract_cli.render(v, 1)
        self.assertIn("[R1]* [R2]", text)
        self.assertIn("R1 · contract · run_1", text)
        self.assertIn("  Stop B renaming A's files.", text)
        latest = contract_cli.render(v, None)
        self.assertIn("R2 · correction · run_2", latest)
        self.assertIn("✓ 1. B cannot rename A's file", latest)

    def test_an_old_record_lists_its_rounds_without_text(self) -> None:
        data = self.record([], rounds=2)
        v = contract_cli.view(data)
        self.assertEqual([(r["round"], r["text"]) for r in v["rounds"]], [(1, None), (2, None)])
        self.assertIn("not kept", contract_cli.render(v, 1))
        self.assertEqual(v["version"], 1)

    def test_codex_records_still_show_their_contract(self) -> None:
        data = self.record([])
        data["codex"] = {"contractText": "OBJECTIVE\nทดสอบ"}
        self.assertEqual(contract_cli.view(data)["rounds"][0]["text"], "OBJECTIVE\nทดสอบ")

    def test_cli_json_is_ascii(self) -> None:
        self.stored()
        out = io.StringIO()
        old = os.getcwd()
        os.chdir(self.repo)
        try:
            code = contract_cli.run(SimpleNamespace(ident="run_1", round=None, json=True), env=self.env, out=out)
        finally:
            os.chdir(old)
        self.assertEqual(code, 0)
        text = out.getvalue()
        self.assertTrue(text.isascii())
        self.assertEqual(json.loads(text)["run"], "run_2")


if __name__ == "__main__":
    unittest.main()
