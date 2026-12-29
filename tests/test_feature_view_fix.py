"""Looking back at an ended Feature must not depend on the working folder, on half an audit trail,
on another assignment's records, or on a file and a folder sharing a name."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import awr
import feature
import feature_view
import manager

if __package__:
    from . import test_conversation
    from .test_feature import A, B, E, F, doc
    from .test_feature_view import Looking, quiet
else:
    import test_conversation
    from test_feature import A, B, E, F, doc
    from test_feature_view import Looking, quiet

ZERO = dict(asked=0, approved=0, declined=0)
ONCE = dict(asked=1, approved=1, declined=0)


class Ended(Looking):
    def one(self, value="1"):
        """SIGN-01 with AA-01 alone: built, checked, committed, integrated and locally reviewed."""
        doc(A)
        self.begin([A])
        self.wave()
        self.assertEqual(self.land({A: value})["phase"], "REVIEW")
        self.final = self.call("feature_accept")
        return self.look("feature_summary", offset=0, feature=F)

    def changed(self, name, edit):
        """Look with one audit file rewritten, then put it back as it was."""
        path = manager.project() / "audit" / name
        kept = path.read_bytes()
        rows = [json.loads(line) for line in kept.decode("utf-8").splitlines()]
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in edit(rows)), encoding="utf-8")
        try:
            return self.look("feature_summary", offset=0, feature=F)
        finally:
            path.write_bytes(kept)


class WorkingFolder(Ended):
    def test_attributes_of_the_working_folder_do_not_change_a_stored_diff(self):
        long = "".join(f"line {i:05d} of a long module\n" for i in range(2600)).rstrip("\n")
        whole = self.one(long)
        origin, tip = whole["origin"], whole["tip"]
        self.assertEqual((whole["totals"]["by_kind"]["code"]["added"], whole["totals"]["binary"]), (2600, []))
        self.assertEqual(whole["attributes"], dict(whole["attributes"], pinned=True, source=tip))

        def everything():
            code, text = self.pages("feature_summary", feature=F, scope="code")
            full, all_ = self.pages("feature_summary", feature=F)
            shown, part = self.pages("feature_show", feature=F, commit="2")
            return code, text, full, all_, shown, part
        before = everything()
        self.assertEqual(before[3], quiet(*feature.DIFF, origin, tip, "--"))
        self.assertGreater(before[2]["diff_chars"], feature.PAGE)
        self.assertEqual(before[4]["attributes"]["source"], before[4]["commit"]["sha"])
        Path(".gitattributes").write_text("*.py -diff\n*.md -diff\n", encoding="utf-8")  # Never committed.
        self.assertIn("Binary files", quiet(*feature.DIFF, origin, tip, "--"))  # What plain Git says now.
        self.assertEqual(self.look("feature_summary", offset=0, feature=F), whole)
        self.assertEqual(everything(), before)
        Path(".gitattributes").unlink()
        info = Path(quiet("rev-parse", "--absolute-git-dir").strip()) / "info"
        info.mkdir(exist_ok=True)
        (info / "attributes").write_text("*.py -diff\n", encoding="utf-8")  # Git reads this one whatever is pinned.
        told = self.look("feature_summary", offset=0, feature=F)
        self.assertTrue(any("info/attributes" in gap for gap in told["gaps"]), told["gaps"])
        (info / "attributes").unlink()
        self.assertEqual(self.look("feature_summary", offset=0, feature=F), whole)


class HalfAnAuditTrail(Ended):
    def test_a_missing_request_or_response_is_not_a_refusal_and_not_silence(self):
        self.one()
        self.denied("feature_status", "도구명", answer=False, unknown=1)  # No form: the log is untouched by it.
        whole = self.look("feature_summary", offset=0, feature=F)
        forms = whole["approvals"]
        self.assertEqual((forms["plan"], forms["final"], whole["gaps"]), (ONCE, ONCE, []))
        self.assertEqual({k: v for k, v in forms["outcomes"]["final"].items() if v}, dict(approved=1))
        self.assertEqual([(e["what"], e["status"], e["action"]) for e in forms["evidence"]],
                         [("plan", "CONFIRMED", "accept"), ("final", "CONFIRMED", "accept")])
        self.assertEqual(forms["completion"], dict(recorded_phase="LOCAL_REVIEWED", final_record=True,
                                                   final_approval="CONFIRMED"))
        plan, final = (e["request_id"] for e in forms["evidence"])

        def without(rid, event):
            return self.changed("approvals.jsonl", lambda rows: [
                r for r in rows if not (r.get("request_id") == rid and r.get("event") == event)])

        for what, rid, index in (("final", final, 1), ("plan", plan, 0)):
            with self.subTest(what=what, missing="request"):
                view = without(rid, "request")
                forms = view["approvals"]
                self.assertEqual(forms[what], ZERO)  # Not counted: the request is not on record.
                proof = forms["evidence"][index]
                self.assertEqual((proof["status"], proof["request"], proof["response"], proof["approved"]),
                                 ("REQUEST_MISSING", False, True, True))
                self.assertTrue(any("요청 기록이 감사 로그에 없습니다" in gap for gap in view["gaps"]), view["gaps"])
                self.assertEqual((view["phase"], forms["completion"]["recorded_phase"]), ("LOCAL_REVIEWED",) * 2)
            with self.subTest(what=what, missing="response"):
                view = without(rid, "response")
                forms = view["approvals"]
                self.assertEqual(forms[what], dict(asked=1, approved=0, declined=0))  # Unknown is not declined.
                self.assertEqual({k: v for k, v in forms["outcomes"][what].items() if v}, dict(unanswered=1))
                proof = forms["evidence"][index]
                self.assertEqual((proof["status"], proof["request"], proof["response"], proof["approved"]),
                                 ("RESPONSE_MISSING", True, False, None))
                self.assertTrue(any("응답 기록이 감사 로그에 없습니다" in gap for gap in view["gaps"]), view["gaps"])
                self.assertEqual(view["phase"], "LOCAL_REVIEWED")
        self.assertEqual(without(final, "request")["approvals"]["completion"],
                         dict(recorded_phase="LOCAL_REVIEWED", final_record=True, final_approval="REQUEST_MISSING"))

    def test_declined_cancelled_and_unanswered_forms_are_told_apart(self):
        doc(A)
        self.begin([A])
        self.wave()
        self.land({A: "1"})
        for _ in range(3):
            self.denied("feature_accept", "취소", answer=False)
        self.call("feature_accept")

        def edit(rows):
            mine = [r for r in rows if r.get("event") == "response" and r.get("approved") is False][-3:]
            mine[0].update(action="decline", reason="declined")
            mine[1].update(action="cancel", reason="request_cancelled")
            return [r for r in rows if r is not mine[2]]
        forms = self.changed("approvals.jsonl", edit)["approvals"]
        self.assertEqual(forms["final"], dict(asked=4, approved=1, declined=2))
        self.assertEqual(forms["outcomes"]["final"], dict(approved=1, declined=1, cancelled=1, other=0, unanswered=1))
        self.assertEqual(forms["evidence"][-1]["status"], "CONFIRMED")


class AutomaticRuns(Ended):
    def test_a_missing_automation_log_is_not_zero_runs(self):
        whole = self.one()
        auto = whole["approvals"]["automation"]
        self.assertEqual((whole["approvals"]["auto_commits"], whole["approvals"]["integration_runs"]),
                         (dict(baseline=1, task=1, rejected=0), dict(passed=1, not_passed=0)))
        self.assertEqual((auto["status"], auto["log"], auto["recorded_elsewhere"], auto["missing_keys"], auto["missing_attempts"]),
                         ("COMPLETE", "present", dict(baseline=1, task=1, integrations_passed=1), [], []))

        view = self.changed("automation.jsonl", lambda rows: [])
        forms, auto = view["approvals"], view["approvals"]["automation"]
        self.assertEqual((forms["auto_commits"], forms["integration_runs"]),
                         (dict(baseline=0, task=0, rejected=0), dict(passed=0, not_passed=0)))  # What the log shows.
        self.assertEqual((auto["status"], auto["log"], auto["recorded_elsewhere"], auto["missing_keys"], len(auto["missing_attempts"])),
                         ("MISSING", "empty", dict(baseline=1, task=1, integrations_passed=1), ["AA-01-01", "baseline-01"], 1))
        self.assertTrue(any("자동 실행 기록" in gap and "0회로 볼 수 없습니다" in gap for gap in view["gaps"]), view["gaps"])
        self.assertEqual(view["history"][1]["verification"]["status"], "NO_EVIDENCE")
        self.assertEqual([r["sha"] for r in view["history"]], [r["sha"] for r in whole["history"]])

        view = self.changed("automation.jsonl", lambda rows: [r for r in rows if r.get("key") != "AA-01-01"])
        auto = view["approvals"]["automation"]
        self.assertEqual((view["approvals"]["auto_commits"], auto["status"], auto["missing_keys"], auto["missing_attempts"]),
                         (dict(baseline=1, task=0, rejected=0), "PARTIAL", ["AA-01-01"], []))
        view = self.changed("automation.jsonl", lambda rows: [r for r in rows if r.get("event") != "integrate"])
        auto = view["approvals"]["automation"]
        self.assertEqual((view["approvals"]["integration_runs"]["passed"], auto["status"], auto["missing_keys"],
                          len(auto["missing_attempts"])), (0, "PARTIAL", [], 1))
        self.assertTrue(any("일부" in gap for gap in view["gaps"]))

        # A recovery wrote one commit down twice: still one, and nothing is missing.
        view = self.changed("automation.jsonl", lambda rows: rows + [
            dict(next(r for r in rows if r.get("key") == "AA-01-01"), recovered=True)])
        self.assertEqual((view["approvals"]["auto_commits"], view["approvals"]["automation"]["status"], view["gaps"]),
                         (dict(baseline=1, task=1, rejected=0), "COMPLETE", []))

    def test_no_automatic_run_at_all_is_a_plain_zero(self):
        doc(E)
        with patch.object(feature.Feature, "journal", side_effect=ValueError("cut")):
            with self.assertRaises(ValueError):
                self.begin([E])
        self.call("feature_close")
        view = self.look("feature_summary", offset=0, feature=F)
        auto = view["approvals"]["automation"]
        self.assertEqual((view["approvals"]["auto_commits"], auto["status"], auto["recorded_elsewhere"]),
                         (dict(baseline=0, task=0, rejected=0), "NONE", dict(baseline=0, task=0, integrations_passed=0)))
        self.assertFalse(any("자동 실행 기록" in gap for gap in view["gaps"]), view["gaps"])


class OtherAssignments(Ended):
    def test_a_broken_assignment_of_something_else_changes_nothing_here(self):
        whole = self.one()
        self.assertEqual([(r["status"], r["tests"]) for r in whole["checks"]["feature_tests"]], [("PASS", 2)])
        stray = manager.project() / "batches" / "0123456789ab"
        stray.mkdir()
        (stray / "closed.json").write_text('{"id": "0123456789ab"}\n', encoding="utf-8")
        self.assertEqual(self.look("feature_summary", offset=0, feature=F), whole)
        with self.assertRaises(ValueError):  # Running work still refuses to go on over records it cannot read.
            awr.closed_tasks(manager.project())

    def test_one_broken_wave_keeps_the_evidence_of_the_other(self):
        doc(A)
        doc(B, (A,))
        self.begin([A, B])
        self.wave()
        self.land({A: "1"})
        self.wave()
        self.land({B: "2"})
        self.call("feature_accept")
        whole = self.look("feature_summary", offset=0, feature=F)
        self.assertEqual([r["status"] for r in whole["checks"]["feature_tests"]], ["PASS", "PASS"])
        second = whole["checks"]["wave_integrations"][1]["batch"]
        path = manager.project() / "batches" / second / "summary.json"
        hidden = path.with_name("summary.away")
        path.rename(hidden)
        try:
            view = self.call("feature_summary", offset=0, feature=F)
        finally:
            hidden.rename(path)
        self.assertEqual([(r["task"], r["status"], r["tests"]) for r in view["checks"]["feature_tests"]],
                         [(A, "PASS", 2), (B, "NO_EVIDENCE", None)])
        self.assertEqual({r["task"]: r["result"] for r in view["requirements"]["criteria"]},
                         {A: "SUITE_PASSED", B: "NO_EVIDENCE"})
        self.assertEqual([gap for gap in view["gaps"] if "보관 기록을 읽을 수 없습니다" in gap],
                         [f"종료한 배정 {second}의 보관 기록을 읽을 수 없습니다. 그 묶음의 기능 검사 결과를 확인하지 못했습니다."])


class FileAndFolder(unittest.TestCase):
    def test_a_file_and_a_folder_of_the_same_name_stay_in_their_own_scope(self):
        back = os.getcwd()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_AUTHOR_NAME="Offline",
                   GIT_AUTHOR_EMAIL="test@example.invalid", GIT_COMMITTER_NAME="Offline",
                   GIT_COMMITTER_EMAIL="test@example.invalid")
        with tempfile.TemporaryDirectory(prefix="awr-view-") as temp, patch.dict(os.environ, env, clear=True):
            os.chdir(temp)
            self.addCleanup(os.chdir, back)
            try:
                self.compare()
            finally:
                os.chdir(back)

    def compare(self):
        def git(*args):
            return subprocess.check_output(["git", *args]).decode("utf-8")
        git("init", "-q", "-b", "main")
        Path("keep.py").write_text("kept = 1\n")
        git("add", ".")
        git("commit", "-qm", "zero")
        shas = [git("rev-parse", "HEAD").strip()]
        Path("foo.py").write_text("".join(f"code {i}\n" for i in range(40)))
        Path("data.bin").write_bytes(b"\x00\x01\xff" * 9)
        Path(".gitattributes").write_text("*.txt -diff\n")
        Path("plain.txt").write_text("text that this commit itself marks as not to be diffed\n")
        git("add", ".")
        git("commit", "-qm", "one: a file")
        shas.append(git("rev-parse", "HEAD").strip())
        git("rm", "-q", "foo.py")
        Path("foo.py").mkdir()
        Path("foo.py/manual.md").write_text("".join(f"doc {i}\n" for i in range(25)))
        git("add", ".")
        git("commit", "-qm", "two: a folder of that name")
        shas.append(git("rev-parse", "HEAD").strip())
        zero, one, two = shas
        for old, new, code, docs in ((one, two, ("D", 0, 40), ("A", 25, 0)), (two, one, ("A", 40, 0), ("D", 0, 25))):
            files = feature_view._changes(old, new)
            self.assertEqual({f["path"]: (f["kind"], f["status"], f["added"], f["deleted"]) for f in files},
                             {"foo.py": ("code",) + code, "foo.py/manual.md": ("docs",) + docs})
            full = git(*feature.DIFF, old, new, "--")
            parts = ["diff --git " + part for part in full.split("diff --git ")[1:]]
            self.assertEqual(len(parts), 2)
            names = [f["path"] for f in files]
            got = {}
            for scope in ("code", "docs"):
                paths = [f["path"] for f in files if f["kind"] == scope]
                got[scope] = feature_view._patch(old, new, paths, names)[0]
            # Each scope holds its own file only, and together they are the whole diff.
            self.assertEqual(got["code"], next(p for p in parts if " b/foo.py\n" in p.split("\n", 1)[0] + "\n"))
            self.assertEqual(got["docs"], next(p for p in parts if "manual.md" in p.split("\n", 1)[0]))
            self.assertEqual(sorted(got.values()), sorted(parts))
            self.assertEqual(feature_view._patch(old, new, None, names)[0], full)
            for scope, sign, count in (("code", "+-"[code[0] == "D"], 40), ("docs", "+-"[docs[0] == "D"], 25)):
                body = [line for line in got[scope].splitlines() if line[:1] in "+-" and line[:3] not in ("+++", "---")]
                self.assertEqual((len(body), {line[0] for line in body}), (count, {sign}))
        # What a commit itself says about its files still holds: real binary content, and its own attributes.
        files = {f["path"]: f for f in feature_view._changes(zero, one)}
        self.assertEqual((files["data.bin"]["binary"], files["plain.txt"]["binary"], files["foo.py"]["binary"]),
                         (True, True, False))
        Path(".gitattributes").write_text("*.py -diff\n")  # The working folder says otherwise. It is not asked.
        self.assertEqual({f["path"]: f for f in feature_view._changes(zero, one)}, files)
        text = feature_view._patch(zero, one, None, list(files))[0]
        self.assertIn("+code 39", text)
        self.assertIn("Binary files /dev/null and b/plain.txt differ", text)
        self.assertEqual(subprocess.check_output(["git", "status", "--porcelain"]), b" M .gitattributes\n")


class EndedWire(unittest.TestCase):
    client = test_conversation.Conversation.client

    def test_stored_review_over_the_real_channel_whatever_the_folder_and_the_logs_hold(self):
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
                   GIT_AUTHOR_NAME="Offline", GIT_COMMITTER_NAME="Offline",
                   GIT_AUTHOR_EMAIL="test@example.invalid", GIT_COMMITTER_EMAIL="test@example.invalid")
        with tempfile.TemporaryDirectory(prefix="awr-review-fix-") as temp:
            repo = Path(temp) / "controller repo"
            (repo / "src").mkdir(parents=True)

            def git(*args):
                return subprocess.check_output(["git", "--no-optional-locks", *args], env=env, cwd=repo,
                                               stderr=subprocess.PIPE).decode()
            (repo / "proof.py").write_text("print('Ran 2 tests in 0.01s')\n", encoding="utf-8")
            (repo / "src/a.py").write_text("0\n", encoding="utf-8")
            git("init", "-q", "--template=", "-b", "main")
            git("add", ".")
            git("commit", "-qm", "foundation")
            (repo / "docs/awr").mkdir(parents=True)
            (repo / "docs/awr/AA-01.md").write_text(
                "# AA-01\n- [AC-01] value is positive\n- [AC-02] value is int\n- [EDIT] src/a.py\n- [DEPENDS] NONE\n",
                encoding="utf-8")
            spec = dict(feature="SIGN-01", goal="회원 가입", tasks=["AA-01"], files=["docs/awr/AA-01.md"],
                        commit_pattern="conventional", commit_source="제안", baseline_message="docs: add criteria",
                        limit=3, parallel_tests=False)
            with self.client(repo, env) as call:
                call("awr_setup", {"repo": "local", "checks": [], "test": ["python", "-B", "proof.py"]}, decision=True)
                spec["plan_id"] = json.loads(call("awr_feature_plan", spec))["plan_id"]
                call("awr_feature_start", spec, decision=True)
                lane = json.loads(call("awr_feature_next", {}))["assignments"][0]
                lane = dict(task=lane["task"], lease=lane["lease"])
                seen = json.loads(call("awr_lane_read", dict(lane, path="src/a.py")))["sha256"]
                call("awr_lane_write", dict(lane, path="src/a.py", expected=seen, text="1\n"))
                call("awr_lane_done", lane)
            with self.client(repo, env) as call:
                call("awr_batch_test", {})
                call("awr_feature_commit", {"task": "AA-01", "message": "feat: set a"})
                self.assertEqual(json.loads(call("awr_feature_integrate", {}))["phase"], "REVIEW")
                call("awr_feature_accept", {}, decision=True)
            ask = {"feature": "SIGN-01", "offset": 0}
            state = repo / ".git/awr-claude"
            with self.client(repo, env) as call:
                whole = json.loads(call("awr_feature_summary", ask))
                code = json.loads(call("awr_feature_summary", dict(ask, scope="code")))
                shown = json.loads(call("awr_feature_show", {"feature": "SIGN-01", "commit": "2"}))
                origin, tip = whole["origin"], whole["tip"]
                self.assertEqual((whole["diff"], code["diff"], shown["diff"]), (
                    git(*feature.DIFF, origin, tip, "--"), git(*feature.DIFF, origin, tip, "--", "src"),
                    git(*feature.DIFF, tip + "^", tip, "--")))
                self.assertEqual((whole["totals"]["by_kind"]["code"], whole["gaps"], whole["approvals"]["automation"]["status"]),
                                 (dict(files=1, added=1, deleted=1), [], "COMPLETE"))
                (repo / ".gitattributes").write_text("*.py -diff\n", encoding="utf-8")
                other = state / "batches" / "0123456789ab"
                other.mkdir()
                (other / "closed.json").write_text('{"id": "0123456789ab"}\n', encoding="utf-8")
                self.assertEqual(json.loads(call("awr_feature_summary", ask)), whole)
                self.assertEqual(json.loads(call("awr_feature_summary", dict(ask, scope="code"))), code)
                self.assertEqual(json.loads(call("awr_feature_show", {"feature": "SIGN-01", "commit": "2"})), shown)
                log = state / "audit" / "automation.jsonl"
                kept = log.read_bytes()
                log.write_bytes(b"")
                empty = json.loads(call("awr_feature_summary", ask))
                log.write_bytes(kept)
                self.assertEqual((empty["approvals"]["auto_commits"]["task"], empty["approvals"]["automation"]["status"],
                                  empty["approvals"]["automation"]["recorded_elsewhere"]),
                                 (0, "MISSING", dict(baseline=1, task=1, integrations_passed=1)))
                self.assertTrue(any("0회로 볼 수 없습니다" in gap for gap in empty["gaps"]))
                approvals = state / "audit" / "approvals.jsonl"
                kept = approvals.read_bytes()
                final = whole["approvals"]["evidence"][-1]["request_id"]
                approvals.write_bytes(b"".join(line for line in kept.splitlines(True) if not (
                    final.encode() in line and b'"event": "response"' in line)))
                half = json.loads(call("awr_feature_summary", ask))
                approvals.write_bytes(kept)
                self.assertEqual((half["approvals"]["final"], half["approvals"]["outcomes"]["final"]["unanswered"],
                                  half["phase"]), (dict(asked=1, approved=0, declined=0), 1, "LOCAL_REVIEWED"))
                self.assertEqual(json.loads(call("awr_feature_summary", ask)), whole)
            self.assertEqual(git("status", "--porcelain=v1"), "?? .gitattributes\n")


if __name__ == "__main__":
    unittest.main()
