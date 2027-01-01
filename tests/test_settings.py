"""The change of registered settings: its records, a stop at each step, and the lock of every entry.

Real Git repositories and real record files. A stop is made by letting the function that writes a record
fail after a given number of records, or the replacement of the settings file fail, so the files left
behind are the ones a real stop would leave. Nothing here is reachable from a tool or a command yet:
the functions are called directly.

`test_regression_*` failed before the change. `test_control_*` passed before it as well and must stay.
`test_added_*` cover behaviour that did not exist.
"""
import contextlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import awr
import locks
import programs
import settings

import test_check_launch as launch

ROOT = Path(__file__).resolve().parent.parent
SOLO, A, B, TOOL, PYTHON = launch.SOLO, launch.A, launch.B, launch.TOOL, launch.PYTHON
BUSY = "다른 매니저가 처리 중"
HOLD = ("import sys\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[1])\nimport locks\n"
        "with locks.exclusive(Path(sys.argv[2])):\n    print('held', flush=True)\n    sys.stdin.read()\n")


@contextlib.contextmanager
def stopping(after):
    """Let this many records be written, then fail each later one as a full disk would."""
    real, count = settings.publish, [0]

    def publish(path, data):
        count[0] += 1
        if count[0] > after:
            raise OSError(28, "no space left on device")
        return real(path, data)

    with patch.object(settings, "publish", side_effect=publish):
        yield


class Base(launch.Repo):
    def setUp(self):
        super().setUp()
        self.root = Path(".git/awr-claude").resolve()

    def register(self, test=PYTHON):
        self.call("setup", repo="local", checks=[], test=list(test))

    def profile(self):
        return json.loads((self.root / "project.json").read_text(encoding="utf-8"))

    def records(self, task):
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((self.root / task).glob("[0-9]*.json"))]

    def plan(self, **changes):
        values = {k: v for k, v in self.profile().items() if k != settings.KEY}
        values.update(changes)
        return settings.draft(self.root, values)

    def change(self, **changes):
        return settings.begin(self.root, self.plan(**changes), channel="test")

    def stopped(self, after=None, **changes):
        """Begin a change that stops: after this many records, or while the settings file is replaced."""
        halt = stopping(after) if after else patch.object(os, "replace", side_effect=PermissionError(13, "in use"))
        with halt, self.assertRaises(OSError):
            self.change(**changes)
        return settings.pending(self.root)

    def changes(self):
        folder = self.root / settings.FOLDER
        return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []

    def files(self):
        """Every record under the AWR folder with its bytes, but the lock file."""
        return {p.relative_to(self.root).as_posix(): p.read_bytes()
                for p in sorted(self.root.rglob("*")) if p.is_file() and p.name != "control.lock"}

    def terminal(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), \
                patch.object(sys, "argv", ["awr.py", *argv]):
            return awr.main(), out.getvalue()

    def unclear(self, run, *named):
        with self.assertRaises(ValueError) as caught:
            run()
        reason = str(caught.exception)
        self.assertTrue(reason.startswith(settings.UNCLEAR), reason)
        for name in named:
            self.assertIn(name, reason)


