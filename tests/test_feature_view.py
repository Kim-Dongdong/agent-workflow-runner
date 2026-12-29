"""The review of a Feature, at its end and long after it: real Git, stored records, nothing changed by looking."""
import contextlib
import hashlib
import io
import json
import os
import secrets
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import awr
import feature
import feature_view
import integration
import manager

if __package__:
    from .test_feature import A, B, C, D, E, F, FILE, Base, doc
else:
    from test_feature import A, B, C, D, E, F, FILE, Base, doc


def quiet(*args):
    return awr.git("--no-optional-locks", *args)


class Looking(Base):
    def call(self, op, answer=True, **args):
        """As the MCP channel does it: every form is written to the approval log, asked and answered."""
        write = manager.audit(self.home)

        def reply(msg):
            rid = reply.request_id = "awr-" + secrets.token_hex(12)
            write("awr_" + op, args, dict(event="request", request_id=rid, message_hash="0" * 64))
            self.forms.append((op, msg.split("\n")[:3], msg))
            said = answer(msg) if callable(answer) else answer
            write("awr_" + op, args, dict(event="response", request_id=rid, duration_ms=1, confirmed=said is True,
                                          action="accept" if said is True else "cancel", approved=said is True,
                                          reason="offline answer"))
            return said
        with contextlib.redirect_stdout(io.StringIO()):
            return manager.dispatch("awr_" + op, args, reply)

    def frozen(self):
        """Everything a query must leave alone. The index is read before any Git command runs."""
        folder = Path(quiet("rev-parse", "--absolute-git-dir").strip())
        index = hashlib.sha256((folder / "index").read_bytes()).hexdigest()
        kept = {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted((folder / "awr-claude").rglob("*")) if p.is_file()}
        return (index, kept, quiet("rev-parse", "HEAD"), quiet("symbolic-ref", "HEAD"), quiet("for-each-ref"),
                quiet("status", "--porcelain=v1", "--untracked-files=all"), quiet("worktree", "list"),
                quiet("stash", "list"), len(self.forms), sorted(p.name for p in self.home.parent.iterdir()))

    def look(self, op, **args):
        """A read-only tool: no form, no lock, and the repository exactly as before."""
        before = self.frozen()
        with patch.object(manager.parallel, "exclusive", side_effect=AssertionError("a query took the write lock")):
            result = self.call(op, answer=lambda _: self.fail("a query asked for an approval"), **args)
        self.assertEqual(self.frozen(), before, op)
        return result

    def refused(self, op, pattern, **args):
        before = self.frozen()
        self.denied(op, pattern, answer=lambda _: self.fail("a refused query asked for an approval"), **args)
        self.assertEqual(self.frozen(), before, op)

    def whole(self):
        """Three Tasks that start together, then one that needs all three. Ends at REVIEW."""
        for t in (A, B, C):
            doc(t)
        doc(D, (A, B, C))
        self.begin([A, B, C, D])
        self.wave()
        self.assertEqual(self.land({A: "1", B: "2", C: "3"})["phase"], "ACTIVE")
        self.wave()
        self.assertEqual(self.land({D: "4"})["phase"], "REVIEW")
        return self.look("feature_summary", offset=0)

    def pages(self, op, **args):
        first = self.look(op, offset=0, **args)
        text, page = first["diff"], first
        while page["next_offset"] is not None:
            self.assertFalse(page["complete"])
            page = self.look(op, offset=page["next_offset"], review_id=first["review_id"], **args)
            self.assertEqual((page["offset"], page["review_id"]), (len(text), first["review_id"]))
            text += page["diff"]
        self.assertEqual((page["complete"], page["read_through"], len(text)), (True, first["diff_chars"], first["diff_chars"]))
        return first, text


