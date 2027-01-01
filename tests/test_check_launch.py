"""A check whose program cannot be started. Real Git repositories and real child processes.

The check program is a tiny real executable in a folder that only these tests put on PATH. It is
present, absent or not a program at all, so the operating system itself decides whether it starts.
No model, account or network is used.

Three kinds of tests live here. `test_regression_*` reproduce a defect of the code before the
change and failed there. `test_control_*` describe behaviour that must stay as it was and passed
before the change as well. `test_added_*` cover behaviour that did not exist before.
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import awr
import check_runner
import manager
import parallel
from mcp_wire import serve

import test_feature as feature_tests

TOOL = "awrcheck"
PYTHON = ["python", "-B", "proof.py"]
GENERIC = "도구 처리 중 오류"
SOLO = "CORE-01"
A, B = PAIR = ["AA-01", "BB-01"]
EDIT = {SOLO: "src/app.py", A: "src/first.py", B: "src/second.py"}
PROOF = """import pathlib
path = pathlib.Path('src/app.py')
text = path.read_text()
if 'drift' in text:
    path.write_text(text + '# changed while the check ran\\n')
raise SystemExit(1 if 'fail' in text else 0)
"""
KEPT = ("task", "base_sha", "criteria", "criteria_hash", "profile", "mode", "ticket", "fixes", "work_sha", "spent")


def install(folder, kind):
    """Make the check program startable ("good"), present but not a program ("broken") or absent (None)."""
    target = folder / (TOOL + (".exe" if os.name == "nt" else ""))
    if target.exists():
        target.unlink()
    if kind == "good":
        if os.name == "nt":
            shutil.copyfile(shutil.which("hostname"), target)
        else:
            target.write_text("#!/bin/sh\nexit 0\n")
            target.chmod(0o755)
    elif kind == "broken":
        target.write_bytes(b"\0this is not a program\n")
        target.chmod(0o755)
    elif kind == "failing":  # Starts, runs and ends with a code that is not 0.
        if os.name == "nt":
            shutil.copyfile(shutil.which("where"), target)  # No argument given: it ends with 2.
        else:
            target.write_text("#!/bin/sh\nexit 2\n")
            target.chmod(0o755)


def hide(*names):
    """Keep files of these names out of Git's sight in every worktree, as a local tool folder would be."""
    exclude = Path(awr.git("rev-parse", "--path-format=absolute", "--git-common-dir").strip()) / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    with open(exclude, "a", encoding="utf-8") as out:
        out.write("".join(name + "\n" for name in names))


# Runs the real lane check with one fault put in: the file that receives the check's output cannot be made.
NO_OUTPUT = ("import os, runpy, sys, tempfile\n"
             "def refuse(*args, **kwargs): raise OSError(28, 'no space left on device')\n"
             "tempfile.TemporaryFile = refuse\n"
             "sys.argv = sys.argv[1:]\n"
             "sys.path.insert(0, os.path.dirname(sys.argv[0]))\n"
             "runpy.run_path(sys.argv[0], run_name='__main__')\n")


def is_tool(cmd):
    return Path(cmd[0]).stem == TOOL


def is_child(cmd, task=None):
    return len(cmd) == 5 and Path(cmd[2]).name == "parallel.py" and task in (None, cmd[4])


@contextlib.contextmanager
def watching(before=None):
    """List every program that is started. before(cmd) runs first: it may raise, or return another command."""
    real, seen = subprocess.Popen, []

    def popen(cmd, *args, **kwargs):
        named = [str(part) for part in cmd]
        seen.append(named)
        swapped = before(named) if before else None
        return real(swapped or cmd, *args, **kwargs)

    with patch.object(subprocess, "Popen", side_effect=popen):
        yield seen