class Applied(Base):
    def test_regression_wrong_command_of_a_waiting_task_is_corrected_and_the_task_goes_on(self):
        """The case this work exists for: the registered program is not there, and a task waits at READY."""
        self.register([TOOL])
        self.call("start", task=SOLO)
        self.call("start", task=A)
        Path(launch.EDIT[SOLO]).write_text("1\n")
        self.assertIn(TOOL, self.refused("test", task=SOLO))
        before, first = self.profile(), {t: self.records(t) for t in (SOLO, A)}
        self.assertNotIn(settings.KEY, before)

        told = self.change(test=PYTHON)

        self.assertEqual((told["stage"], told["revision"], sorted(told["moved"])), ("done", 1, [A, SOLO]))
        self.assertEqual(self.changes(), [f"00001-{told['attempt']}.done.json", f"00001-{told['attempt']}.json"])
        intent = json.loads((self.root / settings.FOLDER / f"00001-{told['attempt']}.json").read_text("utf-8"))
        self.assertEqual((intent["before"], intent["after"]), (before, self.profile()))
        self.assertEqual(self.profile(), dict(before, test=PYTHON, revision=1))
        for task in (SOLO, A):
            records = self.records(task)
            self.assertEqual(records[:-1], first[task])  # Earlier records are exactly as they were.
            self.assertEqual(records[-1], dict(first[task][-1], profile=self.profile(), at=intent["at"],
                                               settings_change=told["attempt"]))
            for kept in launch.KEPT:
                if kept != "profile":
                    self.assertEqual(records[-1].get(kept), first[task][-1].get(kept), kept)
        self.assertIsNone(settings.pending(self.root))
        self.assertEqual(self.call("test", task=SOLO)["phase"], "TESTED")
        # Records the task made afterwards are its own: the completed change still reads as sound.
        self.assertIsNone(settings.pending(self.root))
        self.assertEqual(self.change(test=[TOOL])["revision"], 2)

    def test_added_reason_of_a_check_that_did_not_start_stays_with_the_old_command(self):
        self.register([TOOL])
        self.call("start", task=SOLO)
        Path(launch.EDIT[SOLO]).write_text("1\n")
        launch.install(self.bin, "broken")
        self.refused("test", task=SOLO)
        self.assertIn("launch", self.records(SOLO)[-1])
        self.change(test=PYTHON)
        self.assertIn("launch", self.records(SOLO)[-2])
        self.assertNotIn("launch", self.records(SOLO)[-1])
        self.assertNotIn("launch", self.call("status", task=SOLO))

    def test_added_values_put_back_get_a_new_revision_and_old_results_are_not_used(self):
        """A, then B, then A again. The settings read as at the start, and the result from the first A is void."""
        self.register(PYTHON)
        self.call("start", task=SOLO)
        Path(launch.EDIT[SOLO]).write_text("1\n")
        self.assertEqual(self.call("test", task=SOLO)["phase"], "TESTED")
        first, tested = self.profile(), self.records(SOLO)

        self.assertEqual(self.change(test=[TOOL])["moved"], [])
        self.assertEqual(self.change(test=PYTHON)["revision"], 2)

        self.assertEqual(self.profile(), dict(first, revision=2))
        self.assertEqual(self.records(SOLO), tested)  # A task with a result is not moved.
        self.assertIn("프로젝트 설정이 바뀌었습니다", self.refused("test", task=SOLO))
        # The commit names one reason for all it requires: a TESTED record under the settings as they are now.
        self.assertIn("TESTED 기록이 필요", self.refused("commit", task=SOLO, kind="candidate",
                                                       files=[launch.EDIT[SOLO]]))
        self.assertEqual(self.records(SOLO), tested)
        self.assertEqual(awr.git("log", "--format=%s").splitlines(), ["foundation"])
        self.assertEqual(self.call("status", task=SOLO)["phase"], "TESTED")  # Still shown, with its old command.
        self.assertEqual(self.call("status", task=SOLO)["profile"], first)

    def test_added_new_task_runs_under_settings_that_carry_a_revision(self):
        self.register([TOOL])
        self.change(test=PYTHON)
        self.call("start", task=SOLO)
        Path(launch.EDIT[SOLO]).write_text("1\n")
        self.assertEqual(self.call("test", task=SOLO)["phase"], "TESTED")
        self.assertEqual(self.records(SOLO)[-1]["profile"][settings.KEY], 1)