class ReviewMaterial(Looking):
    def test_every_commit_its_parents_files_and_checks_match_git_and_the_records(self):
        view = self.whole()
        origin, tip = self.origin, awr.head()
        self.assertEqual((view["feature"], view["phase"], view["origin"], view["tip"], view["active"]),
                         (F, "REVIEW", origin, tip, True))
        self.assertIn("아직 승인 전", view["meaning"])
        history = view["history"]
        graph = {line.split()[0]: line.split()[1:] for line in quiet("rev-list", "--parents", f"{origin}..{tip}").splitlines()}
        self.assertEqual({r["sha"] for r in history}, set(graph))  # Every commit, none twice.
        self.assertEqual([r["n"] for r in history], list(range(1, 8)))
        self.assertEqual([(r["role"], r.get("task")) for r in history], [
            ("baseline", None), ("task", A), ("task", B), ("task", C), ("merge", None), ("merge", None), ("task", D)])
        number = {r["sha"]: r["n"] for r in history}
        for row in history:
            self.assertEqual([p["sha"] for p in row["parents"]], graph[row["sha"]])
            for parent in row["parents"]:  # A parent is the base or an earlier row.
                self.assertTrue(parent["base"] or parent["n"] < row["n"], row)
                self.assertEqual(parent["n"], number.get(parent["sha"]))
            self.assertEqual(row["subject"], quiet("log", "-1", "--format=%s", row["sha"]).strip())
            first = graph[row["sha"]][0]
            self.assertEqual(row["compared_with"], first)
            self.assertEqual([f["path"] for f in row["files"]],
                             quiet("diff", "--name-only", "--no-renames", first, row["sha"]).splitlines())
            counted = [tuple(line.split("\t")) for line in quiet("diff", "--numstat", "--no-renames", first, row["sha"]).splitlines()]
            self.assertEqual([(str(f["added"]), str(f["deleted"]), f["path"]) for f in row["files"]], counted)
            shown, text = self.pages("feature_show", commit=str(row["n"]))
            self.assertEqual(text, quiet(*feature.DIFF, first, row["sha"], "--"))
            self.assertEqual((shown["commit"], shown["of"]), (row, 7))
            self.assertEqual(self.look("feature_show", commit=row["sha"][:9])["commit"]["n"], row["n"])
        base, a, b, c, one, two, d = history
        self.assertEqual((base["holds_criteria_of"], base["record"]["matches_git"]), ([A, B, C, D], True))
        self.assertEqual([f["kind"] for f in base["files"]], ["docs"] * 4)
        for row in (a, b, c):  # Started together from the criteria commit. The order of rows is not a dependency.
            self.assertEqual(([p["n"] for p in row["parents"]], row["wave"], len(row["started_together_with"])), ([1], 1, 2))
            self.assertEqual(row["verification"], dict(row["verification"], kind="feature_test", exit_code=0, tests=2))
            self.assertEqual((row["record"]["matches_git"], row["record"]["recovered"]), (True, False))
            self.assertNotIn("integration", row)
        self.assertIn("선행 작업인 것은 아니다", view["history_reading"])
        # A merge shows both parents and is compared with the first. Only the last one of a wave was tested.
        self.assertEqual((one["joins"], one["combined"], [p["n"] for p in one["parents"]]), (B, [A, B], [2, 3]))
        self.assertEqual((two["joins"], two["combined"], [p["n"] for p in two["parents"]]), (C, [A, B, C], [5, 4]))
        self.assertEqual((one["comparison"], two["comparison"], a["comparison"]), ("first_parent",) * 2 + ("parent",))
        self.assertEqual((one["verification"]["status"], "integration" in one), ("NOT_APPLICABLE", False))
        self.assertEqual(two["integration"], dict(two["integration"], wave=1, tasks=[A, B, C], tests=5, exit_code=0, final=False))
        self.assertEqual(([f["path"] for f in one["files"]], [f["path"] for f in two["files"]]), ([FILE[B]], [FILE[C]]))
        self.assertEqual((d["wave"], d["integration"]["final"], d["integration"]["tests"], [p["n"] for p in d["parents"]]),
                         (2, True, 5, [6]))
        self.assertEqual(view["plan"]["dependencies"][D], [A, B, C])
        self.assertEqual(view["plan"]["revisions"][0]["waiting"][D][0]["kind"], "dependency")

        # The whole change is one diff from the base to the candidate. Merges would count the same lines twice.
        totals = view["totals"]
        net = [line.split("\t") for line in quiet("diff", "--numstat", "--no-renames", origin, tip).splitlines()]
        self.assertEqual((totals["commits"], totals["merges"], totals["files"], totals["new_files"]), (7, 2, 8, 4))
        self.assertEqual((totals["added"], totals["deleted"]), (sum(int(a) for a, _, _ in net), sum(int(d) for _, d, _ in net)))
        self.assertEqual({k: v["files"] for k, v in totals["by_kind"].items()}, dict(code=4, tests=0, docs=4, other=0))
        self.assertEqual((totals["by_kind"]["code"]["added"], totals["by_kind"]["code"]["deleted"]), (4, 4))
        self.assertGreater(sum(r["added"] for r in history), totals["added"])
        self.assertEqual(sum(r["added"] for r in history if r["role"] != "merge"), totals["added"])
        _, text = self.pages("feature_summary")
        self.assertEqual(text, quiet(*feature.DIFF, origin, tip, "--"))
        _, code = self.pages("feature_summary", scope="code")
        self.assertEqual(code, quiet(*feature.DIFF, origin, tip, "--", "src"))
        self.assertNotIn("docs/awr", code)
        _, docs = self.pages("feature_summary", scope="docs")
        self.assertEqual(docs, quiet(*feature.DIFF, origin, tip, "--", "docs"))
        self.assertEqual(self.look("feature_summary", offset=0, scope="tests")["diff_chars"], 0)

        # Criteria are named with their Task. A passed suite is not a criterion confirmed one by one.
        need = view["requirements"]
        self.assertEqual([r["id"] for r in need["criteria"]], [f"{t}/AC-0{i}" for t in (A, B, C, D) for i in (1, 2)])
        self.assertEqual({r["result"] for r in need["criteria"]}, {"SUITE_PASSED"})
        self.assertEqual([(r["path"], r["commit"]) for r in need["by_task"][B]["code"]], [(FILE[B], 3), (FILE[B], 5)])
        checks = view["checks"]
        self.assertEqual([(r["task"], r["status"], r["tests"]) for r in checks["feature_tests"]],
                         [(t, "PASS", 2) for t in (A, B, C, D)])
        self.assertEqual([(w["tasks"], w["tests"], w["final"], w["earlier_attempts"]) for w in checks["wave_integrations"]],
                         [([A, B, C], 5, False, []), ([D], 5, True, [])])
        self.assertEqual((checks["final_integration"]["wave"], checks["ci"]["status"], checks["independent_review"]["status"]),
                         (2, "NOT_APPLICABLE", "NOT_APPLICABLE"))
        self.assertIn("더해", checks["counting"])

        # Forms: the setup apart, one plan, nothing per Task, no final approval yet.
        forms = view["approvals"]
        self.assertEqual(forms["setup"], dict(asked=1, approved=1, declined=0))
        self.assertEqual(forms["plan"], dict(asked=1, approved=1, declined=0))
        for group in ("plan_change", "task_commit", "intervention", "external", "final", "stop"):
            self.assertEqual(forms[group], dict(asked=0, approved=0, declined=0), group)
        self.assertEqual((forms["auto_commits"], forms["integration_runs"], forms["unverified"]),
                         (dict(baseline=1, task=4, rejected=0), dict(passed=2, not_passed=0), 0))
        self.assertEqual(view["gaps"], [])
        self.assertEqual(self.look("feature_summary", offset=0), view)  # The same candidate, the same numbers.

        # Showing is not approving. An approval names what was reviewed, and a different target opens no form.
        ahead = view["next"]
        self.assertEqual((ahead["state"], ahead["stop_after_showing"], ahead["outcome"]), ("REVIEW", True, "LOCAL_REVIEWED"))
        seen = ahead["final_approval"]["pass_back"]
        self.assertEqual(seen, dict(feature=F, review_id=view["review_id"], origin=origin, tip=tip))
        self.assertEqual(self.asked(), ["setup", "feature_start"])
        self.refused("feature_accept", "방금 검토한 대상과 현재 대상이 다릅니다.*후보", **dict(seen, tip=origin))
        self.refused("feature_accept", "검토 식별자", **dict(seen, review_id="0" * 64))
        self.refused("feature_accept", "승인창을 열지 않았습니다", **dict(seen, feature=A))
        self.refused("feature_show", "이력.*속한 커밋이 아닙니다", commit=origin)
        self.refused("feature_show", "1번부터 7번까지", commit="8")
        self.assertEqual(self.asked(), ["setup", "feature_start"])
        final = self.call("feature_accept", **seen)
        self.assertEqual((final["phase"], final["review_id"], final["tip"]), ("LOCAL_REVIEWED", view["review_id"], tip))

        # Ended: found by its ID from its own records, the same commits and numbers, and now one final approval.
        self.refused("feature_summary", "진행 중인 Feature가 없습니다", offset=0)
        listed = self.look("feature_list")
        self.assertEqual((listed["active"], listed["count"]), (None, 1))
        self.assertEqual({k: listed["features"][0][k] for k in ("n", "feature", "goal", "phase", "tip", "origin", "official",
                                                               "active", "ended_at", "incomplete")},
                         dict(n=1, feature=F, goal="회원 가입", phase="LOCAL_REVIEWED", tip=tip, origin=origin,
                              official=False, active=False, ended_at=final["at"], incomplete=0))
        after = self.look("feature_summary", offset=0, feature=F)
        for part in ("history", "totals", "requirements", "checks", "review_id", "files", "diff", "plan", "net_files"):
            self.assertEqual(after[part], view[part], part)
        self.assertEqual((after["phase"], after["active"], after["ended_at"], after["gaps"]),
                         ("LOCAL_REVIEWED", False, final["at"], []))
        self.assertIn("공식 채택 아님", after["meaning"])
        self.assertEqual((after["approvals"]["plan"], after["approvals"]["final"], after["approvals"]["setup"]),
                         (dict(asked=1, approved=1, declined=0),) * 3)
        self.assertEqual((after["next"]["state"], after["next"]["read_only"]), ("LOCAL_REVIEWED", True))
        third = self.look("feature_show", feature=F, commit="3", review_id=view["review_id"])
        self.assertEqual((third["commit"], third["diff"]), (b, quiet(*feature.DIFF, base["sha"], b["sha"], "--")))
        past = self.look("feature_status", feature=F)
        self.assertEqual((past["phase"], past["ended"], past["approvals"]), ("LOCAL_REVIEWED", True, after["approvals"]))
        self.assertEqual(self.call("feature_status"), {"feature": None, "ended": {F: "LOCAL_REVIEWED"}})
        self.refused("feature_accept", "진행 중인 Feature가 없습니다", **seen)  # Never opened again.
        self.refused("feature_summary", "기록이 이 저장소에 없습니다", offset=0, feature="NONE-99")

    def test_a_file_changed_again_and_changed_back_is_shown_step_by_step_and_counted_once(self):
        for t in (A, B, C):
            doc(t)
        self.begin([A, B, C])
        self.wave()
        for t, value in ((A, "1"), (B, "7"), (C, "3")):
            self.submit(t, value)
        self.call("batch_test")
        for t in (A, B, C):
            self.call("feature_commit", task=t, message=f"feat: implement {t.lower()}")

        def failing(base_sha, candidates, test, env, feature=False):
            return dict(status="TEST_FAILED", base_sha=base_sha, candidates=dict(candidates), merged_tree=None,
                        conflicts=[], exit_code=1, elapsed_seconds=0.1, reason="combined check failed", tests=3)
        for value, seconds in (("5", 0), ("7", 10)):  # The second fix puts the first content back.
            with patch.object(integration, "integrate", side_effect=failing):
                self.assertEqual(self.call("feature_integrate")["status"], "TEST_FAILED")
            assigned = self.call("fix", task=B, ac="AC-02", evidence="combined check", hypothesis="constant", seconds=seconds)
            self.keys[B]["lease"] = assigned["lease"]
            self.submit(B, value)
            self.call("batch_test")
            self.call("feature_commit", task=B, message=f"fix: set b to {value}")
        self.assertEqual(self.call("feature_integrate")["phase"], "REVIEW")
        # A recovery wrote one commit down a second time. It is still one commit.
        log = manager.project() / "audit" / "automation.jsonl"
        lines = log.read_text(encoding="utf-8").splitlines()
        again = next(json.loads(line) for line in lines if '"key": "BB-01-02"' in line)
        log.write_text("\n".join(lines + [json.dumps(dict(again, recovered=True))]) + "\n", encoding="utf-8")

        view = self.look("feature_summary", offset=0)
        steps = [r for r in view["history"] if r.get("task") == B]
        self.assertEqual([(r["role"], r["seq"], r["of"], r["subject"]) for r in steps], [
            ("task", 1, 3, "feat: implement bb-01"), ("followup", 2, 3, "fix: set b to 5"), ("followup", 3, 3, "fix: set b to 7")])
        self.assertEqual([r["n"] for r in steps], [3, 4, 5])  # One Task's commits stay together, parents first.
        texts = [self.look("feature_show", commit=str(r["n"]))["diff"] for r in steps]
        for text, (old, new) in zip(texts, (("0", "7"), ("7", "5"), ("5", "7"))):
            self.assertEqual([line for line in text.splitlines() if line[:1] in "+-" and line[:3] not in ("+++", "---")],
                             ["-" + old, "+" + new])
        self.assertEqual([(r["added"], r["deleted"]) for r in steps], [(1, 1)] * 3)
        whole = next(f for f in view["net_files"] if f["path"] == FILE[B])
        self.assertEqual((whole["added"], whole["deleted"]), (1, 1))  # Net: 0 became 7. The detour is not added up.
        self.assertEqual((view["totals"]["commits"], view["totals"]["merges"], view["totals"]["by_kind"]["code"]["added"]),
                         (8, 2, 3))
        told = view["revisions"]
        self.assertEqual(list(told), [B])
        self.assertEqual([(e["what"], e["stage"]) for e in told[B]], [
            ("commit", "initial"), ("integration", "failure"), ("fix_request", "fix_request"), ("commit", "followup"),
            ("integration", "failure"), ("fix_request", "fix_request"), ("commit", "followup"), ("integration", "recheck")])
        self.assertEqual([e["commit"] for e in told[B] if e["what"] == "commit"], [3, 4, 5])
        failure = told[B][1]
        self.assertEqual((failure["status"], failure["reason"], failure["tests"]), ("TEST_FAILED", "combined check failed", 3))
        self.assertEqual((told[B][2]["ac"], told[B][2]["approved"]), ("AC-02", True))
        self.assertNotIn("combined check", json.dumps(told[B][2]))  # The fix text is not in the audit, and not invented.
        wave = view["checks"]["wave_integrations"][0]
        self.assertEqual(([a["status"] for a in wave["earlier_attempts"]], wave["status"], wave["final"]),
                         (["TEST_FAILED"] * 2, "PASS", True))
        forms = view["approvals"]
        self.assertEqual((forms["auto_commits"], forms["integration_runs"], forms["commit_conflicts"]),
                         (dict(baseline=1, task=5, rejected=0), dict(passed=1, not_passed=2), []))
        self.assertEqual((forms["intervention"], forms["plan"]["asked"]), (dict(asked=2, approved=2, declined=0), 1))
        self.assertEqual(self.call("feature_status")["approvals"]["auto_commits"], 5)
        self.assertEqual(view["gaps"], [])


