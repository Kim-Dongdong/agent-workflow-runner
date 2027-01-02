"""The tool and the terminal command that change the registered settings, as a person meets them.

Real Git repositories and real record files. The form is answered by the test. What it showed is kept,
so a test can say what a person would have read before approving.

`test_regression_*` failed before the change: there was no way to correct the settings. `test_added_*`
cover behaviour that did not exist. `test_control_*` passed before it as well and must stay.
"""
import builtins
import contextlib
import io
import json
import os
from pathlib import Path
from unittest.mock import patch

import approval
import awr
import manager
import settings

import test_check_launch as launch
import test_feature as planned
import test_feature_view as looking
import test_settings as base

SOLO, A, B, TOOL, PYTHON = launch.SOLO, launch.A, launch.B, launch.TOOL, launch.PYTHON
OTHER = ["python", "-B", "-c", "pass"]


class Tool(base.Base):
    def setUp(self):
        super().setUp()
        self.forms, self.during = [], None

    def ask(self, answer=True):
        def ask(message):
            ask.request_id = "awr-" + format(len(self.forms), "024x")
            self.forms.append(str(message))
            if self.during:  # What happens in the world while the form waits for its answer.
                self.during()
            return answer
        return ask

    def settings(self, answer=True, **args):
        with contextlib.redirect_stdout(io.StringIO()):
            return manager.dispatch("awr_settings", args, self.ask(answer))

    def denied(self, answer=True, **args):
        kept = self.files()
        with self.assertRaises(ValueError) as caught:
            self.settings(answer, **args)
        self.assertEqual(self.files(), kept)
        return str(caught.exception)

    def remote(self, test=PYTHON, checks=("test",)):
        self.call("setup", repo="owner/project", checks=list(checks), test=list(test))

    def log(self):
        return approval.rows(self.root, "approvals.jsonl")


