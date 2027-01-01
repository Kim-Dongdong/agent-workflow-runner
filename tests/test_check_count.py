"""A check that is known to have run no test does not pass, wherever AWR reads what the check prints.

Real Git repositories and real child processes. The check is a small Python file that says how
many tests it ran in the words of a known runner. The number comes from the environment, so the
same committed check can say 2 at one step and 0 at the next.

`test_regression_*` failed before the change: a run of no test passed there. `test_control_*`
describe what stays as it was. `test_added_*` cover what did not exist before.
"""
import io
import json
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import awr
import check_runner
import integration

import test_check_launch as launch
import test_workflow as workflow

SOLO, A, B, PAIR, EDIT, PYTHON = launch.SOLO, launch.A, launch.B, launch.PAIR, launch.EDIT, launch.PYTHON
TASK = workflow.TASK
# COUNT: how many tests to claim everywhere. COUNT_feature and COUNT_integration: at that step only.
# "none" prints no summary at all. LOUD: that many lines of other output first, on both streams.
# AFTER: that many lines after the summary.
NAMES = ("COUNT", "COUNT_", "COUNT_feature", "COUNT_integration", "LOUD", "AFTER", "EXIT")
COUNTED = """import os, sys
for n in range(int(os.environ.get('LOUD', '0'))):
    print('noise', n, 'x' * 60)
    print('warning', n, file=sys.stderr)
said = os.environ.get('COUNT_' + os.environ.get('AWR_TEST_PHASE', ''), os.environ.get('COUNT', '2'))
if said != 'none':
    print('Ran %s tests in 0.010s' % said)
    print('OK' if int(said) else 'NO TESTS RAN')
for n in range(int(os.environ.get('AFTER', '0'))):
    print('closing', n, 'x' * 60)
raise SystemExit(int(os.environ.get('EXIT', '0')))
"""
ZERO = "검사가 0건 실행됐습니다. 통과로 인정하지 않습니다."


def saying(**values):
    return patch.dict(os.environ, {k: str(v) for k, v in values.items()})


def unsaid(case):
    """Nothing this machine's environment says reaches the check: only what a test says."""
    kept = {k: v for k, v in os.environ.items() if k not in NAMES}
    ctx = patch.dict(os.environ, kept, clear=True)
    ctx.start()
    case.addCleanup(ctx.stop)


class Terminal(workflow.Flow):
    """A solo check typed as a command. Where this process's output is no terminal (a pipe, a log,
    another program), the check writes to a file, is counted, and what it printed is passed on.
    A person at a terminal is the one exception: the check is given the terminal itself."""
    def setUp(self):
        super().setUp()
        unsaid(self)
        Path("proof.py").write_text(COUNTED)
        self.commit("a check that says how many tests it ran")

    def last(self):
        return json.loads(sorted(self.history.glob("[0-9]*.json"))[-1].read_text(encoding="utf-8"))

    def test_regression_typed_check_that_ran_nothing_is_a_local_failure_where_output_is_no_terminal(self):
        self.start(local=True)
        self.code.write_text(workflow.GOOD)
        with saying(COUNT=0, LOUD=3):
            said = self.cli("test", TASK, fail=True)
        self.assertIn(ZERO, said)
        for part in ("noise 2", "warning 2", "Ran 0 tests in 0.010s"):  # Passed on once the check ended.
            self.assertIn(part, said)
        kept = self.last()
        self.assertEqual((kept["phase"], kept["local"]["exit_code"], kept["local"]["tests"]), ("LOCAL_FAILED", 0, 0))

    def test_control_typed_check_that_ran_some_tests_passes_and_keeps_the_count(self):
        self.start(local=True)
        self.code.write_text(workflow.GOOD)
        said = self.cli("test", TASK)
        self.assertIn("Ran 2 tests in 0.010s", said)
        self.assertNotIn("실행 건수는 확인하지 않았습니다", said)
        self.assertEqual((self.last()["phase"], self.last()["local"]["tests"]), ("TESTED", 2))

    def test_regression_typed_check_again_before_the_review_that_ran_nothing_sends_nothing(self):
        self.prepare()
        with saying(COUNT=0):
            said = self.cli("review", TASK, "17", fail=True)
        self.assertIn("현재 후보의 검사가 0건 실행됐습니다. 통과로 인정하지 않습니다. Codex 미호출.", said)
        self.stub["evaluate"].assert_not_called()
        self.stub["verify"].assert_not_called()
        self.assertEqual((self.last()["phase"], self.last()["local"]["tests"]), ("LOCAL_FAILED", 0))

    def test_control_person_at_a_terminal_gets_the_check_on_the_terminal_and_is_told_it_was_not_counted(self):
        self.start(local=True)
        self.code.write_text(workflow.GOOD)
        given, real = [], check_runner.spawn

        def spawn(argv, program, **options):
            given.append(options)  # The real terminal of whoever runs these tests is not written to.
            return real(argv, program, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        env=options["env"])
        with patch.object(check_runner, "spawn", side_effect=spawn), patch.object(awr, "_terminal", return_value=True), \
                saying(COUNT=0):
            said = self.cli("test", TASK)
        options, = given
        self.assertEqual((options["stdin"], options["stdout"], options["stderr"]), (subprocess.DEVNULL, None, None))
        self.assertIn("검사 출력을 터미널에 그대로 보냈습니다. 실행 건수는 확인하지 않았습니다.", said)
        kept = self.last()
        self.assertEqual((kept["phase"], kept["local"]["exit_code"]), ("TESTED", 0))
        self.assertIsNone(kept["local"]["tests"], "what the terminal was given is not read, so nothing is claimed of it")

    def test_control_failing_check_at_a_terminal_is_a_failure(self):
        self.start(local=True)
        self.code.write_text(workflow.GOOD)
        with patch.object(check_runner, "spawn", side_effect=lambda argv, program, **options: subprocess.Popen(
                argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=options["env"])), \
                patch.object(awr, "_terminal", return_value=True), saying(EXIT=1):
            said = self.cli("test", TASK, fail=True)
        self.assertIn("로컬 검사가 실패했습니다", said)
        self.assertEqual(self.last()["phase"], "LOCAL_FAILED")

    def test_added_output_that_is_no_terminal_is_not_one_and_a_closed_one_is_not_either(self):
        with patch.object(awr.sys, "stdout", io.StringIO()):
            self.assertFalse(awr._terminal())
        closed = io.StringIO()
        closed.close()
        with patch.object(awr.sys, "stdout", closed):
            self.assertFalse(awr._terminal())
        with patch.object(awr.sys, "stdout", None):
            self.assertFalse(awr._terminal())


