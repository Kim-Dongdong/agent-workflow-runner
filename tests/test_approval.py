"""Approval audit log and form header. In-memory MCP sessions; disposable Git repositories."""
import contextlib
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Timer
import unittest

import approval
from mcp_wire import serve


MANAGER = Path(__file__).resolve().parents[1] / "manager.py"
TOOLS = [{"name": "awr_commit", "description": "커밋", "inputSchema": {"type": "object"}}]
SECRET = "password=hunter2-do-not-store"
ARGS = {"task": "SLUG-01", "kind": "candidate", "files": ["textkit/slug.py"],
        "lease": "a" * 40, "text": SECRET, "evidence": "private evidence", "hypothesis": "private guess"}
CALL = {"id": 9, "method": "tools/call", "params": {"name": "awr_commit", "arguments": ARGS}}
ACCEPT = {"action": "accept", "content": {"confirm": True}}


def rows(folder):
    file = folder / "audit" / "approvals.jsonl"
    return [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines()] if file.exists() else []


def unanswered(log):
    """How a developer finds requests whose process ended before any outcome was stored."""
    return ({r["request_id"] for r in log if r["event"] == "request"}
            - {r["request_id"] for r in log if r["event"] == "response"})


class Client:
    """Feeds the server one frame at a time and answers each form from a queue."""
    def __init__(self, calls, answers):
        self.pending = [{"id": 0, "method": "initialize", "params": {
            "protocolVersion": "2025-11-25", "capabilities": {"elicitation": {"form": {}}}}},
            {"method": "notifications/initialized"}, *calls]
        self.answers = list(answers)
        self.sent = []

    def __iter__(self):
        return self

    def __next__(self):
        if not self.pending:
            raise StopIteration
        return (json.dumps(dict(jsonrpc="2.0", **self.pending.pop(0))) + "\n").encode()

    def write(self, data):
        frame = json.loads(data)
        self.sent.append(frame)
        if frame.get("method") == "elicitation/create" and self.answers:
            answer = self.answers.pop(0)
            if callable(answer):
                answer = answer(frame)
            if answer is not None:
                self.pending.insert(0, answer)

    def flush(self):
        pass

    def forms(self):
        return [f for f in self.sent if f.get("method") == "elicitation/create"]


def reply(result=ACCEPT, **override):
    return lambda form: dict({"id": form["id"], "result": result}, **override)


