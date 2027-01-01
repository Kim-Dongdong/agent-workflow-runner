"""A check that is known to have run no test does not pass, on any path.

Real Git repositories and real child processes. The check is a small Python file that says how
many tests it ran in the words of a known runner. The number comes from the environment, so the
same committed check can say 2 at one step and 0 at the next.

`test_regression_*` failed before the change: a run of no test passed there. `test_control_*`
describe what stays as it was. `test_added_*` cover what did not exist before.
"""
import json
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import awr
import check_runner

import test_check_launch as launch
import test_workflow as workflow

SOLO, A, B, PAIR, EDIT, PYTHON = launch.SOLO, launch.A, launch.B, launch.PAIR, launch.EDIT, launch.PYTHON
TASK = workflow.TASK
# COUNT: how many tests to claim everywhere. COUNT_feature and COUNT_integration: at that step only.
# "none" prints no summary at all. LOUD: that many lines of other output first, on both streams.
COUNTED = """import os, sys
for n in range(int(os.environ.get('LOUD', '0'))):
    print('noise', n, 'x' * 60)
    print('warning', n, file=sys.stderr)
said = os.environ.get('COUNT_' + os.environ.get('AWR_TEST_PHASE', ''), os.environ.get('COUNT', '2'))
if said != 'none':
    print('Ran %s tests in 0.010s' % said)
    print('OK' if int(said) else 'NO TESTS RAN')
raise SystemExit(int(os.environ.get('EXIT', '0')))
"""
ZERO = "검사가 0건 실행됐습니다. 통과로 인정하지 않습니다."


def saying(**values):
    return patch.dict(os.environ, {k: str(v) for k, v in values.items()})


class Terminal(workflow.Flow):
    """The terminal path, a remote project: the check at awr test and the one again before the review."""
    def setUp(self):
        super().setUp()
        Path("proof.py").write_text(COUNTED)
        self.commit("a check that says how many tests it ran")

    def last(self):
        return json.loads(sorted(self.history.glob("[0-9]*.json"))[-1].read_text(encoding="utf-8"))

    def test_regression_solo_check_that_ran_nothing_is_a_local_failure(self):
        self.start(local=True)
        self.code.write_text(workflow.GOOD)
        with saying(COUNT=0):
            said = self.cli("test", TASK, fail=True)
        self.assertIn(ZERO, said)
        kept = self.last()
        self.assertEqual((kept["phase"], kept["local"]["exit_code"], kept["local"]["tests"]), ("LOCAL_FAILED", 0, 0))

    def test_control_check_that_ran_some_tests_passes_and_keeps_the_count(self):
        self.start(local=True)
        self.code.write_text(workflow.GOOD)
        self.cli("test", TASK)
        kept = self.last()
        self.assertEqual((kept["phase"], kept["local"]["tests"]), ("TESTED", 2))

    def test_control_count_that_is_not_known_is_decided_by_the_exit_code_and_kept_as_unknown(self):
        self.start(local=True)
        self.code.write_text(workflow.GOOD)
        with saying(COUNT="none"):
            self.cli("test", TASK)
        kept = self.last()
        self.assertEqual((kept["phase"], kept["local"]["exit_code"]), ("TESTED", 0))
        self.assertIn("tests", kept["local"])
        self.assertIsNone(kept["local"]["tests"])

    def test_control_failing_check_is_a_failure_whatever_it_counted(self):
        self.start(local=True)
        self.code.write_text(workflow.GOOD)
        with saying(COUNT=5, EXIT=1):
            said = self.cli("test", TASK, fail=True)
        self.assertIn("로컬 검사가 실패했습니다", said)
        self.assertNotIn(ZERO, said)
        self.assertEqual((self.last()["phase"], self.last()["local"]["tests"]), ("LOCAL_FAILED", 5))

    def test_added_terminal_shows_what_the_check_prints_while_the_count_is_read(self):
        """The output is shown by the check's own process on this path. What the child wrote is read
        back from the file descriptor the terminal would be, not from a replaced sys.stdout."""
        self.start(local=True)
        self.code.write_text(workflow.GOOD)
        shown = Path(self.history.parent, "shown.txt")
        with open(shown, "wb") as out, patch.object(awr.sys, "stdout", type("Out", (), dict(
                buffer=out, write=lambda self, text: out.write(text.encode("utf-8")), flush=lambda self: out.flush()))()), \
                patch.object(awr.sys, "argv", ["awr.py", "test", TASK]), saying(COUNT=3, LOUD=4):
            self.assertEqual(awr.main(), 0)
        text = shown.read_bytes().decode("utf-8")
        shown.unlink()
        for part in ("noise 3", "warning 3", "Ran 3 tests in 0.010s"):
            self.assertIn(part, text)
        self.assertEqual(self.last()["local"]["tests"], 3)

    def test_regression_check_again_before_the_review_that_ran_nothing_sends_nothing(self):
        self.prepare()
        with saying(COUNT=0):
            said = self.cli("review", TASK, "17", fail=True)
        self.assertIn("현재 후보의 검사가 0건 실행됐습니다. 통과로 인정하지 않습니다. Codex 미호출.", said)
        self.stub["evaluate"].assert_not_called()
        self.stub["verify"].assert_not_called()
        kept = self.last()
        self.assertEqual((kept["phase"], kept["local"]["tests"]), ("LOCAL_FAILED", 0))
        self.assertFalse(list(self.history.glob("*.lock")))

    def test_added_review_material_says_how_many_tests_ran(self):
        self.prepare()
        self.cli("review", TASK, "17")
        self.assertEqual(self.stub["evaluate"].call_args.args[1]["local"],
                         {"argv": ["python", "-B", "proof.py"], "exit_code": 0, "tests": 2, "test_env": {}})
        self.assertEqual(self.status()["phase"], "PASS")

    def test_added_review_material_keeps_an_unknown_count_as_unknown(self):
        self.prepare()
        with saying(COUNT="none"):
            self.cli("review", TASK, "17")
        self.assertIsNone(self.stub["evaluate"].call_args.args[1]["local"]["tests"])