for inherited in [name for name in dir(workflow.Flow) if name.startswith("test_")]:
    setattr(Terminal, inherited, None)  # This file borrows that class's repository, not its tests.


class Counted(launch.Repo):
    def setUp(self):
        super().setUp()
        unsaid(self)
        Path("proof.py").write_text(COUNTED)
        awr.git("add", "proof.py")
        awr.git("commit", "-qm", "a check that says how many tests it ran")


class Conversation(Counted):
    """A solo check asked for over MCP: the check at awr_test and the one again before the review."""
    def begin(self, local=True):
        self.call("setup", repo="local" if local else "owner/project", checks=[] if local else ["test"], test=PYTHON)
        self.call("start", task=SOLO)
        Path(EDIT[SOLO]).write_text("1\n")

    def candidate(self):
        self.begin(local=False)
        self.call("test", task=SOLO)
        awr.git("add", EDIT[SOLO])
        awr.git("commit", "-qm", "candidate")
        self.mock_evaluate.side_effect = workflow.make_report

    def last(self):
        return json.loads(sorted(Path(".git/awr-claude", SOLO).glob("[0-9]*.json"))[-1].read_text(encoding="utf-8"))

    def test_regression_solo_check_that_ran_nothing_is_refused_with_the_reason(self):
        self.begin()
        with saying(COUNT=0):
            self.assertIn(ZERO, self.refused("test", task=SOLO))
        kept = self.last()
        self.assertEqual((kept["phase"], kept["local"]["exit_code"], kept["local"]["tests"]), ("LOCAL_FAILED", 0, 0))
        self.assertEqual(self.call("status", task=SOLO)["phase"], "LOCAL_FAILED")

    def test_control_check_that_ran_some_tests_passes_and_keeps_the_count(self):
        self.begin()
        self.call("test", task=SOLO)
        self.assertEqual((self.last()["phase"], self.last()["local"]["tests"]), ("TESTED", 2))

    def test_control_count_that_is_not_known_is_decided_by_the_exit_code_and_kept_as_unknown(self):
        self.begin()
        with saying(COUNT="none"):
            self.call("test", task=SOLO)
        kept = self.last()
        self.assertEqual((kept["phase"], kept["local"]["exit_code"]), ("TESTED", 0))
        self.assertIn("tests", kept["local"])
        self.assertIsNone(kept["local"]["tests"])

    def test_control_failing_check_is_a_failure_whatever_it_counted(self):
        self.begin()
        with saying(COUNT=5, EXIT=1):
            reason = self.refused("test", task=SOLO)
        self.assertIn("로컬 검사가 실패했습니다", reason)
        self.assertNotIn(ZERO, reason)
        self.assertEqual((self.last()["phase"], self.last()["local"]["tests"]), ("LOCAL_FAILED", 5))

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

    def test_regression_check_again_before_the_review_that_ran_nothing_sends_nothing(self):
        self.candidate()
        with saying(COUNT=0):
            reason = self.refused("review", task=SOLO, pr=1)
        self.assertIn("현재 후보의 검사가 0건 실행됐습니다. 통과로 인정하지 않습니다. Codex 미호출.", reason)
        self.mock_evaluate.assert_not_called()
        self.mock_verify.assert_not_called()
        kept = self.last()
        self.assertEqual((kept["phase"], kept["local"]["tests"]), ("LOCAL_FAILED", 0))
        self.assertEqual(list(Path(".git/awr-claude", SOLO).glob("*.lock")), [])

    def test_added_review_material_says_how_many_tests_ran(self):
        self.candidate()
        self.call("review", task=SOLO, pr=1)
        self.assertEqual(self.mock_evaluate.call_args.args[1]["local"],
                         {"argv": PYTHON, "exit_code": 0, "tests": 2, "test_env": {}})
        self.assertEqual(self.call("status", task=SOLO)["phase"], "PASS")

    def test_added_review_material_keeps_an_unknown_count_as_unknown(self):
        self.candidate()
        with saying(COUNT="none"):
            self.call("review", task=SOLO, pr=1)
        self.assertIsNone(self.mock_evaluate.call_args.args[1]["local"]["tests"])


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

    def test_added_output_file_that_cannot_be_made_for_the_combined_check_is_a_check_not_started(self):
        self.begin()
        self.call("batch_test")
        for task in PAIR:
            self.call("commit", task=task, kind="candidate", files=[EDIT[task]])
        real, made = integration.tempfile.TemporaryFile, []

        def second(*args, **kwargs):  # The first holds the candidates on their way in. The second is the check's.
            made.append(kwargs)
            if len(made) == 2:
                raise OSError(28, "no space left on device")
            return real(*args, **kwargs)
        with patch.object(integration.tempfile, "TemporaryFile", side_effect=second):
            result = self.call("batch_integrate")
        self.assertEqual(len(made), 2)
        self.assertEqual((result["status"], result["exit_code"]), ("BLOCKED", None))
        self.assertEqual((result["launch"]["stage"], result["launch"]["kind"]), ("prepare", "output"))
        self.assertIn("통합 검사를 시작하지 못했습니다", result["reason"])