class EndedFeatures(Looking):
    def other(self, name, tasks, answer=True):
        args = self.spec(tasks, feature=name, goal="다음 기능 " + name, baseline_message="docs: add more criteria")
        plan = self.call("feature_plan", **args)
        self.assertEqual(plan["blockers"], [])
        return self.call("feature_start", answer=answer, **dict(args, plan_id=plan["plan_id"]))

    def test_an_ended_feature_reads_the_same_whatever_happens_after_it(self):
        doc(A)
        doc(B)
        self.begin([A, B])
        self.wave()
        self.land({A: "1", B: "2"})
        self.denied("feature_accept", "취소", answer=False)
        final = self.call("feature_accept")
        first = self.look("feature_summary", offset=0, feature=F)
        self.assertEqual((first["approvals"]["final"], first["approvals"]["plan"]),
                         (dict(asked=2, approved=1, declined=1), dict(asked=1, approved=1, declined=0)))
        self.assertEqual((first["phase"], first["tip"], first["review_id"]), ("LOCAL_REVIEWED", final["tip"], final["review_id"]))
        show = self.look("feature_show", feature=F, commit="2")

        # A second Feature, with forms of its own: a declined plan, a plan, a fix, a declined final approval.
        doc(C)
        self.denied("feature_start", "취소", answer=False, **self.pending("NEXT-02", [C]))
        self.other("NEXT-02", [C])
        self.wave()
        self.submit(C, "9")
        self.call("batch_test")
        assigned = self.call("fix", task=C, ac="AC-01", evidence="value", hypothesis="constant", seconds=0)
        self.keys[C]["lease"] = assigned["lease"]
        self.assertEqual(self.land({C: "3"})["phase"], "REVIEW")
        self.denied("feature_accept", "취소", answer=False)
        pointer = manager.project() / "features" / "active.json"
        self.assertEqual(self.look("feature_summary", offset=0, feature=F), first)  # Not one count moved.
        self.assertEqual(self.look("feature_show", feature=F, commit="2"), show)
        self.assertEqual(json.loads(pointer.read_text(encoding="utf-8")), {"id": "NEXT-02"})
        listed = self.look("feature_list")
        self.assertEqual((listed["active"], [(r["n"], r["feature"], r["phase"], r["active"]) for r in listed["features"]]),
                         ("NEXT-02", [(1, F, "LOCAL_REVIEWED", False), (2, "NEXT-02", "REVIEW", True)]))
        now = self.look("feature_summary", offset=0)  # Without an ID it is still the open Feature.
        self.assertEqual((now["feature"], now["origin"], now["approvals"]["intervention"], now["approvals"]["final"]),
                         ("NEXT-02", final["tip"], dict(asked=1, approved=1, declined=0), dict(asked=1, approved=0, declined=1)))
        self.assertEqual((now["approvals"]["plan"], now["approvals"]["setup"]),
                         (dict(asked=1, approved=1, declined=0),) * 2)
        self.assertEqual(self.call("feature_status")["feature"], "NEXT-02")
        self.refused("feature_accept", "지금 진행 중인 Feature는 NEXT-02", feature=F)
        self.refused("feature_show", "속한 커밋이 아닙니다", feature=F, commit=now["tip"])

        # Stopped after it had a candidate, then one stopped before its criteria commit.
        self.call("feature_close")
        doc(E)
        with patch.object(feature.Feature, "journal", side_effect=ValueError("cut")):
            with self.assertRaises(ValueError):
                self.other("LAST-03", [E])
        self.call("feature_close")
        listed = self.look("feature_list")
        self.assertEqual([(r["feature"], r["phase"], r["has_candidate"], bool(r["ended_at"])) for r in listed["features"]], [
            (F, "LOCAL_REVIEWED", True, True), ("NEXT-02", "CLOSED", True, True), ("LAST-03", "CLOSED", False, True)])
        self.assertEqual(listed["active"], None)
        stopped = self.look("feature_summary", offset=0, feature="NEXT-02")
        self.assertEqual((stopped["phase"], stopped["tip"], len(stopped["history"]), stopped["approvals"]["stop"],
                          stopped["approvals"]["final"]),
                         ("CLOSED", now["tip"], 2, dict(asked=1, approved=1, declined=0), dict(asked=1, approved=0, declined=1)))
        self.assertIn("최종 승인 기록 없음", stopped["meaning"])
        early = self.look("feature_summary", offset=0, feature="LAST-03")
        self.assertEqual((early["phase"], early["tip"], early["history"], early["diff"], early["totals"]["commits"]),
                         ("CLOSED", None, [], "", 0))
        self.assertTrue(any("후보 커밋이 없습니다" in gap for gap in early["gaps"]))
        self.assertEqual(early["approvals"]["plan"]["approved"], 1)
        self.refused("feature_show", "보여 줄 수 없습니다", feature="LAST-03", commit="1")

        # Branches and task folders may go. The stored base and candidate are still read, not the current HEAD.
        awr.git("switch", "-q", "main")
        for line in awr.git("worktree", "list", "--porcelain").splitlines():
            if line.startswith("worktree ") and "/.awr-" in line.replace("\\", "/"):
                awr.git("worktree", "remove", "--force", line[9:])
        for name in awr.git("for-each-ref", "--format=%(refname:short)", "refs/heads/awr").split():
            awr.git("branch", "-q", "-D", name)
        self.assertEqual(awr.head(), self.origin)
        self.assertEqual(self.look("feature_summary", offset=0, feature=F), first)
        self.assertEqual(self.look("feature_show", feature=F, commit="2"), show)

    def pending(self, name, tasks):
        args = self.spec(tasks, feature=name, goal="다음 기능 " + name, baseline_message="docs: add more criteria")
        return dict(args, plan_id=self.call("feature_plan", **args)["plan_id"])

    def test_official_acceptance_is_told_apart_and_names_each_criterion(self):
        doc(A)
        doc(B)
        self.begin([A, B], local=False)
        self.wave()
        self.land({A: "1", B: "2"})
        before = self.look("feature_summary", offset=0)
        self.assertEqual((before["checks"]["ci"]["status"], before["checks"]["independent_review"]["status"],
                          {r["result"] for r in before["requirements"]["criteria"]}), ("NOT_RUN", "NOT_RUN", {"SUITE_PASSED"}))
        self.call("feature_review", pr=7)
        self.call("feature_accept")
        view = self.look("feature_summary", offset=0, feature=F)
        self.assertEqual((view["phase"], view["official"], view["merged"]), ("ACCEPTED", True, False))
        self.assertIn("실제 병합·배포와 별개", view["meaning"])
        checks = view["checks"]
        self.assertEqual((checks["ci"]["status"], checks["ci"]["pr"], checks["ci"]["rechecked_at_final"],
                          checks["independent_review"]["status"]), ("PASS", 7, True, "PASS"))
        self.assertEqual({(r["result"], r["basis"]) for r in view["requirements"]["criteria"]},
                         {("CONFIRMED", "독립 평가가 이 기준을 개별로 판정")})
        self.assertEqual((view["approvals"]["external"], view["approvals"]["final"]),
                         (dict(asked=1, approved=1, declined=0),) * 2)
        self.assertEqual(self.look("feature_list")["features"][0]["official"], True)
        self.assertEqual(view["gaps"], [])


