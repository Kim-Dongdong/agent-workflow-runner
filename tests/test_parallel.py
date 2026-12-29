"""Exercise the manager against two real Git worktrees. Mock only consent, CI and Codex."""
import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import awr
import manager
import parallel
from test_workflow import make_report


A, B = TASKS = ["AA-01", "BB-01"]
PATH = {A:"src/first.py", B:"src/second.py"}
PROOF = r"""
import os, pathlib, time
t = os.environ['AWR_TASK_ID']
phase = os.environ['AWR_TEST_PHASE']
namespace = os.environ['AWR_TEST_NAMESPACE']
assert namespace.endswith(t.lower().replace('-', '_'))
def value(name):
    return pathlib.Path('src', name+'.py').read_text().strip()
if phase == 'integration':
    assert t == 'INTEGRATION'
    assert value('first') == '1' and value('second') == '2'
else:
    assert phase == 'feature' and t in ('AA-01', 'BB-01')
    if os.getenv('AWR_PROOF_SYNC'):
        shared = pathlib.Path(os.environ['AWR_PROOF_SYNC'])
        (shared / t).write_text(namespace)
        deadline = time.monotonic() + 12
        while not all((shared / k).exists() for k in ('AA-01','BB-01')):
            assert time.monotonic() < deadline, 'both workers should run concurrently'
            time.sleep(.04)
    if t == 'AA-01':
        assert value('first') == '1' and value('second') == '0'
    else:
        assert value('first') == '0' and int(value('second')) > 0
"""