class Changed(Tool):
    def test_regression_wrong_command_is_corrected_in_the_conversation_and_the_task_goes_on(self):
        self.register([TOOL])
        self.call("start", task=SOLO)
        Path(launch.EDIT[SOLO]).write_text("1\n")
        self.assertIn(TOOL, self.refused("test", task=SOLO))
        self.assertEqual(self.call("overview")["revision"], 0)

        told = self.settings(test=PYTHON)

        self.assertEqual(len(self.forms), 1)
        form = self.forms[0]
        for part in ("[AWR 승인] 프로젝트 설정 변경", "검사 명령", TOOL + " → " + " ".join(PYTHON), "0 → 1",
                     "새 설정으로 옮기는 작업", SOLO, "검사 실행 없음", "엄격한지는 AWR이 판단하지 못합니다"):
            self.assertIn(part, form)
        self.assertEqual((told["change"]["stage"], told["change"]["moved"]), ("done", [SOLO]))
        self.assertEqual((told["test"], told["revision"], told["settings_change"]), (PYTHON, 1, None))
        intent = settings._intent(self.root, 1, told["change"]["attempt"])
        self.assertEqual((intent["channel"], intent["request"]), ("conversation", "awr-" + "0" * 24))
        self.assertIn(["새 설정으로 옮기는 작업", SOLO], intent["shown"])
        self.assertEqual(self.call("test", task=SOLO)["phase"], "TESTED")

    def test_added_form_that_is_not_approved_writes_nothing(self):
        self.register([TOOL])
        self.call("start", task=SOLO)
        self.assertIn("취소", self.denied(False, test=PYTHON))
        self.assertEqual(len(self.forms), 1)
        self.assertEqual(self.profile()["test"], [TOOL])

    def test_regression_overview_tells_the_registered_feature_limit(self):
        self.assertIsNone(self.call("overview")["feature_limit"])  # Not registered yet.
        self.register(PYTHON)
        self.assertNotIn("feature_limit", self.profile())
        self.assertEqual(self.call("overview")["feature_limit"], 3)  # The default, when none was given.
        self.settings(feature_limit=2)
        told = self.call("overview")
        self.assertEqual((told["feature_limit"], told["revision"]), (2, 1))

    def test_added_only_what_is_named_changes(self):
        self.register(PYTHON)
        first = self.profile()
        self.settings(feature_limit=2)
        self.assertEqual(self.profile(), dict(first, feature_limit=2, revision=1))
        self.assertIn("Feature 동시 구현 상한", self.forms[0])
        self.assertIn("3건 (기본값) → 2건", self.forms[0])
        self.settings(test=OTHER)
        self.assertEqual(self.profile(), dict(first, feature_limit=2, test=OTHER, revision=2))

    def test_added_values_that_the_first_registration_refuses_are_refused_here_too(self):
        self.register(PYTHON)
        for bad, why in ((dict(test=["bash", "run.sh"]), "직접 실행할"), (dict(test=["python", "a b"]), "공백"),
                         (dict(repo="owner/project"), "--check"), (dict(checks=["test"]), "local은"),
                         (dict(repo="../x"), "owner/repo"), (dict(), "하나 이상"), (dict(test=PYTHON), "바뀌는 값이 없습니다")):
            with self.subTest(bad=bad):
                self.assertIn(why, self.denied(**bad))
        self.assertIn("입력이 맞지 않습니다", self.denied(adapter="ci.py"))  # Never from the conversation.
        self.assertIn("입력이 맞지 않습니다", self.denied(feature_limit=4))
        self.assertEqual(self.forms, [])

    def test_added_local_project_becomes_a_remote_one_and_back_when_no_task_waits(self):
        self.register(PYTHON)
        self.call("start", task=SOLO)
        Path(launch.EDIT[SOLO]).write_text("1\n")
        self.assertEqual(self.call("test", task=SOLO)["phase"], "TESTED")
        tested = self.records(SOLO)
        self.settings(repo="owner/project", checks=["test", "lint"])
        self.assertEqual((self.profile()["repo"], self.profile()["required"]), ("owner/project", ["test", "lint"]))
        self.assertIn(f"{SOLO}(TESTED)", self.forms[0])
        self.assertEqual(self.records(SOLO), tested)  # Not moved. Its result belongs to the old settings.
        self.assertIn("프로젝트 설정이 바뀌었습니다", self.refused("test", task=SOLO))
        self.settings(repo="local", checks=[])
        self.assertEqual((self.profile()["repo"], self.profile()["required"], self.profile()[settings.KEY]),
                         ("local", [], 2))

    def test_added_lists_of_checks_that_differ_never_make_the_same_form(self):
        """Found in review: one name with a comma in it and two names were shown as the same line."""
        self.remote()
        for one, other in ((["ci\u00a0suite"], ["ci suite"]), (["ci\u200bsuite"], ["cisuite"]), (["ci\u3000suite"], ["ci suite"]),
                           (["ci\u2420\u2420suite"], ["ci  suite"]),
                           (["ci\u3164"], ["ci"]), (["ci\u2800x"], ["ci x"]), (["ci\ufe0f"], ["ci"]), (["c\u0456"], ["ci"]),
                           (["검사"], ["검사\u115f"]),
                           (["unit, lint"], ["unit", "lint"]), (["ci  suite"], ["ci suite"]), (["a, b", "c"], ["a", "b, c"])):
            with self.subTest(one=one):
                self.forms.clear()
                self.denied(False, checks=one)
                self.denied(False, checks=other)
                self.assertEqual(len(self.forms), 2)
                self.assertNotEqual(self.forms[0], self.forms[1])
        self.assertIn('"test" → "unit, lint"', self.shown(["unit, lint"]))
        self.assertIn('"test" → "unit", "lint"', self.shown(["unit", "lint"]))
        self.assertIn('"test" → "단위 검사", "c\\u0456"', self.shown(["단위 검사", "c\u0456"]))

    def shown(self, checks):
        self.forms.clear()
        self.denied(False, checks=checks)
        return self.forms[0]

    def test_added_every_task_that_is_moved_is_named(self):
        names = [f"TT-{i:02d}" for i in range(1, 9)]
        for name in names:
            self.assertIn(name, awr._tasks(names))
        self.assertEqual(awr._tasks([]), "없음")

    def test_added_request_that_mixes_a_change_with_an_unfinished_one_is_refused(self):
        self.register(PYTHON)
        self.assertIn("시도 ID와 함께", self.denied(action="void", feature_limit=2))
        self.assertIn("비어 있습니다", self.denied(test=[]))
        self.assertEqual(self.forms, [])

    def test_added_tool_is_listed_and_is_not_a_query(self):
        names = [tool["name"] for tool in manager.TOOLS]
        self.assertEqual(len(names), 39)
        self.assertIn("awr_settings", names)
        self.assertNotIn("settings", manager.READ_ONLY)
        self.assertEqual(manager.SCHEMAS["awr_settings"]["required"], [])


