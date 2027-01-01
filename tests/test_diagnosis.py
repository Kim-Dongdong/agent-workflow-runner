"""The read-only diagnosis and the record of errors nobody expected.

Real Git repositories. The diagnosis is asked through the tool as a client would. Every file under
the folder it is asked in, Git's own included, is compared before and after, and what it must never
do is made to fail the test if it happens: taking the lock, running the check, asking a person,
asking tempfile for a folder (which writes a file to try one) and adding to a record.
"""
import contextlib
import hashlib
import io
import json
import os
import tempfile
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import approval
import awr
import diagnosis
import manager
import programs
import provider
import settings
from mcp_wire import serve

import test_check_launch as launch
import test_settings as base

SOLO, TOOL, PYTHON = launch.SOLO, launch.TOOL, launch.PYTHON
GENERIC = "도구 처리 중 오류가 발생했습니다. 상태를 확인하고 자동 재시도하지 마세요."


def never(what):
    def refuse(*args, **kwargs):
        raise AssertionError(what)
    return refuse


def tree(folder="."):
    """Every file under the folder and what it holds, and every folder: one made and left empty is seen too."""
    return {p.as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
            for p in sorted(Path(folder).rglob("*"))}


def diagnose():
    """Ask as a client does, with everything a diagnosis must not do set to fail."""
    with patch.object(manager.parallel, "exclusive", side_effect=never("a diagnosis took the lock")), \
            patch.object(awr, "check_test", side_effect=never("a diagnosis ran the check")), \
            patch.object(tempfile, "gettempdir", side_effect=never("a diagnosis asked tempfile, which writes a file")), \
            patch.object(tempfile, "mkstemp", side_effect=never("a diagnosis made a temporary file")), \
            patch.object(approval, "_append", side_effect=never("a diagnosis added to a record")), \
            contextlib.redirect_stdout(io.StringIO()):
        told = manager.dispatch("awr_diagnose", {}, never("a diagnosis asked for an approval"))
    return told, {item["id"]: item for item in told["items"]}


@contextlib.contextmanager
def tools(**present):
    """Whether gh and codex are found is said here, not by what this machine has installed."""
    real = programs.look

    def look(name, batch=()):
        if name in present:
            return os.path.join(os.sep, "tools", name) if present[name] else None
        return real(name, batch)
    with patch.object(programs, "look", side_effect=look):
        yield


class Asked(launch.Repo):
    def look(self):
        before = tree(), awr.git("status", "--porcelain=v1", "--untracked-files=all"), awr.git("for-each-ref")
        told, items = diagnose()
        self.assertEqual((tree(), awr.git("status", "--porcelain=v1", "--untracked-files=all"),
                          awr.git("for-each-ref")), before)
        return told, items


