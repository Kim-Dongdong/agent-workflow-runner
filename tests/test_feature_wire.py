"""Real MCP channel for one Feature: one plan form, three lanes, automatic commits, one final form."""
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


class FeatureWire(unittest.TestCase):
    client = test_conversation.Conversation.client

    def test_one_plan_form_no_commit_forms_and_one_final_form(self):
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
                   GIT_AUTHOR_NAME="Offline", GIT_COMMITTER_NAME="Offline",
                   GIT_AUTHOR_EMAIL="test@example.invalid", GIT_COMMITTER_EMAIL="test@example.invalid")
        with tempfile.TemporaryDirectory(prefix="awr-feature-wire-") as temp:
            repo = Path(temp) / "controller repo"
            (repo / "src").mkdir(parents=True)

            def git(*args):
                return subprocess.check_output(["git", *args], env=env, cwd=repo, stderr=subprocess.PIPE).decode().strip()

            paths = {"AA-01": "src/one.py", "BB-01": "src/two.py", "CC-01": "src/three.py"}
            (repo / "proof.py").write_text(
                "import os\nfrom pathlib import Path\n"
                "task = os.environ['AWR_TASK_ID']\n"
                "want = {'AA-01': ['one'], 'BB-01': ['two'], 'CC-01': ['three'],\n"
                "        'INTEGRATION': ['one', 'three', 'two']}[task]\n"
                "assert sorted(p.stem for p in Path('src').glob('*.py')) == want\n"
                "print('Ran %d tests in 0.01s' % len(want))\n", encoding="utf-8")
            git("init", "-q", "--template=", "-b", "main")
            git("add", ".")
            git("commit", "-qm", "foundation")
            origin = git("rev-parse", "HEAD")
            docs = repo / "docs/awr"
            docs.mkdir(parents=True)
            for task, path in paths.items():
                (docs / (task + ".md")).write_text(
                    f"# {task}\n- [AC-01] value is positive\n- [AC-02] value is int\n"
                    f"- [EDIT] {path}\n- [DEPENDS] NONE\n", encoding="utf-8")
            spec = dict(feature="CART-01", goal="장바구니 합계", tasks=list(paths),
                        files=[f"docs/awr/{t}.md" for t in paths], commit_pattern="conventional",
                        commit_source="CONTRIBUTING.md 없음 · Conventional Commits 제안",
                        baseline_message="docs: add cart criteria", limit=3, parallel_tests=False)

            with self.client(repo, env) as call:
                call("awr_setup", {"repo": "local", "checks": [], "test": ["python", "-B", "proof.py"]}, decision=True)
                plan = json.loads(call("awr_feature_plan", spec))
                self.assertEqual((plan["waves"], plan["blockers"]), ([list(paths)], []))
                params = dict(spec, plan_id=plan["plan_id"])
                call("awr_feature_start", dict(params, approved=True), fail=True)
                call("awr_feature_start", params, decision=False, fail=True)
                self.assertEqual((git("rev-parse", "HEAD"), git("symbolic-ref", "--short", "HEAD")), (origin, "main"))
                started = json.loads(call("awr_feature_start", params, decision=True))
                self.assertEqual(started["phase"], "ACTIVE")
                wave = json.loads(call("awr_feature_next", {}))
                lanes = {a["task"]: dict(task=a["task"], lease=a["lease"]) for a in wave["assignments"]}
                self.assertEqual(set(lanes), set(paths))
                call("awr_feature_next", {}, fail=True)
                for i, (task, path) in enumerate(paths.items(), 1):
                    args = dict(lanes[task], path=path)
                    self.assertEqual(json.loads(call("awr_lane_read", args))["sha256"], "NEW")
                    call("awr_lane_write", dict(args, expected="NEW", text=f"value = {i}\n"))
                    call("awr_lane_done", lanes[task])

            # A new server process continues from the stored plan and its recorded approval.
            with self.client(repo, env) as call:
                # Without the recorded approval of this plan, or with other settings, nothing automatic runs.
                state = repo / ".git/awr-claude"
                log, kept = state / "audit/approvals.jsonl", state / "audit/kept.jsonl"
                log.rename(kept)
                self.assertIn("감사 로그", call("awr_feature_integrate", {}, fail=True))
                kept.rename(log)
                profile = (state / "project.json").read_bytes()
                (state / "project.json").write_bytes(profile.replace(b"proof.py", b"other.py"))
                self.assertIn("프로젝트 설정이 바뀌었습니다", call("awr_feature_integrate", {}, fail=True))
                (state / "project.json").write_bytes(profile)
                plan = state / "features/CART-01/plan-00001.json"
                stored = plan.read_bytes()
                plan.write_bytes(stored.replace(b'"limit": 3', b'"limit": 2'))
                self.assertNotEqual(plan.read_bytes(), stored)
                self.assertIn("계획 기록이 바뀌었습니다", call("awr_feature_integrate", {}, fail=True))
                plan.write_bytes(stored)
                tested = json.loads(call("awr_batch_test", {}))
                self.assertEqual(tested["check_exit"], {t: 0 for t in paths})
                commits = {}
                for task, path in paths.items():
                    call("awr_commit", dict(task=task, kind="candidate", files=[path]), fail=True)
                    # No decision is passed: the reply must come without any form in between.
                    made = json.loads(call("awr_feature_commit", {
                        "task": task, "message": f"feat(cart): add {Path(path).stem}"}))
                    commits[task] = made["sha"]
                    self.assertEqual((made["files"], made["recovered"]), ([path], False))
                status = json.loads(call("awr_feature_integrate", {}))
                self.assertEqual((status["phase"], status["done"]), ("REVIEW", list(paths)))
                self.assertEqual(status["approvals"], {
                    # Counted from the approved plan on. The cancelled try before it is in the log, not here.
                    "plan": {"asked": 1, "approved": 1}, "external": {"asked": 0, "approved": 0},
                    "final": {"asked": 0, "approved": 0}, "task_commit": {"asked": 0, "approved": 0},
                    "intervention": {"asked": 0, "approved": 0}, "auto_commits": 3, "commit_conflicts": [], "recorded": True})
                self.assertEqual(list(status["activity"]["lanes"]), list(paths))
                self.assertEqual({row["calls"] for row in status["activity"]["lanes"].values()}, {3})
                self.assertIsInstance(status["activity"]["common_seconds"], float)

            with self.client(repo, env) as call:
                summary = json.loads(call("awr_feature_summary", {"offset": 0}))
                self.assertEqual({t: row["commits"] for t, row in summary["tasks"].items()},
                                 {t: [sha] for t, sha in commits.items()})
                self.assertIn("+value = 3", summary["diff"])
                call("awr_feature_accept", {}, decision=False, fail=True)
                final = json.loads(call("awr_feature_accept", {}, decision=True))
                self.assertEqual((final["phase"], final["official"], final["review_id"]),
                                 ("LOCAL_REVIEWED", False, summary["review_id"]))
                self.assertEqual(json.loads(call("awr_feature_status", {})),
                                 {"feature": None, "ended": {"CART-01": "LOCAL_REVIEWED"}})

            tip = git("rev-parse", "HEAD")
            self.assertEqual((final["tip"], git("symbolic-ref", "--short", "HEAD"), git("rev-parse", "main")),
                             (tip, "awr/feature/CART-01", origin))
            self.assertEqual(git("status", "--porcelain"), "")
            self.assertEqual(sorted(git("log", "--format=%s", "--no-merges", f"{origin}..HEAD").splitlines()), [
                "docs: add cart criteria", "feat(cart): add one", "feat(cart): add three", "feat(cart): add two"])
            audit = repo / ".git/awr-claude/audit"
            log = [json.loads(line) for line in (audit / "approvals.jsonl").read_text(encoding="utf-8").splitlines()]
            asked = [r for r in log if r["event"] == "request"]
            answers = {r["request_id"]: r for r in log if r["event"] == "response"}
            # One plan, one final review, and their two cancelled tries. Nothing for a task start or commit.
            self.assertEqual([r["operation"] for r in asked],
                             ["setup", "feature_start", "feature_start", "feature_accept", "feature_accept"])
            self.assertEqual([answers[r["request_id"]]["approved"] for r in asked], [True, False, True, False, True])
            text = (audit / "automation.jsonl").read_text(encoding="utf-8")
            done = [json.loads(line) for line in text.splitlines()]
            automatic = [r for r in done if r["event"] == "auto_commit"]
            self.assertEqual([(r["kind"], r["task"]) for r in automatic],
                             [("baseline", "AA-01")] + [("candidate", t) for t in paths])
            self.assertEqual({r["plan_approval"] for r in automatic}, {asked[2]["request_id"]})
            self.assertEqual([r["sha"] for r in automatic[1:]], list(commits.values()))
            self.assertEqual([r["status"] for r in done if r["event"] == "integrate"], ["PASS"])
            self.assertEqual(final["approval"], asked[4]["request_id"])
            for lane in lanes.values():
                self.assertNotIn(lane["lease"], text + json.dumps(log))
            self.assertNotIn("value = ", text)
            self.assertEqual(self.heads, [
                ["[AWR 승인] 프로젝트 초기 설정 · controller repo", "Local · CI 없음 · python -B proof.py",
                 "설정 등록만 수행 · 검사 실행 없음"]] + [
                ["[AWR 승인] 기능 계획 · CART-01", f"Task 3건 · 묶음 1개 · 동시 구현 최대 3건 · 기준 {origin[:7]}",
                 "브랜치 전환 · Task별 자동 커밋·통합 허용 · 외부 전송·푸시 없음"]] * 2 + [
                ["[AWR 승인] 기능 최종 승인 · CART-01",
                 f"기준 {origin[:7]} → 후보 {tip[:7]} · Task 3건 · 커밋 6개 · 변경 파일 6개",
                 "로컬 검토 기록 · 공식 채택 아님 · 원격 병합 없음"]] * 2)


