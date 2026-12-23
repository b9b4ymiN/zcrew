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
from types import ModuleType
from unittest import mock

from test_zcode_activity import Fixture

SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"_test_{name}", SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


wt = _load("worktree")
zcrew = _load("zcrew")


def link_folder(target: Path, link: Path) -> None:
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)


class WorktreeCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(os.path.realpath(self._tmp.name))
        self.repo = self.root / "app"
        self.repo.mkdir()
        self.env = {"ZCODE_COMMANDER_STATE": str(self.root / "state"), "USERPROFILE": str(self.root),
                    "HOME": str(self.root), "ZCREW_ZCODE_DB": str(self.root / "db.sqlite")}
        self.git(self.repo, "init", "-q", "-b", "main")
        for key, value in (("user.name", "t"), ("user.email", "t@example.invalid"), ("core.autocrlf", "false")):
            self.git(self.repo, "config", key, value)
        self.write(self.repo / ".gitignore", "target/\nnode_modules\n.env\n*.db\nbin/\nbuild/\nlocal.cfg\n")
        self.write(self.repo / "a.txt", "one\n")
        self.commit(self.repo, "first")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def git(self, cwd: Path, *args: str) -> str:
        done = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def write(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, cwd: Path, message: str) -> None:
        self.git(cwd, "add", "-A")
        self.git(cwd, "commit", "-q", "-m", message)

    def zc(self, *args: str, cwd: Path | None = None) -> tuple[int, str, str]:
        out, err, old = io.StringIO(), io.StringIO(), os.getcwd()
        os.chdir(cwd or self.repo)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = wt.run(zcrew.build_parser().parse_args(["worktree", *args]), env=self.env, out=out)
        finally:
            os.chdir(old)
        return code, out.getvalue(), err.getvalue()

    def add(self, task: str) -> Path:
        code, out, err = self.zc("add", task)
        self.assertEqual(code, 0, err)
        return Path(out.splitlines()[0])

    def finished(self, task: str = "done", merge: bool = True) -> Path:
        """A slot with one commit, merged into main."""
        path = self.add(task)
        self.write(path / f"{task}.txt", "work\n")
        self.commit(path, task)
        if merge:
            self.git(self.repo, "merge", "-q", "--no-ff", "--no-edit", f"zc/{task}")
        return path

    def row(self, name: str, *args: str) -> dict:
        code, out, err = self.zc("list", "--json")
        self.assertEqual(code, 0, err)
        return next(r for r in json.loads(out)["worktrees"] if r["name"] == name)

    def assert_kept(self, path: Path, reason: str, *args: str) -> None:
        """Neither a plain clean nor one that names it deletes it, and the reason is said."""
        for names in ([], [path.name]):
            code, out, err = self.zc("clean", *names, "--yes", *args)
            self.assertIn(reason, out, err)
            self.assertIn(f"kept     {path.name}: ", out)  # not tried and refused by git
            self.assertTrue(path.is_dir())


