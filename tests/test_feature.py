"""A whole Feature against real Git worktrees. Mock only the form answer, CI and Codex."""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import awr
import feature
import integration
import manager
import parallel


F = "SIGN-01"
A, B, C, D, E = TASKS = ["AA-01", "BB-01", "CC-01", "DD-01", "EE-01"]
FILE = {t: f"src/{t[0].lower()}.py" for t in TASKS}
BRANCH = "awr/feature/" + F
PROOF = r"""
import os, pathlib, time
task, phase = os.environ['AWR_TASK_ID'], os.environ['AWR_TEST_PHASE']
files = {p.stem: p.read_text().strip() for p in sorted(pathlib.Path('src').glob('*.py'))}
if phase == 'integration':
    assert task == 'INTEGRATION'
    assert list(files.values()).count('7') < 2, 'two sevens fail only when combined'
    print('Ran %d tests in 0.01s' % len(files))
else:
    mine = files[task[0].lower()]
    assert mine not in ('0', '9'), 'not implemented or defective'
    if task == 'DD-01':
        assert all(files[k] != '0' for k in 'abc'), 'needs the three integrated results'
    shared = os.environ.get('AWR_PROOF_SYNC')
    if shared and task in ('AA-01', 'BB-01', 'CC-01'):
        pathlib.Path(shared, task).write_text(os.environ['AWR_TEST_NAMESPACE'])
        deadline = time.monotonic() + 15
        while not all(pathlib.Path(shared, k).exists() for k in ('AA-01', 'BB-01', 'CC-01')):
            assert time.monotonic() < deadline, 'three checks should run at the same time'
            time.sleep(.04)
    if mine != 'quiet':
        print('Ran %d tests in 0.01s' % (0 if mine == 'none' else 2))
"""


def doc(task, depends=("NONE",), extra=""):
    Path("docs/awr").mkdir(parents=True, exist_ok=True)
    Path(f"docs/awr/{task}.md").write_text(
        f"# {task}\n- [AC-01] normal T1\n- [AC-02] regression T2\n"
        + "".join(f"- [DEPENDS] {d}\n" for d in depends) + f"- [EDIT] {FILE[task]}\n- [LOCK] proof.py\n" + extra)


def report(exe, payload, anchors):
    return json.dumps(dict(anchors, verdict="PASS", limitations=[], coverage=[
        dict(id=k, status="met", evidence="src L1", reproduction="") for k in payload["ids"]])).encode(), None