class LongAndBroken(Looking):
    def test_pages_join_to_the_git_diff_and_a_changed_candidate_is_not_read_on(self):
        doc(A)
        self.begin([A])
        self.wave()
        long = "".join(f"line {i:05d} of a long module\n" for i in range(2600))
        self.assertEqual(self.land({A: long.rstrip("\n")})["phase"], "REVIEW")
        tip = awr.head()
        first, text = self.pages("feature_summary")
        self.assertGreater(first["diff_chars"], feature.PAGE)
        self.assertEqual(text, quiet(*feature.DIFF, self.origin, tip, "--"))
        self.assertEqual((first["read_through"], first["complete"]), (feature.PAGE, False))
        shown, text = self.pages("feature_show", commit="2", path=FILE[A])
        self.assertEqual(text, quiet(*feature.DIFF, tip + "^", tip, "--"))
        self.refused("feature_show", "바뀐 파일이 아닙니다", commit="2", path="proof.py")
        self.refused("feature_summary", "offset이 diff 길이를 넘습니다", offset=first["diff_chars"] + 1)

        # The candidate moves while the reader is between two pages.
        doc(B)
        self.call("feature_amend", tasks=[B], files=["docs/awr/BB-01.md"], baseline_message="docs: add bb criteria")
        self.refused("feature_summary", "검토 대상이 처음 조회한 때와 다릅니다", offset=first["next_offset"],
                     review_id=first["review_id"])
        self.refused("feature_show", "처음부터 다시 조회", commit="2", review_id=first["review_id"])
        self.refused("feature_accept", "지금 단계", **first["next"]["final_approval"]["pass_back"])
        self.wave()
        self.land({B: "2"})
        again = self.look("feature_summary", offset=0)
        self.assertNotEqual(again["review_id"], first["review_id"])
        self.assertEqual([r["sha"] for r in again["history"][:2]], [r["sha"] for r in first["history"]])
        self.assertEqual([(r["role"], r.get("revision")) for r in again["history"]],
                         [("baseline", 1), ("task", None), ("baseline", 2), ("task", None)])
        self.assertEqual((again["plan"]["revisions"][1]["base"], again["approvals"]["plan_change"]),
                         (tip, dict(asked=1, approved=1, declined=0)))
        self.refused("feature_accept", "방금 검토한 대상과 현재 대상이 다릅니다", **first["next"]["final_approval"]["pass_back"])

    def test_missing_objects_checks_and_audit_lines_are_named_not_filled_in(self):
        doc(A)
        doc(B)
        self.begin([A, B])
        self.wave()
        self.land({A: "1", B: "2"})
        self.call("feature_accept")
        whole = self.look("feature_summary", offset=0, feature=F)
        self.assertEqual(whole["gaps"], [])
        root = manager.project()

        def without(path):
            """Look with one stored thing away, then put it back."""
            hidden = path.with_name(path.name + ".away")
            path.rename(hidden)
            try:
                return self.call("feature_summary", offset=0, feature=F), self.call("feature_list")["features"][0]
            finally:
                hidden.rename(path)

        tip = whole["tip"]
        view, card = without(root.parent / "objects" / tip[:2] / tip[2:])
        self.assertTrue(any(f"후보 커밋 {tip[:7]}의 객체가 이 저장소에 없습니다" in gap for gap in view["gaps"]))
        self.assertEqual((view["history"], view["diff"], view["tip"], view["phase"], card["incomplete"] > 0),
                         ([], "", tip, "LOCAL_REVIEWED", True))
        self.assertEqual(view["tasks"][A]["commits"], whole["tasks"][A]["commits"])  # What the records still say.
        self.assertEqual(view["approvals"], whole["approvals"])

        batch = whole["checks"]["wave_integrations"][0]["batch"]
        view, _ = without(root / "batches" / batch / "summary.json")
        self.assertEqual([r["status"] for r in view["checks"]["feature_tests"]], ["NO_EVIDENCE"] * 2)
        self.assertEqual({r["result"] for r in view["requirements"]["criteria"]}, {"NO_EVIDENCE"})
        self.assertTrue(any("보관 기록을 읽을 수 없습니다" in gap for gap in view["gaps"]))
        self.assertEqual(view["history"], whole["history"])

        view, _ = without(root / "audit" / "approvals.jsonl")
        self.assertEqual((view["approvals"]["recorded"], view["approvals"]["plan"]["asked"], view["approvals"]["final"]["asked"]),
                         (False, 0, 0))
        for part in ("계획 1차의 승인 기록을 감사 로그에서 확인할 수 없습니다", "최종 승인의 요청·응답 기록"):
            self.assertTrue(any(part in gap for gap in view["gaps"]), part)

        view, _ = without(root / "audit" / "automation.jsonl")
        self.assertEqual(view["approvals"]["auto_commits"], dict(baseline=0, task=0, rejected=0))
        self.assertEqual({r["verification"]["status"] for r in view["history"] if r["role"] == "task"}, {"NO_EVIDENCE"})
        self.assertEqual([r["sha"] for r in view["history"]], [r["sha"] for r in whole["history"]])  # Git still has them.

        view, _ = without(root / "features" / F / "commits" / "AA-01-01.result.json")
        self.assertTrue(any("자동 커밋 기록이 없습니다" in gap for gap in view["gaps"]))
        view, card = without(root / "features" / F / "final.json")
        self.assertTrue(any("최종 승인 기록(final.json)이 없습니다" in gap for gap in view["gaps"]))
        self.assertEqual((view["phase"], card["phase"]), ("LOCAL_REVIEWED",) * 2)

        # A request that belongs to no known Feature, inside the window, is not counted for this one.
        log = root / "audit" / "approvals.jsonl"
        kept = log.read_text(encoding="utf-8")
        rows = [json.loads(line) for line in kept.splitlines()]
        stray = dict(next(r for r in rows if r.get("operation") == "feature_accept"), request_id="stray", operation="fix",
                     tool="awr_fix", task_id="ZZ-99")
        rows.insert(len(rows) - 2, stray)
        log.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
        view = self.call("feature_summary", offset=0, feature=F)
        self.assertEqual((view["approvals"]["unverified"], view["approvals"]["intervention"]["asked"],
                          view["approvals"]["final"]), (1, 0, whole["approvals"]["final"]))
        self.assertTrue(any("귀속을 확인할 수 없는 승인 요청 1건" in gap for gap in view["gaps"]))
        log.write_text(kept, encoding="utf-8")
        self.assertEqual(self.look("feature_summary", offset=0, feature=F), whole)