class Held(Tool):
    """A task waits at READY. What checks it may be corrected when it never ran, and never lessened."""
    def waiting(self, test, remote=False):
        self.remote(test) if remote else self.register(test)
        self.call("start", task=SOLO)

    def test_added_command_that_starts_is_not_replaced_while_a_task_waits(self):
        self.waiting(PYTHON)
        said = self.denied(test=OTHER)
        self.assertIn(SOLO, said)
        self.assertIn("시작되지 못한 경우에만", said)
        self.assertEqual(self.forms, [])

    def test_added_task_that_waits_after_a_failed_check_keeps_the_check_that_failed(self):
        """The case the limit exists for: leave to fix was given, and the command would be made one that passes."""
        self.waiting(PYTHON)
        Path(launch.EDIT[SOLO]).write_text("fail\n")
        self.refused("test", task=SOLO)
        self.assertEqual(self.records(SOLO)[-1]["phase"], "LOCAL_FAILED")
        self.call("fix", task=SOLO, ac="AC-01", evidence="the check ended with 1", hypothesis="wrong value", seconds=0)
        self.assertEqual(self.records(SOLO)[-1]["phase"], "READY")
        self.assertIn("시작되지 못한 경우에만", self.denied(test=OTHER))
        self.settings(feature_limit=2)  # What does not touch the checks is still allowed.
        self.assertEqual(self.records(SOLO)[-1]["profile"]["feature_limit"], 2)

    def test_added_check_that_once_failed_stands_though_its_program_is_gone_now(self):
        launch.install(self.bin, "failing")
        self.waiting([TOOL])
        Path(launch.EDIT[SOLO]).write_text("1\n")
        self.refused("test", task=SOLO)
        self.assertEqual(self.records(SOLO)[-1]["phase"], "LOCAL_FAILED")
        self.call("fix", task=SOLO, ac="AC-01", evidence="the check ended with 2", hypothesis="wrong value", seconds=0)
        self.assertEqual(self.records(SOLO)[-1]["phase"], "READY")
        self.assertNotIn("local", self.records(SOLO)[-1])
        launch.install(self.bin, None)
        self.assertFalse(settings.found([TOOL])[0])
        said = self.denied(test=PYTHON)
        self.assertIn("이미 검사 결과를 받은 작업", said)
        self.assertIn(SOLO, said)
        self.assertEqual(self.forms, [])

    def test_added_program_that_came_back_while_the_form_waited_is_not_replaced(self):
        self.waiting([TOOL])
        self.during = lambda: launch.install(self.bin, "good")
        self.assertIn("시작되지 못한 경우에만", self.denied(test=PYTHON))
        self.assertEqual(len(self.forms), 1)  # Approved, and still not applied.

    def test_added_program_that_cannot_be_found_now_may_be_replaced(self):
        self.waiting([TOOL])
        self.call("start", task=A)
        self.assertEqual(sorted(self.settings(test=PYTHON)["change"]["moved"]), [A, SOLO])
        self.assertIn("검사 실행 파일", self.forms[0])

    def test_added_program_that_is_there_may_be_replaced_only_when_every_waiting_task_failed_to_start_it(self):
        self.waiting([TOOL])
        self.call("start", task=A)
        launch.install(self.bin, "broken")
        Path(launch.EDIT[SOLO]).write_text("1\n")
        self.refused("test", task=SOLO)
        self.assertIn("launch", self.records(SOLO)[-1])
        self.assertNotIn("launch", self.records(A)[-1])
        self.assertIn("시작되지 못한 경우에만", self.denied(test=PYTHON))  # A never tried it.
        Path(launch.EDIT[SOLO]).write_text("0\n")
        Path(launch.EDIT[A]).write_text("1\n")
        self.refused("test", task=A)
        self.assertIn("launch", self.records(A)[-1])
        Path(launch.EDIT[A]).write_text("0\n")
        self.assertEqual(sorted(self.settings(test=PYTHON)["change"]["moved"]), [A, SOLO])

    def test_added_repository_and_required_checks_are_kept_while_a_task_waits(self):
        self.waiting(PYTHON, remote=True)
        self.assertIn("저장소와 CI 어댑터", self.denied(repo="local", checks=[]))
        self.assertIn("저장소와 CI 어댑터", self.denied(repo="owner/other"))
        self.assertIn("더할 수만", self.denied(checks=["lint"]))  # One taken away, though another is added.
        self.assertEqual(self.forms, [])
        self.settings(checks=["test", "lint"])  # One more check is not less.
        self.assertEqual(self.records(SOLO)[-1]["profile"]["required"], ["test", "lint"])