class Base(unittest.TestCase):
    autocrlf = False

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="awr-feature-")
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        self.home = Path(tmp.name) / "one feature"
        self.home.mkdir()
        os.chdir(self.home)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "AWR_"))}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
                   GIT_AUTHOR_NAME="Offline", GIT_AUTHOR_EMAIL="test@example.invalid",
                   GIT_COMMITTER_NAME="Offline", GIT_COMMITTER_EMAIL="test@example.invalid")
        ctx = patch.dict(os.environ, env, clear=True)
        ctx.start()
        self.addCleanup(ctx.stop)
        for name, fun in (("verify", self.verify), ("command", lambda: "dummy"), ("evaluate", report)):
            ctx = patch.object(awr, name, side_effect=fun)
            setattr(self, "mock_" + name, ctx.start())
            self.addCleanup(ctx.stop)
        awr.git("init", "-q", "-b", "main")
        if self.autocrlf:
            awr.git("config", "core.autocrlf", "true")
        Path("src").mkdir()
        for path in FILE.values():
            Path(path).write_bytes(b"0\n")
        Path("proof.py").write_text(PROOF)
        awr.git("add", ".")
        awr.git("commit", "-qm", "foundation")
        self.forms = []

    @staticmethod
    def verify(profile, pr, sha):
        return dict(repo=profile["repo"], pr=pr, sha=sha, checks=[dict(name="test", id=pr, conclusion="success")])

    def call(self, op, answer=True, **args):
        with contextlib.redirect_stdout(io.StringIO()):
            def reply(msg):
                lines = msg.split("\n")
                self.assertTrue(lines[0].startswith("[AWR 승인] ") and all(map(str.strip, lines[:3])), lines[:3])
                self.assertEqual(lines[3:5] + lines[5].split(), ["", "── 상세 ──", "요청", "ID"])
                self.forms.append((op, lines[:3], msg))
                return answer(msg) if callable(answer) else answer
            return manager.dispatch("awr_" + op, args, reply)

    def denied(self, op, pattern="", **args):
        with self.assertRaisesRegex(ValueError, pattern, msg=op):
            self.call(op, **args)

    def asked(self):
        return [op for op, _, _ in self.forms]

    def spec(self, tasks, **more):
        return dict(dict(feature=F, goal="회원 가입", tasks=tasks, files=[f"docs/awr/{t}.md" for t in tasks],
                         commit_pattern="conventional", commit_source="규칙 문서 없음 · Conventional Commits 제안",
                         baseline_message="docs: add signup criteria", limit=3, parallel_tests=False), **more)

    def begin(self, tasks, local=True, **more):
        self.call("setup", repo="local" if local else "owner/project", checks=[] if local else ["test"],
                  test=["python", "-B", "proof.py"])
        self.origin = awr.head()
        self.plan_args = self.spec(tasks, **more)
        plan = self.call("feature_plan", **self.plan_args)
        self.assertEqual(plan["blockers"], [])
        self.plan_args["plan_id"] = plan["plan_id"]
        return self.call("feature_start", **self.plan_args)

    def wave(self):
        result = self.call("feature_next")
        self.keys = {a["task"]: dict(task=a["task"], lease=a["lease"]) for a in result["assignments"]}
        return result

    def submit(self, task, value):
        key = self.keys[task]
        data = self.call("lane_read", path=FILE[task], **key)
        self.call("lane_write", path=FILE[task], expected=data["sha256"], text=value + "\n", **key)
        self.assertTrue(self.call("lane_done", **key)["submitted"])

    def land(self, values):
        for task, value in values.items():
            self.submit(task, value)
        checked = self.call("batch_test")
        for task in values:
            self.assertEqual(checked["lanes"][task]["phase"], "TESTED", checked)
            self.call("feature_commit", task=task, message=f"feat({task.lower()}): implement value")
        return self.call("feature_integrate")

    def lane(self, task):
        return Path(self.call("batch_status")["lanes"][task]["working_dir"])


