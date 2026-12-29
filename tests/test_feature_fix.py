"""Faults found after FEATURE-WORKFLOW-01: files changed after the plan approval, a commit message
rewritten by a hook, and an automatic commit counted twice after a cut. Real Git, hooks and cuts."""
import json
import os
from pathlib import Path
from unittest.mock import patch

import awr
import feature
import manager

if __package__:
    from .test_feature import A, B, BRANCH, Base, C, E, F, FILE, doc
else:
    from test_feature import A, B, BRANCH, Base, C, E, F, FILE, doc

TEST = {t: f"tests/test_{t[0].lower()}.py" for t in (A, B, C, E)}
BODY = "import unittest\n\n\nclass Public(unittest.TestCase):\n    def test_value(self):\n        self.assertTrue(True)\n"


def criteria(task):
    doc(task, extra=f"- [LOCK] {TEST[task]}\n")
    Path("tests").mkdir(exist_ok=True)
    Path(TEST[task]).write_text(BODY)
    return [f"docs/awr/{task}.md", TEST[task]]


class Faults(Base):
    def hook(self, name, body):
        path = Path(awr.git("rev-parse", "--path-format=absolute", "--git-common-dir").strip()) / "hooks" / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"#!/bin/sh\n" + body.encode() + b"\n")
        os.chmod(path, 0o755)
        return path

    def planned(self, tasks=(A,)):
        """The plan is approved, and the run is cut right before the criteria commit."""
        files = sorted(f for t in tasks for f in criteria(t))
        with patch.object(feature.Feature, "prepare", side_effect=ValueError("cut")):
            with self.assertRaisesRegex(ValueError, "cut"):
                self.begin(list(tasks), files=files)
        self.assertEqual(self.call("feature_status")["phase"], "PLANNED")
        return files

    def untouched(self):
        self.assertEqual((awr.head(), self.call("feature_status")["phase"]), (self.origin, "PLANNED"))
        self.assertFalse((manager.project() / "batches").exists())
        self.assertLessEqual(set(awr.git("branch", "--list", "awr/*").split()), {"*", BRANCH})  # No task branch.
        self.assertEqual(awr.git("worktree", "list").count("\n"), 1)

    def rows(self, event="auto_commit"):
        log = manager.project() / "audit" / "automation.jsonl"
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return [r for r in map(json.loads, lines) if r["event"] == event]

    def checked(self, values):
        for task, value in values.items():
            self.submit(task, value)
        checked = self.call("batch_test")
        self.assertEqual({t: checked["lanes"][t]["phase"] for t in values}, {t: "TESTED" for t in values})

    def count(self, task, base):
        return int(awr.git("-C", str(self.lane(task)), "rev-list", "--count", f"{base}..HEAD").strip())