class Repo(unittest.TestCase):
    """A disposable repository, and a folder on PATH that holds the check program or nothing."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="awr-launch-")
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        top = Path(tmp.name).resolve()
        self.bin, self.home = top / "bin", top / "repo"
        self.bin.mkdir()
        self.home.mkdir()
        os.chdir(self.home)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "AWR_"))}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
                   GIT_AUTHOR_NAME="Offline", GIT_AUTHOR_EMAIL="test@example.invalid",
                   GIT_COMMITTER_NAME="Offline", GIT_COMMITTER_EMAIL="test@example.invalid",
                   PATH=str(self.bin) + os.pathsep + os.environ["PATH"])
        ctx = patch.dict(os.environ, env, clear=True)
        ctx.start()
        self.addCleanup(ctx.stop)
        for name, fun in (("verify", self.verify), ("command", lambda: "dummy"), ("evaluate", None)):
            ctx = patch.object(awr, name, side_effect=fun)
            setattr(self, "mock_" + name, ctx.start())
            self.addCleanup(ctx.stop)
        awr.git("init", "-q")
        Path("src").mkdir()
        for path in EDIT.values():
            Path(path).write_text("0\n")
        Path("proof.py").write_text(PROOF)
        Path("docs/awr").mkdir(parents=True)
        for task, path in EDIT.items():
            Path(f"docs/awr/{task}.md").write_text(
                f"# {task}\n- [AC-01] normal T1\n- [AC-02] regression T2\n"
                f"- [DEPENDS] NONE\n- [EDIT] {path}\n- [LOCK] proof.py\n")
        awr.git("add", ".")
        awr.git("commit", "-qm", "foundation")

    @staticmethod
    def verify(profile, pr, sha):
        return dict(repo=profile["repo"], pr=pr, sha=sha, checks=[dict(name="test", id=pr, conclusion="success")])

    def call(self, op, answer=True, **args):
        with contextlib.redirect_stdout(io.StringIO()):
            return manager.dispatch("awr_" + op, args, lambda message: answer)

    def refused(self, op, **args):
        """The request is refused with a reason that a person can act on, never with a bare OS error."""
        with self.assertRaises(ValueError) as caught:
            self.call(op, **args)
        return str(caught.exception)


class Solo(Repo):
    def begin(self, test, local=True):
        self.call("setup", repo="local" if local else "owner/project", checks=[] if local else ["test"], test=test)
        self.call("start", task=SOLO)
        Path(EDIT[SOLO]).write_text("1\n")

    def records(self):
        return [json.loads(p.read_text(encoding="utf-8"))
                for p in sorted(Path(".git/awr-claude", SOLO).glob("[0-9]*.json"))]

    def phases(self):
        return [r["phase"] for r in self.records()]

    def test_regression_missing_program_leaves_the_task_ready(self):
        self.begin([TOOL])
        reason = self.refused("test", task=SOLO)
        self.assertIn(TOOL, reason)
        self.assertEqual(self.phases(), ["READY"])
        self.assertNotIn("launch", self.call("status", task=SOLO))
        self.assertEqual(Path(EDIT[SOLO]).read_text(), "1\n")
        install(self.bin, "good")
        self.assertEqual(self.call("test", task=SOLO)["phase"], "TESTED")
        self.assertEqual(self.phases(), ["READY", "TESTING", "TESTED"])

    def test_regression_missing_program_on_the_terminal_path(self):
        self.begin([TOOL])
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), \
                patch.object(sys, "argv", ["awr.py", "test", SOLO]):
            self.assertEqual(awr.main(), 1)
        self.assertIn(TOOL, out.getvalue())
        self.assertEqual(self.phases(), ["READY"])

    def test_regression_missing_program_reaches_the_client_as_a_reason(self):
        self.begin([TOOL])
        frames = [{"id": 0, "method": "initialize",
                   "params": {"protocolVersion": "2025-11-25", "capabilities": {"elicitation": {"form": {}}}}},
                  {"method": "notifications/initialized"},
                  {"id": 5, "method": "tools/call", "params": {"name": "awr_test", "arguments": {"task": SOLO}}}]
        raw = "".join(json.dumps(dict(jsonrpc="2.0", **frame)) + "\n" for frame in frames)
        out = BytesIO()
        serve(manager.TOOLS, manager.dispatch, BytesIO(raw.encode()), out)
        reply = [json.loads(line) for line in out.getvalue().splitlines()][-1]["result"]
        text = reply["content"][0]["text"]
        self.assertTrue(reply["isError"])
        self.assertNotIn(GENERIC, text)
        self.assertIn(TOOL, text)
        self.assertEqual(self.phases(), ["READY"])

    def test_regression_program_that_cannot_be_created_returns_to_ready(self):
        self.begin([TOOL])
        install(self.bin, "good")
        self.call("test", task=SOLO)
        fixed = self.call("fix", task=SOLO, ac="AC-01", evidence="T1 failed", hypothesis="constant", seconds=30)
        self.assertEqual((fixed["mode"], fixed["fixes"]), ("fix", 1))
        Path(EDIT[SOLO]).write_text("2\n")
        before = self.records()[-1]
        self.assertEqual(before["phase"], "READY")
        install(self.bin, "broken")
        with watching() as seen:
            reason = self.refused("test", task=SOLO)
        self.assertIn(TOOL, reason)
        self.assertEqual(sum(map(is_tool, seen)), 1, "one request tries to start the check once")
        self.assertEqual(self.phases()[-2:], ["TESTING", "READY"])
        after = self.records()[-1]
        self.assertEqual((after["launch"]["stage"], after["launch"]["program"]), ("spawn", TOOL))
        self.assertEqual({k: after.get(k) for k in KEPT}, {k: before.get(k) for k in KEPT})
        self.assertEqual((after["fixes"], after["ticket"]["attempt"], after["spent"]), (1, 1, 30))
        self.assertEqual(Path(EDIT[SOLO]).read_text(), "2\n")
        self.assertEqual(self.call("status", task=SOLO)["launch"]["stage"], "spawn")
        # A started-but-unfinished solo task still blocks a new assignment, exactly as a plain READY does.
        with self.assertRaisesRegex(ValueError, "단독 작업이 진행 중"):
            parallel.unused(manager.project(), PAIR)

        kept = sorted(Path(".git/awr-claude", SOLO).glob("[0-9]*.json"))[-1]
        frozen = kept.read_bytes()
        install(self.bin, "good")
        status = self.call("test", task=SOLO)
        self.assertEqual(status["phase"], "TESTED")
        self.assertNotIn("launch", status)
        self.assertEqual(self.phases()[-4:], ["TESTING", "READY", "TESTING", "TESTED"])
        self.assertTrue(all("launch" not in r for r in self.records()[-2:]))
        self.assertEqual(kept.read_bytes(), frozen, "an earlier record is never rewritten")

    def test_regression_recheck_before_review_names_the_program(self):
        self.begin([TOOL], local=False)
        install(self.bin, "good")
        self.call("test", task=SOLO)
        awr.git("add", EDIT[SOLO])
        awr.git("commit", "-qm", "candidate")
        for kind, stage in ((None, "prepare"), ("broken", "spawn")):
            install(self.bin, kind)
            reason = self.refused("review", task=SOLO, pr=1)
            self.assertIn(TOOL, reason, stage)
            self.assertEqual(self.phases(), ["READY", "TESTING", "TESTED"], stage)
        self.mock_verify.assert_not_called()
        self.mock_evaluate.assert_not_called()
        self.assertEqual(list(Path(".git/awr-claude", SOLO).glob("*.lock")), [])

    def test_regression_program_that_cannot_be_examined_is_refused_with_a_reason(self):
        self.begin([TOOL])
        install(self.bin, "good")
        frames = [{"id": 0, "method": "initialize",
                   "params": {"protocolVersion": "2025-11-25", "capabilities": {"elicitation": {"form": {}}}}},
                  {"method": "notifications/initialized"},
                  {"id": 5, "method": "tools/call", "params": {"name": "awr_test", "arguments": {"task": SOLO}}}]
        raw = "".join(json.dumps(dict(jsonrpc="2.0", **frame)) + "\n" for frame in frames)
        out = BytesIO()
        # The operating system answers "access denied" when the candidate file is looked at.
        with patch.object(check_runner, "_runs", side_effect=PermissionError(13, "access denied")):
            serve(manager.TOOLS, manager.dispatch, BytesIO(raw.encode()), out)
            direct = self.refused("test", task=SOLO)
        reply = [json.loads(line) for line in out.getvalue().splitlines()][-1]["result"]
        for text in (reply["content"][0]["text"], direct):
            self.assertIn(TOOL, text)
            self.assertIn("확인하지 못", text)
            self.assertNotIn(GENERIC, text)
        self.assertTrue(reply["isError"])
        self.assertEqual(self.phases(), ["READY"])
        self.assertEqual(self.call("test", task=SOLO)["phase"], "TESTED")

    def test_control_repository_root_on_path_does_not_supply_the_program(self):
        """The same registered name and the same PATH, asked from the repository itself."""
        self.begin([TOOL])
        hide(TOOL, TOOL + ".exe")
        install(self.home, "good")
        with patch.dict(os.environ, PATH=str(self.home) + os.pathsep + os.environ["PATH"]):
            self.assertIn(TOOL, self.refused("test", task=SOLO))
            self.assertEqual(self.phases(), ["READY"])
            install(self.bin, "good")  # A tool folder outside the repository is used as before.
            with watching() as seen:
                self.assertEqual(self.call("test", task=SOLO)["phase"], "TESTED")
        self.assertEqual([Path(cmd[0]).parent for cmd in seen if is_tool(cmd)], [self.bin])

    def test_control_failing_check_is_a_local_failure(self):
        self.begin(PYTHON)
        Path(EDIT[SOLO]).write_text("fail\n")
        self.refused("test", task=SOLO)
        self.assertEqual(self.phases(), ["READY", "TESTING", "LOCAL_FAILED"])
        last = self.records()[-1]
        self.assertEqual(last["local"]["exit_code"], 1)
        self.assertNotIn("launch", last)

    def test_control_check_lost_after_it_started_stays_testing(self):
        self.begin(PYTHON)
        real = subprocess.Popen

        def popen(cmd, *args, **kwargs):
            proc = real(cmd, *args, **kwargs)
            if str(cmd[-1]) == "proof.py":
                wait, calls = proc.wait, []

                def lost(*a, **k):
                    calls.append(1)
                    if len(calls) == 1:
                        raise RuntimeError("the connection to the running check was lost")
                    return wait(*a, **k)
                proc.wait = lost
            return proc

        with patch.object(subprocess, "Popen", side_effect=popen), self.assertRaises(RuntimeError):
            self.call("test", task=SOLO)
        self.assertEqual(self.phases(), ["READY", "TESTING"], "a check that did start is never called not started")

    def test_control_file_changed_during_the_check_stays_testing(self):
        self.begin(PYTHON)
        Path(EDIT[SOLO]).write_text("drift\n")
        self.assertIn("검사 중 작업 파일이 바뀌었습니다", self.refused("test", task=SOLO))
        self.assertEqual(self.phases(), ["READY", "TESTING"])

    def test_control_ready_solo_task_blocks_a_new_pair_and_a_feature_preview(self):
        self.call("setup", repo="local", checks=[], test=PYTHON)
        self.call("start", task=SOLO)
        plan = self.call("batch_plan", tasks=PAIR)
        with self.assertRaisesRegex(ValueError, "단독 작업이 진행 중"):
            self.call("batch_start", tasks=PAIR, plan_id=plan["plan_id"], parallel_tests=False)
        spec = dict(feature="SIGN-01", goal="회원 가입", tasks=PAIR,
                    files=[f"docs/awr/{t}.md" for t in PAIR], commit_pattern="conventional",
                    commit_source="규칙 문서 없음 · Conventional Commits 제안",
                    baseline_message="docs: add signup criteria", limit=2, parallel_tests=False)
        preview = self.call("feature_plan", **spec)
        self.assertTrue(any("단독 작업이 진행 중" in why for why in preview["blockers"]), preview["blockers"])
        with self.assertRaisesRegex(ValueError, "시작할 수 없습니다.*단독 작업이 진행 중"):
            self.call("feature_start", plan_id=preview["plan_id"], **spec)
        self.assertFalse(awr.git("branch", "--list", "awr/feature/*"))


class Lanes(Repo):
    """Two isolated lanes of one approved pair. Their checks run one after the other."""
    def begin(self, test=(TOOL,)):
        self.call("setup", repo="local", checks=[], test=list(test))
        plan = self.call("batch_plan", tasks=PAIR)
        started = self.call("batch_start", tasks=PAIR, plan_id=plan["plan_id"], parallel_tests=False)
        self.keys = {a["task"]: dict(task=a["task"], lease=a["lease"]) for a in started["assignments"]}
        for task, value in ((A, "1"), (B, "2")):
            key = self.keys[task]
            data = self.call("lane_read", path=EDIT[task], **key)
            self.call("lane_write", path=EDIT[task], expected=data["sha256"], text=value + "\n", **key)
            self.assertTrue(self.call("lane_done", **key)["submitted"])

    def lanes(self):
        return self.call("batch_status")["lanes"]

    def phases(self, task):
        folder = Path(self.lanes()[task]["working_dir"])
        meta = Path(awr.git("-C", str(folder), "rev-parse", "--absolute-git-dir").strip()) / "awr-claude" / task
        return [json.loads(p.read_text(encoding="utf-8"))["phase"] for p in sorted(meta.glob("[0-9]*.json"))]

    def retest_only(self, task, other):
        """After the environment is repaired, a new request runs the lane that never ran and no other."""
        settled = self.phases(other)
        install(self.bin, "good")
        with watching() as seen:
            again = self.call("batch_test")
        self.assertEqual(again["check_exit"], {task: 0})
        self.assertEqual([cmd[4] for cmd in seen if is_child(cmd)], [task])
        self.assertEqual(again["lanes"][task]["phase"], "TESTED")
        self.assertNotIn("launch", again["lanes"][task])
        self.assertNotIn("check_notes", again)
        self.assertEqual(self.phases(other), settled)

    def test_regression_missing_program_starts_no_lane_check(self):
        self.begin()
        with watching() as seen:
            reason = self.refused("batch_test")
        self.assertEqual(list(filter(is_child, seen)), [], "no lane check is started")
        for task in PAIR:
            self.assertIn(task, reason)
            self.assertEqual(self.phases(task), ["READY"])
        self.assertIn(TOOL, reason)
        lanes = self.lanes()
        self.assertEqual([lanes[t]["submitted"] for t in PAIR], [True, True])
        install(self.bin, "good")
        self.assertEqual(self.call("batch_test")["check_exit"], {A: 0, B: 0})

    def test_regression_one_lane_cannot_create_the_program(self):
        self.begin()
        install(self.bin, "good")
        with watching(lambda cmd: install(self.bin, "broken") if is_child(cmd, B) else None):
            checked = self.call("batch_test")
        self.assertEqual(checked["check_exit"][A], 0)
        self.assertNotEqual(checked["check_exit"][B], 0)
        self.assertEqual(checked["lanes"][A]["phase"], "TESTED")
        row = checked["lanes"][B]
        self.assertEqual(row["phase"], "READY")
        self.assertEqual((row["launch"]["stage"], row["submitted"]), ("spawn", True))
        self.assertEqual(list(checked["check_notes"]), [B])
        self.assertEqual(checked["check_notes"][B]["stage"], "spawn")
        self.assertIn(TOOL, checked["check_notes"][B]["reason"])
        self.assertEqual(self.phases(B), ["READY", "TESTING", "READY"])
        self.assertEqual(self.lanes()[B]["launch"]["stage"], "spawn")
        self.retest_only(B, A)

    def test_regression_one_lane_loses_the_program_after_the_first_check(self):
        self.begin()
        install(self.bin, "good")
        with watching(lambda cmd: install(self.bin, None) if is_child(cmd, B) else None):
            checked = self.call("batch_test")
        self.assertEqual(checked["lanes"][A]["phase"], "TESTED")
        self.assertEqual(checked["lanes"][B]["phase"], "READY")
        self.assertNotIn("launch", checked["lanes"][B])
        self.assertEqual(checked["check_notes"][B]["stage"], "prepare")
        self.assertIn(TOOL, checked["check_notes"][B]["reason"])
        self.assertEqual(self.phases(B), ["READY"])
        self.retest_only(B, A)

    def test_regression_lane_check_process_itself_cannot_be_created(self):
        self.begin()
        install(self.bin, "good")

        def refuse(cmd):
            if is_child(cmd, B):
                raise OSError(24, "too many open files")

        with watching(refuse):
            checked = self.call("batch_test")
        self.assertEqual(checked["check_exit"], {A: 0, B: None})
        self.assertEqual(checked["lanes"][A]["phase"], "TESTED")
        self.assertEqual(checked["lanes"][B]["phase"], "READY")
        self.assertEqual(list(checked["check_notes"]), [B])
        self.assertEqual((checked["check_notes"][B]["stage"], checked["check_notes"][B]["started"]), ("child", False))
        self.assertEqual(self.phases(B), ["READY"])
        self.retest_only(B, A)

    def test_added_unclear_lane_result_is_not_called_not_started(self):
        self.begin()
        install(self.bin, "good")
        claim = [sys.executable, "-c", "raise SystemExit(4)"]  # Says "could not create" but left no record.
        with watching(lambda cmd: claim if is_child(cmd, B) else None):
            checked = self.call("batch_test")
        note = checked["check_notes"][B]
        self.assertEqual((note["stage"], note["started"]), ("unknown", None))
        self.assertEqual(checked["lanes"][A]["phase"], "TESTED")
        self.assertNotIn("launch", checked["lanes"][B])

    def children(self, seen):
        """How many times this request tried to create each lane's check process. Counted, not inferred."""
        return {t: len([cmd for cmd in seen if is_child(cmd, t)]) for t in PAIR}

    def test_added_first_request_creates_one_check_process_for_each_lane(self):
        """Watched: the lane check processes this server creates. The check program itself is created
        inside those processes, out of sight here, so its count is read from each lane's own records:
        one TESTING record is written immediately before each attempt, and never without one."""
        self.begin()
        install(self.bin, "good")
        with watching(lambda cmd: install(self.bin, "broken") if is_child(cmd, B) else None) as seen:
            self.call("batch_test")
        self.assertEqual(self.children(seen), {A: 1, B: 1})
        self.assertEqual(len(list(filter(is_child, seen))), 2)
        self.assertEqual(list(filter(is_tool, seen)), [], "this process starts no check program itself")
        self.assertEqual([self.phases(t).count("TESTING") for t in PAIR], [1, 1])

    def test_added_refused_lane_process_is_not_tried_again(self):
        self.begin()
        install(self.bin, "good")

        def refuse(cmd):
            if is_child(cmd, B):
                raise OSError(24, "too many open files")

        with watching(refuse) as seen:
            self.call("batch_test")
        self.assertEqual(self.children(seen), {A: 1, B: 1})
        self.assertEqual([self.phases(t).count("TESTING") for t in PAIR], [1, 0])

    def test_regression_lane_does_not_take_the_program_from_the_repository_root(self):
        """The lane runs in its own folder, so the repository root is not its current folder. A file
        in that root still must not stand in for the tool when the root happens to be on PATH."""
        self.begin()
        hide(TOOL, TOOL + ".exe")
        install(self.home, "good")
        with patch.dict(os.environ, PATH=str(self.home) + os.pathsep + os.environ["PATH"]):
            with watching() as seen:
                reason = self.refused("batch_test")
            self.assertEqual(list(filter(is_child, seen)), [])
            self.assertIn(TOOL, reason)
            self.assertEqual([self.phases(t) for t in PAIR], [["READY"], ["READY"]])
            install(self.bin, "good")
            self.assertEqual(self.call("batch_test")["check_exit"], {A: 0, B: 0})

    def test_regression_lane_that_ends_without_a_result_is_reported_as_unclear(self):
        """The lane check process ends with a plain failure code and the lane's record did not move."""
        self.begin()
        install(self.bin, "good")
        silent = [sys.executable, "-c", "raise SystemExit(1)"]
        with watching(lambda cmd: silent if is_child(cmd, B) else None):
            checked = self.call("batch_test")
        self.assertEqual(checked["check_exit"], {A: 0, B: 1})
        self.assertEqual((checked["lanes"][A]["phase"], checked["lanes"][B]["phase"]), ("TESTED", "READY"))
        self.assertEqual(list(checked["check_notes"]), [B])
        note = checked["check_notes"][B]
        self.assertEqual((note["stage"], note["started"]), ("unknown", None))
        self.assertNotIn("다시 요청하세요", note["reason"])
        self.assertEqual(self.phases(B), ["READY"])
        self.assertNotIn("launch", checked["lanes"][B])

    def test_control_lane_check_that_ran_and_failed_needs_no_note(self):
        self.begin()
        install(self.bin, "failing")
        checked = self.call("batch_test")
        self.assertEqual([checked["lanes"][t]["phase"] for t in PAIR], ["LOCAL_FAILED", "LOCAL_FAILED"])
        self.assertNotIn("check_notes", checked)
        self.assertEqual([self.phases(t) for t in PAIR], [["READY", "TESTING", "LOCAL_FAILED"]] * 2)

    def test_added_integration_takes_a_written_path_from_the_combined_tree(self):
        """A program written with a folder is looked for in the combined tree. One that exists only as
        an untracked file of the working folders is not in that tree, so the combination is not checked."""
        local = "tools/" + TOOL + (".exe" if os.name == "nt" else "")
        self.begin(test=[local])
        hide("tools/")
        folders = [self.home] + [Path(row["working_dir"]) for row in self.lanes().values()]
        for folder in folders:
            (folder / "tools").mkdir()
            install(folder / "tools", "good")
        self.assertEqual(self.call("batch_test")["check_exit"], {A: 0, B: 0})
        for task in PAIR:
            self.call("commit", task=task, kind="candidate", files=[EDIT[task]])
        result = self.call("batch_integrate")
        self.assertEqual((result["status"], result["launch"]["stage"]), ("BLOCKED", "prepare"))
        self.assertIn(local, result["reason"])

    def test_regression_integration_names_the_program(self):
        self.begin()
        install(self.bin, "good")
        self.call("batch_test")
        for task in PAIR:
            self.call("commit", task=task, kind="candidate", files=[EDIT[task]])
        record = manager.project() / "batches" / self.call("batch_status")["batch"] / "integration.json"
        for kind, stage in ((None, "prepare"), ("broken", "spawn")):
            install(self.bin, kind)
            result = self.call("batch_integrate")
            self.assertEqual((result["status"], result["exit_code"]), ("BLOCKED", None), stage)
            self.assertIn(TOOL, result["reason"], stage)
            self.assertEqual(result["launch"]["stage"], stage)
            self.assertEqual(json.loads(record.read_text(encoding="utf-8"))["status"], "BLOCKED")
        install(self.bin, "good")
        self.assertEqual(self.call("batch_integrate")["status"], "LOCAL_PASSED")


