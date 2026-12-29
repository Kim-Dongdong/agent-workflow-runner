"""Real MCP channel: the review shown at the end of a Feature, and the same review from a new server process."""
import hashlib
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

PATHS = {"AA-01": "src/one.py", "BB-01": "src/two.py", "CC-01": "src/three.py", "DD-01": "src/four.py"}
DIFF = ("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--color=never")


class ReviewWire(unittest.TestCase):
    client = test_conversation.Conversation.client

    def test_review_at_the_end_and_again_after_a_restart_and_another_feature(self):
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
                   GIT_AUTHOR_NAME="Offline", GIT_COMMITTER_NAME="Offline",
                   GIT_AUTHOR_EMAIL="test@example.invalid", GIT_COMMITTER_EMAIL="test@example.invalid")
        with tempfile.TemporaryDirectory(prefix="awr-review-wire-") as temp:
            repo = Path(temp) / "controller repo"
            (repo / "src").mkdir(parents=True)
            (repo / "tests").mkdir()

            def git(*args):
                return subprocess.check_output(["git", "--no-optional-locks", *args], env=env, cwd=repo,
                                               stderr=subprocess.PIPE).decode()

            def frozen():
                state = repo / ".git"
                kept = {p.relative_to(state).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                        for p in sorted((state / "awr-claude").rglob("*")) if p.is_file()}
                return (hashlib.sha256((state / "index").read_bytes()).hexdigest(), kept, git("rev-parse", "HEAD"),
                        git("symbolic-ref", "HEAD"), git("for-each-ref"), git("status", "--porcelain=v1"),
                        git("worktree", "list"), len(self.__dict__.get("heads", [])))

            (repo / "proof.py").write_text(
                "from pathlib import Path\n"
                "print('Ran %d tests in 0.01s' % (2 * len(list(Path('src').glob('*.py')))))\n", encoding="utf-8")
            git("init", "-q", "--template=", "-b", "main")
            git("add", ".")
            git("commit", "-qm", "foundation")
            origin = git("rev-parse", "HEAD").strip()
            docs = repo / "docs/awr"
            docs.mkdir(parents=True)
            tests = {}
            for task, path in PATHS.items():
                needs = "".join(f"- [DEPENDS] {t}\n" for t in list(PATHS)[:3]) if task == "DD-01" else "- [DEPENDS] NONE\n"
                tests[task] = f"tests/test_{Path(path).stem}.py"
                (docs / (task + ".md")).write_text(
                    f"# {task}\n- [AC-01] value is positive\n- [AC-02] value is int\n"
                    f"- [EDIT] {path}\n- [LOCK] {tests[task]}\n{needs}", encoding="utf-8")
                (repo / tests[task]).write_text("import unittest\n", encoding="utf-8")
            spec = dict(feature="CART-01", goal="장바구니 합계", tasks=list(PATHS),
                        files=[f"docs/awr/{t}.md" for t in PATHS] + sorted(tests.values()),
                        commit_pattern="conventional", commit_source="규칙 문서 없음 · 제안",
                        baseline_message="docs: add cart criteria", limit=3, parallel_tests=False)

            def build(tasks):
                """One wave, in two server processes: every step continues from what is stored."""
                with self.client(repo, env) as call:
                    wave = json.loads(call("awr_feature_next", {}))
                    self.assertEqual([a["task"] for a in wave["assignments"]], tasks)
                    for a in wave["assignments"]:
                        lane = dict(task=a["task"], lease=a["lease"])
                        call("awr_lane_write", dict(lane, path=PATHS[a["task"]], expected="NEW",
                                                    text=f"value = {len(PATHS[a['task']])}\n"))
                        call("awr_lane_done", lane)
                with self.client(repo, env) as call:
                    call("awr_batch_test", {})
                    for task in tasks:
                        call("awr_feature_commit", {"task": task, "message": f"feat(cart): add {Path(PATHS[task]).stem}"})
                    return json.loads(call("awr_feature_integrate", {}))

            def look(call, name, args):
                """No decision is passed, so a form would break the call. Nothing may differ afterwards."""
                before = frozen()
                result = json.loads(call(name, args))
                self.assertEqual(frozen(), before, name)
                return result

            with self.client(repo, env) as call:
                call("awr_setup", {"repo": "local", "checks": [], "test": ["python", "-B", "proof.py"]}, decision=True)
                plan = json.loads(call("awr_feature_plan", spec))
                self.assertEqual((plan["waves"], plan["blockers"]), ([list(PATHS)[:3], ["DD-01"]], []))
                # Before the change, an ended Feature could not be looked at. The same calls are made below.
                call("awr_feature_start", dict(spec, plan_id=plan["plan_id"]), decision=True)
            self.assertEqual(build(list(PATHS)[:3])["phase"], "ACTIVE")
            self.assertEqual(build(["DD-01"])["phase"], "REVIEW")

            with self.client(repo, env) as call:
                # The review at the end: asked for by nobody's approval, and nothing is approved by it.
                view = look(call, "awr_feature_summary", {"offset": 0, "scope": "code"})
                tip = git("rev-parse", "HEAD").strip()
                self.assertEqual((view["phase"], view["origin"], view["tip"], view["next"]["stop_after_showing"]),
                                 ("REVIEW", origin, tip, True))
                graph = {line.split()[0]: line.split()[1:] for line in git("rev-list", "--parents", f"{origin}..{tip}").splitlines()}
                history = view["history"]
                self.assertEqual(({r["sha"] for r in history}, [r["n"] for r in history]), (set(graph), list(range(1, 8))))
                self.assertEqual([(r["role"], r.get("task")) for r in history], [
                    ("baseline", None), ("task", "AA-01"), ("task", "BB-01"), ("task", "CC-01"), ("merge", None),
                    ("merge", None), ("task", "DD-01")])
                for row in history:
                    first = graph[row["sha"]][0]
                    self.assertEqual([p["sha"] for p in row["parents"]], graph[row["sha"]])
                    self.assertEqual(row["subject"], git("log", "-1", "--format=%s", row["sha"]).strip())
                    self.assertEqual([f["path"] for f in row["files"]],
                                     git("diff", "--name-only", "--no-renames", first, row["sha"]).splitlines())
                    shown = look(call, "awr_feature_show", {"commit": str(row["n"]), "review_id": view["review_id"]})
                    self.assertEqual((shown["diff"], shown["next_offset"], shown["commit"]),
                                     (git(*DIFF, first, row["sha"], "--"), None, row))
            with self.client(repo, env) as call:
                self.assertEqual(view["diff"], git(*DIFF, origin, tip, "--", "src"))
                self.assertEqual(look(call, "awr_feature_summary", {"offset": 0})["diff"], git(*DIFF, origin, tip, "--"))
                self.assertEqual({k: v["files"] for k, v in view["totals"]["by_kind"].items()},
                                 dict(code=4, tests=4, docs=4, other=0))
                self.assertEqual((view["totals"]["commits"], view["totals"]["files"], view["totals"]["by_kind"]["code"]["added"]),
                                 (7, 12, 4))
                third = look(call, "awr_feature_show", {"commit": "3"})
                # The public test of a Task went in with the criteria commit, and is shown as such.
                self.assertEqual([(t["path"], t["commit"], t["where"]) for t in third["related_tests"]],
                                 [("tests/test_two.py", 1, "기준 커밋")])
                test = look(call, "awr_feature_show", {"commit": "1", "path": "tests/test_two.py"})
                self.assertEqual(test["diff"], git(*DIFF, origin, history[0]["sha"], "--", "tests/test_two.py"))
                self.assertEqual([(w["tests"], w["final"]) for w in view["checks"]["wave_integrations"]], [(6, False), (8, True)])
                forms = view["approvals"]
                self.assertEqual([forms[k] for k in ("setup", "plan", "task_commit", "final")], [
                    dict(asked=1, approved=1, declined=0)] * 2 + [dict(asked=0, approved=0, declined=0)] * 2)
                self.assertEqual(forms["auto_commits"], dict(baseline=1, task=4, rejected=0))
                seen = view["next"]["final_approval"]["pass_back"]
                self.assertIn("방금 검토한 대상과 현재 대상이 다릅니다",
                              call("awr_feature_accept", dict(seen, tip=origin), fail=True))  # No form was sent.
                self.assertIn("이력", call("awr_feature_show", {"commit": origin}, fail=True))
                final = json.loads(call("awr_feature_accept", seen, decision=True))
                self.assertEqual((final["phase"], final["review_id"]), ("LOCAL_REVIEWED", view["review_id"]))

            # A new process, as a new conversation would have it.
            with self.client(repo, env) as call:
                listed = look(call, "awr_feature_list", {})
                self.assertEqual((listed["active"], [(r["feature"], r["phase"], r["tip"], r["goal"]) for r in listed["features"]]),
                                 (None, [("CART-01", "LOCAL_REVIEWED", tip, "장바구니 합계")]))
                self.assertIn("진행 중인 Feature가 없습니다", call("awr_feature_summary", {"offset": 0}, fail=True))
                past = look(call, "awr_feature_summary", {"offset": 0, "feature": "CART-01", "scope": "code"})
                for part in ("history", "totals", "checks", "requirements", "review_id", "diff", "plan"):
                    self.assertEqual(past[part], view[part], part)
                self.assertEqual((past["phase"], past["approvals"]["final"], past["approvals"]["plan"], past["gaps"]),
                                 ("LOCAL_REVIEWED", dict(asked=1, approved=1, declined=0), dict(asked=1, approved=1, declined=0), []))
                self.assertEqual(look(call, "awr_feature_show", {"feature": "CART-01", "commit": "3"})["diff"], third["diff"])

                # Another Feature starts and gathers approvals of its own. HEAD is no longer the old candidate.
                (docs / "EE-01.md").write_text("# EE-01\n- [AC-01] five\n- [AC-02] int\n- [EDIT] src/five.py\n- [DEPENDS] NONE\n", encoding="utf-8")
                PATHS["EE-01"] = "src/five.py"
                self.addCleanup(PATHS.pop, "EE-01")
                more = dict(spec, feature="NEXT-02", goal="다음 기능", tasks=["EE-01"], files=["docs/awr/EE-01.md"],
                            baseline_message="docs: add next criteria")
                more["plan_id"] = json.loads(call("awr_feature_plan", more))["plan_id"]
                call("awr_feature_start", more, decision=False, fail=True)
                call("awr_feature_start", more, decision=True)
            self.assertEqual(build(["EE-01"])["phase"], "REVIEW")
            with self.client(repo, env) as call:
                call("awr_feature_accept", {}, decision=False, fail=True)
                self.assertNotEqual(git("rev-parse", "HEAD").strip(), tip)
                again = look(call, "awr_feature_summary", {"offset": 0, "feature": "CART-01", "scope": "code"})
                self.assertEqual(again, past)
                self.assertEqual(look(call, "awr_feature_status", {"feature": "CART-01"})["approvals"], past["approvals"])
                now = look(call, "awr_feature_status", {})
                self.assertEqual((now["feature"], now["phase"]), ("NEXT-02", "REVIEW"))
                listed = look(call, "awr_feature_list", {})
                self.assertEqual((listed["active"], [r["feature"] for r in listed["features"]]), ("NEXT-02", ["CART-01", "NEXT-02"]))
                self.assertIn("지금 진행 중인 Feature는 NEXT-02", call("awr_feature_accept", {"feature": "CART-01"}, fail=True))


if __name__ == "__main__":
    unittest.main()
