"""The read-only diagnosis and the record of errors nobody expected.

Real Git repositories. The diagnosis is asked through the tool as a client would, and everything it
could have changed is compared before and after.
"""
import contextlib
import hashlib
import io
import json
import os
import subprocess
import tempfile
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import approval
import awr
import diagnosis
import manager
import programs
import settings
from mcp_wire import serve

import test_check_launch as launch
import test_settings as base

SOLO, TOOL, PYTHON = launch.SOLO, launch.TOOL, launch.PYTHON


class Asked(launch.Repo):
    def frozen(self):
        """Everything a diagnosis must leave alone: AWR's files, the index, the refs and the working tree."""
        folder = Path(awr.git("rev-parse", "--absolute-git-dir").strip())
        files = {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in sorted(folder.rglob("*")) if p.is_file()}
        return files, awr.git("status", "--porcelain=v1", "--untracked-files=all"), awr.git("for-each-ref")

    def look(self):
        before = self.frozen()
        with patch.object(manager.parallel, "exclusive", side_effect=AssertionError("a diagnosis took the lock")), \
                patch.object(awr, "check_test", side_effect=AssertionError("a diagnosis ran the check")):
            told = self.call("diagnose", answer=lambda _: self.fail("a diagnosis asked for an approval"))
        self.assertEqual(self.frozen(), before)
        return told, {item["id"]: item for item in told["items"]}

    @contextlib.contextmanager
    def without(self, *names):
        real = programs.look
        with patch.object(programs, "look", side_effect=lambda name, batch=(): None if name in names else real(name, batch)):
            yield


class Diagnosed(Asked):
    def test_added_ready_local_project_has_nothing_in_its_way_and_needs_neither_gh_nor_codex(self):
        self.call("setup", repo="local", checks=[], test=PYTHON)
        with self.without("gh", "codex"):
            told, items = self.look()
        self.assertEqual((told["ready"], told["blocked"]), (True, []))
        self.assertIn("로컬 작업 가능", told["verdict"])
        self.assertEqual((items["gh"]["state"], items["codex"]["state"]), ("skip", "skip"))
        for name in ("python", "git", "repository", "settings", "check", "temp"):
            self.assertEqual(items[name]["state"], "ok", name)
        self.assertIn("로컬 전용", items["settings"]["detail"])
        self.assertIn("설정 회차 0", items["settings"]["detail"])
        self.assertTrue(any("세션을 다시 시작" in note for note in told["notes"]))

    def test_added_project_that_is_not_registered_is_told_the_one_next_step(self):
        told, items = self.look()
        self.assertEqual((told["ready"], items["settings"]["state"]), (True, "info"))
        self.assertIn("등록", told["verdict"])
        self.assertIn("등록", items["settings"]["action"])
        self.assertNotIn("check", items)
        self.assertFalse(Path(".git/awr-claude").exists())

    def test_added_remote_project_without_its_tools_says_what_is_stopped(self):
        self.call("setup", repo="owner/project", checks=["test"], test=PYTHON)
        with self.without("gh", "codex"):
            told, items = self.look()
        self.assertEqual((told["ready"], sorted(told["blocked"])), (False, ["codex", "gh"]))
        self.assertIn("로컬 검사까지는 가능", told["verdict"])
        self.assertIn("CI 결과", items["gh"]["action"])
        self.assertIn("독립 평가", items["codex"]["action"])
        with self.without("codex"):
            told, items = self.look()
        self.assertEqual((told["blocked"], items["gh"]["state"]), (["codex"], "ok"))

    def test_added_check_program_that_cannot_be_started_is_named(self):
        self.call("setup", repo="local", checks=[], test=[TOOL])
        told, items = self.look()
        self.assertEqual((told["ready"], told["blocked"], items["check"]["state"]), (False, ["check"], "fail"))
        self.assertIn(TOOL, items["check"]["detail"])
        self.assertIn("검사를 시작할 수 없습니다", told["verdict"])
        launch.install(self.bin, "good")  # A file put into a folder already on PATH counts at once.
        told, items = self.look()
        self.assertEqual((told["ready"], items["check"]["state"]), (True, "ok"))

    def test_added_unfinished_change_of_settings_is_shown_with_what_to_ask_for(self):
        self.call("setup", repo="local", checks=[], test=[TOOL])
        self.call("start", task=SOLO)
        with base.stopping(1), self.assertRaises(OSError):
            self.call("settings", test=PYTHON)
        told, items = self.look()
        self.assertIn("settings_change", told["blocked"])
        self.assertIn("replaced", items["settings_change"]["detail"])
        self.assertIn("이어서 적용", items["settings_change"]["action"])
        self.assertIn("조회만", told["verdict"])

    def test_added_long_temporary_folder_is_warned_of_before_integration_fails(self):
        self.call("setup", repo="local", checks=[], test=PYTHON)
        for length, state in ((120, "ok"), (160, "warn"), (200, "fail")):
            with self.subTest(length=length):
                with patch.object(diagnosis.tempfile, "gettempdir", return_value="C:\\" + "t" * (length - 3)), \
                        patch.object(diagnosis.os, "name", "nt"), \
                        patch.object(diagnosis.Path, "resolve", lambda self, *a, **k: self):
                    item = {i["id"]: i for i in diagnosis.report()["items"]}["temp"]
                self.assertEqual(item["state"], state)
                self.assertIn(f"{length}자", item["detail"])

    def test_added_old_git_is_a_warning_and_not_a_stop(self):
        real = diagnosis._git
        with patch.object(diagnosis, "_git", side_effect=lambda *a: "git version 2.40.1.windows.1" if a == ("version",) else real(*a)):
            told, items = self.look()
        self.assertEqual((items["git"]["state"], told["blocked"]), ("warn", []))
        self.assertIn("2.41", items["git"]["action"])