class Diagnosed(Asked):
    def test_added_ready_local_project_has_nothing_in_its_way_and_needs_neither_gh_nor_codex(self):
        self.call("setup", repo="local", checks=[], test=PYTHON)
        with tools(gh=False, codex=False):
            told, items = self.look()
        self.assertEqual((told["ready"], told["blocked"]), (True, []))
        self.assertIn("로컬 작업 가능", told["verdict"])
        self.assertEqual((items["gh"]["state"], items["codex"]["state"]), ("skip", "skip"))
        for name in ("python", "git", "repository", "settings", "check", "temp"):
            self.assertEqual(items[name]["state"], "ok", name)
        self.assertIn("로컬 전용", items["settings"]["detail"])
        self.assertIn("설정 회차 0", items["settings"]["detail"])
        self.assertTrue(any("세션을 다시 시작" in note for note in told["notes"]))
        self.assertTrue(any("외부 서비스를 호출하지 않았습니다" in note for note in told["notes"]))

    def test_added_project_that_is_not_registered_is_told_the_one_next_step(self):
        told, items = self.look()
        self.assertEqual((told["ready"], items["settings"]["state"]), (True, "info"))
        self.assertIn("등록", told["verdict"])
        self.assertIn("등록", items["settings"]["action"])
        self.assertNotIn("check", items)
        self.assertFalse(Path(".git/awr-claude").exists())

    def test_added_remote_project_without_its_tools_says_what_is_stopped(self):
        self.call("setup", repo="owner/project", checks=["test"], test=PYTHON)
        with tools(gh=False, codex=False):
            told, items = self.look()
        self.assertEqual((told["ready"], sorted(told["blocked"])), (False, ["codex", "gh"]))
        self.assertEqual(told["verdict"], "로컬 검사까지는 가능. CI 결과를 확인하지 못합니다. 독립 평가와 기준 검토를 하지 못합니다.")
        self.assertIn("CI 결과", items["gh"]["action"])
        self.assertIn("독립 평가", items["codex"]["action"])
        with tools(gh=True, codex=False):
            told, items = self.look()
        self.assertEqual((told["blocked"], items["gh"]["state"]), (["codex"], "ok"))
        with tools(gh=True, codex=True), patch.dict(os.environ, {name: "" for name in diagnosis.assessment.API_ENV}):
            told, items = self.look()
        self.assertEqual((told["ready"], told["verdict"]), (True, "원격 작업 가능."))

    def test_regression_codex_that_a_review_would_refuse_for_its_environment_is_not_called_ready(self):
        """A review is refused while a key for the API is set. The diagnosis names the variable and never its value."""
        self.call("setup", repo="owner/project", checks=["test"], test=PYTHON)
        clean = {name: "" for name in diagnosis.assessment.API_ENV}
        with tools(gh=True, codex=True), patch.dict(os.environ, dict(clean, OPENAI_API_KEY="sk-value-that-stays-out")):
            told, items = self.look()
            with patch.object(programs, "path", return_value="codex"), self.assertRaises(ValueError):
                diagnosis.assessment.command()  # What the review itself does with this environment.
        self.assertEqual((told["ready"], told["blocked"], items["codex"]["state"]), (False, ["codex"], "fail"))
        self.assertIn("OPENAI_API_KEY", items["codex"]["detail"])
        self.assertNotIn("sk-value-that-stays-out", json.dumps(told, ensure_ascii=False))
        self.assertIn("로컬 검사까지는 가능", told["verdict"])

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
                with patch.object(tempfile, "tempdir", "C:\\" + "t" * (length - 3)), \
                        patch.object(diagnosis.os, "name", "nt"), \
                        patch.object(diagnosis.Path, "resolve", lambda self, *a, **k: self):
                    told, items = diagnose()
                self.assertEqual(items["temp"]["state"], state)
                self.assertIn(f"{length}자", items["temp"]["detail"])
                self.assertEqual("temp" in told["blocked"], state == "fail")

    def at(self, temp):
        with patch.object(tempfile, "tempdir", temp), patch.object(diagnosis.os, "name", "nt"), \
                patch.object(diagnosis.Path, "resolve", lambda self, *a, **k: self):
            return diagnose()[1]["temp"]

    def test_added_temporary_folder_limits_are_the_ones_counted_by_hand(self):
        """177 is the longest that works and 178 the first that fails, with object names of 40. Within
        20 of the limit is warned of. The numbers are written out, not taken from the code they check."""
        self.call("setup", repo="local", checks=[], test=PYTHON)
        for length, state in ((157, "ok"), (158, "warn"), (177, "warn"), (178, "fail")):
            with self.subTest(length=length):
                item = self.at("C:\\" + "t" * (length - 3))
                self.assertEqual(item["state"], state)
                self.assertNotIn("SHA-256", item["detail"])
        self.assertIn("177자를 넘으면 실패합니다.", self.at("C:\\" + "t" * 170)["action"])
        wide = self.at("C:\\" + "t" * 173 + "\U0001F600")  # 177 characters that Windows counts as 178.
        self.assertEqual(wide["state"], "fail")
        self.assertIn("178자", wide["detail"])
        self.assertIn("TMPDIR, TEMP, TMP 가운데 먼저 있는 것", wide["action"])

    def test_added_repository_of_sha256_has_a_lower_limit(self):
        """Its pack has a name 24 longer, so 153 is the longest that works."""
        other = self.home.parent / "long-names"
        other.mkdir()
        os.chdir(other)
        awr.git("init", "-q", "--object-format=sha256")
        Path("a").write_text("a\n")
        awr.git("add", "a")
        awr.git("commit", "-qm", "first")
        self.assertEqual(len(awr.git("rev-parse", "HEAD").strip()), 64)
        for length, state in ((133, "ok"), (134, "warn"), (153, "warn"), (154, "fail"), (177, "fail")):
            with self.subTest(length=length):
                item = self.at("C:\\" + "t" * (length - 3))
                self.assertEqual(item["state"], state)
                self.assertIn("SHA-256 저장소", item["detail"])
        self.assertIn("153자를 넘으면 실패합니다.", self.at("C:\\" + "t" * 150)["action"])

    def test_regression_temporary_folder_is_found_without_asking_tempfile_for_it(self):
        """tempfile writes a file into each place it tries, the first time it is asked. The environment
        says where it would go. diagnose() fails the test if tempfile is asked."""
        self.call("setup", repo="local", checks=[], test=PYTHON)
        with patch.object(tempfile, "tempdir", None), \
                patch.dict(os.environ, {"TMPDIR": "", "TEMP": str(self.bin), "TMP": str(self.home / "absent")}):
            told, items = self.look()
            self.assertIsNone(tempfile.tempdir)
        self.assertEqual(items["temp"]["state"], "ok")
        self.assertIn(str(self.bin), items["temp"]["detail"])
        with patch.object(tempfile, "tempdir", None), \
                patch.dict(os.environ, {"TMPDIR": "", "TEMP": str(self.home / "absent"), "TMP": ""}):
            told, items = self.look()
        self.assertEqual((items["temp"]["state"], told["ready"]), ("warn", True))
        self.assertIn("찾지 못함", items["temp"]["detail"])

    def test_regression_temporary_folder_inside_the_repository_stops_integration_and_is_said(self):
        inside = self.home / "tmp"
        inside.mkdir()
        self.call("setup", repo="local", checks=[], test=PYTHON)
        for place in (inside, self.home):
            with self.subTest(place=place), patch.object(tempfile, "tempdir", str(place)):
                told, items = self.look()
                self.assertEqual((items["temp"]["state"], told["blocked"]), ("fail", ["temp"]))
                self.assertIn("저장소 안에 있음", items["temp"]["detail"])
                self.assertIn("통합 검증은 임시 폴더 때문에 실패합니다", told["verdict"])

    def test_added_old_git_is_a_warning_and_not_a_stop(self):
        real = diagnosis._git
        with patch.object(diagnosis, "_git", side_effect=lambda *a: "git version 2.40.1.windows.1" if a == ("version",) else real(*a)):
            told, items = self.look()
        self.assertEqual((items["git"]["state"], told["blocked"]), ("warn", []))
        self.assertIn("2.41", items["git"]["action"])

    def test_regression_folder_of_a_lane_is_not_called_ready(self):
        """Every tool but the status ones refuses in a working copy AWR made for a lane. So does the verdict."""
        launch.Lanes.begin(self)
        launch.install(self.bin, "good")
        os.chdir(self.call("batch_status")["lanes"][launch.A]["working_dir"])
        self.assertIn("병렬 구현용 사본", self.refused("start", task=SOLO))
        told, items = self.look()
        self.assertEqual((told["ready"], told["blocked"]), (False, ["lane"]))
        self.assertEqual(told["verdict"], "병렬 구현용 사본입니다. 원래 저장소의 매니저에서 진행하세요.")
        self.assertIn("원래 저장소", items["lane"]["action"])