class ApprovedFiles(Faults):
    """FIX-01. What was approved is what gets committed, also after a restart."""

    def test_changed_criteria_or_public_test_stops_before_commit_and_assignment(self):
        files = self.planned()
        for path in (TEST[A], "docs/awr/AA-01.md"):
            with self.subTest(path=path):
                kept = Path(path).read_bytes()
                Path(path).write_bytes(kept + b"# one more line\n")
                self.denied("feature_next", "계획 승인 뒤 기준 파일이 바뀌었습니다.*" + path)
                self.untouched()
                self.assertIn(path, " ".join(self.call("feature_status")["notes"]))
                Path(path).write_bytes(kept)
        result = self.wave()  # Restored to the approved content: the stored approval is enough again.
        self.assertEqual(sorted(self.keys), [A])
        self.assertEqual(awr.git("rev-parse", "HEAD^").strip(), self.origin)
        self.assertEqual(sorted(awr.git("diff", "--name-only", self.origin, result["base_sha"]).split()), files)
        self.assertEqual(self.asked(), ["setup", "feature_start"])

    def test_file_added_or_deleted_after_the_approval(self):
        self.planned()
        Path("tests/test_extra.py").write_text(BODY)
        self.denied("feature_next", "계획 승인 뒤 기준 파일이 바뀌었습니다.*추가.*tests/test_extra.py")
        self.untouched()
        Path("tests/test_extra.py").unlink()
        kept = Path(TEST[A]).read_bytes()
        Path(TEST[A]).unlink()
        self.denied("feature_next", "계획 승인 뒤 기준 파일이 바뀌었습니다.*없어.*" + TEST[A])
        self.untouched()
        Path(TEST[A]).write_bytes(kept)
        self.wave()
        self.assertEqual(self.call("feature_status")["phase"], "ACTIVE")

    def test_hook_refusal_then_unchanged_files_continue_under_the_same_approval(self):
        files = sorted(criteria(A))
        hook = self.hook("pre-commit", "exit 1")
        with self.assertRaisesRegex(ValueError, "Hook"):
            self.begin([A], files=files)
        self.assertEqual((awr.head(), self.call("feature_status")["phase"]), (self.origin, "PLANNED"))
        hook.unlink()
        self.wave()
        self.assertEqual(awr.git("rev-list", "--count", f"{self.origin}..HEAD").strip(), "1")
        self.assertEqual([(r["key"], r["recovered"]) for r in self.rows()], [("baseline-01", False)])
        self.assertEqual(self.asked(), ["setup", "feature_start"])

    def test_hook_refusal_then_changed_and_restaged_file_needs_a_new_approval(self):
        files = sorted(criteria(A))
        hook = self.hook("pre-commit", "exit 1")
        with self.assertRaisesRegex(ValueError, "Hook"):
            self.begin([A], files=files)
        hook.unlink()
        Path(TEST[A]).write_bytes(Path(TEST[A]).read_bytes() + b"# added after the approval\n")
        awr.git("add", "--", TEST[A])
        self.denied("feature_next", "계획 승인 뒤 기준 파일이 바뀌었습니다.*" + TEST[A])
        self.untouched()

        again = dict(tasks=[A], files=files, baseline_message="docs: add signup criteria")
        self.denied("feature_amend", "취소", answer=False, **again)
        self.untouched()
        self.denied("feature_next", "계획 승인 뒤 기준 파일이 바뀌었습니다")
        status = self.call("feature_amend", **again)
        self.assertEqual(status["phase"], "ACTIVE")
        head = self.forms[-1][1]
        self.assertEqual(head[0], f"[AWR 승인] 계획 재승인 · {F}")
        self.assertIn(TEST[A], head[1])
        self.assertIn(TEST[A], self.forms[-1][2])
        self.assertIn("added after the approval", awr.git("show", f"HEAD:{TEST[A]}"))
        self.assertEqual(awr.git("rev-list", "--count", f"{self.origin}..HEAD").strip(), "1")
        self.assertEqual([r["key"] for r in self.rows()], ["baseline-02"])
        self.wave()
        self.assertEqual(sorted(self.keys), [A])
        self.assertEqual(self.asked(), ["setup", "feature_start", "feature_amend", "feature_amend"])
        self.assertEqual(self.call("feature_status")["approvals"]["plan"], {"asked": 0, "approved": 0})  # No wire log.

    def test_new_approval_is_only_for_changed_files_of_the_same_tasks(self):
        files = self.planned()
        again = dict(tasks=[A], files=files, baseline_message="docs: add signup criteria")
        self.denied("feature_amend", "바뀐 기준 파일이 없습니다", **again)
        Path(TEST[A]).write_bytes(Path(TEST[A]).read_bytes() + b"# changed\n")
        doc(B)
        self.denied("feature_amend", "같은 Task", **dict(again, tasks=[A, B], files=files + ["docs/awr/BB-01.md"]))
        Path("docs/awr/BB-01.md").unlink()
        self.untouched()
        self.assertEqual(self.asked(), ["setup", "feature_start"])

    def test_added_task_is_bound_to_its_approved_files_too(self):
        doc(A)
        self.begin([A])
        self.wave()
        self.assertEqual(self.land({A: "1"})["phase"], "REVIEW")
        tip = awr.head()
        files = sorted(criteria(E))
        extra = dict(tasks=[E], files=files, baseline_message="docs: add ee criteria")
        with patch.object(feature.Feature, "prepare", side_effect=ValueError("cut")):
            self.denied("feature_amend", "cut", **extra)
        kept = Path(TEST[E]).read_bytes()
        Path(TEST[E]).write_bytes(kept + b"# changed after the amendment was approved\n")
        self.denied("feature_next", "계획 승인 뒤 기준 파일이 바뀌었습니다.*" + TEST[E])
        self.assertEqual((awr.head(), self.call("feature_status")["phase"]), (tip, "PLANNED"))
        Path(TEST[E]).write_bytes(kept)
        self.wave()
        self.assertEqual((sorted(self.keys), awr.git("rev-parse", "HEAD^").strip()), ([E], tip))
        self.assertEqual(self.land({E: "5"})["phase"], "REVIEW")
        self.assertEqual(self.asked(), ["setup", "feature_start", "feature_amend"])