class Elsewhere(Asked):
    """Where no other tool answers: not a repository, not its root, no commit yet."""
    def other(self, commit=None, inside=False):
        folder = Path(tempfile.mkdtemp(prefix="awr-diagnosis-", dir=self.home.parent))
        os.chdir(folder)
        if commit is not None:
            awr.git("init", "-q")
            if commit:
                Path("a.txt").write_text("0\n")
                awr.git("add", "a.txt")
                awr.git("commit", "-qm", "first")
        if inside:
            Path("deep").mkdir()
            os.chdir("deep")
        return folder

    def ask(self):
        with contextlib.redirect_stdout(io.StringIO()):
            told = manager.dispatch("awr_diagnose", {}, None)
        return told, {item["id"]: item for item in told["items"]}

    def test_added_folder_that_is_not_a_repository_is_told_one_thing_to_do(self):
        folder = self.other()
        told, items = self.ask()
        self.assertEqual((told["ready"], items["repository"]["state"]), (False, "fail"))
        self.assertIn("Git 저장소가 아님", items["repository"]["detail"])
        self.assertIn("루트 폴더에서 AWR을 여세요", items["repository"]["action"])
        self.assertIn("쓸 수 없습니다", told["verdict"])
        self.assertNotIn("settings", items)
        self.assertEqual(list(folder.iterdir()), [])
        self.assertIn("저장소 루트", self.refused("overview"))  # Every other tool still refuses here.

    def test_added_repository_without_a_commit_is_told_to_make_one(self):
        self.other(commit=False)
        told, items = self.ask()
        self.assertEqual(items["repository"]["state"], "fail")
        self.assertIn("첫 커밋", items["repository"]["action"])
        self.assertFalse(Path(".git/awr-claude").exists())

    def test_added_folder_inside_a_repository_is_sent_to_its_root(self):
        self.other(commit=True, inside=True)
        told, items = self.ask()
        self.assertEqual(items["repository"]["state"], "fail")
        self.assertIn("저장소 루트가 아님", items["repository"]["detail"])

    def test_added_missing_git_is_said_and_nothing_else_is_guessed(self):
        with patch.object(programs, "path", return_value=None):
            told, items = self.ask()
        self.assertEqual((items["git"]["state"], items["repository"]["state"]), ("fail", "fail"))
        self.assertEqual(items["git"]["action"], programs.NO_GIT)