class CleanTests(WorktreeCase):
    def test_a_finished_worktree_goes_only_with_yes(self) -> None:
        path = self.finished()
        self.write(path / "target" / "big.bin", "x" * 1000)
        code, out, _ = self.zc("clean")
        self.assertEqual(code, 0)
        self.assertIn("nothing deleted", out)
        self.assertTrue((path / "target" / "big.bin").is_file())
        code, out, _ = self.zc("clean", "--yes")
        self.assertEqual(code, 0, out)
        self.assertFalse(path.exists())
        self.assertIn("deleted  app-zc-1", out)
        self.assertIn("zc/done", self.git(self.repo, "branch", "--list", "zc/done"))
        self.assertEqual(len(wt.worktrees(self.repo)), 1)

    def test_uncommitted_work_is_kept(self) -> None:
        path = self.finished()
        self.write(path / "new.txt", "not added\n")
        self.assert_kept(path, "1 uncommitted change", "--drop-ignored")
        (path / "new.txt").unlink()
        self.write(path / "a.txt", "edited\n")
        self.assert_kept(path, "1 uncommitted change", "--drop-ignored")
        self.git(path, "add", "a.txt")
        self.assert_kept(path, "1 uncommitted change", "--drop-ignored")

    def test_a_change_git_is_told_to_ignore_is_kept(self) -> None:
        path = self.finished()
        self.git(path, "update-index", "--assume-unchanged", "a.txt")
        self.write(path / "a.txt", "hidden\n")
        self.assert_kept(path, "told to ignore")
        self.git(path, "update-index", "--no-assume-unchanged", "a.txt")
        self.git(path, "update-index", "--skip-worktree", "a.txt")
        self.assert_kept(path, "told to ignore")

    def test_unmerged_commits_are_kept(self) -> None:
        self.assert_kept(self.finished(merge=False), "not merged", "--drop-ignored")

    def test_commits_after_the_merge_are_kept(self) -> None:
        path = self.finished()
        self.write(path / "later.txt", "x\n")
        self.commit(path, "later")
        self.assert_kept(path, "not merged")

    def test_ignored_files_that_are_not_build_output_are_kept(self) -> None:
        path = self.finished()
        self.write(path / ".env", "A=1\n")
        self.write(path / "data" / "app.db", "rows\n")
        self.assert_kept(path, ".env")
        code, out, _ = self.zc("clean", "--yes", "--drop-ignored")
        self.assertEqual(code, 0, out)
        self.assertFalse(path.exists())

    def test_a_task_that_has_not_committed_yet_is_kept_unless_named(self) -> None:
        path = self.add("starting")
        code, out, _ = self.zc("clean", "--yes")
        self.assertIn("no commits yet", out)
        self.assertTrue(path.is_dir())
        self.assertEqual(self.zc("clean", "app-zc-1", "--yes")[0], 0)
        self.assertFalse(path.exists())

    def test_a_running_worker_keeps_its_worktree(self) -> None:
        path = self.finished()
        now = int(time.time() * 1000)
        gate = self.root / "state" / "gate" / "codex_1.json"
        record = {"runIds": ["codex_1"], "cwd": str(path), "startedAt": now, "worker": "codex", "codex": {"endedAt": None}}
        self.write(gate, json.dumps(record))
        self.assert_kept(path, "codex_1 has not ended")
        # a background correction keeps the first round's exit code
        record["codex"].update(background=True, jobId="job_2", lastExit=0)
        self.write(gate, json.dumps(record))
        self.assert_kept(path, "codex_1 has not ended")
        record["codex"]["endedAt"] = now
        self.write(gate, json.dumps(record))
        db = Fixture(self.root)
        db.session("sess_1", str(path), "t", now - 5000, now)
        db.exec("INSERT INTO part (id, message_id, session_id, time_created, time_updated, data) VALUES (?,?,?,?,?,?)",
                ("p1", "m1", "sess_1", now, now, json.dumps({"type": "text", "text": "working"})))
        self.assert_kept(path, "a ZCode worker is running")

    def test_a_leased_folder_is_kept(self) -> None:
        path = self.finished()
        lease = self.root / ".zcode" / "cli" / "zcode-mcp-resource-leases.sqlite"
        lease.parent.mkdir(parents=True)
        import sqlite3
        conn = sqlite3.connect(lease)
        conn.execute("CREATE TABLE resource_lease (resource_key TEXT)")
        conn.execute("INSERT INTO resource_lease VALUES (?)", (f"path:{path}",))
        conn.commit()
        self.assert_kept(path, "a worker holds it")
        # the bridge that held it died without giving it back
        now = int(time.time() * 1000)
        conn.executescript("DROP TABLE resource_lease; CREATE TABLE resource_lease (owner_id TEXT, resource_key TEXT);"
                           "CREATE TABLE bridge_owner (owner_id TEXT, heartbeat_ms INTEGER);")
        conn.execute("INSERT INTO resource_lease VALUES ('o1', ?)", (f"path:{path}",))
        conn.execute("INSERT INTO bridge_owner VALUES ('o1', ?)", (now,))
        conn.commit()
        self.assert_kept(path, "a worker holds it")
        conn.execute("UPDATE bridge_owner SET heartbeat_ms = ?", (now - 60 * 60 * 1000,))
        conn.commit()
        conn.close()
        self.assertTrue(self.row("app-zc-1")["can_clean"])

    def test_an_unreadable_database_keeps_everything(self) -> None:
        path = self.finished()
        self.write(self.root / "db.sqlite", "not a database, but long enough to be read as one" * 40)
        self.assert_kept(path, "cannot tell whether a worker runs")

    def test_locked_current_and_half_done_are_kept(self) -> None:
        path = self.finished()
        self.git(self.repo, "worktree", "lock", str(path))
        self.assert_kept(path, "locked")
        self.git(self.repo, "worktree", "unlock", str(path))
        code, out, _ = self.zc("clean", "--yes", cwd=path)
        self.assertIn("you are in it", out)
        self.assertTrue(path.is_dir())
        git_dir = Path(self.git(path, "rev-parse", "--absolute-git-dir"))
        self.write(git_dir / "MERGE_HEAD", self.git(path, "rev-parse", "HEAD"))
        self.assert_kept(path, "half done")

    def test_the_main_checkout_is_never_offered(self) -> None:
        self.finished()
        code, out, err = self.zc("clean", "app", "--yes")
        self.assertEqual(code, 2)
        self.assertIn("not one of the extra worktrees", err)
        self.assertTrue(self.repo.is_dir())

    def test_links_go_and_their_targets_stay(self) -> None:
        path = self.finished()
        shared = self.root / "shared"
        self.write(shared / "keep.txt", "precious\n")
        link_folder(shared, path / "node_modules")
        (path / "target").mkdir()
        link_folder(shared, path / "target" / "deep")
        code, out, _ = self.zc("clean", "--yes")
        self.assertEqual(code, 0, out)
        self.assertFalse(path.exists())
        self.assertEqual((shared / "keep.txt").read_text(encoding="utf-8"), "precious\n")

    def test_it_looks_again_right_before_deleting(self) -> None:
        path = self.finished()
        real = wt.survey

        def survey_then_edit(*args: object, **kw: object) -> object:
            found = real(*args, **kw)
            self.write(path / "late.txt", "typed while the list was shown\n")
            return found

        with mock.patch.object(wt, "survey", survey_then_edit):
            code, out, _ = self.zc("clean", "--yes")
        self.assertIn("1 uncommitted change", out)
        self.assertTrue((path / "late.txt").is_file())

    def test_a_git_command_that_hangs_ends_in_an_error(self) -> None:
        with mock.patch.object(wt.subprocess, "run", side_effect=subprocess.TimeoutExpired("git", 1)):
            code, _, err = self.zc("list")
        self.assertEqual(code, 2)
        self.assertIn("took longer than", err)

    def test_read_only_build_files_go(self) -> None:
        path = self.finished()
        self.write(path / "target" / "ro.bin", "x")
        os.chmod(path / "target" / "ro.bin", 0o444)
        self.assertEqual(self.zc("clean", "--yes")[0], 0)
        self.assertFalse(path.exists())


    def test_folders_that_may_hold_real_files_are_kept(self) -> None:
        path = self.finished()
        self.write(path / "bin" / "my-tool.sh", "written by hand\n")
        self.assert_kept(path, "bin/")
        (path / "bin" / "my-tool.sh").unlink()
        (path / "bin").rmdir()
        (path / "target" / "lib").mkdir(parents=True)
        self.git(path / "target" / "lib", "init", "-q")
        self.assert_kept(path, "target/")
        wt.remove_entry(path / "target")
        (path / "target").mkdir()
        self.git(path / "target", "init", "-q", "--bare", "mirror.git")
        self.assert_kept(path, "target/")

    def test_commits_only_the_worktree_remembers_are_kept(self) -> None:
        path = self.finished()
        self.git(path, "switch", "-q", "--detach")
        self.write(path / "side.txt", "only here\n")
        self.commit(path, "side")
        self.git(path, "switch", "-q", "zc/done")
        self.assert_kept(path, "no branch holds")
        self.git(path, "branch", "side", "HEAD@{1}")
        self.assertEqual(self.zc("clean", "--yes")[0], 0)
        self.assertFalse(path.exists())

    def test_an_amended_commit_does_not_block(self) -> None:
        path = self.finished(merge=False)
        self.git(path, "commit", "-q", "--amend", "-m", "better words")
        self.git(self.repo, "merge", "-q", "--no-ff", "--no-edit", "zc/done")
        self.assertTrue(self.row("app-zc-1")["can_clean"])

    def test_a_path_that_became_a_link_is_kept(self) -> None:
        path = self.finished()
        self.write(path / "target" / "x.bin", "x")
        moved = self.root / "moved"
        path.rename(moved)
        link_folder(moved, path)
        self.assert_kept(path, "a link")
        self.assertTrue((moved / "target" / "x.bin").is_file())

    def test_git_variables_of_the_caller_do_not_mislead(self) -> None:
        path = self.finished()
        self.write(path / "a.txt", "staged\n")
        self.git(path, "add", "a.txt")
        self.write(path / "a.txt", "one\n")  # only this worktree's own index knows
        with mock.patch.dict(os.environ, {"GIT_DIR": str(self.repo / ".git"), "GIT_INDEX_FILE": str(self.repo / ".git/index")}):
            code, out, err = self.zc("clean", "--yes")
        self.assertIn("1 uncommitted change", out, err)
        self.assertTrue(path.is_dir())

    def test_a_run_that_waits_for_review_keeps_its_folder(self) -> None:
        path = self.finished()
        now = int(time.time() * 1000)
        record = {"runIds": ["run_1"], "cwd": str(path), "startedAt": now, "rounds": 1, "verdicts": []}
        gate = self.root / "state" / "gate" / "run_1.json"
        self.write(gate, json.dumps(record))
        self.assert_kept(path, "run_1 has no verdict")
        self.assertEqual(self.add("two").name, "app-zc-2")
        record["verdicts"] = [{"round": 0, "verdict": "reject"}]  # its correction may be on the way
        self.write(gate, json.dumps(record))
        self.assert_kept(path, "run_1 was sent back")
        record["verdicts"].append({"round": 0, "verdict": "accept"})
        self.write(gate, json.dumps(record))
        self.assertTrue(self.row("app-zc-1")["can_clean"])

    def test_a_rejected_run_holds_until_a_later_one_is_accepted(self) -> None:
        self.finished()
        now = int(time.time() * 1000)
        day = 24 * 60 * 60 * 1000
        path = self.root / "app-zc-1"
        gate = self.root / "state" / "gate"

        def record(run: str, started: int, verdict: str, at: int) -> None:
            self.write(gate / f"{run}.json", json.dumps({
                "runIds": [run], "cwd": str(path), "startedAt": started, "rounds": 1,
                "verdicts": [{"at": at, "round": 0, "verdict": verdict}]}))

        record("run_new", now - 3 * day, "accept", now - 3 * day)
        record("run_old", now - 8 * day, "reject", now - 1000)  # an old round, sent back just now
        self.assert_kept(path, "run_old was sent back")
        record("run_new", now - 500, "reject", now)
        self.assert_kept(path, "was sent back")
        record("run_new", now - 500, "accept", now)  # a new thread finished the task
        self.assertTrue(self.row("app-zc-1")["can_clean"])

        def change(run: str, **fields: object) -> None:
            data = json.loads((gate / f"{run}.json").read_text(encoding="utf-8"))
            self.write(gate / f"{run}.json", json.dumps({**data, **fields}))

        # a slow gate on round 1 reports after round 2 was decided: its time is not round 2's
        late = {"at": now + 5000, "round": 0, "verdict": "reject"}
        change("run_old", rounds=2, verdicts=[{"at": now - 1000, "round": 1, "verdict": "reject"}, late])
        self.assertTrue(self.row("app-zc-1")["can_clean"])
        change("run_old", rounds=1, verdicts=[{"at": now + 1000, "round": 0, "verdict": "reject"}])
        change("run_new", rounds=2, verdicts=[{"at": now, "round": 1, "verdict": "accept"}, late])
        self.assert_kept(path, "run_old was sent back")
        # an older run accepted after the newer one was sent back does not stand in for it
        record("run_new", now - 9 * day, "accept", now + 9000)
        self.assert_kept(path, "run_old was sent back")
        # an accept in another folder of the worktree is another task's
        change("run_new", rounds=1, cwd=str(path / "frontend"), verdicts=[{"at": now + 9000, "round": 0, "verdict": "accept"}])
        self.assert_kept(path, "run_old was sent back")

    def test_locked_or_reassigned_while_the_list_was_shown(self) -> None:
        path = self.finished()
        self.write(path / "target" / "x.bin", "x")
        real = wt.survey

        def survey_then(change: object) -> object:
            def survey(*args: object, **kw: object) -> object:
                found = real(*args, **kw)
                change()
                return found
            return survey

        with mock.patch.object(wt, "survey", survey_then(lambda: self.git(self.repo, "worktree", "lock", str(path)))):
            self.assertIn("kept     app-zc-1: locked", self.zc("clean", "--yes")[1])
        self.assertTrue((path / "target" / "x.bin").is_file())
        self.git(self.repo, "worktree", "unlock", str(path))
        for names in ([], ["app-zc-1"]):
            with mock.patch.object(wt, "survey", survey_then(lambda: self.git(path, "switch", "-q", "-c", f"zc/new{len(names)}", "main"))):
                self.assertIn("another branch", self.zc("clean", *names, "--yes")[1])
            self.assertTrue((path / "target" / "x.bin").is_file())
            self.git(path, "switch", "-q", "zc/done")

    @unittest.skipUnless(os.name == "nt", "only Windows refuses to delete a file in use")
    def test_a_file_in_use_keeps_the_whole_worktree(self) -> None:
        path = self.finished()
        self.write(path / "target" / "a.bin", "x")
        self.write(path / "target" / "z.bin", "x")
        with (path / "target" / "z.bin").open("rb"):
            self.assertIn("in use", self.zc("clean", "--yes")[1])
        self.assertTrue((path / "target" / "a.bin").is_file())
        self.assertEqual(self.zc("clean", "--yes")[0], 0)

    def test_submodules_are_kept(self) -> None:
        path = self.finished(merge=False)
        head = self.git(path, "rev-parse", "HEAD")
        self.git(path, "update-index", "--add", "--cacheinfo", f"160000,{head},sub")
        (path / "sub").mkdir()
        self.git(path, "commit", "-q", "-m", "sub")
        self.git(self.repo, "merge", "-q", "--no-ff", "--no-edit", "zc/done")
        self.assert_kept(path, "submodules")