class ApprovedFilesWithLineEndingConversion(ApprovedFiles):
    autocrlf = True

    def test_line_ending_change_that_git_stores_the_same_is_not_a_change(self):
        self.planned()
        for path in (TEST[A], "docs/awr/AA-01.md"):
            data = Path(path).read_bytes()
            lf = data.replace(b"\r\n", b"\n")
            Path(path).write_bytes(lf if data != lf else lf.replace(b"\n", b"\r\n"))
            self.assertNotEqual(Path(path).read_bytes(), data)
        self.wave()
        self.assertEqual(self.call("feature_status")["phase"], "ACTIVE")
        self.assertNotIn("\r", awr.git("show", f"HEAD:{TEST[A]}"))


class StoredMessage(Faults):
    """FIX-02. The message that Git stored must follow the approved rule, not only the requested one."""

    def ready(self):
        doc(A)
        self.begin([A])
        self.wave()
        self.checked({A: "1"})
        return awr.head()

    def test_hook_may_change_the_message_within_the_rule(self):
        base = self.ready()
        self.hook("commit-msg", "printf 'fix(aa): reworded by the hook\\n\\nSigned-off-by: Offline\\n' > \"$1\"")
        made = self.call("feature_commit", task=A, message="feat: implement a")
        self.assertEqual((made["message"], made["requested_message"]),
                         ("fix(aa): reworded by the hook\n\nSigned-off-by: Offline", "feat: implement a"))
        row = self.rows()[-1]
        self.assertEqual((row["sha"], row["message_changed"], row["rule_ok"]), (made["sha"], True, True))
        self.assertEqual((row["message"], row["requested_message"]), (made["message"], "feat: implement a"))
        self.assertEqual(self.count(A, base), 1)
        self.assertEqual(self.call("feature_integrate")["phase"], "REVIEW")

    def test_hook_may_add_a_body(self):
        self.ready()
        self.hook("commit-msg", "printf '\\nReviewed-by: nobody\\n' >> \"$1\"")
        made = self.call("feature_commit", task=A, message="feat: implement a")
        self.assertEqual(made["message"], "feat: implement a\n\nReviewed-by: nobody")
        self.assertEqual(self.call("feature_status")["approvals"]["auto_commits"], 1)
        self.assertEqual(self.call("feature_integrate")["phase"], "REVIEW")

    def test_unchanged_message_and_failing_hook(self):
        base = self.ready()
        hook = self.hook("commit-msg", "exit 1")
        self.denied("feature_commit", "Hook", task=A, message="feat: implement a")
        self.assertEqual((self.count(A, base), self.call("feature_status")["commits"]), (0, {}))
        hook.unlink()
        made = self.call("feature_commit", task=A, message="feat: implement a")
        self.assertEqual((made["message"], self.rows()[-1]["message_changed"]), ("feat: implement a", False))
        self.assertEqual(self.count(A, base), 1)

    def test_stored_message_outside_the_rule_is_kept_but_never_counts(self):
        base = self.ready()
        hook = self.hook("commit-msg", "printf 'update text\\n' > \"$1\"")
        args = dict(task=A, message="feat: implement a")
        self.denied("feature_commit", "실제 커밋 제목.*승인한 규칙", **args)
        lane = self.lane(A)
        sha = awr.git("-C", str(lane), "rev-parse", "HEAD").strip()
        self.assertEqual(awr.git("-C", str(lane), "log", "-1", "--format=%s").strip(), "update text")
        self.assertEqual(self.count(A, base), 1)  # The commit and its evidence are kept as they are.
        for _ in range(2):  # A new request, or a new server process, reads the same verdict from the files.
            status = self.call("feature_status")
            self.assertEqual((status["phase"], status["commits"], status["approvals"]["auto_commits"]),
                             ("ACTIVE", {}, 0))
            self.assertEqual(status["rejected_commits"], [dict(key="AA-01-01", task=A, sha=sha)])
            self.assertIn("AA-01-01", " ".join(status["notes"]))
            self.denied("feature_commit", "실제 커밋 제목.*승인한 규칙", **args)
            self.denied("feature_integrate", "승인한 규칙과 다른 커밋")
            self.denied("feature_next", "끝나지 않았습니다")
        self.assertEqual(self.count(A, base), 1)  # Not amended, reset or committed again.
        self.assertEqual(awr.git("-C", str(lane), "rev-parse", "HEAD").strip(), sha)
        self.assertEqual(self.rows(), [r for r in self.rows() if r["key"] == "baseline-01"])
        rejected = self.rows("auto_commit_rejected")
        self.assertEqual([(r["key"], r["sha"], r["rule_ok"], r["message_changed"]) for r in rejected],
                         [("AA-01-01", sha, False, True)])
        self.assertEqual((rejected[0]["message"], rejected[0]["requested_message"]),
                         ("update text", "feat: implement a"))

        # The developer rewrites the subject by hand. The same request then takes that commit, once.
        hook.unlink()
        awr.git("-C", str(lane), "commit", "-q", "--amend", "-m", "feat: implement a")
        made = self.call("feature_commit", **args)
        fixed = awr.git("-C", str(lane), "rev-parse", "HEAD").strip()
        self.assertEqual((made["sha"], made["message"]), (fixed, "feat: implement a"))
        self.assertNotEqual(fixed, sha)
        last = self.rows()[-1]
        self.assertEqual((last["key"], last["sha"], last["replaces"], last["rule_ok"]),
                         ("AA-01-01", fixed, sha, True))
        status = self.call("feature_integrate")
        self.assertEqual((status["phase"], status["commits"], status["approvals"]["auto_commits"],
                          status["rejected_commits"], status["approvals"]["commit_conflicts"]),
                         ("REVIEW", {A: [fixed]}, 1, [], []))
        self.assertEqual(self.call("feature_accept")["phase"], "LOCAL_REVIEWED")
        self.assertEqual(self.asked(), ["setup", "feature_start", "feature_accept"])

    def test_rule_breaking_baseline_message_and_final_approval(self):
        doc(A)
        hook = self.hook("commit-msg", "printf 'update text\\n' > \"$1\"")
        with self.assertRaisesRegex(ValueError, "실제 커밋 제목.*승인한 규칙"):
            self.begin([A])
        self.assertEqual(self.call("feature_status")["phase"], "PLANNED")
        self.denied("feature_next", "실제 커밋 제목.*승인한 규칙")
        self.assertFalse((manager.project() / "batches").exists())
        hook.unlink()
        awr.git("commit", "-q", "--amend", "-m", "docs: add signup criteria")
        self.wave()
        self.assertEqual(self.land({A: "1"})["phase"], "REVIEW")
        # Final approval reads the same records. A rejected commit left on file blocks it.
        folder = manager.project() / "features" / F / "commits"
        kept = json.loads((folder / "AA-01-01.result.json").read_text(encoding="utf-8"))
        (folder / "AA-01-02.result.json").write_text(json.dumps(dict(kept, rule_ok=False)), encoding="utf-8")
        self.denied("feature_accept", "승인한 규칙과 다른 커밋")
        (folder / "AA-01-02.result.json").unlink()
        self.assertEqual(self.call("feature_accept")["phase"], "LOCAL_REVIEWED")