class Whole(Counted):
    """All of what a check printed is read, a line at a time: the summary counts wherever it is."""
    SAMPLES = (b"Ran 1 test in 0.1s\nRan 0 tests in 0.0s\n", b"Ran 0 tests in 0.1s\n=== 7 passed in 0.02s ===\n",
               b"Ran 1 test in 0.1s\n=== no tests ran in 0.02s ===\n", b"", b"ok", b"Tests:       4 passed, 4 total",
               b"===== 3 passed, 1 skipped in 0.12s =====", b"=" * 100000 + b"\nTotal tests: 9\r\n",
               b"Tests run: 2, Failures: 0\nTests run: 5, Failures: 0, Errors: 0", b"Ran 12 tests in 0.3s\n\nOK",
               b"============ no tests ran in 0.01s ============", b"no newline at the end Ran 3 tests in 1s")

    def read(self, text):
        with io.BytesIO(text) as sink:
            return integration.counted(sink)

    def test_control_file_is_counted_as_the_same_text_held_whole_would_be(self):
        for text in self.SAMPLES:
            with self.subTest(text=text[:40]):
                self.assertEqual(self.read(text), integration.executed(text))

    def test_regression_summary_is_read_however_much_comes_before_or_after_it(self):
        noise = b"x" * 79 + b"\n"
        self.assertEqual(self.read(noise * 100000 + b"Ran 4 tests in 0.1s\n\nOK\n"), 4)
        self.assertEqual(self.read(b"Ran 0 tests in 0.1s\n" + noise * 100000), 0)
        self.assertEqual(self.read(b"Ran 4 tests in 0.1s\n" + noise * 100000), 4)
        self.assertIsNone(self.read(noise * 100000))

    def test_regression_run_of_nothing_is_refused_over_mcp_with_much_output_after_the_summary(self):
        """More after the summary than any end of the output that might be read alone."""
        self.call("setup", repo="local", checks=[], test=PYTHON)
        self.call("start", task=SOLO)
        Path(EDIT[SOLO]).write_text("1\n")
        with saying(COUNT=0, LOUD=2000, AFTER=3000):
            self.assertIn(ZERO, self.refused("test", task=SOLO))
        record = sorted(Path(".git/awr-claude", SOLO).glob("[0-9]*.json"))[-1]
        kept = json.loads(record.read_text(encoding="utf-8"))
        self.assertEqual((kept["phase"], kept["local"]["tests"]), ("LOCAL_FAILED", 0))

    def test_regression_combined_run_of_nothing_fails_with_much_output_after_the_summary(self):
        launch.Lanes.begin(self, test=PYTHON)
        self.call("batch_test")
        for task in PAIR:
            self.call("commit", task=task, kind="candidate", files=[EDIT[task]])
        with saying(COUNT_integration=0, AFTER=3000):
            result = self.call("batch_integrate")
        self.assertEqual((result["status"], result["exit_code"], result["tests"]), ("TEST_FAILED", 0, 0))