class Unfinished(Tool):
    def setUp(self):
        super().setUp()
        self.register([TOOL])
        self.call("start", task=SOLO)
        self.call("start", task=A)
        self.old = self.profile()

    def stop(self, after=None):
        halt = base.stopping(after) if after else patch.object(os, "replace", side_effect=PermissionError(13, "in use"))
        with halt, patch.object(settings.time, "sleep"), self.assertRaises(OSError):
            self.settings(test=PYTHON)
        self.forms.clear()
        return self.call("overview")["settings_change"]

    def test_added_change_that_stopped_part_way_is_shown_and_finished_after_a_new_approval(self):
        told = self.stop(2)
        self.assertEqual((told["stage"], len(told["moved"]), len(told["waiting"])), ("replaced", 1, 1))
        attempt = told["attempt"]
        self.assertEqual(self.denied(test=OTHER), settings.UNFINISHED)  # No new values until it is finished.
        self.assertEqual(self.refused("start", task=B), settings.UNFINISHED)
        self.assertIn("새 값은 받지 않습니다", self.denied(attempt=attempt, action="resume", test=OTHER))
        self.assertIn("새 값은 받지 않습니다", self.denied(attempt=attempt))
        for empty in (dict(checks=[]), dict(test=[])):  # An empty list is a value too.
            self.assertIn("새 값은 받지 않습니다", self.denied(attempt=attempt, action="resume", **empty))
        self.assertIn("이어서 적용하세요", self.denied(attempt=attempt, action="void"))
        self.assertEqual(self.forms, [])

        self.assertIn("취소", self.denied(False, attempt=attempt, action="resume"))
        self.assertEqual(self.call("overview")["settings_change"]["stage"], "replaced")
        done = self.settings(attempt=attempt, action="resume")

        form = self.forms[-1]
        for part in ("이어서 적용", attempt, TOOL + " → " + " ".join(PYTHON), "이미 옮긴 작업", "아직 옮기지 않은 작업",
                     told["moved"][0], told["waiting"][0], "conversation", "새 값은 받지 않습니다"):
            self.assertIn(part, form)
        self.assertEqual((done["change"]["stage"], sorted(done["change"]["moved"])), ("done", [A, SOLO]))
        self.assertEqual((done["settings_change"], done["revision"], done["test"]), (None, 1, PYTHON))
        kept, shown = self.files(), len(self.forms)
        again = self.settings(attempt=attempt, action="resume")  # Already complete: the result, and no form.
        self.assertEqual(again["change"]["stage"], "done")
        self.assertEqual((self.files(), len(self.forms)), (kept, shown))
        self.assertEqual(self.call("start", task=B)["phase"], "READY")

    def test_added_change_that_applied_nothing_is_set_aside_and_asked_again(self):
        told = self.stop()
        self.assertEqual((told["stage"], told["moved"], sorted(told["waiting"])), ("intent", [], [A, SOLO]))
        attempt = told["attempt"]
        self.assertEqual(self.denied(attempt=attempt, action="resume"), settings.NOTHING)
        self.assertEqual(self.forms, [])
        self.assertIn("취소", self.denied(False, attempt=attempt, action="void"))
        told = self.settings(attempt=attempt, action="void")
        self.assertIn("무효 처리", self.forms[-1])
        self.assertIn("아무것도 적용하지 않은", self.forms[-1])
        self.assertEqual((told["change"]["stage"], told["settings_change"], told["revision"]), ("void", None, 0))
        kept, shown = self.files(), len(self.forms)
        self.settings(attempt=attempt, action="void")  # A second time: nothing, and no form.
        self.assertEqual((self.files(), len(self.forms)), (kept, shown))
        self.assertIn("무효", self.denied(attempt=attempt, action="resume"))
        self.assertEqual(self.profile(), self.old)
        self.assertEqual(self.settings(test=PYTHON)["revision"], 1)

    def test_added_state_that_was_read_wrongly_once_never_skips_the_form(self):
        """Found in review: a first reading that failed sent the request to the branch that answers
        without a form, and that branch then read again and wrote."""
        for action, after in (("void", None), ("resume", 1)):
            with self.subTest(action=action):
                attempt = self.stop(after)["attempt"]
                true = settings.report(self.root)
                wrong = [dict(true, stage="conflict")]
                with patch.object(settings, "report", side_effect=lambda root: wrong.pop() if wrong else true):
                    self.assertIn("달라졌습니다", self.denied(attempt=attempt, action=action))
                self.assertEqual(self.forms, [])
                self.settings(attempt=attempt, action=action)  # As it should be: asked, then done.
                self.assertEqual(len(self.forms), 1)
                self.assertIsNone(self.call("overview")["settings_change"])

    def test_added_id_of_no_change_is_refused_and_no_form_is_shown(self):
        self.stop(1)
        for action in ("resume", "void"):
            self.denied(attempt="0" * 12, action=action)
        self.assertEqual(self.forms, [])

    def test_added_records_that_cannot_be_told_apart_are_shown_and_nothing_is_applied(self):
        told = self.stop(1)
        settings.publish(self.root / SOLO / "00002.json", dict(self.records(SOLO)[-1], ticket="0" * 64))
        seen = self.call("overview")["settings_change"]
        self.assertEqual((seen["stage"], seen["conflict"]), ("conflict", [SOLO]))
        for action in ("resume", "void"):
            self.assertTrue(self.denied(attempt=told["attempt"], action=action).startswith(settings.UNCLEAR))
        (self.root / settings.FOLDER / "notes.txt").write_text("x")
        seen = self.call("overview")["settings_change"]
        self.assertEqual(seen["stage"], "unclear")
        self.assertTrue(seen["reason"].startswith(settings.UNCLEAR))
        self.assertEqual(self.forms, [])