class CountedOnce(Faults):
    """FIX-03. One Git commit is one automatic commit, wherever the run was cut."""

    def test_cut_at_every_step_of_one_commit_and_the_count_over_three_tasks(self):
        for t in (A, B, C):
            doc(t)
        self.begin([A, B, C])
        self.wave()
        self.checked({A: "1", B: "2", C: "3"})
        base, saved = awr.head(), feature.create

        def after(suffix, seen=[]):
            def cut(path, value):
                if str(path).endswith(suffix) and not seen:
                    seen.append(path)
                    if suffix.startswith(".result"):
                        raise ValueError("cut before the result file")
                    saved(path, value)
                    raise ValueError("cut after the result file")
                return saved(path, value)
            return cut

        cuts = {
            A: ("right after the Git commit, before the audit line",
                patch.object(feature.approval, "automate", side_effect=ValueError("cut before the audit line")), 1),
            B: ("after the audit line, before the result file",
                patch.object(feature, "create", side_effect=after(".result.json", [])), 2),
            C: ("after the result file, before the state",
                patch.object(feature.Feature, "save", side_effect=ValueError("cut after the result file")), 1),
        }
        shas = {}
        for done, (task, (label, cut, lines)) in enumerate(cuts.items(), 1):
            with self.subTest(label):
                args = dict(task=task, message=f"feat: implement {task.lower()}")
                with cut:
                    self.denied("feature_commit", "cut", **args)
                sha = awr.git("-C", str(self.lane(task)), "rev-parse", "HEAD").strip()
                self.assertEqual(self.count(task, base), 1)
                again = self.call("feature_commit", **args)
                self.assertEqual(again["sha"], sha)
                self.denied("feature_commit", "새 변경이 없습니다", **args)  # The same request once more.
                shas[task] = [sha]
                status = self.call("feature_status")
                mine = [r for r in self.rows() if r["key"] == task + "-01"]
                self.assertEqual((self.count(task, base), status["commits"], status["approvals"]["auto_commits"],
                                  status["approvals"]["commit_conflicts"], len(mine), {r["sha"] for r in mine}),
                                 (1, shas, done, [], lines, {sha}))  # Recovery lines stay. They count once.
        self.assertEqual([r["recovered"] for r in self.rows() if r["key"] == "BB-01-01"], [False, True])
        status = self.call("feature_integrate")
        self.assertEqual((status["phase"], status["approvals"]["auto_commits"]), ("REVIEW", 3))
        self.assertEqual(self.asked(), ["setup", "feature_start"])

    def test_same_commit_key_with_another_sha_is_reported_not_merged(self):
        doc(A)
        self.begin([A])
        self.wave()
        self.checked({A: "1"})
        made = self.call("feature_commit", task=A, message="feat: implement a")
        log = manager.project() / "audit" / "automation.jsonl"
        forged = dict(self.rows()[-1], sha="0" * 40, recovered=True)
        with log.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(forged) + "\n")
        status = self.call("feature_status")
        self.assertEqual((status["approvals"]["commit_conflicts"], status["approvals"]["auto_commits"],
                          status["commits"]), (["AA-01-01"], 1, {A: [made["sha"]]}))
        self.assertIn("AA-01-01", " ".join(status["notes"]))
        self.denied("feature_integrate", "서로 다른 커밋")
        self.assertEqual(self.call("feature_status")["phase"], "ACTIVE")