class Linked:
    """The folder given to AWR is a linked worktree. Git's main worktree is another folder (self.main).

    The repository root that a bare name is never taken from is the folder AWR was started in, for the
    request and for every lane check alike. Git's main worktree is an ordinary folder to both."""
    def setUp(self):
        super().setUp()
        self.main = self.home
        self.home = self.main.parent / "project"
        awr.git("worktree", "add", "-q", "-b", "registered", str(self.home))
        os.chdir(self.home)
        hide(TOOL, TOOL + ".exe")

    def on_path(self, folder):
        install(folder, "good")
        ctx = patch.dict(os.environ, PATH=str(folder) + os.pathsep + os.environ["PATH"])
        ctx.start()
        self.addCleanup(ctx.stop)
        return folder / (TOOL + (".exe" if os.name == "nt" else ""))


class LinkedSolo(Linked, Repo):
    begin = Solo.begin  # The helper, without Solo's tests.

    def phases(self):  # A linked worktree keeps its records in its own Git folder, not in ./.git.
        meta = Path(awr.git("rev-parse", "--absolute-git-dir").strip()) / "awr-claude" / SOLO
        return [json.loads(p.read_text(encoding="utf-8"))["phase"] for p in sorted(meta.glob("[0-9]*.json"))]

    def test_regression_main_worktree_is_an_ordinary_folder_to_a_linked_registration(self):
        tool = self.on_path(self.main)
        self.begin([TOOL])
        with watching() as seen:
            self.assertEqual(self.call("test", task=SOLO)["phase"], "TESTED")
        self.assertEqual([cmd[0] for cmd in seen if is_tool(cmd)], [str(tool)])

    def test_control_registered_linked_folder_does_not_supply_the_program(self):
        self.on_path(self.home)
        self.begin([TOOL])
        self.assertIn(TOOL, self.refused("test", task=SOLO))
        self.assertEqual(self.phases(), ["READY"])