class Listed(Asked):
    def test_added_tool_is_listed_and_takes_no_arguments(self):
        names = [tool["name"] for tool in manager.TOOLS]
        self.assertEqual(len(names), 39)
        self.assertIn("awr_diagnose", names)
        self.assertEqual(manager.SCHEMAS["awr_diagnose"]["properties"], {})
        self.assertIn("입력이 맞지 않습니다", self.refused("diagnose", task=SOLO))


class Faults(Asked):
    """An error that no code expected: the client gets the one sentence, the record gets the place."""
    SECRET = "token-9f3a and C:\\Users\\someone\\notes.txt"

    def session(self, dispatch):
        init = {"id": 0, "method": "initialize", "params": {"protocolVersion": "2025-11-25",
                                                            "capabilities": {"elicitation": {"form": {}}}}}
        call = {"id": 9, "method": "tools/call", "params": {"name": "awr_status", "arguments": {"task": SOLO}}}
        raw = "".join(json.dumps(dict(jsonrpc="2.0", **f)) + "\n" for f in (init, {"method": "notifications/initialized"}, call))
        out = BytesIO()
        serve(manager.TOOLS, dispatch, BytesIO(raw.encode()), out, audit=manager.audit(self.home),
              fault=manager.faults(self.home))
        return [json.loads(line) for line in out.getvalue().splitlines()][-1]["result"]

    def rows(self):
        return [json.loads(line) for line in Path(".git/awr-claude/audit/errors.jsonl").read_text("utf-8").splitlines()]

    def test_regression_unexpected_error_leaves_where_it_came_from_and_nothing_a_person_typed(self):
        self.call("setup", repo="local", checks=[], test=PYTHON)

        def broken(root, op, args, ask):
            raise RuntimeError(self.SECRET)
        with patch.object(manager, "route", side_effect=broken):
            reply = self.session(manager.dispatch)
        self.assertTrue(reply["isError"])
        self.assertEqual(reply["content"][0]["text"], "도구 처리 중 오류가 발생했습니다. 상태를 확인하고 자동 재시도하지 마세요.")
        row, = self.rows()
        self.assertEqual((row["tool"], row["error"]), ("awr_status", "RuntimeError"))
        self.assertEqual([(f["file"], f["function"]) for f in row["where"]][:2],
                         [("mcp_wire.py", "serve"), ("manager.py", "dispatch")])
        self.assertEqual(sorted(row), ["at", "error", "pid", "tool", "where"])
        for frame in row["where"]:
            self.assertEqual(sorted(frame), ["file", "function", "line"])
            self.assertNotIn(os.sep, frame["file"])
        text = Path(".git/awr-claude/audit/errors.jsonl").read_text("utf-8")
        for part in ("token-9f3a", "someone", SOLO, str(self.home)):
            self.assertNotIn(part, text)
        told, items = self.look()
        self.assertEqual((items["errors"]["state"], told["ready"]), ("info", True))
        for part in ("1건", "awr_status", "RuntimeError", "manager.py"):
            self.assertIn(part, items["errors"]["detail"])

    def test_added_refusal_with_a_reason_is_not_an_error_to_record(self):
        reply = self.session(manager.dispatch)  # Not registered: refused with a reason a person can act on.
        self.assertTrue(reply["isError"])
        self.assertFalse(Path(".git/awr-claude/audit/errors.jsonl").exists())

    def test_added_record_that_cannot_be_written_changes_nothing_of_the_answer(self):
        def broken(name, args, ask):
            raise KeyError("x")
        with patch.object(approval, "_append", side_effect=OSError("disk full")):
            reply = self.session(broken)
        self.assertEqual(reply["content"][0]["text"], "도구 처리 중 오류가 발생했습니다. 상태를 확인하고 자동 재시도하지 마세요.")

    def test_added_line_cut_short_is_counted_apart(self):
        folder = Path(".git/awr-claude/audit")
        folder.mkdir(parents=True)
        (folder / "errors.jsonl").write_bytes(b'{"at": "t", "tool": "awr_x", "error": "E", "where": []}\n{"at": ')
        self.assertEqual(approval.faults(Path(".git/awr-claude")), dict(
            count=1, unread=1, last=[dict(at="t", tool="awr_x", error="E", where=[])]))
        self.assertEqual(approval.faults(Path("nowhere")), dict(count=0, unread=0, last=[]))