class WholeFeature(Base):
    def test_three_at_once_then_dependent_task_and_one_final_review(self):
        for t in (A, B, C):
            doc(t)
        doc(D, (A, B, C))
        started = self.begin([A, B, C, D], parallel_tests=True)
        self.assertEqual((started["phase"], started["branch"], started["origin"]), ("ACTIVE", BRANCH, self.origin))
        self.assertEqual(awr.git("symbolic-ref", "--short", "HEAD").strip(), BRANCH)
        self.assertEqual(awr.git("rev-parse", "main").strip(), self.origin)
        self.assertEqual(awr.git("rev-parse", "HEAD^").strip(), self.origin)
        self.assertEqual(awr.git("log", "-1", "--format=%s").strip(), "docs: add signup criteria")
        awr.clean()
        self.assertEqual(self.forms[1][1], [
            f"[AWR 승인] 기능 계획 · {F}", f"Task 4건 · 묶음 2개 · 동시 구현 최대 3건 · 기준 {self.origin[:7]}",
            "브랜치 전환 · Task별 자동 커밋·통합 허용 · 외부 전송·푸시 없음"])
        text = self.forms[1][2]
        for part in ("이 승인 한 번에 포함되는 자동 실행", "통과한 변경의 자동 로컬 커밋", "기능 전체의 최종 승인",
                     "원격 푸시, PR 생성, 병합", f"1) {A} + {B} + {C}", f"2) {D}   (선행: {A}, {B}, {C})",
                     f"== {D} ==", f"EDIT  {FILE[D]}", "python -B proof.py", "docs: add signup criteria"):
            self.assertIn(part, text)

        first = self.wave()
        self.assertEqual(sorted(self.keys), [A, B, C])
        self.assertEqual(first["waiting"][D][0]["kind"], "dependency")
        self.denied("feature_next", "끝나지 않았습니다")
        baseline = awr.head()
        with patch.dict(os.environ, AWR_PROOF_SYNC=str(self.home.parent)):
            self.submit(A, "1")
            self.submit(B, "2")
            self.submit(C, "3")
            checked = self.call("batch_test")
        self.assertEqual(len({(self.home.parent / t).read_text() for t in (A, B, C)}), 3)
        self.assertEqual([checked["lanes"][t]["local"]["tests"] for t in (A, B, C)], [2, 2, 2])
        self.denied("feature_integrate", "자동 커밋")
        self.denied("feature_commit", "승인한 규칙", task=A, message="added stuff")
        made = self.call("feature_commit", task=A, message="feat(aa): implement value\n\nBody line.")
        self.assertEqual((made["files"], made["recovered"]), ([FILE[A]], False))
        self.denied("feature_commit", "새 변경이 없습니다", task=A, message="feat(aa): again")
        for t in (B, C):
            self.call("feature_commit", task=t, message=f"feat({t.lower()}): implement value")
        self.assertEqual(awr.head(), baseline)
        status = self.call("feature_integrate")
        self.assertEqual((status["phase"], status["done"], status["wave"]), ("ACTIVE", [A, B, C], None))
        self.assertEqual(status["tip"], awr.head())
        self.assertEqual([Path(FILE[t]).read_text() for t in (A, B, C, D)], ["1\n", "2\n", "3\n", "0\n"])
        self.assertEqual(status["integrations"][0]["tests"], 5)
        self.assertEqual(awr.git("rev-parse", "main").strip(), self.origin)

        second = self.wave()
        self.assertEqual((sorted(self.keys), second["base_sha"]), ([D], status["tip"]))
        review = self.land({D: "4"})
        self.assertEqual((review["phase"], review["done"]), ("REVIEW", [A, B, C, D]))
        self.assertEqual(self.asked(), ["setup", "feature_start"])  # No form for any task start or commit.

        summary = self.call("feature_summary", offset=0)
        for part in ("docs/awr/AA-01.md", "src/d.py", "+4"):
            self.assertIn(part, summary["diff"])
        self.assertEqual(len(summary["commits"]), 7)  # Criteria, four tasks, two merges of the three-way wave.
        self.assertEqual(len(summary["files"]), 8)
        self.assertEqual(summary["tasks"][A]["state"], "INTEGRATED")
        self.assertEqual([ac for ac, _ in summary["tasks"][A]["criteria"]], ["AC-01", "AC-02"])
        self.assertEqual(summary["tasks"][A]["commits"], [made["sha"]])
        self.assertTrue(any("공식 채택이 아닙니다" in item for item in summary["unresolved"]))
        self.assertEqual(self.call("feature_summary", offset=10)["diff"], summary["diff"][10:])
        self.denied("feature_summary", offset=summary["diff_chars"] + 1)

        self.denied("feature_accept", "취소", answer=False)
        def drift(_):
            Path("stray.txt").write_text("changed while the form was open")
            return True
        self.denied("feature_accept", answer=drift)
        Path("stray.txt").unlink()
        self.assertEqual(self.call("feature_status")["phase"], "REVIEW")
        final = self.call("feature_accept")
        self.assertEqual((final["phase"], final["official"], final["merged"]), ("LOCAL_REVIEWED", False, False))
        self.assertEqual((final["origin"], final["tip"], final["review_id"]),
                         (self.origin, awr.head(), summary["review_id"]))  # No commit made for the approval.
        self.assertEqual(self.forms[-1][1], [
            f"[AWR 승인] 기능 최종 승인 · {F}",
            f"기준 {self.origin[:7]} → 후보 {final['tip'][:7]} · Task 4건 · 커밋 7개 · 변경 파일 8개",
            "로컬 검토 기록 · 공식 채택 아님 · 원격 병합 없음"])
        self.assertIn(f"git diff {self.origin}..{final['tip']}", self.forms[-1][2])
        self.assertEqual(self.asked(), ["setup", "feature_start"] + ["feature_accept"] * 3)
        self.assertEqual(self.call("feature_status"), {"feature": None, "ended": {F: "LOCAL_REVIEWED"}})
        self.assertEqual([row["phase"] for row in self.call("overview")["tasks"]], ["INTEGRATED"] * 4)
        self.denied("feature_next")
        self.assertEqual(awr.git("rev-parse", "main").strip(), self.origin)

    def test_failed_or_empty_check_blocks_the_dependent_wave(self):
        doc(A)
        doc(B)
        doc(C, (A, B))
        self.begin([A, B, C])
        self.wave()
        self.submit(A, "1")
        self.submit(B, "none")
        rows = self.call("batch_test")["lanes"]
        self.assertEqual([rows[t]["phase"] for t in (A, B)], ["TESTED", "LOCAL_FAILED"])
        self.assertEqual((rows[B]["local"]["exit_code"], rows[B]["local"]["tests"]), (0, 0))
        self.call("feature_commit", task=A, message="feat: implement a")
        self.denied("feature_commit", "TESTED", task=B, message="feat: implement b")
        self.denied("feature_integrate")
        self.denied("feature_next", "끝나지 않았습니다")
        self.assertEqual(self.call("feature_status")["waiting"][C][0]["kind"], "dependency")
        assigned = self.call("fix", task=B, ac="AC-01", evidence="no test ran", hypothesis="constant", seconds=0)
        self.keys[B]["lease"] = assigned["lease"]
        self.submit(B, "quiet")
        rows = self.call("batch_test")["lanes"]
        self.assertEqual((rows[B]["phase"], rows[B]["local"]["tests"]), ("TESTED", None))  # Unknown is not zero.
        self.call("feature_commit", task=B, message="fix: implement b")
        self.assertEqual(self.call("feature_integrate")["done"], [A, B])
        self.assertEqual(sorted(a["task"] for a in self.call("feature_next")["assignments"]), [C])
        self.assertEqual(self.asked(), ["setup", "feature_start", "fix"])

    def test_conflict_or_failed_integration_keeps_the_last_verified_result(self):
        for t in (A, B, C):
            doc(t)
        self.begin([A, B, C])
        self.wave()
        for t, value in ((A, "7"), (B, "7"), (C, "1")):
            self.submit(t, value)
        self.call("batch_test")
        for t in (A, B, C):
            self.call("feature_commit", task=t, message=f"feat: implement {t.lower()}")
        base = awr.head()

        def third_conflicts(base_sha, candidates, test, env, feature=False):
            return dict(status="CONFLICT", base_sha=base_sha, candidates=dict(candidates), merged_tree=None,
                        conflicts=[FILE[C]], exit_code=None, elapsed_seconds=None, reason="conflict",
                        conflict_at=C, combined=[A, B])
        with patch.object(integration, "integrate", side_effect=third_conflicts):
            result = self.call("feature_integrate")
        self.assertEqual((result["status"], result["conflict_at"], result["combined"], result["tip"]),
                         ("CONFLICT", C, [A, B], None))
        self.assertIn("마지막으로 검증한 결과 그대로", result["recovery"])
        result = self.call("feature_integrate")
        self.assertEqual((result["status"], result["tip"]), ("TEST_FAILED", None))
        status = self.call("feature_status")
        self.assertEqual((status["phase"], status["done"], status["tip"], awr.head()), ("ACTIVE", [], base, base))
        self.assertEqual(Path(FILE[A]).read_text(), "0\n")
        awr.clean()
        self.denied("feature_next", "끝나지 않았습니다")
        assigned = self.call("fix", task=B, ac="AC-02", evidence="combined check", hypothesis="constant", seconds=0)
        self.keys[B]["lease"] = assigned["lease"]
        self.submit(B, "2")
        self.assertEqual(self.call("batch_test")["check_exit"], {B: 0})
        self.denied("feature_integrate", "자동 커밋")
        self.call("feature_commit", task=B, message="fix: correct b")
        status = self.call("feature_integrate")
        self.assertEqual((status["phase"], status["done"]), ("REVIEW", [A, B, C]))
        self.assertEqual(len(status["commits"][B]), 2)
        self.assertEqual([Path(FILE[t]).read_text() for t in (A, B, C)], ["7\n", "2\n", "1\n"])

    def test_guards_before_and_during_the_plan_approval(self):
        self.call("setup", repo="local", checks=[], test=["python", "-B", "proof.py"])
        origin = awr.head()
        doc(A)
        doc(B)
        spec = self.spec([A, B])
        plan = self.call("feature_plan", **spec)
        self.assertEqual((plan["waves"], plan["blockers"]), ([[A, B]], []))
        for limit in (0, 4, "3", True):
            self.denied("feature_plan", **dict(spec, limit=limit))
        self.denied("feature_plan", "규칙", **dict(spec, baseline_message="add criteria"))
        self.denied("feature_plan", "정규식", **dict(spec, commit_pattern="(unclosed"))
        self.denied("feature_start", "계획이 바뀌었습니다", plan_id="0" * 64, **spec)
        self.denied("feature_start", plan_id=plan["plan_id"], approved=True, **spec)
        self.denied("feature_start", "취소", answer=False, plan_id=plan["plan_id"], **spec)
        def edit(_):
            doc(A, extra="- [READ] proof.py\n")
            return True
        self.denied("feature_start", "바뀌었습니다", answer=edit, plan_id=plan["plan_id"], **spec)
        self.assertFalse(feature.active(manager.project()))
        self.assertEqual((awr.head(), awr.git("symbolic-ref", "--short", "HEAD").strip()), (origin, "main"))
        self.assertEqual(awr.git("branch", "--list", "awr/*"), "")
        Path("notes.txt").write_text("unrelated")
        blocked = self.call("feature_plan", **spec)
        self.assertIn("notes.txt", blocked["blockers"][0])
        self.denied("feature_start", "시작할 수 없습니다", plan_id=blocked["plan_id"], **spec)
        Path("notes.txt").unlink()
        doc(B, ("ZZ-01",))
        self.denied("feature_plan", "목록에 없습니다", **spec)
        doc(A, (B,))
        doc(B, (A,))
        self.denied("feature_plan", "순환", **spec)
        self.denied("batch_start", tasks=[A, B, C], plan_id="0" * 64, parallel_tests=False)  # A pair stays a pair.
        self.assertEqual(self.asked(), ["setup", "feature_start", "feature_start"])

    def test_limits_from_the_plan_and_from_the_project(self):
        self.call("setup", repo="local", checks=[], test=["python", "-B", "proof.py"], feature_limit=2)
        self.assertIn("Feature 동시 구현 상한  2건", self.forms[0][2])
        for t in (A, B, C, D):
            doc(t)
        spec = self.spec([A, B, C, D])
        self.denied("feature_plan", "상한은 2건", **spec)
        two = self.call("feature_plan", **dict(spec, limit=2))
        self.assertEqual(two["waves"], [[A, B], [C, D]])
        self.assertEqual({t: why[0]["kind"] for t, why in two["waiting"].items()}, {C: "capacity", D: "capacity"})
        self.assertEqual(self.call("feature_plan", **dict(spec, limit=1))["waves"], [[A], [B], [C], [D]])
        self.denied("setup", repo="local", checks=[], test=["python", "-B", "proof.py"], feature_limit=3)

    def test_keys_locks_other_tools_and_stopping(self):
        doc(A)
        doc(B)
        self.begin([A, B])
        self.wave()
        root = manager.project()
        with parallel.exclusive(root):
            for op, args in (("feature_next", {}), ("batch_test", {}), ("feature_integrate", {}),
                             ("feature_commit", dict(task=A, message="feat: a"))):
                self.denied(op, "다른 매니저", **args)
        for op, args in (("commit", dict(task=A, kind="candidate", files=[FILE[A]])), ("batch_integrate", {}),
                         ("batch_accept", {}), ("batch_close", {}), ("start", dict(task=A)),
                         ("review", dict(task=A, pr=1)), ("criteria", dict(task=A)),
                         ("batch_baseline", dict(tasks=[A, B], files=["docs/awr/AA-01.md"]))):
            self.denied(op, "Feature", **args)
        self.denied("feature_start", "시작할 수 없습니다", **self.plan_args)
        old = dict(self.keys[A])
        self.keys[A]["lease"] = self.call("batch_reassign", task=A)["lease"]
        self.denied("lane_read", "만료", path=FILE[A], **old)
        self.denied("lane_read", path=FILE[B], task=B, lease=self.keys[A]["lease"])
        self.submit(A, "1")
        self.denied("feature_close", "취소", answer=False)
        closed = self.call("feature_close")
        self.assertEqual((closed["phase"], closed["branch"], closed["origin_ref"]), ("CLOSED", BRANCH, "main"))
        self.assertEqual(self.call("status", task=A)["phase"], "CLOSED")
        self.denied("lane_done", **self.keys[B])
        self.assertEqual(self.call("feature_status")["ended"], {F: "CLOSED"})
        self.assertIn(BRANCH, awr.git("branch", "--list", "awr/*"))
        self.assertEqual(self.forms[-1][1], [
            f"[AWR 승인] 기능 중단 · {F}", f"통합 완료 0건 · 미완료 2건 · 후보 {closed['tip'][:7]}",
            "Feature 종료 및 작업 키 폐기 · 브랜치·작업 폴더·기록 유지 · 삭제 없음"])
        self.assertEqual(self.asked(), ["setup", "feature_start", "batch_reassign", "feature_close", "feature_close"])

    def test_restart_between_the_approval_and_the_first_commit(self):
        doc(A)
        with patch.object(feature.Feature, "prepare", side_effect=ValueError("cut")):
            with self.assertRaises(ValueError):
                self.begin([A])
        self.assertEqual((awr.head(), awr.git("symbolic-ref", "--short", "HEAD").strip()), (self.origin, "main"))
        self.assertEqual(self.call("feature_status")["phase"], "PLANNED")
        result = self.wave()
        self.assertEqual((sorted(self.keys), awr.git("symbolic-ref", "--short", "HEAD").strip()), ([A], BRANCH))
        self.assertEqual(awr.git("rev-parse", "HEAD^").strip(), self.origin)
        self.assertEqual(result["base_sha"], awr.head())
        self.assertEqual(self.asked(), ["setup", "feature_start"])