class Unreadable(Asked):
    """What cannot be looked at becomes an item that says so. The diagnosis still answers, and the
    words of the error, which may hold a path, are not passed on."""
    def setUp(self):
        super().setUp()
        self.call("setup", repo="local", checks=[], test=PYTHON)

    def test_regression_folder_of_changes_that_cannot_be_listed(self):
        with patch.object(settings, "report", side_effect=PermissionError(13, "denied", "C:\\secret\\changes")):
            told, items = self.look()
        self.assertEqual((items["settings_change"]["state"], told["blocked"]), ("fail", ["settings_change"]))
        self.assertIn("확인하지 못함 (PermissionError)", items["settings_change"]["detail"])
        self.assertNotIn("secret", json.dumps(told, ensure_ascii=False))
        self.assertEqual(items["settings"]["state"], "ok")

    def test_regression_settings_file_whose_kind_cannot_be_asked(self):
        real = Path.is_file

        def is_file(path):
            if path.name == "project.json":
                raise PermissionError(13, "denied")
            return real(path)
        before = tree()
        with patch.object(Path, "is_file", is_file):
            told, items = diagnose()
        self.assertEqual(tree(), before)
        self.assertEqual((items["settings"]["state"], told["verdict"]), ("fail", "등록한 설정을 읽지 못했습니다."))
        self.assertNotIn("check", items)

    def test_regression_git_folder_that_git_will_not_name_is_not_a_project_to_register(self):
        real = diagnosis._git
        with patch.object(diagnosis, "_git", side_effect=lambda *a: None if "--absolute-git-dir" in a else real(*a)):
            told, items = self.look()
        self.assertEqual((items["repository"]["state"], told["ready"]), ("fail", False))
        self.assertIn("Git 관리 폴더를 확인하지 못함", items["repository"]["detail"])
        self.assertNotIn("settings", items)
        self.assertEqual(told["verdict"], "이 폴더에서는 AWR을 쓸 수 없습니다.")

    def test_added_settings_of_a_shape_no_tool_could_use_are_not_called_ready(self):
        config = Path(".git/awr-claude/project.json")
        kept = config.read_bytes()
        for text in ('{"repo":"local","required":[],"test":["python",null]}', '{"test":["python"]}', "[]",
                     "[" * 100000, '{"repo":"local","required":[],"test":[]}'):
            with self.subTest(text=text[:40]):
                config.write_text(text, encoding="utf-8")
                told, items = self.look()
                self.assertEqual((items["settings"]["state"], told["ready"]), ("fail", False))
                self.assertEqual(told["verdict"], "등록한 설정을 읽지 못했습니다.")
        config.write_bytes(kept)
        self.assertTrue(self.look()[0]["ready"])

    def test_added_record_of_errors_with_rows_of_another_shape_is_still_answered(self):
        folder = Path(".git/awr-claude/audit")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "errors.jsonl").write_bytes(b'null\n{"where": [1], "tool": "awr_x"}\n[1, 2]\n')
        told, items = self.look()
        self.assertEqual((items["errors"]["state"], told["ready"]), ("info", True))
        self.assertIn("1건 · 읽지 못한 줄 2건", items["errors"]["detail"])

    def test_added_record_of_errors_that_cannot_be_read_at_all_is_an_item_and_not_a_failure(self):
        with patch.object(approval, "faults", side_effect=RuntimeError("C:\\secret")):
            told, items = self.look()
        self.assertEqual((items["errors"]["state"], told["ready"]), ("warn", True))
        self.assertNotIn("secret", json.dumps(told, ensure_ascii=False))


