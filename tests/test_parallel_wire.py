"""Real MCP channel, two disposable Git worktrees, no remote or model calls."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

if __package__:
    from . import test_conversation
else:
    import test_conversation


class ParallelWire(unittest.TestCase):
    client = test_conversation.Conversation.client

    def test_plan_cancel_start_two_lanes_reconnect_and_close(self):
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
                   GIT_AUTHOR_NAME="Offline", GIT_COMMITTER_NAME="Offline",
                   GIT_AUTHOR_EMAIL="test@example.invalid", GIT_COMMITTER_EMAIL="test@example.invalid")
        with tempfile.TemporaryDirectory(prefix="awr-pair-") as temp:
            repo = Path(temp) / "controller repo"
            docs = repo / "docs/awr"
            docs.mkdir(parents=True)

            def git(*args):
                return subprocess.check_output(["git", *args], env=env, cwd=repo, stderr=subprocess.PIPE)

            paths = {"AA-01": "src/left.py", "BB-01": "src/right.py"}
            for task, path in paths.items():
                (docs / (task + ".md")).write_text(
                    f"# {task}\n- [AC-01] value is positive\n- [AC-02] value is int\n"
                    f"- [EDIT] {path}\n- [DEPENDS] NONE\n", encoding="utf-8")
            (repo / "proof.py").write_text(
                "import os\nfrom pathlib import Path\n"
                "task = os.environ['AWR_TASK_ID']\n"
                "expected = {'AA-01': ['left'], 'BB-01': ['right'], 'INTEGRATION': ['left', 'right']}\n"
                "assert sorted(p.stem for p in Path('src').glob('*.py')) == expected[task]\n"
                "assert os.environ['AWR_TEST_PHASE'] == ('integration' if task == 'INTEGRATION' else 'feature')\n"
                "assert os.environ['AWR_TEST_NAMESPACE'].endswith(task.lower().replace('-', '_'))\n"
                "print('offline only')\n", encoding="utf-8")
            git("init", "-q", "--template=")
            git("add", ".")
            git("commit", "-qm", "public contracts")
            head = git("rev-parse", "HEAD")
            initial_trees = git("worktree", "list", "--porcelain")
            with self.client(repo, env) as call:
                call("awr_setup", {"repo": "local", "checks": [],
                                   "test": ["python", "-B", "proof.py"]}, decision=True)
                plan = json.loads(call("awr_batch_plan", {"tasks": list(paths)}))
                self.assertTrue(plan["can_parallel"])
                self.assertEqual(plan["waves"], [list(paths)])
                params = dict(tasks=list(paths), plan_id=plan["plan_id"], parallel_tests=False)
                call("awr_batch_start", dict(params, approved=True), fail=True)
                call("awr_batch_start", params, decision=False, fail=True)
                self.assertEqual(git("worktree", "list", "--porcelain"), initial_trees)
                started = json.loads(call("awr_batch_start", params, decision=True))
                lanes = {a["task"]: dict(task=a["task"], lease=a["lease"])
                         for a in started["assignments"]}
                self.assertEqual(set(lanes), set(paths))
                self.assertNotEqual(lanes["AA-01"]["lease"], lanes["BB-01"]["lease"])
                self.assertEqual(git("worktree", "list", "--porcelain").count(b"worktree "), 3)
                # Knowing another lane's ID cannot repurpose one's own write permission.
                call("awr_lane_write", dict(lanes["AA-01"], task="BB-01", path=paths["BB-01"],
                                            text="bad", expected="NEW"), fail=True)
                for i, (task, path) in enumerate(paths.items(), 1):
                    args = dict(lanes[task], path=path)
                    self.assertEqual(json.loads(call("awr_lane_read", args))["sha256"], "NEW")
                    content = f"value = {i}\n"
                    call("awr_lane_write", dict(args, expected="NEW", text=content))
                    self.assertEqual(json.loads(call("awr_lane_read", args))["text"], content)
                    call("awr_lane_done", lanes[task])
                    call("awr_lane_done", lanes[task], fail=True)
                    self.assertFalse((repo / path).exists())

            with self.client(repo, env) as call:
                status = json.loads(call("awr_batch_status", {}))
                for task, path in paths.items():
                    lane = status["lanes"][task]
                    self.assertEqual(lane["phase"], "READY")
                    self.assertTrue(lane["submitted"])
                    self.assertEqual(lane["changes"], [path])
                    self.assertNotIn(lanes[task]["lease"], json.dumps(status))
                call("awr_batch_close", {}, decision=False, fail=True)
                self.assertEqual(json.loads(call("awr_batch_status", {}))["batch"], status["batch"])
                tested = json.loads(call("awr_batch_test", {}))
                self.assertEqual(tested["check_exit"], {t: 0 for t in paths})
                for task in paths:
                    self.assertEqual(tested["lanes"][task]["phase"], "TESTED")
                call("awr_batch_test", {}, fail=True)
                call("awr_batch_integrate", {}, fail=True)

            with self.client(repo, env) as call:
                candidates = {}
                for task, path in paths.items():
                    params = dict(task=task, kind="candidate", files=[path])
                    candidates[task] = json.loads(call("awr_commit", params, decision=True))["sha"]
                preview = json.loads(call("awr_batch_integrate", {}, decision=True))
                self.assertEqual(preview["status"], "LOCAL_PASSED", preview)
                self.assertEqual(preview["candidates"], candidates)
                self.assertEqual(preview["exit_code"], 0)
                call("awr_batch_accept", {}, fail=True)
                closed = json.loads(call("awr_batch_close", {}, decision=True))
                self.assertFalse(closed["accepted"])
                self.assertFalse(closed["merged"])
                call("awr_lane_done", lanes["AA-01"], fail=True)
            # Approvals asked from inside a lane are still recorded in the controller repository.
            central = repo / ".git/awr-claude/audit/approvals.jsonl"
            self.assertEqual([p for p in (repo / ".git").rglob("approvals.jsonl")], [central])
            self.assertFalse(list(repo.parent.glob(".awr-*/*/.git/awr-claude")))
            text = central.read_text(encoding="utf-8")
            for lane in lanes.values():
                self.assertNotIn(lane["lease"], text)
            log = [json.loads(line) for line in text.splitlines()]
            asked = [r for r in log if r["event"] == "request"]
            answers = {r["request_id"]: r for r in log if r["event"] == "response"}
            self.assertEqual([r["operation"] for r in asked],
                             ["setup", "batch_start", "batch_start", "batch_close", "commit_candidate",
                              "commit_candidate", "batch_integrate", "batch_close"])
            self.assertEqual([answers[r["request_id"]]["approved"] for r in asked],
                             [True, False, True, False, True, True, True, True])
            self.assertEqual([r["batch_id"] for r in asked], [None] * 3 + [status["batch"]] * 5)
            commits = asked[4:6]
            self.assertEqual([r["task_id"] for r in commits], list(paths))
            self.assertEqual([r["target"]["files"] for r in commits], [[p] for p in paths.values()])
            for row, task in zip(commits, paths):
                self.assertEqual(Path(row["workdir"]).name, task)
                self.assertEqual(Path(row["workdir"]).parent.name, ".awr-" + status["batch"])
            self.assertEqual(Path(asked[0]["workdir"]).resolve(), repo.resolve())
            batch, short = status["batch"], {t: sha[:7] for t, sha in candidates.items()}
            close = [f"[AWR 승인] 병렬 종료 · {batch}", "AA-01 + BB-01 · 배정 종료 및 작업 키 폐기 · 로컬 채택 없음",
                     "브랜치·작업 폴더·실행 기록 유지 · 삭제 없음"]
            begin = ["[AWR 승인] 병렬 시작 · AA-01 + BB-01", f"기준 {head.decode()[:7]} · 독립 브랜치와 작업 폴더 2개 생성",
                     "격리된 병렬 구현 허용 · 기능 검사 순차 실행"]
            self.assertEqual(self.heads, [
                ["[AWR 승인] 프로젝트 초기 설정 · controller repo", "Local · CI 없음 · python -B proof.py",
                 "설정 등록만 수행 · 검사 실행 없음"], begin, begin, close,
                ["[AWR 승인] 후보 커밋 · AA-01", "src/left.py · 변경 파일 1개", "로컬 커밋 생성 · 원격 푸시 없음"],
                ["[AWR 승인] 후보 커밋 · BB-01", "src/right.py · 변경 파일 1개", "로컬 커밋 생성 · 원격 푸시 없음"],
                ["[AWR 승인] 통합 검증 · AA-01 + BB-01",
                 f"후보 AA-01 {short['AA-01']} + BB-01 {short['BB-01']} · 임시 저장소에서 결합",
                 "통합 검사 실행 · 원본 브랜치 병합 없음"], close])
            self.assertEqual(git("rev-parse", "HEAD"), head)
            self.assertEqual(git("status", "--porcelain"), b"")