class AutomaticCommit(Base):
    autocrlf = True

    def test_single_task_commit_is_bound_to_the_checked_files_and_never_repeats(self):
        doc(A)
        self.begin([A])
        self.wave()
        self.submit(A, "1")
        self.assertEqual(self.call("batch_test")["lanes"][A]["phase"], "TESTED")
        lane, base, args = self.lane(A), awr.head(), dict(task=A, message="feat: implement a")

        def git(*command):
            return awr.git("-C", str(lane), *command)

        checked = (lane / FILE[A]).read_bytes()
        self.assertEqual(checked, b"1\r\n")
        (lane / FILE[A]).write_bytes(b"5\r\n")
        self.denied("feature_commit", "검사 이후", **args)
        (lane / FILE[A]).write_bytes(checked)
        (lane / "src/zz.py").write_text("out of scope")
        self.denied("feature_commit", "허용 범위", **args)
        (lane / "src/zz.py").unlink()
        with patch.object(feature, "create", side_effect=ValueError("no space left")):
            self.denied("feature_commit", "no space", **args)
        self.assertEqual((git("rev-parse", "HEAD").strip(), git("status", "--porcelain").strip()),
                         (base, "M " + FILE[A]))  # Nothing staged, nothing committed.

        hook = Path(awr.git("rev-parse", "--path-format=absolute", "--git-common-dir").strip()) / "hooks" / "pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_bytes(b"#!/bin/sh\nexit 1\n")
        os.chmod(hook, 0o755)
        self.denied("feature_commit", "Hook", **args)
        self.assertEqual(git("rev-parse", "HEAD").strip(), base)
        self.assertTrue(git("status", "--porcelain").startswith("M  "))  # Left staged. Not reset, not retried.
        hook.unlink()
        with patch.object(feature.approval, "automate", side_effect=ValueError("ended right after the commit")):
            self.denied("feature_commit", "ended right", **args)
        sha = git("rev-parse", "HEAD").strip()
        self.assertEqual(git("rev-parse", "HEAD^").strip(), base)
        self.assertEqual(self.call("feature_status")["commits"], {})
        again = self.call("feature_commit", **args)
        self.assertEqual((again["sha"], again["recovered"]), (sha, True))
        self.assertEqual(git("rev-list", "--count", f"{base}..HEAD").strip(), "1")
        self.denied("feature_commit", "새 변경이 없습니다", **args)
        self.assertEqual(git("cat-file", "-p", f"{sha}:{FILE[A]}"), "1\n")  # Stored with LF, as Git converts it.

        status = self.call("feature_integrate")
        self.assertEqual((status["phase"], status["tip"], awr.head()), ("REVIEW", sha, sha))
        log = (manager.project() / "audit" / "automation.jsonl").read_text(encoding="utf-8")
        rows = [json.loads(line) for line in log.splitlines()]
        commits = [r for r in rows if r["event"] == "auto_commit"]
        self.assertEqual([(r["key"], r["kind"], r["recovered"]) for r in commits],
                         [("baseline-01", "baseline", False), ("AA-01-01", "candidate", True)])
        self.assertEqual((commits[1]["sha"], commits[1]["previous_head"], commits[1]["files"], commits[1]["tests"]),
                         (sha, base, [FILE[A]], 2))
        self.assertEqual(len(commits[1]["tested_hash"]), 64)
        self.assertNotIn(self.keys[A]["lease"], log)
        self.assertFalse((manager.project() / "audit" / "approvals.jsonl").exists())
        self.assertEqual([r["status"] for r in rows if r["event"] == "integrate"], ["PASS"])
        self.assertEqual(self.asked(), ["setup", "feature_start"])