class Changes(unittest.TestCase):
    def test_binary_other_encodings_deletions_renames_and_kinds(self):
        back = os.getcwd()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_AUTHOR_NAME="Offline",
                   GIT_AUTHOR_EMAIL="test@example.invalid", GIT_COMMITTER_NAME="Offline",
                   GIT_COMMITTER_EMAIL="test@example.invalid")
        with tempfile.TemporaryDirectory(prefix="awr-view-") as temp, patch.dict(os.environ, env, clear=True):
            os.chdir(temp)
            self.addCleanup(os.chdir, back)
            self.compare(lambda *args: subprocess.check_output(["git", *args]).decode("utf-8", "replace").strip())
            os.chdir(back)  # Before the folder is removed.
        for path, expected in {
                "src/textkit/slug.py": "code", "tests/test_slug.py": "tests", "src/test/java/App.java": "tests",
                "web/cart.spec.ts": "tests", "pkg/cart_test.go": "tests", "docs/awr/TEXT-01.md": "docs",
                "README.md": "docs", "LICENSE": "docs", "pyproject.toml": "other", "Makefile": "other",
                "tools/check.py": "code", ".github/workflows/ci.yml": "other", "conftest.py": "tests"}.items():
            self.assertEqual(feature_view.kind(path), expected, path)

    def compare(self, git):
        if True:
            def unused(*args):
                return subprocess.check_output(["git", *args]).decode("utf-8", "replace").strip()
            git("init", "-q", "-b", "main")
            Path("old name.py").write_bytes(b"".join(b"line %d\n" % i for i in range(30)))
            Path("gone.txt").write_bytes(b"bye\n")
            git("add", ".")
            git("commit", "-qm", "one")
            one = git("rev-parse", "HEAD")
            git("mv", "old name.py", "new name.py")
            git("rm", "-q", "gone.txt")
            Path("logo.bin").write_bytes(b"\x00\x01\xff\xfe" * 20)
            Path("latin.py").write_bytes("caf\u00e9 = 1\n".encode("latin-1"))
            git("add", ".")
            git("commit", "-qm", "two")
            two = git("rev-parse", "HEAD")
            files = {f["path"]: f for f in feature_view._changes(one, two)}
            self.assertEqual({p: (f["status"], f["binary"], f["added"], f["deleted"]) for p, f in files.items()}, {
                "gone.txt": ("D", False, 0, 1), "latin.py": ("A", False, 1, 0), "logo.bin": ("A", True, 0, 0),
                "new name.py": ("A", False, 30, 0), "old name.py": ("D", False, 0, 30)})
            text, replaced = feature_view._patch(one, two)
            self.assertTrue(replaced)
            self.assertIn("caf\ufffd = 1", text)
            self.assertIn("Binary files /dev/null and b/logo.bin differ", text)
            self.assertEqual(feature_view._patch(one, two, ["gone.txt"]), (git(*feature.DIFF, one, two, "--", "gone.txt") + "\n", False))
            self.assertEqual(feature_view._patch(one, two, []), ("", False))
            self.assertEqual(feature_view._changes(one, "0" * 40), None)
            self.assertEqual(feature_view._patch("0" * 40, two), (None, False))
            status = subprocess.check_output(["git", "status", "--porcelain"])
            self.assertEqual(status, b"")


if __name__ == "__main__":
    unittest.main()