class Refused(Base):
    def test_added_nothing_is_written_when_the_plan_no_longer_holds(self):
        self.register([TOOL])
        self.call("start", task=SOLO)
        plan = self.plan(test=PYTHON)
        self.call("start", task=A)  # Happened while the person was reading the form.
        kept = self.files()
        with self.assertRaises(ValueError) as caught:
            settings.begin(self.root, plan, channel="test")
        self.assertIn("바뀌었습니다", str(caught.exception))
        self.assertEqual(self.files(), kept)

    def test_added_plan_no_longer_holds_when_a_task_that_is_not_moved_went_on(self):
        self.register(PYTHON)
        self.call("start", task=SOLO)
        Path(launch.EDIT[SOLO]).write_text("fail\n")
        self.refused("test", task=SOLO)
        self.assertEqual(self.records(SOLO)[-1]["phase"], "LOCAL_FAILED")
        plan = self.plan(test=[TOOL])
        self.assertEqual([(row["task"], row["phase"]) for row in plan["others"]], [(SOLO, "LOCAL_FAILED")])
        settings.publish(self.root / SOLO / "00004.json", dict(self.records(SOLO)[-1], at="later"))
        kept = self.files()
        with self.assertRaises(ValueError) as caught:
            settings.begin(self.root, plan, channel="test")
        self.assertIn("바뀌었습니다", str(caught.exception))
        self.assertEqual(self.files(), kept)

    def test_added_states_and_values_that_refuse_a_change(self):
        self.register(PYTHON)
        with self.assertRaises(ValueError) as same:
            self.plan()
        self.assertIn("바뀌는 값이 없습니다", str(same.exception))
        for bad in ({settings.KEY: 3}, {"test_env": "x"}, {"test": ("python", "x.py")}, {"extra": {1: "a"}},
                    {"extra": {1.5}}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):  # The last three do not survive a JSON file.
                self.plan(**bad)
        self.call("start", task=SOLO)
        Path(launch.EDIT[SOLO]).write_text("1\n")

        def stop(profile, *, before, **more):
            before()
            raise ValueError("the server ended while the check ran")

        with patch.object(awr, "check_test", side_effect=stop):
            self.refused("test", task=SOLO)
        self.assertEqual(self.records(SOLO)[-1]["phase"], "TESTING")
        kept = self.files()
        with self.assertRaises(ValueError) as caught:
            self.plan(test=[TOOL])
        self.assertIn(SOLO, str(caught.exception))
        self.assertIn("TESTING", str(caught.exception))
        self.assertEqual(self.files(), kept)

    def test_added_assignment_in_progress_refuses_a_change(self):
        self.register(PYTHON)
        plan = self.call("batch_plan", tasks=launch.PAIR)
        self.call("batch_start", tasks=launch.PAIR, plan_id=plan["plan_id"], parallel_tests=False)
        with self.assertRaises(ValueError) as caught:
            self.plan(test=[TOOL])
        self.assertIn("병렬 배정", str(caught.exception))

    def test_added_revision_must_be_a_whole_number_that_is_not_negative(self):
        self.assertEqual(settings.number({}), 0)
        self.assertEqual(settings.number({settings.KEY: 4}), 4)
        for bad in (True, -1, 1.0, "1", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                settings.number({settings.KEY: bad})

    def test_added_last_revision_the_record_names_can_hold_is_refused_before_anything_is_written(self):
        self.register(PYTHON)
        self.change(test=[TOOL])
        kept = self.files()
        with patch.object(settings, "LIMIT", 1), self.assertRaises(ValueError) as caught:
            self.plan(test=PYTHON)
        self.assertIn("한도", str(caught.exception))
        self.assertEqual(self.files(), kept)
        self.assertEqual(settings.LIMIT, 99999)
        self.assertEqual(len(f"{settings.LIMIT:05d}"), 5)

    def test_added_plan_that_only_compares_equal_to_the_present_one_is_not_stored(self):
        self.register([TOOL])
        self.call("start", task=SOLO)
        kept = self.files()
        for spoil in (lambda plan: plan["after"].update(revision=True),
                      lambda plan: plan["tasks"][0].update(last=True),
                      lambda plan: plan.pop("others")):
            with self.subTest():
                plan = self.plan(test=PYTHON)
                spoil(plan)
                with self.assertRaises(ValueError) as caught:
                    settings.begin(self.root, plan, channel="test")
                self.assertIn("바뀌었습니다", str(caught.exception))
                self.assertEqual(self.files(), kept)
        self.change(test=PYTHON)
        self.call("start", task=A)  # A waiting task whose settings carry True where the revision 1 belongs.
        record = self.records(A)[-1]
        self.assertEqual(record["profile"][settings.KEY], 1)
        (self.root / A / "00001.json").write_text(
            json.dumps(dict(record, profile=dict(record["profile"], revision=True))), encoding="utf-8")
        with self.assertRaises(ValueError) as caught:
            self.plan(test=[TOOL])
        self.assertIn(A, str(caught.exception))
        self.assertIn("현재 설정과 다릅니다", str(caught.exception))

    def test_added_task_whose_next_record_number_the_names_cannot_hold_refuses_a_change(self):
        self.register([TOOL])
        self.call("start", task=SOLO)
        self.change(test=PYTHON)
        kept = self.files()
        with patch.object(settings, "LIMIT", 2), self.assertRaises(ValueError) as caught:
            self.plan(test=[TOOL])
        self.assertIn(SOLO, str(caught.exception))
        self.assertIn("한도", str(caught.exception))
        self.assertEqual(self.files(), kept)

    def test_added_attempt_id_that_was_used_before_is_not_given_again(self):
        self.register([TOOL])
        real, given = settings.secrets.token_hex, iter(["a" * 12, "a" * 12, "a" * 12, "b" * 12])
        with patch.object(settings.secrets, "token_hex", side_effect=lambda n=None: next(given) if n == 6 else real(n)):
            self.assertEqual(self.change(test=PYTHON)["attempt"], "a" * 12)
            self.assertEqual(self.change(test=[TOOL])["attempt"], "b" * 12)
        self.assertIsNone(settings.pending(self.root))

    def test_added_completed_changes_that_do_not_follow_from_one_another(self):
        self.register([TOOL])
        self.change(test=PYTHON)
        second = self.change(test=[TOOL])
        path = self.root / settings.FOLDER / f"00002-{second['attempt']}.json"
        intent = json.loads(path.read_text(encoding="utf-8"))
        before = dict(intent["before"], test=["other"])  # Sound in itself. Not what the first change left.
        path.write_text(settings.encoded(dict(intent, before=before, before_hash=settings._mark(before))) + "\n",
                        encoding="utf-8")
        self.unclear(lambda: settings.pending(self.root), path.with_suffix(".done.json").name.replace(".json.done", ".done"))
        self.assertTrue(self.refused("start", task=SOLO).startswith(settings.UNCLEAR))

    def test_added_revision_in_the_settings_without_the_records_of_its_changes(self):
        self.register(PYTHON)
        (self.root / "project.json").write_text(json.dumps(dict(self.profile(), revision=2)), encoding="utf-8")
        self.unclear(lambda: self.plan(test=[TOOL]), "회차")


class Stopped(Base):
    """A stop right after each step. What is left is told apart, other requests wait, and the change ends once."""
    def setUp(self):
        super().setUp()
        self.register([TOOL])
        self.call("start", task=SOLO)
        self.call("start", task=A)
        self.old = self.profile()

    def waits(self):
        """Every request but a query is refused with the reason, on both paths, and nothing is written."""
        kept = self.files()
        self.assertEqual(self.refused("start", task=B), settings.UNFINISHED)
        self.assertEqual(self.refused("test", task=SOLO), settings.UNFINISHED)
        self.assertEqual(self.refused("setup", repo="local", checks=[], test=PYTHON), settings.UNFINISHED)
        code, said = self.terminal("test", SOLO)
        self.assertEqual(code, 1)
        self.assertIn(settings.UNFINISHED, said)
        with self.assertRaises(ValueError) as again:
            self.plan(test=PYTHON)
        self.assertEqual(str(again.exception), settings.UNFINISHED)
        self.assertEqual(self.call("status", task=SOLO)["phase"], "READY")
        self.assertEqual(self.terminal("status", SOLO)[0], 0)
        self.assertIn(SOLO, [row["task"] for row in self.call("overview")["tasks"]])
        self.assertEqual(self.files(), kept)

    def ends(self, told):
        self.assertEqual((told["stage"], sorted(told["moved"])), ("done", [A, SOLO]))
        self.assertEqual(self.profile(), dict(self.old, test=PYTHON, revision=1))
        self.assertEqual([len(self.records(t)) for t in (SOLO, A)], [2, 2])
        done = self.files()
        again = settings.resume(self.root, told["attempt"])  # Asked a second time: the result, and nothing more.
        self.assertEqual((again["stage"], sorted(again["moved"])), ("done", [A, SOLO]))
        self.assertEqual(self.files(), done)
        with self.assertRaises(ValueError):
            settings.void(self.root, told["attempt"])
        self.assertEqual(self.files(), done)
        self.assertIsNone(settings.pending(self.root))
        self.assertEqual(self.call("start", task=B)["phase"], "READY")

    def test_added_stop_before_the_settings_file_is_set_aside_and_asked_again(self):
        intent = self.stopped(test=PYTHON)
        first = intent["attempt"]
        self.assertEqual(settings.report(self.root)["stage"], "intent")
        self.assertEqual(self.profile(), self.old)
        self.assertEqual([p.name for p in self.root.glob("*.tmp")], [])
        self.waits()
        with self.assertRaises(ValueError) as caught:  # Nothing was applied, so there is nothing to go on with.
            settings.resume(self.root, first)
        self.assertEqual(str(caught.exception), settings.NOTHING)
        self.assertEqual(self.profile(), self.old)

        settings.void(self.root, first)
        self.assertEqual(self.changes(), [f"00001-{first}.json", f"00001-{first}.void.json"])  # The intent is kept.
        self.assertIsNone(settings.pending(self.root))
        kept = self.files()
        settings.void(self.root, first)  # A second time does nothing.
        with self.assertRaises(ValueError) as stale:  # A change that was set aside is never applied.
            settings.resume(self.root, first)
        self.assertIn("무효", str(stale.exception))
        self.assertEqual(self.files(), kept)
        self.assertEqual(self.profile(), self.old)

        told = self.change(test=PYTHON)  # The revision was not used up. The attempt is another one.
        self.assertEqual(told["revision"], 1)
        self.assertNotEqual(told["attempt"], first)
        with self.assertRaises(ValueError):
            settings.resume(self.root, first)
        self.ends(told)

    def test_added_settings_file_that_another_program_holds_for_a_moment_is_replaced(self):
        real, calls = os.replace, []

        def replace(source, target):
            calls.append(target)
            if len(calls) < 3:
                raise PermissionError(13, "in use")
            return real(source, target)

        with patch.object(os, "replace", side_effect=replace), patch.object(settings.time, "sleep"):
            told = self.change(test=PYTHON)
        self.assertEqual(len(calls), 3)
        self.ends(told)

    def test_added_stop_while_a_change_is_set_aside_leaves_it_unfinished(self):
        intent = self.stopped(test=PYTHON)
        with patch.object(os, "fsync", side_effect=OSError(5, "input/output error")), self.assertRaises(OSError):
            settings.void(self.root, intent["attempt"])
        self.assertEqual(self.changes(), [f"00001-{intent['attempt']}.json"])
        self.assertEqual(settings.pending(self.root), intent)
        self.waits()
        settings.void(self.root, intent["attempt"])
        self.assertIsNone(settings.pending(self.root))
        self.assertEqual(self.call("start", task=B)["phase"], "READY")

    def test_added_record_that_a_change_was_set_aside_must_agree_with_its_intent(self):
        intent = self.stopped(test=PYTHON)
        path = self.root / settings.FOLDER / f"00001-{intent['attempt']}.void.json"
        right = dict(attempt=intent["attempt"], revision=1, before_hash=intent["before_hash"], at="now")
        for other in (dict(revision=2), dict(revision=True), dict(before_hash="0" * 64)):
            with self.subTest(other=other):
                settings.publish(path, dict(right, **other))
                self.unclear(lambda: settings.pending(self.root), path.name)
                self.assertTrue(self.refused("start", task=B).startswith(settings.UNCLEAR))
                path.unlink()
        settings.void(self.root, intent["attempt"])
        self.assertIsNone(settings.pending(self.root))
        # Set aside, and the settings are no longer the ones that attempt started from.
        (self.root / "project.json").write_text(json.dumps(dict(self.old, test=["other"])), encoding="utf-8")
        self.unclear(lambda: settings.pending(self.root), f"00001-{intent['attempt']}.json")
        self.assertTrue(self.refused("start", task=B).startswith(settings.UNCLEAR))

    def test_regression_record_cut_after_a_completed_change_does_not_stop_other_tasks(self):
        """The task's own later records, a cut one included, are not the change's to judge."""
        told = self.change(test=PYTHON)
        (self.root / SOLO / "00003.json").write_bytes(b"")  # What a stop while the next record is written leaves.
        self.assertIsNone(settings.pending(self.root))
        self.assertEqual(self.call("start", task=B)["phase"], "READY")
        self.assertEqual(self.terminal("status", A)[0], 0)
        self.assertEqual(settings.resume(self.root, told["attempt"])["stage"], "done")
        (self.root / SOLO / "00002.json").write_bytes(b"")  # The record the change itself left is another matter.
        self.unclear(lambda: settings.pending(self.root), f"00001-{told['attempt']}.done.json")

    def test_added_stop_after_the_settings_file_goes_on_with_the_tasks(self):
        intent = self.stopped(1, test=PYTHON)
        told = settings.report(self.root)
        self.assertEqual((told["stage"], sorted(told["waiting"]), told["moved"]), ("replaced", [A, SOLO], []))
        self.assertEqual(self.profile()[settings.KEY], 1)
        with self.assertRaises(ValueError) as caught:  # Applied in part: it can only be finished.
            settings.void(self.root, intent["attempt"])
        self.assertIn("이어서 적용", str(caught.exception))
        self.waits()
        self.ends(settings.resume(self.root, intent["attempt"]))

    def test_added_stop_between_two_tasks_writes_only_the_one_that_is_left(self):
        intent = self.stopped(2, test=PYTHON)
        told = settings.report(self.root)
        self.assertEqual((told["stage"], len(told["moved"]), len(told["waiting"])), ("replaced", 1, 1))
        self.waits()
        with stopping(1), self.assertRaises(OSError):  # A second stop, now before the completion record.
            settings.resume(self.root, intent["attempt"])
        told = settings.report(self.root)
        self.assertEqual((told["stage"], sorted(told["moved"]), told["waiting"]), ("replaced", [A, SOLO], []))
        self.waits()
        self.ends(settings.resume(self.root, intent["attempt"]))

    def test_added_record_cut_while_it_is_written_never_gets_its_name(self):
        path = self.root / SOLO / "00002.json"
        for links in (settings.LINKS, not settings.LINKS):  # Both ways of giving a file its name.
            with self.subTest(links=links), patch.object(settings, "LINKS", links):
                with patch.object(os, "fsync", side_effect=OSError(5, "input/output error")), \
                        self.assertRaises(OSError):
                    settings.publish(path, {"phase": "READY"})
                self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ["00001.json"])
                settings.publish(path, {"n": 1})
                with self.assertRaises(ValueError):
                    settings.publish(path, {"n": 2})
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"n": 1})
                self.assertEqual(sorted(p.name for p in path.parent.iterdir()), ["00001.json", "00002.json"])
                path.unlink()

    def test_added_leftover_of_a_stopped_write_is_not_read_as_a_record(self):
        (self.root / settings.FOLDER).mkdir()
        for folder in (self.root / settings.FOLDER, self.root / SOLO):
            (folder / "0123456789abcdef0123.tmp").write_bytes(b"")
        self.assertIsNone(settings.pending(self.root))
        self.assertEqual(self.call("status", task=SOLO)["phase"], "READY")
        self.ends(self.change(test=PYTHON))