class ChangedAfterApprovalWire(unittest.TestCase):
    client = test_conversation.Conversation.client

    def test_new_server_does_not_commit_a_file_changed_after_the_plan_approval(self):
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
                   GIT_AUTHOR_NAME="Offline", GIT_COMMITTER_NAME="Offline",
                   GIT_AUTHOR_EMAIL="test@example.invalid", GIT_COMMITTER_EMAIL="test@example.invalid")
        with tempfile.TemporaryDirectory(prefix="awr-feature-wire-") as temp:
            repo = Path(temp) / "repo"
            (repo / "src").mkdir(parents=True)

            def git(*args):
                return subprocess.check_output(["git", *args], env=env, cwd=repo, stderr=subprocess.PIPE).decode().strip()

            (repo / "proof.py").write_text("print('Ran 1 test in 0.01s')\n", encoding="utf-8")
            git("init", "-q", "-b", "main")
            git("add", ".")
            git("commit", "-qm", "foundation")
            origin = git("rev-parse", "HEAD")
            (repo / "docs/awr").mkdir(parents=True)
            (repo / "tests").mkdir()
            (repo / "docs/awr/AA-01.md").write_text(
                "# AA-01\n- [AC-01] value is positive\n- [AC-02] value is int\n- [EDIT] src/one.py\n"
                "- [LOCK] tests/test_one.py\n- [DEPENDS] NONE\n", encoding="utf-8")
            (repo / "tests/test_one.py").write_text("import unittest\n", encoding="utf-8")
            files = ["docs/awr/AA-01.md", "tests/test_one.py"]
            spec = dict(feature="CART-02", goal="합계", tasks=["AA-01"], files=files, commit_pattern="conventional",
                        commit_source="제안", baseline_message="docs: add criteria", limit=3, parallel_tests=False)
            hook = repo / ".git/hooks/pre-commit"
            hook.parent.mkdir(exist_ok=True)
            hook.write_bytes(b"#!/bin/sh\nexit 1\n")
            os.chmod(hook, 0o755)

            with self.client(repo, env) as call:
                call("awr_setup", {"repo": "local", "checks": [], "test": ["python", "-B", "proof.py"]}, decision=True)
                plan = json.loads(call("awr_feature_plan", spec))
                self.assertIn("Hook", call("awr_feature_start", dict(spec, plan_id=plan["plan_id"]),
                                           decision=True, fail=True))
                self.assertEqual(json.loads(call("awr_feature_status", {}))["phase"], "PLANNED")

            hook.unlink()
            with (repo / "tests/test_one.py").open("a", encoding="utf-8", newline="\n") as stream:
                stream.write("# added after the approval\n")
            git("add", "--", "tests/test_one.py")

            with self.client(repo, env) as call:  # A new server process, with only the earlier plan approval.
                refused = call("awr_feature_next", {}, fail=True)
                self.assertIn("계획 승인 뒤 기준 파일이 바뀌었습니다", refused)
                self.assertIn("tests/test_one.py", refused)
                status = json.loads(call("awr_feature_status", {}))
                self.assertEqual((status["phase"], status["tip"], git("rev-parse", "HEAD")), ("PLANNED", None, origin))
                self.assertFalse((repo / ".git/awr-claude/batches").exists())
                again = dict(tasks=["AA-01"], files=files, baseline_message="docs: add criteria")
                call("awr_feature_amend", again, decision=False, fail=True)
                self.assertEqual(git("rev-parse", "HEAD"), origin)
                approved = json.loads(call("awr_feature_amend", again, decision=True))
                self.assertEqual(approved["phase"], "ACTIVE")
                self.assertEqual(approved["approvals"]["plan"], {"asked": 3, "approved": 2})
                self.assertEqual(len(json.loads(call("awr_feature_next", {}))["assignments"]), 1)

            self.assertIn("added after the approval", git("show", "HEAD:tests/test_one.py"))
            self.assertEqual(git("rev-list", "--count", f"{origin}..HEAD"), "1")
            audit = repo / ".git/awr-claude/audit"
            asked = [json.loads(line) for line in (audit / "approvals.jsonl").read_text(encoding="utf-8").splitlines()]
            requests = [r for r in asked if r["event"] == "request"]
            self.assertEqual([r["operation"] for r in requests],
                             ["setup", "feature_start", "feature_amend", "feature_amend"])
            done = [json.loads(line) for line in (audit / "automation.jsonl").read_text(encoding="utf-8").splitlines()]
            commits = [r for r in done if r["event"] == "auto_commit"]
            self.assertEqual([(r["key"], r["plan_revision"], r["plan_approval"]) for r in commits],
                             [("baseline-02", 2, requests[3]["request_id"])])
            self.assertEqual(self.heads[-1][0], "[AWR 승인] 계획 재승인 · CART-02")