class LinkedLanes(Linked, Repo):
    begin, lanes, phases, children = Lanes.begin, Lanes.lanes, Lanes.phases, Lanes.children

    def test_regression_request_and_lane_checks_skip_the_same_folder(self):
        """The program is only in Git's main worktree, which is on PATH. The request finds it there,
        so every lane check has to find it there as well: one request, one way of looking."""
        self.on_path(self.main)
        self.begin()
        with watching() as seen:
            checked = self.call("batch_test")
        self.assertEqual(self.children(seen), {A: 1, B: 1})
        self.assertEqual(checked["check_exit"], {A: 0, B: 0})
        self.assertNotIn("check_notes", checked)
        self.assertEqual([checked["lanes"][t]["phase"] for t in PAIR], ["TESTED", "TESTED"])
        self.assertEqual([self.phases(t) for t in PAIR], [["READY", "TESTING", "TESTED"]] * 2)

    def test_control_registered_linked_folder_is_skipped_by_the_request(self):
        self.on_path(self.home)
        self.begin()
        with watching() as seen:
            reason = self.refused("batch_test")
        self.assertEqual(list(filter(is_child, seen)), [])
        self.assertIn(TOOL, reason)
        self.assertEqual([self.phases(t) for t in PAIR], [["READY"], ["READY"]])

    def test_added_lane_names_the_folder_awr_was_started_in(self):
        """Asked from inside each lane, as its check and the check before a review ask."""
        self.begin()
        batch = self.call("batch_status")["batch"]
        for row in self.lanes().values():
            os.chdir(row["working_dir"])
            try:
                self.assertEqual(Path(awr.registered_root(batch)), self.home)
                self.assertNotEqual(Path(awr.registered_root(batch)), self.main)
                with self.assertRaises(ValueError):
                    awr.registered_root("0" * 12)
            finally:
                os.chdir(self.home)