class Conflict(Base):
    """Records that the order of a change cannot have produced. It stops, says which, and writes nothing."""
    def setUp(self):
        super().setUp()
        self.register([TOOL])
        self.call("start", task=SOLO)
        self.call("start", task=A)
        self.intent = self.stopped(1, test=PYTHON)  # The settings are the new ones. No task is moved.
        self.attempt = self.intent["attempt"]

    def stuck(self, *named):
        kept = self.files()
        self.assertEqual(settings.report(self.root)["stage"], "conflict")
        self.unclear(lambda: settings.resume(self.root, self.attempt), *named)
        self.unclear(lambda: settings.void(self.root, self.attempt))
        self.assertEqual(self.files(), kept)
        self.assertEqual(self.refused("start", task=B), settings.UNFINISHED)

    def blocked(self, *named):
        """The records disagree as a whole: no request but a query goes on, on either path."""
        kept = self.files()
        self.unclear(lambda: settings.pending(self.root), *named)
        self.assertTrue(self.refused("start", task=B).startswith(settings.UNCLEAR))
        self.assertTrue(self.refused("test", task=SOLO).startswith(settings.UNCLEAR))
        code, said = self.terminal("test", SOLO)
        self.assertEqual(code, 1)
        self.assertIn(settings.UNCLEAR, said)
        self.unclear(lambda: settings.resume(self.root, self.attempt))
        self.unclear(lambda: settings.void(self.root, self.attempt))
        self.unclear(lambda: self.plan(test=[TOOL, "again"]))
        self.assertEqual(self.call("status", task=SOLO)["phase"], "READY")
        self.assertEqual(self.files(), kept)

    def carried(self, task, **other):
        record = settings._carried(self.records(task)[-1], self.intent)
        record.update(other)
        return record

    def done(self, **other):
        record = dict(attempt=self.attempt, revision=1, after_hash=self.intent["after_hash"], at="now",
                      tasks=[row["task"] for row in self.intent["tasks"]])
        record.update(other)
        settings.publish(self.root / settings.FOLDER / f"00001-{self.attempt}.done.json", record)

    def rewrite(self, **other):
        """Put other values into the intent on disk, as a damaged record would have them."""
        path = self.root / settings.FOLDER / f"00001-{self.attempt}.json"
        path.write_text(settings.encoded(dict(self.intent, **other)) + "\n", encoding="utf-8")

    def test_added_intent_that_no_longer_yields_the_promised_records_adds_none(self):
        """Found before the first task record is written, not after."""
        rows = self.intent["tasks"]
        for other in (dict(at="2000-01-01T00:00:00+00:00"),
                      dict(tasks=[rows[0], dict(rows[1], next_hash="0" * 64)])):
            with self.subTest(other=sorted(other)):
                self.rewrite(**other)
                self.stuck(rows[1]["task"])
                self.assertEqual([len(self.records(t)) for t in (SOLO, A)], [1, 1])
        self.rewrite()
        self.assertEqual(settings.resume(self.root, self.attempt)["stage"], "done")

    def test_added_settings_with_a_revision_and_no_record_of_the_change_stop_every_request(self):
        (self.root / settings.FOLDER / f"00001-{self.attempt}.json").unlink()
        self.assertEqual(self.profile()[settings.KEY], 1)
        self.blocked("회차")

    def test_added_same_attempt_id_under_two_revisions_is_not_chosen_between(self):
        settings.resume(self.root, self.attempt)
        settings.publish(self.root / settings.FOLDER / f"00002-{self.attempt}.json", dict(self.intent))
        self.unclear(lambda: settings.pending(self.root), "시도 ID")
        self.unclear(lambda: settings.resume(self.root, self.attempt))
        self.assertTrue(self.refused("start", task=B).startswith(settings.UNCLEAR))

    def test_added_next_record_with_the_new_settings_and_another_ticket_is_not_taken_as_moved(self):
        wrong = self.carried(SOLO, ticket="0" * 64)
        self.assertEqual(wrong["profile"], self.intent["after"])
        settings.publish(self.root / SOLO / "00002.json", wrong)
        self.stuck(SOLO)
        self.assertEqual(len(self.records(A)), 1)  # The other task was not moved past the conflict.

    def test_added_next_record_of_another_phase_or_commit_is_not_taken_as_moved(self):
        for other in (dict(phase="TESTED"), dict(work_sha="0" * 40)):
            with self.subTest(other=other):
                path = self.root / A / "00002.json"
                settings.publish(path, self.carried(A, **other))
                self.stuck(A)
                path.unlink()

    def test_added_record_after_the_moved_one_is_a_conflict_while_the_change_is_unfinished(self):
        settings.publish(self.root / SOLO / "00002.json", self.carried(SOLO))
        self.assertEqual(settings.report(self.root)["moved"], [SOLO])
        settings.publish(self.root / SOLO / "00003.json", self.carried(SOLO))
        self.stuck(SOLO)

    def test_added_settings_that_are_neither_the_old_nor_the_new_ones(self):
        (self.root / "project.json").write_text(json.dumps(dict(self.intent["after"], test=["other"])),
                                                encoding="utf-8")
        self.stuck("설정 파일")

    def test_added_revision_that_only_compares_equal_is_not_the_new_settings(self):
        """True equals 1 in a comparison of values. It is not the revision that the change wrote."""
        self.assertEqual(dict(self.intent["after"], revision=True), self.intent["after"])
        (self.root / "project.json").write_text(json.dumps(dict(self.intent["after"], revision=True)),
                                                encoding="utf-8")
        self.stuck("설정 파일")
        self.assertEqual([len(self.records(t)) for t in (SOLO, A)], [1, 1])

    def test_added_completion_record_that_the_task_records_contradict_stops_every_request(self):
        """All its own fields are right. One task was moved and the other was not."""
        settings.publish(self.root / SOLO / "00002.json", self.carried(SOLO))
        self.done()
        self.blocked(f"00001-{self.attempt}.done.json")

    def test_added_completion_record_that_is_empty_or_names_other_tasks_stops_every_request(self):
        for task in (SOLO, A):
            settings.publish(self.root / task / "00002.json", self.carried(task))
        path = self.root / settings.FOLDER / f"00001-{self.attempt}.done.json"
        for make in (lambda: path.write_bytes(b""), lambda: self.done(tasks=[SOLO]),
                     lambda: self.done(revision=True), lambda: self.done(after_hash="0" * 64)):
            with self.subTest():
                make()
                self.blocked(path.name)
                path.unlink()
        self.done()  # The one that agrees with everything is a completed change.
        self.assertIsNone(settings.pending(self.root))
        self.assertEqual(self.call("start", task=B)["phase"], "READY")

    def test_added_change_set_aside_and_completed_at_once_is_not_chosen_between(self):
        for task in (SOLO, A):
            settings.publish(self.root / task / "00002.json", self.carried(task))
        self.done()
        settings.publish(self.root / settings.FOLDER / f"00001-{self.attempt}.void.json", dict(attempt=self.attempt))
        self.unclear(lambda: settings.pending(self.root), self.attempt)
        self.assertTrue(self.refused("start", task=B).startswith(settings.UNCLEAR))

    def test_added_two_unfinished_changes_are_not_chosen_between(self):
        other = dict(self.intent, attempt="a" * 12)
        settings.publish(self.root / settings.FOLDER / f"00001-{'a' * 12}.json", other)
        self.unclear(lambda: settings.pending(self.root))
        self.assertTrue(self.refused("start", task=B).startswith(settings.UNCLEAR))

    def test_added_name_in_the_change_folder_that_is_no_record_is_not_guessed_at(self):
        for name in ("notes.txt", f"100000-{self.attempt}.json", f"00001-{self.attempt}.done.json.bak"):
            with self.subTest(name=name):
                path = self.root / settings.FOLDER / name
                path.write_bytes(b"{}")
                self.unclear(lambda: settings.pending(self.root), name)
                self.assertTrue(self.refused("start", task=B).startswith(settings.UNCLEAR))
                path.unlink()
        self.assertEqual(settings.pending(self.root), self.intent)