class Adapter(base.Base):
    """A remote project whose CI is asked of a registered file. The file is read to compare and never run."""
    def test_regression_adapter_file_that_changed_or_is_gone_is_not_called_ready(self):
        script = self.bin / "ci.py"
        script.write_text("raise SystemExit('a diagnosis ran the adapter')\n")
        self.call("setup", repo="owner/project", checks=["test"], test=PYTHON)
        self.change(adapter=provider.adapter_spec(str(script)))
        clean = {name: "" for name in diagnosis.assessment.API_ENV}
        with tools(gh=False, codex=True), patch.dict(os.environ, clean):
            told, items = Asked.look(self)
            self.assertEqual((told["ready"], items["gh"]["state"], items["adapter"]["state"]), (True, "skip", "ok"))
            script.write_text("print('another file under the same name')\n")
            told, items = Asked.look(self)
            self.assertEqual((told["ready"], told["blocked"]), (False, ["adapter"]))
            self.assertIn("내용이 바뀜", items["adapter"]["detail"])
            self.assertEqual(told["verdict"], "로컬 검사까지는 가능. CI 결과를 확인하지 못합니다.")
            with self.assertRaises(ValueError):  # What asking for the CI result itself does with this file.
                provider.verify(self.profile(), 1, "a" * 40)
            script.unlink()
            told, items = Asked.look(self)
            self.assertEqual(told["blocked"], ["adapter"])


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

    def ask(self, folder):
        before = tree(folder)
        told, items = diagnose()
        self.assertEqual(tree(folder), before)
        return told, items

    def test_added_folder_that_is_not_a_repository_is_told_one_thing_to_do(self):
        folder = self.other()
        told, items = self.ask(folder)
        self.assertEqual((told["ready"], items["repository"]["state"]), (False, "fail"))
        self.assertIn("Git 저장소가 아님", items["repository"]["detail"])
        self.assertIn("루트 폴더에서 AWR을 여세요", items["repository"]["action"])
        self.assertIn("쓸 수 없습니다", told["verdict"])
        self.assertNotIn("settings", items)
        self.assertEqual(list(folder.iterdir()), [])
        self.assertIn("저장소 루트", self.refused("overview"))  # Every other tool still refuses here.

    def test_added_repository_without_a_commit_is_told_to_make_one(self):
        folder = self.other(commit=False)
        told, items = self.ask(folder)
        self.assertEqual(items["repository"]["state"], "fail")
        self.assertIn("첫 커밋", items["repository"]["action"])
        self.assertFalse(Path(".git/awr-claude").exists())

    def test_added_folder_inside_a_repository_is_sent_to_its_root(self):
        folder = self.other(commit=True, inside=True)
        told, items = self.ask(folder)
        self.assertEqual(items["repository"]["state"], "fail")
        self.assertIn("저장소 루트가 아님", items["repository"]["detail"])

    def test_regression_missing_git_is_said_and_the_folder_is_not_called_something_it_may_not_be(self):
        """Without Git nothing is known of the folder. It is a repository here, and is not said not to be one."""
        for known, reason in ((True, programs.GIT_GONE), (False, programs.NO_GIT)):
            found = dict(programs._FOUND, git="somewhere") if known else {k: v for k, v in programs._FOUND.items() if k != "git"}
            with self.subTest(known=known), patch.object(programs, "path", return_value=None), \
                    patch.dict(programs._FOUND, found, clear=True):
                told, items = self.ask(self.home)
                self.assertEqual((items["git"]["state"], items["git"]["action"]), ("fail", reason))
                self.assertEqual(items["repository"]["state"], "fail")
                self.assertIn("확인하지 못함", items["repository"]["detail"])
                self.assertNotIn("저장소가 아님", items["repository"]["detail"])
                self.assertEqual(told["verdict"], "이 폴더에서는 AWR을 쓸 수 없습니다.")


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
    FILE = Path(".git/awr-claude/audit/errors.jsonl")

    def session(self, dispatch, name="awr_status", **arguments):
        init = {"id": 0, "method": "initialize", "params": {"protocolVersion": "2025-11-25",
                                                            "capabilities": {"elicitation": {"form": {}}}}}
        call = {"id": 9, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
        raw = "".join(json.dumps(dict(jsonrpc="2.0", **f)) + "\n" for f in (init, {"method": "notifications/initialized"}, call))
        out = BytesIO()
        serve(manager.TOOLS, dispatch, BytesIO(raw.encode()), out, audit=manager.audit(self.home),
              fault=manager.faults(self.home))
        return [json.loads(line) for line in out.getvalue().splitlines()][-1]["result"]

    def rows(self):
        return [json.loads(line) for line in self.FILE.read_text("utf-8").splitlines()]

    def test_regression_unexpected_error_leaves_where_it_came_from_and_nothing_a_person_typed(self):
        self.call("setup", repo="local", checks=[], test=PYTHON)

        def broken(root, op, args, ask):
            raise RuntimeError(self.SECRET)
        with patch.object(manager, "route", side_effect=broken):
            reply = self.session(manager.dispatch, task=SOLO)
        self.assertTrue(reply["isError"])
        self.assertEqual(reply["content"][0]["text"], GENERIC)
        row, = self.rows()
        self.assertEqual((row["tool"], row["error"]), ("awr_status", "RuntimeError"))
        self.assertEqual([(f["file"], f["function"]) for f in row["where"]][:2],
                         [("mcp_wire.py", "serve"), ("manager.py", "dispatch")])
        self.assertEqual(sorted(row), ["at", "error", "pid", "tool", "where"])
        for frame in row["where"]:
            self.assertEqual(sorted(frame), ["file", "function", "line"])
            self.assertNotIn(os.sep, frame["file"])
        text = self.FILE.read_text("utf-8")
        for part in ("token-9f3a", "someone", SOLO, str(self.home)):
            self.assertNotIn(part, text)
        told, items = self.look()
        self.assertEqual((items["errors"]["state"], told["ready"]), ("info", True))
        for part in ("1건", "기록에 남은 마지막 오류", "awr_status", "RuntimeError", "manager.py"):
            self.assertIn(part, items["errors"]["detail"])
        self.assertIn("기록하지 못한 오류가 있을 수 있으니", items["errors"]["action"])

    def test_added_refusal_with_a_reason_is_not_an_error_to_record(self):
        reply = self.session(manager.dispatch, task=SOLO)  # Not registered: refused with a reason a person can act on.
        self.assertTrue(reply["isError"])
        self.assertFalse(self.FILE.exists())

    def test_regression_diagnosis_that_fails_writes_nothing_either(self):
        self.call("setup", repo="local", checks=[], test=PYTHON)
        before = tree()
        with patch.object(diagnosis, "report", side_effect=RuntimeError(self.SECRET)):
            reply = self.session(manager.dispatch, name="awr_diagnose")
        self.assertEqual((reply["isError"], reply["content"][0]["text"]), (True, GENERIC))
        self.assertEqual(tree(), before)
        self.assertFalse(self.FILE.exists())

    def test_added_record_that_cannot_be_written_changes_nothing_of_the_answer(self):
        def broken(name, args, ask):
            raise KeyError("x")
        with patch.object(approval, "_append", side_effect=OSError("disk full")) as tried:
            reply = self.session(broken, task=SOLO)
        self.assertEqual((reply["isError"], reply["content"][0]["text"]), (True, GENERIC))
        (folder, name, row), = [call.args for call in tried.call_args_list]
        self.assertEqual((name, row["tool"], row["error"]), ("errors.jsonl", "awr_status", "KeyError"))

    def test_added_place_that_is_not_a_file_is_left_out_and_the_rest_is_kept(self):
        """Code given as text has a name that is no path. On Windows asking where it is fails."""
        try:
            exec(compile("raise KeyError('x')", "<stdin>", "exec"))
        except KeyError as exc:
            approval.fault(Path(".git/awr-claude"), "awr_x", exc, Path(manager.__file__).resolve().parent)
        row, = self.rows()
        self.assertEqual((row["tool"], row["error"], row["where"]), ("awr_x", "KeyError", []))

    def test_added_line_cut_short_is_counted_apart(self):
        self.FILE.parent.mkdir(parents=True)
        self.FILE.write_bytes(b'{"at": "t", "tool": "awr_x", "error": "E", "where": []}\n{"at": ')
        self.assertEqual(approval.faults(Path(".git/awr-claude")), dict(
            count=1, unread=1, last=[dict(at="t", tool="awr_x", error="E", where=[])]))
        self.assertEqual(approval.faults(Path("nowhere")), dict(count=0, unread=0, last=[]))