class Terminal(Tool):
    """The same change from a terminal. A person types the label, and the request and answer are logged."""
    def typed(self, text, *argv, person=True):
        def read(prompt=""):
            if isinstance(text, BaseException):
                raise text
            return text
        stack = contextlib.ExitStack()
        with stack:
            if person:
                stack.enter_context(patch.object(awr, "human"))
            stack.enter_context(patch.object(builtins, "input", side_effect=read))
            return self.terminal("settings", *argv)

    def test_added_change_from_the_terminal_is_applied_and_logged(self):
        self.register([TOOL])
        self.call("start", task=SOLO)
        self.assertEqual(self.log(), [r for r in self.log() if r.get("channel") is None])
        before = len(self.log())
        code, said = self.typed("SETTINGS", "--test", *PYTHON)
        self.assertEqual(code, 0, said)
        for part in ("[AWR 승인] 프로젝트 설정 변경", "요청 ID", "새 설정으로 옮기는 작업", SOLO):
            self.assertIn(part, said)
        self.assertEqual((self.profile()["test"], self.profile()[settings.KEY]), (PYTHON, 1))
        asked, answered = self.log()[before:]
        self.assertEqual((asked["event"], asked["operation"], asked["tool"], asked["channel"]),
                         ("request", "settings", "awr_settings", "terminal"))
        self.assertEqual((answered["event"], answered["approved"], answered["request_id"], answered["channel"]),
                         ("response", True, asked["request_id"], "terminal"))
        self.assertIn(asked["request_id"], said)
        attempt = json.loads(said[said.rindex("\n{"):])["attempt"]
        intent = settings._intent(self.root, 1, attempt)
        self.assertEqual((intent["channel"], intent["request"]), ("terminal", asked["request_id"]))

    def test_added_answer_that_is_not_the_label_writes_nothing_but_the_log(self):
        self.register([TOOL])
        for answer in ("yes", EOFError()):
            with self.subTest(answer=repr(answer)):
                before, kept = len(self.log()), self.profile()
                code, said = self.typed(answer, "--test", *PYTHON)
                self.assertEqual(code, 1)
                self.assertIn("취소", said)
                self.assertEqual((self.profile(), self.changes()), (kept, []))
                asked, answered = self.log()[before:]
                self.assertEqual((answered["approved"], answered["reason"], answered["request_id"]),
                                 (False, "declined", asked["request_id"]))

    def test_added_terminal_that_no_person_sits_at_is_refused_before_anything_is_logged(self):
        self.register([TOOL])
        before = len(self.log())
        code, said = self.typed("SETTINGS", "--test", *PYTHON, person=False)
        self.assertEqual(code, 1)
        self.assertIn("개발자 전용", said)
        self.assertEqual((len(self.log()), self.profile()["test"], self.changes()), (before, [TOOL], []))

    def test_added_unfinished_change_is_finished_from_the_terminal(self):
        self.register([TOOL])
        self.call("start", task=SOLO)
        with base.stopping(1):
            code, said = self.typed("SETTINGS", "--test", *PYTHON)
        self.assertEqual(code, 1)
        attempt = self.call("overview")["settings_change"]["attempt"]
        code, said = self.typed("SETTINGS", "--test", *OTHER)
        self.assertEqual(code, 1)
        self.assertIn(settings.UNFINISHED, said)
        code, said = self.typed("VOID", "--void", attempt)
        self.assertEqual(code, 1)
        self.assertIn("이어서 적용하세요", said)
        code, said = self.typed("RESUME", "--resume", attempt)
        self.assertEqual(code, 0, said)
        self.assertIn("이어서 적용", said)
        self.assertIsNone(self.call("overview")["settings_change"])
        self.assertEqual(self.records(SOLO)[-1]["profile"]["test"], PYTHON)
        self.assertEqual([r["event"] for r in self.log() if r.get("channel") == "terminal"],
                         ["request", "response"] * 2)
        kept = self.files()
        code, said = self.typed("RESUME", "--resume", attempt)  # Already complete: its result, and nothing written.
        self.assertEqual(code, 0, said)
        self.assertIn('"done"', said)
        self.assertNotIn("[AWR 승인]", said)
        self.assertEqual(self.files(), kept)
        code, said = self.typed("RESUME", "--resume", attempt, "--no-checks")
        self.assertEqual(code, 1)
        self.assertIn("새 값은 받지 않습니다", said)

    def test_regression_adapter_file_that_changed_is_pinned_again_from_the_terminal_only(self):
        script = self.bin / "ci.py"
        script.write_text("print('one')\n")
        self.remote()
        code, said = self.typed("SETTINGS", "--adapter", str(script))
        self.assertEqual(code, 0, said)
        first = self.profile()["adapter"]
        self.assertEqual((first["path"], self.profile()[settings.KEY]), (str(script), 1))
        self.assertIn("CI 어댑터", said)
        code, said = self.typed("SETTINGS", "--adapter", str(script))  # The same file, unchanged.
        self.assertEqual(code, 1)
        self.assertIn("바뀌는 값이 없습니다", said)
        script.write_text("print('two')\n")
        code, said = self.typed("SETTINGS", "--adapter", str(script))
        self.assertEqual(code, 0, said)
        second = self.profile()["adapter"]
        self.assertEqual((second["path"], self.profile()[settings.KEY]), (str(script), 2))
        self.assertNotEqual(second["sha256"], first["sha256"])
        for part in (first["sha256"][:12], second["sha256"][:12]):
            self.assertIn(part, said)
        script.write_text("print('three')\n")
        self.settings(feature_limit=2)  # Another change from the conversation leaves the pin as it is.
        self.assertEqual(self.profile()["adapter"], second)
        said = self.denied(repo="local", checks=[])  # It would take the pin away: not from the conversation.
        self.assertIn("터미널에서만", said)
        self.assertEqual(self.forms[1:], [])
        code, said = self.typed("SETTINGS", "--adapter", str(self.home / "proof.py"))  # Inside the repository.
        self.assertEqual(code, 1)
        self.assertIn("저장소 외부", said)
        code, said = self.typed("SETTINGS", "--repo", "local", "--no-checks")
        self.assertEqual(code, 0, said)
        self.assertIn("CI 어댑터", said)  # The form says that the pin goes.
        self.assertIsNone(self.profile()["adapter"])

    def test_added_options_that_contradict_each_other_are_refused(self):
        self.register(PYTHON)
        for argv in (("--resume", "0" * 12, "--void", "0" * 12), ("--check", "a", "--no-checks"), ()):
            with self.subTest(argv=argv):
                self.assertEqual(self.typed("SETTINGS", *argv)[0], 1)
        self.assertEqual(self.changes(), [])