class Locked(Base):
    def test_added_terminal_path_waits_for_the_lock_of_the_conversation_path(self):
        self.register(PYTHON)
        self.call("start", task=SOLO)
        Path(launch.EDIT[SOLO]).write_text("1\n")
        kept = self.files()
        with locks.exclusive(self.root):  # What a form that is still open holds.
            code, said = self.terminal("test", SOLO)
            self.assertEqual(code, 1)
            self.assertIn(BUSY, said)
            self.assertEqual(self.terminal("status", SOLO)[0], 0)
        self.assertEqual(self.files(), kept)
        self.assertEqual(self.terminal("test", SOLO)[0], 0)
        self.assertEqual(self.records(SOLO)[-1]["phase"], "TESTED")

    def test_added_lock_is_held_while_the_terminal_path_runs_and_let_go_after(self):
        self.register(PYTHON)
        self.call("start", task=SOLO)
        Path(launch.EDIT[SOLO]).write_text("1\n")
        seen = []

        def check(profile, **more):  # Runs where the terminal path runs the registered check.
            try:
                with locks.exclusive(self.root):
                    seen.append("free")
            except ValueError as refused:
                seen.append(str(refused))
            raise ValueError("stopped here")

        with patch.object(awr, "check_test", side_effect=check):
            self.assertEqual(self.terminal("test", SOLO)[0], 1)
        self.assertEqual(len(seen), 1)
        self.assertIn(BUSY, seen[0])
        with locks.exclusive(self.root):
            pass

    def test_regression_request_before_the_first_registration_takes_the_lock(self):
        with locks.exclusive(self.root):
            self.assertIn(BUSY, self.refused("setup", repo="local", checks=[], test=PYTHON))
            self.assertEqual(self.call("overview")["configured"], False)
        self.assertFalse((self.root / "project.json").exists())
        self.register(PYTHON)
        self.assertEqual(self.profile()["test"], PYTHON)

    def test_added_lock_of_another_process_refuses_both_paths(self):
        self.register(PYTHON)
        self.call("start", task=SOLO)
        Path(launch.EDIT[SOLO]).write_text("1\n")
        holder = subprocess.Popen([sys.executable, "-B", "-c", HOLD, str(ROOT), str(self.root)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            self.assertEqual(holder.stdout.readline().strip(), b"held")
            kept = self.files()
            self.assertIn(BUSY, self.refused("test", task=SOLO))
            code, said = self.terminal("test", SOLO)
            self.assertEqual(code, 1)
            self.assertIn(BUSY, said)
            self.assertEqual(self.call("status", task=SOLO)["phase"], "READY")
            self.assertEqual(self.files(), kept)
        finally:
            holder.communicate(b"", timeout=60)
        self.assertEqual(holder.returncode, 0)
        self.assertEqual(self.call("test", task=SOLO)["phase"], "TESTED")

    def test_control_module_that_callers_take_the_lock_through_still_has_it(self):
        import parallel
        self.assertIs(parallel.exclusive, locks.exclusive)


class Lane(Base):
    """A lane's own check process asks, when it starts, whether its assignment is still the one in progress."""
    begin, lanes, phases = launch.Lanes.begin, launch.Lanes.lanes, launch.Lanes.phases

    def child(self, task, batch):
        folder = self.folders[task]
        env = dict(programs.handover(os.environ), PYTHONIOENCODING="utf-8")
        return subprocess.run([sys.executable, "-B", str(ROOT / "parallel.py"), batch, task], cwd=folder, env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=300)

    def test_added_check_process_of_an_assignment_that_ended_records_nothing(self):
        launch.install(self.bin, "good")
        self.begin()
        status = self.call("batch_status")
        batch, self.folders = status["batch"], {t: row["working_dir"] for t, row in status["lanes"].items()}
        before = self.phases(A)
        meta = Path(awr.git("-C", self.folders[A], "rev-parse", "--absolute-git-dir").strip()) / "awr-claude" / A
        self.call("batch_close")
        kept = sorted(p.name for p in meta.iterdir())
        done = self.child(A, batch)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("진행 중이 아닙니다", done.stderr.decode("utf-8", "replace"))
        self.assertEqual(sorted(p.name for p in meta.iterdir()), kept)
        self.assertEqual(before, ["READY"])

    def test_control_check_process_of_the_assignment_in_progress_runs(self):
        launch.install(self.bin, "good")
        self.begin()
        status = self.call("batch_test")
        self.assertEqual(status["check_exit"], {A: 0, B: 0})
        self.assertEqual({t: row["phase"] for t, row in status["lanes"].items()}, {A: "TESTED", B: "TESTED"})