class MovedBaseWire(unittest.TestCase):
    client = test_conversation.Conversation.client

    def test_new_server_refuses_a_criteria_commit_on_another_parent(self):
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
                   GIT_AUTHOR_NAME="Offline", GIT_COMMITTER_NAME="Offline",
                   GIT_AUTHOR_EMAIL="test@example.invalid", GIT_COMMITTER_EMAIL="test@example.invalid")
        with tempfile.TemporaryDirectory(prefix="awr-feature-wire-") as temp:
            repo = Path(temp) / "repo"
            (repo / "src").mkdir(parents=True)

            def git(*args):
                return subprocess.check_output(["git", *args], env=env, cwd=repo, stderr=subprocess.PIPE).decode().strip()

            (repo / "proof.py").write_text("print('Ran 1 test in 0.01s')\n", encoding="utf-8")
            git("init", "-q", "-b", "main")
            git("add", ".")
            git("commit", "-qm", "foundation")
            origin = git("rev-parse", "HEAD")
            (repo / "docs/awr").mkdir(parents=True)
            (repo / "tests").mkdir()
            (repo / "docs/awr/AA-01.md").write_text(
                "# AA-01\n- [AC-01] value is positive\n- [AC-02] value is int\n- [EDIT] src/one.py\n"
                "- [LOCK] tests/test_one.py\n- [DEPENDS] NONE\n", encoding="utf-8")
            (repo / "tests/test_one.py").write_text("import unittest\n", encoding="utf-8")
            files = ["docs/awr/AA-01.md", "tests/test_one.py"]
            spec = dict(feature="SIGN-01", goal="가입", tasks=["AA-01"], files=files, commit_pattern="conventional",
                        commit_source="제안", baseline_message="docs: add criteria", limit=3, parallel_tests=False)
            # The first branch switch is cut by a hook that fails once and leaves a marker.
            marker = repo / ".git/switch-was-cut"
            hook = repo / ".git/hooks/post-checkout"
            hook.parent.mkdir(exist_ok=True)
            where = str(marker).replace("\\", "/")  # Absolute: the hook also runs in task worktrees later.
            hook.write_bytes(f'#!/bin/sh\nif [ ! -f "{where}" ]; then : > "{where}"; exit 1; fi\n'.encode())
            os.chmod(hook, 0o755)

            with self.client(repo, env) as call:
                call("awr_setup", {"repo": "local", "checks": [], "test": ["python", "-B", "proof.py"]}, decision=True)
                plan = json.loads(call("awr_feature_plan", spec))
                call("awr_feature_start", dict(spec, plan_id=plan["plan_id"]), decision=True, fail=True)
                status = json.loads(call("awr_feature_status", {}))
                self.assertEqual((status["phase"], status["tip"]), ("PLANNED", None))
            self.assertTrue(marker.exists())  # Cut where intended: switched, nothing committed.
            self.assertEqual((git("branch", "--show-current"), git("rev-parse", "HEAD")),
                             ("awr/feature/SIGN-01", origin))
            self.assertEqual(sorted(git("status", "--porcelain").split()), sorted(["??", "docs/", "??", "tests/"]))

            (repo / "notes.md").write_bytes(b"unrelated note\n")
            git("add", "notes.md")
            git("commit", "--only", "-qm", "docs: unrelated note", "--", "notes.md")
            intervening = git("rev-parse", "HEAD")
            self.assertEqual(git("rev-parse", "HEAD^"), origin)

            with self.client(repo, env) as call:  # A second server process. One plan approval exists.
                refused = call("awr_feature_next", {}, fail=True)
                for part in ("승인한 기준 " + origin[:7], "현재 HEAD " + intervening[:7], "선택지"):
                    self.assertIn(part, refused)
                status = json.loads(call("awr_feature_status", {}))
                self.assertEqual((status["phase"], status["tip"], status["commits"]), ("PLANNED", None, {}))
                self.assertEqual(git("rev-parse", "HEAD"), intervening)
                self.assertEqual(git("rev-list", "--count", f"{origin}..HEAD"), "1")  # Only the developer's commit.
                self.assertFalse((repo / ".git/awr-claude/batches").exists())
                self.assertEqual(git("worktree", "list").count("\n"), 0)
                self.assertFalse((repo / ".git/awr-claude/audit/automation.jsonl").exists())

                # The developer moves the stray commit away. The stored approval then applies again.
                git("branch", "kept-notes", intervening)
                git("reset", "-q", "--hard", origin)
                wave = json.loads(call("awr_feature_next", {}))
                self.assertEqual(len(wave["assignments"]), 1)
                self.assertEqual(json.loads(call("awr_feature_status", {}))["phase"], "ACTIVE")

            self.assertEqual((git("rev-parse", "HEAD^"), git("rev-parse", "main")), (origin, origin))
            self.assertEqual(git("rev-list", "--count", f"{origin}..HEAD"), "1")
            audit = repo / ".git/awr-claude/audit"
            asked = [json.loads(line) for line in (audit / "approvals.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual([r["operation"] for r in asked if r["event"] == "request"], ["setup", "feature_start"])
            done = [json.loads(line) for line in (audit / "automation.jsonl").read_text(encoding="utf-8").splitlines()]
            self.assertEqual([(r["key"], r["previous_head"]) for r in done if r["event"] == "auto_commit"],
                             [("baseline-01", origin)])


if __name__ == "__main__":
    unittest.main()