class ResumeBaseline(Faults):
    """The criteria commit starts from the base that this plan revision was approved on, also after a restart."""

    def stray(self):
        Path("notes.md").write_bytes(b"unrelated note\n")
        awr.git("add", "notes.md")
        awr.git("commit", "--only", "-qm", "docs: unrelated note", "--", "notes.md")
        return awr.head()

    def refused(self, expected, actual, phase="PLANNED"):
        """Nothing was committed, assigned or checked, and the answer names both commits and the ways out."""
        commits, folders = awr.git("rev-list", "--count", "HEAD").strip(), awr.git("worktree", "list")
        with self.assertRaises(ValueError) as caught:
            self.call("feature_next")
        said = str(caught.exception)
        for part in ("승인한 기준 " + expected[:7], "현재 HEAD " + actual[:7], "시작하지 않았습니다", "선택지"):
            self.assertIn(part, said)
        status = self.call("feature_status")
        self.assertEqual((awr.head(), status["phase"], awr.git("rev-list", "--count", "HEAD").strip()),
                         (actual, phase, commits))
        self.assertIn(expected[:7], " ".join(status["notes"]))
        self.assertEqual(awr.git("rev-parse", "main").strip(), self.origin)
        self.assertEqual(awr.git("worktree", "list"), folders)  # No new task folder.
        return said

    def cut_before_commit(self, tasks=(A,)):
        files = sorted(f for t in tasks for f in criteria(t))
        with patch.object(feature.Feature, "journal", side_effect=ValueError("cut before journal")):
            with self.assertRaisesRegex(ValueError, "cut before journal"):
                self.begin(list(tasks), files=files)
        self.assertEqual(self.call("feature_status")["phase"], "PLANNED")
        self.assertEqual(awr.git("branch", "--show-current").strip(), BRANCH)
        return files

    def test_unexpected_parent_when_already_on_feature_branch(self):
        self.cut_before_commit()
        intervening = self.stray()
        self.assertNotEqual(intervening, self.origin)
        self.refused(self.origin, intervening)
        self.assertFalse((manager.project() / "batches").exists())
        self.assertEqual(self.rows(), [])
        again = dict(tasks=[A], files=sorted(["docs/awr/AA-01.md", TEST[A]]),
                     baseline_message="docs: add signup criteria")
        self.denied("feature_amend", **again)  # The earlier approval is not carried over to another HEAD.
        self.assertEqual(self.asked(), ["setup", "feature_start"])
        # The developer puts the branch back themselves. Then the same approval is enough.
        awr.git("branch", "kept-notes", intervening)
        awr.git("reset", "-q", "--soft", self.origin)
        awr.git("reset", "-q", "--", "notes.md")
        Path("notes.md").unlink()
        self.wave()
        self.assertEqual((awr.git("rev-parse", "HEAD^").strip(), sorted(self.keys)), (self.origin, [A]))
        self.assertEqual(self.asked(), ["setup", "feature_start"])

    def test_resume_right_after_the_branch_switch(self):
        self.cut_before_commit()
        result = self.wave()
        self.assertEqual((awr.git("rev-parse", "HEAD^").strip(), sorted(self.keys)), (self.origin, [A]))
        self.assertEqual(awr.git("rev-list", "--count", f"{self.origin}..{result['base_sha']}").strip(), "1")
        self.assertEqual([(r["key"], r["previous_head"], r["recovered"]) for r in self.rows()],
                         [("baseline-01", self.origin, False)])

    def test_plan_without_new_criteria_files(self):
        doc(A)
        awr.git("add", "docs")
        awr.git("commit", "-qm", "docs: criteria committed by hand")
        with patch.object(feature.Feature, "save", side_effect=ValueError("cut before the state")):
            with self.assertRaisesRegex(ValueError, "cut before the state"):
                self.begin([A], files=[])
        self.assertEqual((self.call("feature_status")["phase"], awr.git("branch", "--show-current").strip()),
                         ("PLANNED", BRANCH))
        base = self.origin
        intervening = self.stray()
        with self.assertRaises(ValueError) as caught:
            self.call("feature_next")
        self.assertIn("승인한 기준 " + base[:7], str(caught.exception))
        self.assertIn("현재 HEAD " + intervening[:7], str(caught.exception))
        self.assertEqual((awr.head(), self.call("feature_status")["phase"]), (intervening, "PLANNED"))
        self.assertFalse((manager.project() / "batches").exists())
        awr.git("reset", "-q", "--hard", base)  # Done by the developer, in this throwaway repository.
        result = self.wave()
        self.assertEqual((result["base_sha"], sorted(self.keys), self.rows()), (base, [A], []))

    def test_added_task_starts_from_the_candidate_of_its_own_approval(self):
        doc(A)
        self.begin([A])
        self.wave()
        self.assertEqual(self.land({A: "1"})["phase"], "REVIEW")
        tip = awr.head()
        self.assertNotEqual(tip, self.origin)
        extra = dict(tasks=[E], files=sorted(criteria(E)), baseline_message="docs: add ee criteria")
        with patch.object(feature.Feature, "journal", side_effect=ValueError("cut before journal")):
            self.denied("feature_amend", "cut before journal", **extra)
        intervening = self.stray()
        said = self.refused(tip, intervening)
        self.assertNotIn(self.origin[:7], said)  # This revision was approved on the candidate, not on the first base.
        awr.git("reset", "-q", "--soft", tip)
        awr.git("reset", "-q", "--", "notes.md")
        Path("notes.md").unlink()
        self.wave()
        self.assertEqual((awr.git("rev-parse", "HEAD^").strip(), sorted(self.keys)), (tip, [E]))
        self.assertEqual(self.land({E: "5"})["phase"], "REVIEW")
        self.assertEqual(self.asked(), ["setup", "feature_start", "feature_amend"])

    def test_commit_made_then_cut_is_taken_over_once(self):
        files = sorted(criteria(A))
        with patch.object(feature.approval, "automate", side_effect=ValueError("cut after the commit")):
            with self.assertRaisesRegex(ValueError, "cut after the commit"):
                self.begin([A], files=files)
        made = awr.head()
        self.assertEqual((awr.git("rev-parse", "HEAD^").strip(), self.call("feature_status")["phase"]),
                         (self.origin, "PLANNED"))
        result = self.wave()
        self.assertEqual((result["base_sha"], awr.git("rev-list", "--count", f"{self.origin}..HEAD").strip()),
                         (made, "1"))
        self.assertEqual([(r["key"], r["sha"], r["previous_head"], r["recovered"]) for r in self.rows()],
                         [("baseline-01", made, self.origin, True)])

    def test_another_commit_on_top_of_an_unrecorded_or_recorded_criteria_commit(self):
        cuts = {"before the audit line": patch.object(feature.approval, "automate", side_effect=ValueError("cut")),
                "before the state": patch.object(feature.Feature, "save", side_effect=ValueError("cut"))}
        for label, cut in cuts.items():
            with self.subTest(label):
                self.setUp()
                files = sorted(criteria(A))
                with cut, self.assertRaisesRegex(ValueError, "cut"):
                    self.begin([A], files=files)
                made = awr.head()
                self.assertEqual(awr.git("rev-parse", "HEAD^").strip(), self.origin)
                on_top = self.stray()
                with self.assertRaises(ValueError) as caught:
                    self.call("feature_next")
                self.assertIn("현재 HEAD " + on_top[:7], str(caught.exception))
                self.assertIn(made[:7], str(caught.exception))
                self.assertEqual((awr.head(), self.call("feature_status")["phase"]), (on_top, "PLANNED"))
                self.assertFalse((manager.project() / "batches").exists())
                self.assertEqual(awr.git("rev-list", "--count", f"{self.origin}..HEAD").strip(), "2")
                awr.git("reset", "-q", "--hard", made)  # Done by the developer.
                self.wave()
                self.assertEqual((awr.head(), awr.git("rev-list", "--count", f"{self.origin}..HEAD").strip()),
                                 (made, "1"))  # The same commit, not a second one.
                self.assertEqual(len({r["sha"] for r in self.rows()}), 1)


if __name__ == "__main__":
    import unittest
    unittest.main()