class Kept(Tool):
    def test_control_first_registration_asks_what_it_asked_before(self):
        for bad, why in ((dict(repo="local", checks=[], test=["bash", "run.sh"]), "직접 실행할"),
                         (dict(repo="local", checks=["test"], test=PYTHON), "local은"),
                         (dict(repo="a", checks=["test"], test=PYTHON), "owner/repo"),
                         (dict(repo="local", checks=[], test=["python", "a b"]), "공백"),
                         (dict(repo="owner/project", checks=["test", "test"], test=PYTHON), "검사 이름")):
            with self.subTest(bad=bad):
                self.assertIn(why, self.refused("setup", **bad))
        self.assertFalse((self.root / "project.json").exists())
        self.call("setup", repo="local", checks=[], test=PYTHON, feature_limit=2)
        self.assertEqual(self.profile(), dict(repo="local", required=[], test=PYTHON, adapter=None, feature_limit=2))
        self.assertIn("덮어쓰지 않습니다", self.refused("setup", repo="local", checks=[], test=OTHER))


class Seen(looking.Looking):
    """What a Feature's own queries say of the settings: the ones it was planned under, whatever came after."""
    def test_added_ended_feature_shows_the_check_and_the_revision_it_was_planned_under(self):
        task, name = planned.A, planned.F
        self.call("setup", repo="local", checks=[], test=PYTHON)
        self.call("settings", feature_limit=2)  # Before the Feature: counted apart, as the registration is.
        self.denied("settings", "취소", answer=False, feature_limit=3)
        planned.doc(task)
        self.origin = awr.head()
        self.denied("feature_plan", "상한은 2건", **self.spec([task]))  # The change is what new plans go by.
        args = self.spec([task], limit=2)
        plan = self.call("feature_plan", **args)
        self.assertEqual(plan["blockers"], [])
        self.call("feature_start", **dict(args, plan_id=plan["plan_id"]))
        self.denied("settings", "Feature", test=OTHER)  # Not while a Feature is open.
        self.wave()
        self.land({task: "1"})
        self.call("feature_accept")
        first = self.look("feature_status", feature=name)
        self.assertEqual((first["test"], first["settings_revision"], first["gaps"]), (PYTHON, 1, []))
        forms = first["approvals"]
        self.assertEqual((forms["setup"], forms["settings"]),
                         (dict(asked=1, approved=1, declined=0), dict(asked=2, approved=1, declined=1)))
        self.assertIn("settings", first["approvals"]["reading"])

        self.call("settings", test=OTHER)  # After it ended.

        self.assertEqual((self.call("overview")["test"], self.call("overview")["revision"]), (OTHER, 2))
        after = self.look("feature_status", feature=name)
        self.assertEqual((after["test"], after["settings_revision"], after["approvals"]["settings"]),
                         (PYTHON, 1, forms["settings"]))
        summary = self.look("feature_summary", offset=0, feature=name)
        self.assertEqual((summary["test"], summary["settings_revision"]), (PYTHON, 1))