for inherited in [name for name in dir(workflow.Flow) if name.startswith("test_")]:
    setattr(Terminal, inherited, None)  # This file borrows that class's repository, not its tests.


class Counted(launch.Repo):
    def setUp(self):
        super().setUp()
        Path("proof.py").write_text(COUNTED)
        awr.git("add", "proof.py")
        awr.git("commit", "-qm", "a check that says how many tests it ran")


class Conversation(Counted):
    """The same solo check asked for over MCP."""
    def begin(self):
        self.call("setup", repo="local", checks=[], test=PYTHON)
        self.call("start", task=SOLO)
        Path(EDIT[SOLO]).write_text("1\n")

    def last(self):
        return json.loads(sorted(Path(".git/awr-claude", SOLO).glob("[0-9]*.json"))[-1].read_text(encoding="utf-8"))

    def test_regression_solo_check_that_ran_nothing_is_refused_with_the_reason(self):
        self.begin()
        with saying(COUNT=0):
            self.assertIn(ZERO, self.refused("test", task=SOLO))
        self.assertEqual((self.last()["phase"], self.last()["local"]["tests"]), ("LOCAL_FAILED", 0))
        self.assertEqual(self.call("status", task=SOLO)["phase"], "LOCAL_FAILED")

    def test_control_nothing_a_loud_check_prints_is_given_this_process_s_output(self):
        """Under MCP this process's output is the channel. The check gets a file of its own for both streams."""
        self.begin()
        given = []
        real = check_runner.spawn

        def spawn(argv, program, **options):
            given.append(dict(options, number=options["stdout"].fileno()))
            return real(argv, program, **options)
        with patch.object(check_runner, "spawn", side_effect=spawn), saying(COUNT=7, LOUD=20000):
            self.call("test", task=SOLO)
        options, = given
        self.assertEqual((options["stdin"], options["stderr"]), (subprocess.DEVNULL, subprocess.STDOUT))
        self.assertNotIn(options["stdout"], (None, subprocess.PIPE, subprocess.DEVNULL))
        self.assertNotIn(options["number"], (0, 1, 2))
        self.assertTrue(options["stdout"].closed, "the kept output is gone once the count is read")
        self.assertEqual((self.last()["phase"], self.last()["local"]["tests"]), ("TESTED", 7))


class Lanes(Counted):
    """Two lanes of one pair, which is not a Feature: their checks and the check of the two combined."""
    def begin(self):
        launch.Lanes.begin(self, test=PYTHON)

    def test_regression_lane_check_that_ran_nothing_is_a_local_failure(self):
        self.begin()
        with saying(COUNT_feature=0):
            checked = self.call("batch_test")
        self.assertEqual(checked["check_exit"], {A: 1, B: 1})
        for task in PAIR:
            lane = checked["lanes"][task]
            self.assertEqual((lane["phase"], lane["local"]["exit_code"], lane["local"]["tests"]), ("LOCAL_FAILED", 0, 0))

    def test_regression_check_of_the_pair_combined_that_ran_nothing_is_a_failure(self):
        self.begin()
        checked = self.call("batch_test")
        self.assertEqual([checked["lanes"][t]["local"]["tests"] for t in PAIR], [2, 2])
        for task in PAIR:
            self.call("commit", task=task, kind="candidate", files=[EDIT[task]])
        with saying(COUNT_integration=0):
            result = self.call("batch_integrate")
        self.assertEqual((result["status"], result["exit_code"], result["tests"]), ("TEST_FAILED", 0, 0))
        self.assertIn("0건 실행", result["reason"])
        with saying(COUNT_integration="none"):  # Not known: the exit code decides, as before.
            result = self.call("batch_integrate")
        self.assertEqual((result["status"], result["tests"]), ("LOCAL_PASSED", None))

    def test_control_check_of_the_pair_combined_keeps_the_count_it_read(self):
        self.begin()
        self.call("batch_test")
        for task in PAIR:
            self.call("commit", task=task, kind="candidate", files=[EDIT[task]])
        with saying(COUNT_integration=9):
            result = self.call("batch_integrate")
        self.assertEqual((result["status"], result["tests"]), ("LOCAL_PASSED", 9))