class RemoteFeature(Base):
    def test_added_task_voids_the_review_and_official_acceptance_needs_ci_and_pass(self):
        doc(A)
        doc(B)
        self.begin([A, B], local=False)
        self.wave()
        self.assertEqual(self.land({A: "1", B: "2"})["phase"], "REVIEW")
        self.denied("feature_accept", "독립 평가 PASS")
        self.denied("feature_review", "취소", answer=False, pr=7)
        self.mock_evaluate.assert_not_called()
        verdict = self.call("feature_review", pr=7)
        self.assertEqual((verdict["verdict"], verdict["tip"]), ("PASS", awr.head()))
        payload = self.mock_evaluate.call_args.args[1]
        self.assertEqual(payload["ids"], [f"{t}/{ac}" for t in (A, B) for ac in ("AC-01", "AC-02")])
        self.assertIn(FILE[B], payload["diff"])
        self.assertEqual(payload["base_sha"], self.origin)
        self.denied("feature_review", "호출 기록", pr=7)
        self.assertEqual(self.forms[-1][1], [
            f"[AWR 승인] 독립 평가 · {F}", f"후보 {verdict['tip'][:7]} · PR #7 · 기준 2건, 전체 diff, 검사·CI 결과",
            "Codex 외부 전송 · 채택은 별도 승인"])

        doc(E)
        extra = dict(tasks=[E], files=["docs/awr/EE-01.md"], baseline_message="docs: add ee criteria")
        self.denied("feature_amend", "취소", answer=False, **extra)
        amended = self.call("feature_amend", **extra)
        self.assertEqual((amended["phase"], amended["review"], amended["done"]), ("ACTIVE", None, [A, B]))
        self.assertEqual(self.forms[-1][1], [
            f"[AWR 승인] 계획 변경 · {F}", f"Task 1건 추가 ({E}) · 남은 묶음 1개 · 후보 {verdict['tip'][:7]}",
            "추가 Task의 자동 커밋·통합 허용 · 이전 평가 무효 · 외부 전송 없음"])
        self.wave()
        self.assertEqual(self.land({E: "5"})["phase"], "REVIEW")
        self.denied("feature_accept", "독립 평가 PASS")
        self.call("feature_review", pr=8)
        self.mock_verify.side_effect = lambda p, pr, sha: dict(self.verify(p, pr, sha), checks=[])
        self.denied("feature_accept", "CI")
        self.mock_verify.side_effect = self.verify
        final = self.call("feature_accept")
        self.assertEqual((final["phase"], final["official"], final["merged"]), ("ACCEPTED", True, False))
        self.assertEqual((final["final_ci"]["pr"], final["tip"], len(final["plans"])), (8, awr.head(), 2))
        self.assertEqual(self.forms[-1][1][2], "최신 CI 재확인 후 채택 기록 · 원격 병합 없음")
        self.assertEqual(self.asked(), ["setup", "feature_start", "feature_review", "feature_review", "feature_amend",
                                        "feature_amend", "feature_review", "feature_accept", "feature_accept"])
        self.assertEqual(awr.git("rev-parse", "main").strip(), self.origin)


if __name__ == "__main__":
    unittest.main()