class SlotTests(WorktreeCase):
    def test_reuse_never_overwrites_an_ignored_file(self) -> None:
        path = self.finished("one")
        self.write(path / "local.cfg", "my only copy\n")
        self.write(self.repo / "local.cfg", "tracked now\n")
        self.git(self.repo, "add", "-f", "local.cfg")
        self.git(self.repo, "commit", "-q", "-m", "track it")
        self.assertEqual(self.add("two").name, "app-zc-2")
        self.assertEqual((path / "local.cfg").read_text(encoding="utf-8"), "my only copy\n")
        self.assertEqual(self.git(path, "branch", "--show-current"), "zc/one")

    def test_a_base_does_not_make_its_own_slot_free(self) -> None:
        path = self.finished("one", merge=False)
        code, out, _ = self.zc("add", "two", "--base", "zc/one")
        self.assertEqual(code, 0)
        self.assertEqual(Path(out.splitlines()[0]).name, "app-zc-2")
        self.assertEqual(self.git(path, "branch", "--show-current"), "zc/one")

    def test_a_finished_slot_is_reused_with_its_build_folder(self) -> None:
        path = self.finished("one")
        self.write(path / "target" / "cache.bin", "warm")
        code, out, _ = self.zc("add", "two")
        self.assertEqual(code, 0)
        self.assertEqual(Path(out.splitlines()[0]), path)
        self.assertIn("slot reused (was zc/one)", out)
        self.assertEqual(self.git(path, "branch", "--show-current"), "zc/two")
        self.assertEqual(self.git(path, "rev-parse", "HEAD"), self.git(self.repo, "rev-parse", "HEAD"))
        self.assertTrue((path / "target" / "cache.bin").is_file())
        self.assertIn("zc/one", self.git(self.repo, "branch", "--list", "zc/one"))

    def test_never_more_than_three_and_a_new_task_never_takes_a_held_slot(self) -> None:
        paths = [self.add("a"), self.finished("b", merge=False), self.add("c")]
        self.assertEqual([p.name for p in paths], ["app-zc-1", "app-zc-2", "app-zc-3"])
        code, _, err = self.zc("add", "d")
        self.assertEqual(code, 2)
        self.assertIn("all 3 slots are in use", err)
        self.assertIn("app-zc-2 (zc/b): commits that are not merged", err)
        self.assertEqual([self.git(p, "branch", "--show-current") for p in paths], ["zc/a", "zc/b", "zc/c"])

    def test_a_dirty_slot_is_not_reused(self) -> None:
        path = self.finished("one")
        self.write(path / "note.txt", "mine\n")
        self.assertEqual(self.add("two").name, "app-zc-2")
        self.assertTrue((path / "note.txt").is_file())

    def test_bad_names_and_taken_branches_are_refused(self) -> None:
        for task in ("../x", "a b", "-x", "a..b", "x.lock"):
            self.assertNotEqual(self.zc_exit("add", "--", task), 0, task)
        self.add("one")
        self.assertIn("already exists", self.zc("add", "one")[2])
        self.assertEqual(len(wt.worktrees(self.repo)), 2)

    def zc_exit(self, *args: str) -> int:
        return self.zc(*args)[0]


class ListTests(WorktreeCase):
    def test_list_says_size_branch_and_reason(self) -> None:
        path = self.finished(merge=False)
        self.write(path / "target" / "big.bin", "x" * 5000)
        self.add("next")
        self.git(self.repo, "merge", "-q", "--no-ff", "--no-edit", "zc/done")
        done, fresh = self.row("app-zc-1"), self.row("app-zc-2")
        self.assertEqual((done["can_clean"], done["branch"], done["keep"]), (True, "zc/done", []))
        self.assertGreaterEqual(done["size"], 5000)
        self.assertFalse(fresh["can_clean"])
        code, out, _ = self.zc("list")
        self.assertIn("can go  app-zc-1", out)
        self.assertIn("1 of 2 can go", out)


if __name__ == "__main__":
    unittest.main()
