"""Drive the real plugin over stdio, substituting only the local human and editor."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Timer
import unittest


MANAGER = Path(__file__).resolve().parents[1] / "manager.py"
TASK = {"task": "CORE-01"}


class Conversation(unittest.TestCase):
    @contextmanager
    def client(self, repo, env):
        with subprocess.Popen([sys.executable, "-B", str(MANAGER), "--project", str(repo)],
                              cwd=repo.parent, env=env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            watchdog = Timer(40, proc.kill)
            watchdog.start()

            def send(**frame):
                proc.stdin.write((json.dumps(dict(jsonrpc="2.0", **frame)) + "\n").encode())
                proc.stdin.flush()

            def receive():
                line = proc.stdout.readline()
                self.assertTrue(line, "MCP server ended before replying")
                return json.loads(line)

            count = 2

            def call(name, args, decision=None, fail=False):
                nonlocal count
                count += 1
                send(id=count, method="tools/call", params={"name": name, "arguments": args})
                msg = receive()
                if decision is not None:
                    self.assertEqual(msg.get("method"), "elicitation/create", msg)
                    # What the client is sent: three filled lines, then the detail with the request ID.
                    lines = msg["params"]["message"].split("\n")
                    self.assertTrue(lines[0].startswith("[AWR 승인] ") and all(map(str.strip, lines[:3])), lines[:3])
                    self.assertEqual(lines[3:5], ["", "── 상세 ──"])
                    self.assertEqual(lines[5].split(), ["요청", "ID", msg["id"]])
                    self.assertEqual(msg["params"]["message"].count(msg["id"]), 1)
                    self.assertEqual(msg["params"]["requestedSchema"]["properties"]["confirm"]["title"],
                                     "AWR · 이 작업을 승인합니다")
                    self.__dict__.setdefault("heads", []).append(lines[:3])
                    answer =({"action": "accept", "content": {"confirm": True}}
                              if decision else {"action": "cancel"})
                    send(id=msg["id"], result=answer)
                    msg = receive()
                self.assertEqual(msg.get("id"), count, msg)
                self.assertEqual(msg["result"].get("isError", False), fail, msg)
                return msg["result"]["content"][0]["text"]

            try:
                send(id=1, method="initialize", params={"protocolVersion": "2025-11-25",
                     "capabilities": {"elicitation": {"form": {}}},
                     "clientInfo": {"name": "offline", "version": "1"}})
                self.assertEqual(receive()["result"]["protocolVersion"], "2025-11-25")
                send(method="notifications/initialized")
                send(id=2, method="tools/list")
                tools = {tool["name"] for tool in receive()["result"]["tools"]}
                self.assertTrue({"awr_overview", "awr_setup", "awr_start", "awr_brief",
                                 "awr_test", "awr_status"} <= tools)
                yield call
            finally:
                proc.stdin.close()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                watchdog.cancel()
            self.assertEqual(proc.returncode, 0)

    def test_cancel_then_approve_implement_test_and_reconnect(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
                   GIT_AUTHOR_NAME="Offline", GIT_COMMITTER_NAME="Offline",
                   GIT_AUTHOR_EMAIL="offline@example.invalid", GIT_COMMITTER_EMAIL="offline@example.invalid")
        with tempfile.TemporaryDirectory(prefix="awr-chat-") as tmp:
            repo = Path(tmp) / "test repo"
            (repo / "docs/awr").mkdir(parents=True)
            (repo / "src").mkdir()
            (repo / "docs/awr/CORE-01.md").write_text(
                "# CORE-01\n- [AC-01] double(3) returns 6. T1\n"
                "- [AC-02] double(0) returns 0. T2\n- [EDIT] src/\n", encoding="utf-8")
            code = repo / "src/app.py"
            code.write_text("def double(x): return x\n")
            (repo / "test.py").write_text(
                "from src.app import double\nprint('non-protocol test output')\n"
                "assert double(3) == 6 and double(0) == 0\n")
            for cmd in (["init", "-q"], ["add", "."], ["commit", "-qm", "baseline"]):
                subprocess.run(["git", *cmd], cwd=repo, env=env, check=True, capture_output=True)
            with self.client(repo, env) as call:
                call("awr_overview", {})
                call("awr_setup", {"repo": "local", "checks": [],
                                   "test": ["python", "-B", "test.py"]}, decision=True)
                call("awr_start", dict(TASK, approved=True), fail=True)
                call("awr_start", TASK, decision=False, fail=True)
                call("awr_start", TASK, decision=True)
                self.assertIn("AC-01", call("awr_brief", TASK))
                code.write_text("def double(x): return 2*x\n")
                call("awr_test", TASK)
            with self.client(repo, env) as call:
                self.assertIn("TESTED", call("awr_status", TASK))
            # The real server records each form and its outcome. A forged argument asks nothing.
            log = [json.loads(line) for line in (repo / ".git/awr-claude/audit/approvals.jsonl")
                   .read_text(encoding="utf-8").splitlines()]
            self.assertEqual([r["event"] for r in log], ["request", "response"] * 3)
            self.assertEqual([(r["operation"], r["task_id"]) for r in log[::2]],
                             [("setup", None), ("start", "CORE-01"), ("start", "CORE-01")])
            self.assertEqual([(r["approved"], r["reason"]) for r in log[1::2]],
                             [(True, None), (False, "cancelled"), (True, None)])
            self.assertEqual([r["request_id"] for r in log[::2]], [r["request_id"] for r in log[1::2]])
            self.assertEqual(len({r["request_id"] for r in log}), 3)
            base = subprocess.check_output(["git", "rev-parse", "--short=7", "HEAD"], cwd=repo, env=env).decode().strip()
            start = ["[AWR 승인] 구현 시작 · CORE-01", f"기준 커밋 {base} · 기준 문서의 EDIT 범위 구현 한 건",
                     "소스 수정 허용 · 로컬 검사 1회 허가"]
            self.assertEqual(self.heads, [
                ["[AWR 승인] 프로젝트 초기 설정 · test repo", "Local · CI 없음 · python -B test.py",
                 "설정 등록만 수행 · 검사 실행 없음"], start, start])