class MainLanes(Repo):
    begin, lanes = Lanes.begin, Lanes.lanes

    def test_added_lane_names_the_main_worktree_when_awr_was_started_there(self):
        self.begin()
        batch = self.call("batch_status")["batch"]
        for row in self.lanes().values():
            os.chdir(row["working_dir"])
            try:
                self.assertEqual(Path(awr.registered_root(batch)), self.home)
            finally:
                os.chdir(self.home)


class FeatureLanes(feature_tests.Base):
    """The same lane checks inside a Feature, and the Feature's own integration check."""
    def setUp(self):
        super().setUp()
        self.bin = self.home.parent / "bin"
        self.bin.mkdir()
        ctx = patch.dict(os.environ, PATH=str(self.bin.resolve()) + os.pathsep + os.environ["PATH"])
        ctx.start()
        self.addCleanup(ctx.stop)

    def test_regression_feature_lane_names_the_output_file_it_could_not_prepare(self):
        """The program is there. What one lane's check could not prepare is the file for its output."""
        a, b = tasks = [feature_tests.A, feature_tests.B]
        for task in tasks:
            feature_tests.doc(task)
        self.call("setup", repo="local", checks=[], test=[TOOL])
        args = self.spec(tasks)
        args["plan_id"] = self.call("feature_plan", **args)["plan_id"]
        self.call("feature_start", **args)
        self.wave()
        self.submit(a, "1")
        self.submit(b, "2")
        install(self.bin, "good")
        before = self.call("batch_status")["lanes"][b]["at"]
        with watching(lambda cmd: [cmd[0], "-B", "-c", NO_OUTPUT, *cmd[2:]] if is_child(cmd, b) else None) as seen:
            checked = self.call("batch_test")
        self.assertEqual(len([cmd for cmd in seen if is_child(cmd, b)]), 1)
        self.assertEqual(checked["lanes"][a]["phase"], "TESTED")
        row = checked["lanes"][b]
        self.assertEqual((row["phase"], row["at"], row["submitted"]), ("READY", before, True))
        self.assertNotIn("launch", row)
        note = checked["check_notes"][b]
        self.assertEqual((note["stage"], note["started"]), ("prepare", False))
        self.assertIn("임시 파일", note["reason"])
        self.assertNotIn("찾지 못", note["reason"])
        self.assertEqual(list(checked["check_notes"]), [b])
        with watching() as seen:
            again = self.call("batch_test")
        self.assertEqual(again["check_exit"], {b: 0})
        self.assertEqual([cmd[4] for cmd in seen if is_child(cmd)], [b])

    def test_added_lane_whose_process_cannot_use_the_handed_git_is_reported_and_left_ready(self):
        """One lane's process ends with the code that says it had no usable Git. Nothing of that lane ran."""
        a, b = tasks = [feature_tests.A, feature_tests.B]
        for task in tasks:
            feature_tests.doc(task)
        self.call("setup", repo="local", checks=[], test=[TOOL])
        args = self.spec(tasks)
        args["plan_id"] = self.call("feature_plan", **args)["plan_id"]
        self.call("feature_start", **args)
        self.wave()
        self.submit(a, "1")
        self.submit(b, "2")
        install(self.bin, "good")
        before = self.call("batch_status")["lanes"][b]["at"]
        handed = []
        real = subprocess.Popen

        def popen(cmd, *args, **kwargs):
            named = [str(part) for part in cmd]
            if is_child(named):
                handed.append({k: v for k, v in kwargs["env"].items() if k.upper().startswith("AWR_FOUND_")})
                if named[4] == b:  # As if the Git file went away between the parent's look and this start.
                    kwargs["env"] = dict(kwargs["env"], AWR_FOUND_GIT=str(self.bin / "gone" / "git"))
            return real(cmd, *args, **kwargs)

        with patch.object(subprocess, "Popen", side_effect=popen):
            checked = self.call("batch_test")
        self.assertEqual(handed, [{"AWR_FOUND_GIT": awr.programs.git()}] * 2)
        self.assertEqual(checked["check_exit"], {a: 0, b: check_runner.TOOL})
        self.assertEqual(checked["lanes"][a]["phase"], "TESTED")
        row = checked["lanes"][b]
        self.assertEqual((row["phase"], row["at"], row["submitted"]), ("READY", before, True))
        self.assertNotIn("launch", row)
        note = checked["check_notes"][b]
        self.assertEqual((note["stage"], note["started"]), ("prepare", False))
        self.assertIn("Git", note["reason"])
        self.assertIn("세션을 다시 시작", note["reason"])
        self.assertEqual(list(checked["check_notes"]), [b])
        with watching() as seen:
            again = self.call("batch_test")
        self.assertEqual(again["check_exit"], {b: 0})
        self.assertEqual([cmd[4] for cmd in seen if is_child(cmd)], [b])

    def test_added_git_that_is_gone_for_every_process_is_the_reason_of_the_request(self):
        """The Git file goes away while the lanes' processes start. They end without one, and this
        process has none either, so it cannot read the records: the request gets the reason, not a guess."""
        a, b = tasks = [feature_tests.A, feature_tests.B]
        for task in tasks:
            feature_tests.doc(task)
        self.call("setup", repo="local", checks=[], test=[TOOL])
        args = self.spec(tasks)
        args["plan_id"] = self.call("feature_plan", **args)["plan_id"]
        self.call("feature_start", **args)
        self.wave()
        self.submit(a, "1")
        self.submit(b, "2")
        install(self.bin, "good")
        before = {t: row["at"] for t, row in self.call("batch_status")["lanes"].items()}
        kept, gone = awr.programs.git(), str(self.bin / "gone" / "git")
        real, ended = subprocess.Popen, []

        def popen(cmd, *args, **kwargs):
            named = [str(part) for part in cmd]
            if is_child(named):
                awr.programs._FOUND["git"] = gone  # Gone for this process too, from here on.
                kwargs["env"] = dict(kwargs["env"], AWR_FOUND_GIT=gone)
                ended.append(named[4])
            return real(cmd, *args, **kwargs)

        with patch.dict(awr.programs._FOUND), patch.object(subprocess, "Popen", side_effect=popen), \
                self.assertRaises(ValueError) as caught:
            self.call("batch_test")
        reason = str(caught.exception)
        self.assertEqual(sorted(ended), sorted(tasks))
        self.assertIn("Git", reason)
        self.assertIn("세션을 다시 시작", reason)
        self.assertIn("확인하지 못했습니다", reason)
        self.assertEqual(awr.programs.git(), kept)  # Git is back. Nothing of either lane has changed.
        rows = self.call("batch_status")["lanes"]
        self.assertEqual({t: (rows[t]["phase"], rows[t]["at"]) for t in tasks}, {t: ("READY", before[t]) for t in tasks})
        with watching() as seen:
            again = self.call("batch_test")
        self.assertEqual(again["check_exit"], {a: 0, b: 0})
        self.assertEqual(sorted(cmd[4] for cmd in seen if is_child(cmd)), sorted(tasks))

    def test_regression_feature_lane_and_integration_name_the_program(self):
        a, b = tasks = [feature_tests.A, feature_tests.B]
        for task in tasks:
            feature_tests.doc(task)
        self.call("setup", repo="local", checks=[], test=[TOOL])
        args = self.spec(tasks)
        args["plan_id"] = self.call("feature_plan", **args)["plan_id"]
        self.call("feature_start", **args)
        self.wave()
        self.submit(a, "1")
        self.submit(b, "2")
        install(self.bin, "good")
        with watching(lambda cmd: install(self.bin, "broken") if is_child(cmd, b) else None):
            checked = self.call("batch_test")
        self.assertEqual(checked["lanes"][a]["phase"], "TESTED")
        row = checked["lanes"][b]
        self.assertEqual(row["phase"], "READY")
        self.assertEqual(row["launch"]["stage"], "spawn")
        self.assertEqual(checked["check_notes"][b]["stage"], "spawn")
        self.assertIn(TOOL, checked["check_notes"][b]["reason"])
        install(self.bin, "good")
        with watching() as seen:
            again = self.call("batch_test")
        self.assertEqual(again["check_exit"], {b: 0})
        self.assertEqual([cmd[4] for cmd in seen if is_child(cmd)], [b])
        self.assertNotIn("launch", again["lanes"][b])
        for task in tasks:
            self.call("feature_commit", task=task, message=f"feat({task.lower()}): implement value")

        tip = awr.head()
        for kind, stage in ((None, "prepare"), ("broken", "spawn")):
            install(self.bin, kind)
            result = self.call("feature_integrate")
            self.assertEqual(result["status"], "BLOCKED", stage)
            self.assertIn(TOOL, result["reason"], stage)
            self.assertEqual(result["launch"]["stage"], stage)
            self.assertEqual(awr.head(), tip, "the Feature branch does not move")
            self.assertEqual(self.call("batch_status")["last_integration"]["status"], "BLOCKED")
        install(self.bin, "good")
        done = self.call("feature_integrate")
        self.assertEqual((done["phase"], done["done"], done["wave"]), ("REVIEW", tasks, None))
        self.assertNotEqual(awr.head(), tip, "the tested result was published once its check could run")


if __name__ == "__main__":
    unittest.main()