class Pair(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="awr-batch-")
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        self.home = Path(tmp.name) / "two features"
        self.home.mkdir()
        os.chdir(self.home)
        env = {k:v for k,v in os.environ.items() if not k.startswith(("GIT_", "AWR_"))}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
                   GIT_AUTHOR_NAME="Offline", GIT_AUTHOR_EMAIL="test@example.invalid",
                   GIT_COMMITTER_NAME="Offline", GIT_COMMITTER_EMAIL="test@example.invalid")
        ctx = patch.dict(os.environ, env, clear=True)
        ctx.start()
        self.addCleanup(ctx.stop)
        for name, fun in (("verify", self.verify), ("command", lambda:"dummy"), ("evaluate", make_report)):
            ctx = patch.object(awr, name, side_effect=fun)
            setattr(self, "mock_"+name, ctx.start())
            self.addCleanup(ctx.stop)
        awr.git("init", "-q")
        Path("src").mkdir()
        for p in PATH.values():
            Path(p).write_text("0\n")
        Path("proof.py").write_text(PROOF)
        awr.git("add", ".")
        awr.git("commit", "-qm", "foundation")
        Path("docs/awr").mkdir(parents=True)
        for t in TASKS:
            Path(f"docs/awr/{t}.md").write_text(
                f"# {t}\n- [AC-01] normal T1\n- [AC-02] regression T2\n"
                f"- [DEPENDS] NONE\n- [EDIT] {PATH[t]}\n- [LOCK] proof.py\n")

    @staticmethod
    def verify(profile, pr, sha):
        return dict(repo=profile["repo"], pr=pr, sha=sha, checks=[dict(name="test", id=pr, conclusion="success")])

    def call(self, op, answer=True, **args):
        with contextlib.redirect_stdout(io.StringIO()):
            def reply(msg):
                lines = msg.split("\n")
                self.assertTrue(lines[0].startswith("[AWR 승인] ") and all(map(str.strip, lines[:3])), lines[:3])
                self.assertEqual(lines[3:5] + lines[5].split(), ["", "── 상세 ──", "요청", "ID"])
                self.__dict__.setdefault("heads", {})[op] = lines[:3]
                return answer(msg) if callable(answer) else answer
            return manager.dispatch("awr_"+op, args, reply)

    def denied(self, op, **args):
        with self.assertRaises(ValueError, msg=op):
            self.call(op, **args)

    def baseline(self, local=False):
        self.call("setup", repo="local" if local else "owner/project",
                  checks=[] if local else ["test"], test=["python", "-B", "proof.py"])
        early = self.call("batch_plan", tasks=TASKS)
        self.assertFalse(early["clean"])
        self.call("batch_baseline", tasks=TASKS, files=[f"docs/awr/{t}.md" for t in TASKS])
        self.base = awr.head()
        self.denied("batch_start", tasks=TASKS, plan_id=early["plan_id"], parallel_tests=False)
        self.args = dict(tasks=TASKS, plan_id=self.call("batch_plan", tasks=TASKS)["plan_id"],
                         parallel_tests=False)

    def start(self, local=False, concurrent=False):
        self.baseline(local)
        self.args["parallel_tests"] = concurrent
        result = self.call("batch_start", **self.args)
        self.keys = {a["task"]: dict(task=a["task"], lease=a["lease"]) for a in result["assignments"]}
        self.assertEqual(set(self.keys), set(TASKS))
        self.assertNotIn("lease", str(self.call("overview")))
        self.assertEqual(self.base, awr.head())

    def submit(self, t, value):
        key = self.keys[t]
        data = self.call("lane_read", path=PATH[t], **key)
        self.call("lane_write", path=PATH[t], expected=data["sha256"], text=value+"\n", **key)
        self.assertTrue(self.call("lane_done", **key)["submitted"])

    def candidates(self, second="2"):
        self.submit(A, "1")
        self.submit(B, second)
        checked = self.call("batch_test")
        for t in TASKS:
            self.assertEqual(checked["lanes"][t]["phase"], "TESTED", checked)
            self.call("commit", task=t, kind="candidate", files=[PATH[t]])
        self.assertEqual(awr.head(), self.base)
        awr.clean()

    def test_remote_two_isolated_reviews_and_final_recheck(self):
        self.start(concurrent=True)
        with patch.dict(os.environ, AWR_PROOF_SYNC=str(self.home.parent)):
            self.candidates()
        self.assertNotEqual(*[(self.home.parent/t).read_text() for t in TASKS])
        self.denied("batch_integrate")
        self.denied("review", answer=False, task=A, pr=1)
        self.mock_evaluate.assert_not_called()
        self.call("review", task=A, pr=1)
        self.denied("review", task=B, pr=1)
        self.denied("accept", task=A)
        self.denied("batch_integrate")
        self.call("review", task=B, pr=2)
        self.denied("review", task=B, pr=2)
        self.assertEqual(self.mock_evaluate.call_count, 2)
        for inv, t in zip(self.mock_evaluate.call_args_list, TASKS):
            other = B if t == A else A
            self.assertIn(PATH[t], str(inv.args[1]))
            self.assertNotIn(PATH[other], str(inv.args[1]))
            self.assertNotIn("coverage", str(inv.args[1]))
        self.denied("batch_accept")
        combined = self.call("batch_integrate")
        self.assertEqual(combined["status"], "PASS", combined)
        self.denied("batch_integrate")
        self.denied("batch_accept", answer=False)
        self.mock_verify.side_effect = lambda p, pr, sha: dict(self.verify(p, pr, sha), checks=[])
        self.denied("batch_accept")
        self.mock_verify.side_effect = self.verify
        self.assertTrue(self.call("batch_accept")["accepted"])
        self.denied("batch_accept")
        self.assertTrue(self.call("batch_close")["accepted"])
        pair = " + ".join(f"{t} {self.call('status', task=t)['lane']['head'][:7]}" for t in TASKS)
        batch = self.call("status", task=A)["batch"]
        self.assertEqual({op: self.heads[op] for op in ("batch_baseline", "batch_start", "review", "batch_integrate",
                                                         "batch_accept", "batch_close")}, {
            "batch_baseline": [f"[AWR 승인] 기준 커밋 · {A} + {B}",
                               f"{awr.git('symbolic-ref', '--short', 'HEAD').strip()} · 기준 문서 2개",
                               "로컬 커밋 생성 · 원격 푸시 없음"],
            "batch_start": [f"[AWR 승인] 병렬 시작 · {A} + {B}", f"기준 {self.base[:7]} · 독립 브랜치와 작업 폴더 2개 생성",
                            "격리된 병렬 구현 허용 · 기능 검사 동시 실행"],
            "review": [f"[AWR 승인] 독립 평가 · {B}", f"후보 {pair.split()[-1]} · PR #2 · 기준, diff, 검사·CI 결과",
                       "Codex 외부 전송 · 채택은 별도 승인"],
            "batch_integrate": [f"[AWR 승인] 통합 검증 · {A} + {B}", f"후보 {pair} · 임시 저장소에서 결합",
                                "통합 검사 실행 · CI 상태 조회 · 원본 브랜치 병합 없음"],
            "batch_accept": [f"[AWR 승인] 병렬 채택 · {A} + {B}", f"후보 {pair} · 평가·통합 결과 확인 · 최신 CI 재확인",
                             "로컬 채택 기록 · 원격 병합 없음"],
            "batch_close": [f"[AWR 승인] 병렬 종료 · {batch}", f"{A} + {B} · 배정 종료 및 작업 키 폐기 · 로컬 채택 있음",
                            "브랜치·작업 폴더·실행 기록 유지 · 삭제 없음"]})
        self.assertIsNone(self.call("overview")["batch"])
        self.assertEqual(self.call("status", task=A)["phase"], "ACCEPTED")
        self.denied("batch_start", **self.args)
        self.denied("start", task=B)
        self.assertEqual(awr.head(), self.base)
        self.assertEqual(Path(PATH[A]).read_text().strip(), "0")
        awr.clean()

    def test_local_preview_no_auto_accept(self):
        self.start(local=True)
        self.candidates()
        self.denied("review", task=A, pr=1)
        result = self.call("batch_integrate")
        self.assertEqual(result["status"], "LOCAL_PASSED", result)
        self.denied("batch_accept")
        self.mock_verify.assert_not_called()
        self.mock_evaluate.assert_not_called()
        self.assertTrue(self.call("batch_status")["matches_last_integration"])
        Path("changed").write_text("not approved")
        self.assertFalse(self.call("batch_status")["matches_last_integration"])
        self.denied("batch_integrate")
        self.assertFalse(self.call("batch_close")["accepted"])
        self.assertEqual(self.call("status", task=B)["phase"], "CLOSED")

    def test_integration_only_defect_fixes_one_lane(self):
        self.start()
        self.candidates(second="3")
        for pr,t in enumerate(TASKS,1):
            self.call("review", task=t, pr=pr)
        args = dict(task=B, ac="AC-02", evidence="combined regression", hypothesis="constant", seconds=0)
        self.denied("fix", **args)
        combined = self.call("batch_integrate")
        self.assertEqual(combined["status"], "TEST_FAILED", combined)
        self.denied("batch_accept")
        assigned = self.call("fix", **args)
        self.assertEqual(assigned["mode"], "fix")
        self.assertNotIn("coverage", str(assigned))
        self.denied("lane_done", **self.keys[B])
        self.keys[B]["lease"] = assigned["lease"]
        self.submit(B, "2")
        self.assertEqual(list(self.call("batch_test")["check_exit"]), [B])
        self.call("commit", task=B, kind="candidate", files=[PATH[B]])
        self.denied("batch_integrate")
        self.call("review", task=B, pr=2)
        self.assertEqual(self.call("batch_integrate")["status"], "PASS")
        self.assertEqual(self.mock_evaluate.call_count, 3)

    def test_reassignment_lock_and_test_binding(self):
        self.start(local=True)
        self.denied("batch_start", **self.args)
        self.denied("lane_read", task=A, lease=self.keys[B]["lease"], path=PATH[A])
        self.denied("lane_write", path=PATH[B], expected="NEW", text="2", **self.keys[A])
        self.denied("lane_done", **self.keys[A])
        self.denied("batch_reassign", task=A, answer=False)
        token = self.call("batch_reassign", task=A)["lease"]
        self.assertEqual(self.heads["batch_reassign"], [
            f"[AWR 승인] 작업 재배정 · {A}", "기존 작업 폴더와 변경 내용 유지 · 현재 변경 파일 0개",
            "이전 작업 키 폐기 · 새 작업자에게 쓰기 권한 부여"])
        self.denied("lane_list", prefix="", **self.keys[A])
        self.keys[A]["lease"] = token
        self.submit(A, "1")
        self.denied("lane_done", **self.keys[A])
        self.denied("batch_test")
        self.submit(B, "2")
        with parallel.exclusive(manager.project()):
            self.denied("batch_test")
        self.call("batch_test")
        self.denied("batch_test")
        item = self.call("batch_status")["lanes"][A]
        (Path(item["working_dir"])/PATH[A]).write_text("drift")
        self.denied("commit", task=A, files=[PATH[A]], kind="candidate")
        self.denied("batch_close", answer=False)
        self.call("batch_close")
        self.denied("lane_done", **self.keys[A])

    def test_single_failure_and_correction(self):
        self.start(local=True)
        self.submit(A, "9")
        self.submit(B, "2")
        rows = self.call("batch_test")["lanes"]
        self.assertEqual([rows[t]["phase"] for t in TASKS], ["LOCAL_FAILED","TESTED"])
        self.denied("batch_integrate")
        assigned = self.call("fix", task=A, ac="AC-01", evidence="T1 failed", hypothesis="constant", seconds=0)
        self.assertEqual(self.heads["fix"], [f"[AWR 승인] 수정 허가 · {A}", "AC-01 · 재현한 결함 한 건 수정 · 1/3회차",
                                             "소스 수정 허용 · 로컬 재검사 1회 허가"])
        self.keys[A]["lease"] = assigned["lease"]
        self.submit(A, "1")
        self.assertEqual(self.call("batch_test")["check_exit"], {A:0})

    def test_changed_base_and_invalid_plan(self):
        self.baseline(local=True)
        self.denied("batch_start", **dict(self.args, parallel_tests=1))
        self.denied("batch_start", **dict(self.args, tasks=[A,A]))
        self.denied("batch_start", **self.args, answer=False)
        def change(_):
            Path("drift").write_text("unexpected")
            return True
        self.denied("batch_start", **self.args, answer=change)
        self.assertFalse(parallel.active(manager.project()))
        self.assertEqual(awr.git("branch","--list","awr/*"), "")

    def test_dependency_cannot_be_started_alone_or_in_a_pair(self):
        path = Path(f"docs/awr/{B}.md")
        path.write_text(path.read_text().replace("DEPENDS] NONE", "DEPENDS] "+A))
        self.baseline(local=True)
        self.denied("start", task=B)
        self.denied("batch_start", **self.args)
        self.assertEqual(self.call("batch_plan", tasks=TASKS)["waves"], [[A],[B]])

    def test_submit_then_change_on_disk_and_recover(self):
        self.start(local=True)
        self.submit(A, "1")
        self.submit(B, "2")
        item = self.call("batch_status")["lanes"][B]
        with contextlib.ExitStack() as stack:
            stack.callback(os.chdir, os.getcwd())
            os.chdir(item["working_dir"])
            self.denied("test", task=B)
            self.denied("accept", task=B)
            Path(PATH[B]).write_text("4\n")
        self.denied("batch_test")
        self.assertEqual(self.call("status", task=A)["phase"], "READY")
        updated = self.call("batch_reassign", task=B)
        self.keys[B]["lease"] = updated["lease"]
        self.submit(B, "2")
        self.assertEqual(self.call("batch_test")["check_exit"], {A:0, B:0})
