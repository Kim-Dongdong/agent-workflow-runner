"""Real disposable Git repos and local checks. All external services and approvals mocked."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import awr
import manager
from assessment import parse

TASK = "CORE-01"
SPEC = """# 기능 검증
- [AC-01] double(3) returns 6. T1
- [AC-02] double(0) returns 0. T2
- [EDIT] src/
- [LOCK] src/protected.py
"""
GOOD = "def double(x): return 2*x\n"


def make_report(exe, payload, anchors):
    return json.dumps(dict(anchors, verdict="PASS", limitations=[], coverage=[
        dict(id=k, status="met", evidence="src/app.py L1", reproduction="")
        for k in ("AC-01", "AC-02")])).encode(), {"input_tokens": 12}


class Flow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="awr-offline-")
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(temp.name)
        self.stub = {}
        for name in ("verify", "human", "confirm", "evaluate", "command"):
            ctx = patch.object(awr, name)
            self.stub[name] = ctx.start()
            self.addCleanup(ctx.stop)
        self.stub["evaluate"].side_effect = make_report
        self.stub["verify"].side_effect = lambda p, pr, sha: dict(
            repo=p["repo"], pr=pr, sha=sha, checks=[dict(name="test", id=7, conclusion="success")])
        self.stub["command"].return_value = "mock-codex"
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
                   GIT_AUTHOR_NAME="Offline", GIT_COMMITTER_NAME="Offline",
                   GIT_COMMITTER_EMAIL="test@example.invalid", GIT_AUTHOR_EMAIL="test@example.invalid")
        ctx = patch.dict(os.environ, env, clear=True)
        ctx.start()
        self.addCleanup(ctx.stop)
        self.git("init", "-q")
        Path("docs/awr").mkdir(parents=True)
        self.spec = Path("docs/awr", TASK+".md")
        self.spec.write_text(SPEC, encoding="utf-8")
        Path("src").mkdir()
        self.code = Path("src/app.py")
        self.code.write_text("def double(x): return x\n")
        Path("src/protected.py").write_text("# trusted\n")
        Path("proof.py").write_text("from src.app import double\n"
                                     "raise SystemExit(0 if double(3)==6 and double(0)==0 else 1)\n")
        self.commit("criteria")
        self.history = Path(".git/awr-claude", TASK)

    @staticmethod
    def git(*args):
        subprocess.run(["git", *args], check=True, capture_output=True)

    def commit(self, msg="PRIVATE IMPLEMENTER REPORT"):
        self.git("add", ".")
        self.git("commit", "-qm", msg)

    def cli(self, *args, fail=False):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out), \
                patch.object(sys, "argv", ["awr.py", *args]):
            rc = awr.main()
        self.assertEqual(rc, int(fail), (args, out.getvalue()))
        return out.getvalue()

    def start(self, local=False):
        cfg = ("local",) if local else ("owner/repo", "--check", "test")
        self.cli("setup", *cfg, "--test", "python", "-B", "proof.py")
        self.cli("start", TASK)
        data = json.loads(self.cli("brief", TASK))
        self.assertEqual(data["mode"], "implement")
        expected = subprocess.check_output(["git", "show", "HEAD:docs/awr/"+TASK+".md"])
        self.assertEqual(data["criteria"].encode("utf-8"), expected)
        self.assertIsNone(data["ticket"])

    def prepare(self, local=False):
        self.start(local)
        self.code.write_text(GOOD)
        self.cli("test", TASK)
        self.commit()

    def status(self):
        return json.loads(self.cli("status", TASK))

    def test_full_pass_and_final_gate(self):
        self.prepare()
        self.cli("review", TASK, "17")
        payload = self.stub["evaluate"].call_args.args[1]
        self.assertEqual(set(payload), {"criteria", "base_sha", "diff", "ci", "local"})
        self.assertNotIn("PRIVATE", str(payload))
        self.assertEqual(self.status()["phase"], "PASS")
        self.cli("review", TASK, "17", fail=True)
        self.stub["evaluate"].assert_called_once()
        self.cli("accept", TASK)
        self.assertEqual(self.status()["phase"], "ACCEPTED")
        self.assertEqual(self.stub["verify"].call_count, 3)

    def test_local_only_never_reviews(self):
        self.prepare(local=True)
        self.cli("review", TASK, "1", fail=True)
        self.stub["verify"].assert_not_called()
        self.stub["evaluate"].assert_not_called()
        self.assertEqual(self.status()["phase"], "TESTED")

    def test_protected_and_untracked(self):
        self.start()
        for path in (Path("src/protected.py"), Path("src/.env.dev"), Path("other.txt")):
            old = path.read_bytes() if path.exists() else None
            path.write_text("unexpected\n")
            self.cli("test", TASK, fail=True)
            if old is None:
                path.unlink()
            else:
                path.write_bytes(old)
        self.assertEqual(self.status()["phase"], "READY")

    def test_failed_test_then_one_authorized_fix(self):
        self.start()
        self.code.write_text("def double(x): return 0\n")
        self.cli("test", TASK, fail=True)
        self.assertEqual(self.status()["phase"], "LOCAL_FAILED")
        self.cli("brief", TASK, fail=True)
        with patch("builtins.input", side_effect=["AC-01", "T1", "arithmetic", "1200"]):
            self.cli("fix", TASK, fail=True)
        with patch("builtins.input", side_effect=["AC-01", "T1", "arithmetic", "0"]):
            self.cli("fix", TASK)
        self.assertEqual(json.loads(self.cli("brief", TASK))["ticket"]["attempt"], 1)
        self.code.write_text(GOOD)
        self.cli("test", TASK)
        self.assertEqual(self.status()["phase"], "TESTED")

    def test_failed_remote_or_changed_check_no_call(self):
        self.prepare()
        self.stub["verify"].side_effect = [ValueError("red"), {"id": 10}, {"id": 11}]
        for _ in range(2):
            self.cli("review", TASK, "2", fail=True)
        self.stub["evaluate"].assert_not_called()
        self.assertFalse(list(self.history.glob("*.lock")))
        self.assertEqual(self.status()["phase"], "TESTED")

    def test_interruption_no_duplicate_even_after_missing_last_record(self):
        self.prepare()
        self.stub["evaluate"].side_effect = KeyboardInterrupt()
        self.cli("review", TASK, "2", fail=True)
        self.assertEqual(self.status()["phase"], "REVIEWING")
        self.cli("review", TASK, "2", fail=True)
        sorted(self.history.glob("*.json"))[-1].unlink()  # simulate lost last receipt
        self.cli("review", TASK, "2", fail=True)
        self.stub["evaluate"].assert_called_once()

    def test_bad_report_cannot_pass(self):
        self.prepare()
        self.stub["evaluate"].side_effect = lambda *args: (b'{"verdict":"PASS"}', None)
        self.cli("review", TASK, "3", fail=True)
        self.assertEqual(self.status()["phase"], "INCONCLUSIVE")
        self.cli("accept", TASK, fail=True)
        self.cli("fix", TASK, fail=True)

    def test_fail_then_independent_second_review(self):
        self.prepare()
        def fail(*args):
            data = parse(make_report(*args)[0])
            data.update(verdict="FAIL")
            data["coverage"][0].update(status="violated", evidence="private review", reproduction="R1")
            return json.dumps(data).encode(), None
        self.stub["evaluate"].side_effect = fail
        self.cli("review", TASK, "3", fail=True)
        self.assertEqual(self.status()["phase"], "FAIL")
        with patch("builtins.input", side_effect=["AC-01", "R1", "private hypothesis", "42"]):
            self.cli("fix", TASK)
        self.assertNotIn("private review", self.cli("brief", TASK))
        self.code.write_text(GOOD + "# new code\n")
        self.cli("test", TASK)
        self.commit()
        self.stub["evaluate"].side_effect = make_report
        self.cli("review", TASK, "3")
        self.assertNotIn("private", str(self.stub["evaluate"].call_args.args[1]))
        self.assertEqual(self.status()["phase"], "PASS")

    def test_changed_head_and_stale_ci_refuse_acceptance(self):
        self.prepare()
        self.cli("review", TASK, "1")
        self.stub["verify"].side_effect = ValueError("latest CI failed")
        self.cli("accept", TASK, fail=True)
        self.code.write_text(GOOD + "# drift\n")
        self.commit()
        self.cli("accept", TASK, fail=True)
        self.assertEqual(self.status()["phase"], "PASS")
        self.assertEqual(self.stub["verify"].call_count, 3)

    def test_corrupt_review_cannot_be_adopted(self):
        self.prepare()
        self.cli("review", TASK, "1")
        latest = sorted(self.history.glob("*.json"))[-1]
        data = parse(latest.read_bytes())
        data["report"]["input_hash"] = "0"*64
        latest.write_text(json.dumps(data), encoding="utf-8")
        self.cli("accept", TASK, fail=True)
        self.assertEqual(self.stub["verify"].call_count, 2)

    def test_green_but_new_run_requires_human_review(self):
        self.prepare()
        self.cli("review", TASK, "1")
        receipt = self.status()["ci"]
        receipt["checks"][0]["id"] += 1
        self.stub["verify"].side_effect = None
        self.stub["verify"].return_value = receipt
        self.cli("accept", TASK, fail=True)
        self.assertEqual(self.status()["phase"], "PASS")

    def test_scope_rechecked_after_human_commit(self):
        self.prepare()
        self.spec.write_text(SPEC.replace("AC-02", "AC-03"), encoding="utf-8")
        self.commit()
        self.cli("review", TASK, "8", fail=True)
        self.stub["evaluate"].assert_not_called()

    def test_status_read_only(self):
        self.cli("status", "XX-01", fail=True)
        self.assertFalse(self.history.parent.exists())
        self.start()
        self.assertEqual(self.status(), self.status())
        self.assertEqual(len(list(self.history.glob("*.json"))), 1)
        self.stub["verify"].assert_not_called()

    def test_mcp_review_decline_then_confirm_and_adopt(self):
        self.prepare()
        review = {"task": TASK, "pr": 42}
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(ValueError):
                manager.dispatch("awr_review", review, lambda message: False)
            self.stub["evaluate"].assert_not_called()
            prompts = []
            def allow(message):
                prompts.append(message)
                return True
            state = manager.dispatch("awr_review", review, allow)
            self.assertEqual(state["phase"], "PASS")
            self.assertIn("src/app.py", prompts[0])
            self.assertIn(state["candidate"], prompts[0])
            self.assertNotIn("PRIVATE IMPLEMENTER REPORT", prompts[0])
            state = manager.dispatch("awr_accept", {"task": TASK}, allow)
            self.assertEqual(state["phase"], "ACCEPTED")
            self.assertEqual(len(prompts), 2)
            sha = state["candidate"][:7]
            self.assertEqual([p.split("\n")[:5] for p in prompts], [
                [f"[AWR 승인] 독립 평가 · {TASK}", f"후보 {sha} · PR #42 · 기준, diff, 검사·CI 결과",
                 "Codex 외부 전송 · 채택은 별도 승인", "", "── 상세 ──"],
                [f"[AWR 승인] 최종 채택 · {TASK}", f"후보 {sha} · PR #42 · 최신 CI 상태 재확인",
                 "로컬 채택 기록 · 원격 병합 없음", "", "── 상세 ──"]])
            self.assertIn("외부 전송  있음 · 아래 기준, diff, 검사·CI 결과를 Codex로 전송", prompts[0])
            self.assertIn("외부 전송  없음 · CI 상태 조회만", prompts[1])
            self.stub["evaluate"].assert_called_once()

    def test_criteria_is_opt_in_and_never_replayed(self):
        with patch("assessment.command", return_value="mock"), patch("assessment.isolated") as external:
            external.return_value = (b'{"gaps":[],"cases":["T1", "T2"]}', None)
            with self.assertRaises(ValueError):
                manager.dispatch("awr_criteria", {"task": TASK}, lambda _: False)
            external.assert_not_called()
            shown = []
            response = manager.dispatch("awr_criteria", {"task": TASK}, lambda m: shown.append(m) or True)
            self.assertEqual(shown[0].split("\n")[:5], [
                f"[AWR 승인] 기준 검토 · {TASK}", f"docs/awr/{TASK}.md 전문 · 구현 전 공개 인수 기준 검토",
                "Codex 외부 전송 · 소스 변경 없음", "", "── 상세 ──"])
            self.assertEqual(response["report"]["cases"], ["T1", "T2"])
            self.assertEqual(set(external.call_args.args[2]), {"criteria", "task"})
            with self.assertRaises(ValueError):
                manager.dispatch("awr_criteria", {"task": TASK}, lambda _: True)
            external.assert_called_once()

    def test_mcp_fix_receives_one_ticket_after_confirmation(self):
        self.start(local=True)
        self.code.write_text("def double(x): return 0\n")
        self.cli("test", TASK, fail=True)
        args = dict(task=TASK, ac="AC-01", evidence="T1 got 0", hypothesis="factor", seconds=12)
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(ValueError):
                manager.dispatch("awr_fix", dict(args, approved=True), lambda _: True)
            with self.assertRaises(ValueError):
                manager.dispatch("awr_fix", args, lambda _: False)
            manager.dispatch("awr_fix", args, lambda _: True)
            brief = manager.dispatch("awr_brief", {"task":TASK}, lambda _: False)
        self.assertEqual(brief["mode"], "fix")
        self.assertEqual(brief["ticket"]["remaining_seconds"], 1188)


class Boundaries(unittest.TestCase):
    def test_invalid_contract(self):
        for bad in [SPEC.replace("AC-01", "AC-02"), SPEC.replace("src/", "../src/"),
                    SPEC.replace("EDIT", "OTHER"), SPEC.replace("src/", "/src/"),
                    SPEC.replace("src/", "src/*"), SPEC + "\n- [LOCK] "]:
            with self.assertRaises(ValueError):
                awr.contract(bad)

    def test_duplicate_json_keys_rejected(self):
        with self.assertRaises(ValueError):
            parse(b'{"verdict":"FAIL","verdict":"PASS"}')

    def test_control_codes_and_suspected_secrets_do_not_leave(self):
        for value in ["\x1b[2J", "password=example-value", "X"*95001]:
            with self.assertRaises(ValueError):
                awr.reject_sensitive(value)

    def test_non_interactive_cannot_approve(self):
        with patch.object(sys, "stdin", io.StringIO("YES\n")), self.assertRaises(ValueError):
            awr.human()

    def test_agent_cannot_approve(self):
        with patch.object(sys.stdin, "isatty", return_value=True), \
             patch.object(sys.stdout, "isatty", return_value=True), \
             patch.dict(os.environ, {"CLAUDECODE": "1"}), self.assertRaises(ValueError):
            awr.human()