class ApprovalAudit(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="awr-audit-")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "awr-claude"
        self.done = []

    def run_session(self, answers, calls=(CALL,), audit="default", body="본문 " + SECRET):
        def work(name, args, ask):
            ask(approval.form("후보 커밋", args["task"], "textkit/slug.py · 변경 파일 1개",
                              "로컬 커밋 생성 · 원격 푸시 없음", [("작업 ID", args["task"])],
                              files="없음", detail=body))
            # The outcome must already be on record when the approved work starts.
            self.done.append(len(rows(self.folder)))
            return "done"

        if audit == "default":
            audit = lambda name, args, event: approval.record(self.folder, name, args, event)
        client = Client(calls, answers)
        serve(TOOLS, work, client, client, audit=audit)
        return client

    def test_approved_request_and_response_share_one_id(self):
        client = self.run_session([reply()])
        (form,) = client.forms()
        request, response = rows(self.folder)
        self.assertEqual((request["event"], response["event"]), ("request", "response"))
        self.assertEqual(request["request_id"], form["id"])
        self.assertEqual(response["request_id"], form["id"])
        self.assertEqual(request["message_hash"],
                         hashlib.sha256(form["params"]["message"].encode("utf-8")).hexdigest())
        self.assertEqual({k: request[k] for k in ("tool", "operation", "task_id", "batch_id", "target")},
                         dict(tool="awr_commit", operation="commit_candidate", task_id="SLUG-01", batch_id=None,
                              target={"kind": "candidate", "files": ["textkit/slug.py"]}))
        self.assertEqual({k: response[k] for k in ("action", "confirmed", "approved", "reason")},
                         dict(action="accept", confirmed=True, approved=True, reason=None))
        self.assertTrue(request["requested_at"].endswith("+00:00"))
        self.assertTrue(response["responded_at"].endswith("+00:00"))
        self.assertGreaterEqual(response["duration_ms"], 0)
        self.assertEqual(self.done, [2])
        self.assertFalse(client.sent[-1]["result"]["isError"])
        self.assertFalse(unanswered(rows(self.folder)))

    def test_every_refusal_is_recorded_and_stops_the_work(self):
        cancel = lambda form: {"method": "notifications/cancelled", "params": {"requestId": form["id"]}}
        cases = [
            (reply({"action": "decline"}), "decline", None, "declined"),
            (reply({"action": "cancel"}), "cancel", None, "cancelled"),
            (reply({"action": "accept", "content": {"confirm": False}}), "accept", False, "not_confirmed"),
            (reply({"action": "accept", "content": {"confirm": "true"}}), "accept", None, "invalid_response"),
            (reply({"action": "accept", "content": {"confirm": True, "extra": 1}}), "accept", None, "invalid_response"),
            (reply({"action": "accept"}), "accept", None, "invalid_response"),
            (reply({"action": "approve", "content": {"confirm": True}}), None, None, "invalid_response"),
            (reply("yes"), None, None, "invalid_response"),
            (reply(error={"code": -1, "message": "x"}), None, None, "client_error"),
            (cancel, None, None, "request_cancelled"),
            (reply(id="awr-old"), None, None, "connection_closed"),
            (None, None, None, "connection_closed"),
        ]
        for number, (answer, action, confirmed, reason) in enumerate(cases, 1):
            client = self.run_session([answer])
            log = rows(self.folder)
            self.assertEqual(len(log), 2 * number, reason)
            self.assertEqual(log[-1]["request_id"], log[-2]["request_id"])
            self.assertEqual({k: log[-1][k] for k in ("action", "confirmed", "approved", "reason")},
                             dict(action=action, confirmed=confirmed, approved=False, reason=reason))
            self.assertTrue(client.sent[-1]["result"]["isError"], reason)
        self.assertFalse(self.done)

    def test_consecutive_requests_are_independent(self):
        ids = []

        def first(form):
            ids.append(form["id"])
            return {"id": form["id"], "result": ACCEPT}

        def replay(form):  # The earlier approval is sent again for the second form.
            ids.append(form["id"])
            return {"id": ids[0], "result": ACCEPT}

        other = dict(CALL, id=10, params={"name": "awr_commit", "arguments": dict(ARGS, task="WRAP-01")})
        self.run_session([first, replay], calls=(CALL, other))
        log = rows(self.folder)
        self.assertEqual([(r["event"], r["request_id"]) for r in log],
                         [("request", ids[0]), ("response", ids[0]), ("request", ids[1]), ("response", ids[1])])
        self.assertNotEqual(ids[0], ids[1])
        self.assertEqual([r["task_id"] for r in log[::2]], ["SLUG-01", "WRAP-01"])
        self.assertEqual([(r["approved"], r["reason"]) for r in log[1::2]],
                         [(True, None), (False, "connection_closed")])
        self.assertEqual(self.done, [2])

    def test_no_work_when_the_record_cannot_be_stored(self):
        def broken(name, args, event):
            raise ValueError("기록 실패")
        client = self.run_session([reply()], audit=broken)
        self.assertFalse(client.forms())  # Not even the form is sent.
        self.assertTrue(client.sent[-1]["result"]["isError"])

        def response_fails(name, args, event):
            if event["event"] == "response":
                raise OSError("disk full")
            approval.record(self.folder, name, args, event)
        client = self.run_session([reply()], audit=response_fails)
        self.assertEqual(len(client.forms()), 1)
        self.assertTrue(client.sent[-1]["result"]["isError"])
        self.assertEqual(len(unanswered(rows(self.folder))), 1)

        blocked = self.folder.parent / "blocked"
        blocked.mkdir()
        (blocked / "audit").write_text("not a directory")
        with self.assertRaisesRegex(ValueError, "감사 기록"):
            approval.record(blocked, "awr_setup", {}, dict(event="request", request_id="awr-1", message_hash="0"))
        client = self.run_session([reply()], audit=lambda n, a, e: approval.record(blocked, n, a, e))
        self.assertFalse(client.forms())
        self.assertFalse(self.done)

    def test_existing_records_are_kept(self):
        file = self.folder / "audit" / "approvals.jsonl"
        file.parent.mkdir(parents=True)
        earlier = b'{"event":"request","request_id":"awr-earlier"}\n{"event":"respon'  # Cut short by a crash.
        file.write_bytes(earlier)
        self.run_session([reply()])
        data = file.read_bytes()
        self.assertTrue(data.startswith(earlier + b"\n"))
        tail = [json.loads(line) for line in data[len(earlier):].splitlines() if line]
        self.assertEqual([r["event"] for r in tail], ["request", "response"])

    def test_only_identifiers_are_stored(self):
        client = self.run_session([reply()])
        self.assertIn(SECRET, client.forms()[0]["params"]["message"])
        text = (self.folder / "audit" / "approvals.jsonl").read_text(encoding="utf-8")
        for private in (SECRET, "hunter2", ARGS["lease"], "private evidence", "private guess", "본문", "[AWR 승인]"):
            self.assertNotIn(private, text)
        request = rows(self.folder)[0]
        self.assertEqual(set(request), {"event", "request_id", "requested_at", "tool", "operation", "task_id",
                                        "batch_id", "target", "workdir", "message_hash", "pid"})
        self.assertEqual(set(rows(self.folder)[1]), {"event", "request_id", "responded_at", "duration_ms",
                                                     "action", "confirmed", "approved", "reason", "pid"})

    def test_form_header_request_id_and_checkbox(self):
        message = self.run_session([reply()]).forms()[0]
        shown = message["params"]["message"].split("\n")
        self.assertEqual(shown[:6], ["[AWR 승인] 후보 커밋 · SLUG-01", "textkit/slug.py · 변경 파일 1개",
                                     "로컬 커밋 생성 · 원격 푸시 없음", "", "── 상세 ──",
                                     "요청 ID    " + message["id"]])
        self.assertEqual(shown[6:10], ["작업 ID    SLUG-01", "파일 변경  없음", "외부 전송  없음", "채택 기록  없음"])
        self.assertEqual(shown[10:12], ["", "본문 " + SECRET])  # The earlier full detail is still sent.
        self.assertEqual("\n".join(shown).count(message["id"]), 1)
        confirm = message["params"]["requestedSchema"]
        self.assertEqual(confirm, {"type": "object", "required": ["confirm"], "properties": {
            "confirm": {"type": "boolean", "title": "AWR · 이 작업을 승인합니다"}}})
        self.assertLessEqual(approval._width(confirm["properties"]["confirm"]["title"]), 30)

    def test_first_three_lines_survive_long_and_wide_input(self):
        tasks = [f"TASK-{n:02d}" for n in range(1, 13)]
        text = approval.form("기준 커밋", approval.names(tasks), "가나다라 " * 40 + "끝", "로컬 커밋 생성 · 원격 푸시 없음",
                             [("작업 ID", ", ".join(tasks)), ("변경 파일", "a\nb")], files="없음", detail="전체 목록")
        lines = text.split("\n")
        self.assertEqual(lines[0], "[AWR 승인] 기준 커밋 · TASK-01 + TASK-02 + TASK-03 외 9건")
        self.assertTrue(lines[1].endswith(approval.MORE))  # A cut is announced, and only on the target line.
        self.assertEqual(lines[2], "로컬 커밋 생성 · 원격 푸시 없음")
        self.assertEqual(lines[3:5], ["", "── 상세 ──"])
        for line in lines[:3]:
            self.assertTrue(line.strip())
            self.assertLessEqual(approval._width(line), approval.COLUMNS)
        self.assertEqual(approval._width("한글ab"), 6)
        self.assertGreater(approval._width(lines[1]), approval.COLUMNS - 3)
        self.assertIn(", ".join(tasks), text)  # The whole list stays in the detail.
        self.assertIn("변경 파일  a b", text)
        self.assertEqual(approval.form("종류", "대상\n\n주입", "둘째\n\n줄", "셋째", [], files="없음").split("\n")[:4],
                         ["[AWR 승인] 종류 · 대상 주입", "둘째 줄", "셋째", ""])
        self.assertEqual(approval.listing(list("abcde")), "a, b, c 외 2건")
        long_path = "src/main/java/com/example/very/deep/package/name/SomethingController.java"
        self.assertTrue(approval.tail(long_path).startswith("…"))
        self.assertTrue(approval.tail(long_path).endswith("/name/SomethingController.java"))
        self.assertLessEqual(approval._width(approval.tail(long_path)), 40)
        self.assertEqual(approval.tail("textkit/slug.py"), "textkit/slug.py")

    def test_request_id_goes_only_to_its_own_line_over_real_stdio(self):
        # Project and check names that look like a placeholder are user data and stay as written.
        repo = self.folder.parent / "demo-{request_id}"
        with self.manager(repo) as (send, receive):
            send(id=2, method="tools/call", params={"name": "awr_setup", "arguments": {
                "repo": "owner/repo", "checks": ["verify-{request_id}", "{request_id}"],
                "test": ["python", "-B", "t.py"]}})
            form = receive()
            self.assertEqual(form.get("method"), "elicitation/create", form)
            send(id=form["id"], result={"action": "decline"})
            self.assertTrue(receive()["result"]["isError"])
        text = form["params"]["message"]
        lines = text.split("\n")
        self.assertEqual(lines[:6], [
            "[AWR 승인] 프로젝트 초기 설정 · demo-{request_id}",
            "GitHub · owner/repo · 필수 CI 2개 · python -B t.py",
            "검사 및 CI 설정 등록 · 즉시 실행 없음", "", "── 상세 ──", "요청 ID      " + form["id"]])
        self.assertEqual(text.count(form["id"]), 1)
        self.assertIn("프로젝트     demo-{request_id}", lines)
        self.assertIn("필수 CI      verify-{request_id}, {request_id}", lines)
        self.assertIn('    "verify-{request_id}",', lines)  # Also in the full detail, several times over.
        self.assertGreaterEqual(text.count("{request_id}"), 6)
        request, response = rows(repo / ".git" / "awr-claude")
        self.assertEqual((request["request_id"], response["request_id"]), (form["id"], form["id"]))
        self.assertEqual(request["message_hash"], hashlib.sha256(text.encode("utf-8")).hexdigest())
        self.assertEqual((response["approved"], response["reason"]), (False, "declined"))

    def test_plain_message_still_gets_its_request_id(self):
        def work(name, args, ask):
            return ask("머리말 없는 기존 호출")
        client = Client((CALL,), [reply()])
        serve(TOOLS, work, client, client)  # The earlier four-argument call keeps working, without a log.
        (form,) = client.forms()
        self.assertEqual(form["params"]["message"], "머리말 없는 기존 호출\n\n요청 ID  " + form["id"])
        self.assertFalse(client.sent[-1]["result"]["isError"])

    @contextlib.contextmanager
    def manager(self, repo):
        """The real server process on a new repository. It is killed when the block ends."""
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
                   GIT_AUTHOR_NAME="Offline", GIT_COMMITTER_NAME="Offline",
                   GIT_AUTHOR_EMAIL="test@example.invalid", GIT_COMMITTER_EMAIL="test@example.invalid")
        repo.mkdir()
        (repo / "a.txt").write_text("a\n")
        for cmd in (["init", "-q"], ["add", "."], ["commit", "-qm", "initial"]):
            subprocess.run(["git", *cmd], cwd=repo, env=env, check=True, capture_output=True)
        proc = subprocess.Popen([sys.executable, "-B", str(MANAGER), "--project", str(repo)], env=env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        watchdog = Timer(30, proc.kill)  # A reply that never comes fails the test instead of hanging it.
        watchdog.start()
        try:
            def send(**frame):
                proc.stdin.write((json.dumps(dict(jsonrpc="2.0", **frame)) + "\n").encode())
                proc.stdin.flush()

            def receive():
                return json.loads(proc.stdout.readline())
            send(id=1, method="initialize", params={"protocolVersion": "2025-11-25",
                                                    "capabilities": {"elicitation": {"form": {}}}})
            receive()
            send(method="notifications/initialized")
            yield send, receive
        finally:
            watchdog.cancel()
            proc.kill()
            proc.wait()
            proc.stdin.close()
            proc.stdout.close()

    def test_killed_process_leaves_a_request_without_an_outcome(self):
        repo = self.folder.parent / "repo"
        with self.manager(repo) as (send, receive):
            send(id=2, method="tools/call", params={"name": "awr_setup", "arguments": {
                "repo": "local", "checks": [], "test": ["python", "-B", "t.py"]}})
            form = receive()
            self.assertEqual(form["method"], "elicitation/create")
            self.assertEqual(form["params"]["message"].split("\n")[:3], [
                "[AWR 승인] 프로젝트 초기 설정 · repo", "Local · CI 없음 · python -B t.py",
                "설정 등록만 수행 · 검사 실행 없음"])
        log = rows(repo / ".git" / "awr-claude")
        self.assertEqual([r["event"] for r in log], ["request"])
        self.assertEqual(log[0]["operation"], "setup")
        self.assertEqual(unanswered(log), {form["id"]})
        self.assertFalse((repo / ".git" / "awr-claude" / "project.json").exists())


if __name__ == "__main__":
    unittest.main()
