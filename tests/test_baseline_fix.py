"""What the plan form of a remote Feature says about CI, and from which Git version attributes are pinned.

Real Git in disposable repositories. Form answers, CI and Codex are mocked."""
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import feature_view
from test_feature import A, B, F, Base, doc
from test_feature_view import Looking


class RemotePlanForm(Base):
    """The remote review looks CI up first and asks only before sending. The plan form says so."""

    def plan_form(self, local):
        doc(A)
        self.begin([A], local=local)
        return next(message for op, _, message in self.forms if op == "feature_start")

    def test_remote_plan_does_not_promise_a_form_for_the_ci_lookup(self):
        form = self.plan_form(local=False)
        apart = form.split("포함되지 않아 그때마다 따로 승인받는 것")[1].split("하지 않는 것")[0]
        self.assertIn("외부 전송(Codex 독립 평가)", apart)
        self.assertNotIn("CI 조회", apart.split("\n\n")[0])  # The list of separately approved things.
        self.assertNotIn("CI 조회는 요청할 때 별도 승인", form)
        self.assertNotIn("평가 전 필수 CI 조회", form)
        told = "독립 평가를 요청하면 먼저 필수 CI를 조회합니다"
        self.assertIn(told, form)
        after = form.split(told)[1].split("\n\n")[0]
        for part in ("승인 없이", "평가 자료를 보내기 전에 별도 승인", "다시 확인"):
            self.assertIn(part, after)
        row = next(line for line in form.split("\n") if line.startswith("예상 외부 작업"))
        self.assertIn("CI 조회", row)
        self.assertIn("전송은 별도 승인", row)

    def test_local_plan_shows_no_remote_steps(self):
        form = self.plan_form(local=True)
        for absent in ("CI 조회", "필수 CI", "PR #", "독립 평가를 요청하면"):
            self.assertNotIn(absent, form.split("== ")[0], absent)
        self.assertIn("없음 · 로컬 전용", form)

    @staticmethod
    def row(form, label):
        return next(line for line in form.split("\n") if line.startswith(label)).split(None, 2)[2]

    def test_local_plan_does_not_offer_a_review_it_cannot_run(self):
        """A local project has no independent review, so its form must not list one as approvable."""
        form = self.plan_form(local=True)
        self.assertNotIn("외부 전송(Codex 독립 평가)", form)
        self.assertNotIn("독립 평가는 별도 승인", form)
        self.assertEqual(self.row(form, "외부 전송"), "없음 · 로컬 전용은 독립 평가 미제공")
        self.assertIn("로컬 전용 프로젝트는 독립 평가를 제공하지 않습니다.", form)
        self.wave()
        self.assertEqual(self.land({A: "1"})["phase"], "REVIEW")
        asked = self.asked()
        self.denied("feature_review", "로컬 전용", answer=lambda _: self.fail("a local review opened a form"), pr=7)
        self.assertEqual((self.asked(), self.mock_verify.call_count, self.mock_evaluate.call_count), (asked, 0, 0))

    def test_remote_plan_still_lists_the_review_as_separately_approved(self):
        form = self.plan_form(local=False)
        self.assertEqual(self.row(form, "외부 전송"), "없음 · 독립 평가는 별도 승인")
        self.assertIn(" · 외부 전송(Codex 독립 평가)\n", form)
        self.assertNotIn("독립 평가를 제공하지 않습니다", form)

    def later_and_fixed(self, local):
        """Tasks can be added and criteria files approved again. Test command, commit rule and limit cannot change."""
        form = self.plan_form(local)
        later = form.split("포함되지 않아 그때마다 따로 승인받는 것")[1].split("\n\n")[0]
        for part in ("Task 추가", "기준 커밋 전", "같은 Task 목록", "편집 범위", "기능 전체의 최종 승인"):
            self.assertIn(part, later)
        for part in ("검사 명령", "커밋 규칙", "상한"):
            self.assertNotIn(part, later)
        fixed = form.split("이 Feature에서 바꿀 수 없는 것")[1].split("\n\n")[0]
        for part in ("검사 명령", "커밋 규칙", "동시 구현 상한", "새로 계획할 때", "설정 변경을 승인받아야 바뀝니다"):
            self.assertIn(part, fixed)
        self.assertIn("원래 브랜치·원격 브랜치로의 병합", form.split("하지 않는 것")[1].split("\n\n")[0])

    def test_local_plan_separates_later_approvals_from_fixed_settings(self):
        self.later_and_fixed(local=True)
        for extra in (dict(test=["python", "other.py"]), dict(commit_pattern="^x"), dict(limit=1)):
            with self.subTest(extra=extra):  # The tool has no input that could change them.
                self.denied("feature_amend", "입력", tasks=[B], files=[f"docs/awr/{B}.md"],
                            baseline_message="docs: add one", **extra)

    def test_remote_plan_separates_later_approvals_from_fixed_settings(self):
        self.later_and_fixed(local=False)

    def test_review_runs_in_the_order_the_form_tells(self):
        """CI, form, CI, Codex. A refused form leaves one lookup and no Codex run."""
        self.plan_form(local=False)
        self.wave()
        self.assertEqual(self.land({A: "1"})["phase"], "REVIEW")
        seen = []
        self.mock_verify.side_effect = lambda p, pr, sha: seen.append("ci") or self.verify(p, pr, sha)
        evaluate = self.mock_evaluate.side_effect
        self.mock_evaluate.side_effect = lambda *args: seen.append("codex") or evaluate(*args)

        def refuse(message):
            seen.append("form")
            return False

        def accept(message):
            seen.append("form")
            return True

        self.denied("feature_review", "취소", answer=refuse, pr=7)
        self.assertEqual(seen, ["ci", "form"])
        del seen[:]
        self.assertEqual(self.call("feature_review", answer=accept, pr=7)["verdict"], "PASS")
        self.assertEqual(seen, ["ci", "form", "ci", "codex"])
        self.assertEqual(self.asked(), ["setup", "feature_start", "feature_review", "feature_review"])


class AttributeSourceVersion(unittest.TestCase):
    """git --attr-source exists from Git 2.41.0."""

    def pins(self, version):
        answer = SimpleNamespace(returncode=0, stdout=version.encode(), stderr=b"")
        with patch.object(feature_view, "_PINS", None), \
                patch.object(feature_view.subprocess, "run", return_value=answer) as run:
            result = feature_view._pins()
            self.assertEqual(run.call_args.args[0], ["git", "version"])
        return result

    def test_boundary_between_2_40_and_2_41(self):
        for version, expected in (("git version 2.39.9", False), ("git version 2.40.0", False),
                                  ("git version 2.40.1", False), ("git version 2.40.1.windows.1", False),
                                  ("git version 2.41.0", True), ("git version 2.41.0.windows.3", True),
                                  ("git version 2.41.1", True), ("git version 2.48.1.windows.1", True),
                                  ("git version 3.0.0", True), ("git version 1.9.5", False),
                                  ("git version 2.9.0", False), ("", False), ("git version unknown", False)):
            with self.subTest(version=version):
                self.assertIs(self.pins(version), expected)

    def test_answer_is_asked_once(self):
        answer = SimpleNamespace(returncode=0, stdout=b"git version 2.41.0", stderr=b"")
        with patch.object(feature_view, "_PINS", None), \
                patch.object(feature_view.subprocess, "run", return_value=answer) as run:
            self.assertTrue(feature_view._pins() and feature_view._pins())
            self.assertEqual(run.call_count, 1)


class OlderGit(Base):
    """Below 2.41 nothing is pinned: the option is not passed and the reader is told."""

    def looked(self, pinned):
        used, real = [], subprocess.run

        def run(command, *args, **more):
            used.append(command)
            return real(command, *args, **more)

        with patch.object(feature_view, "_PINS", pinned), patch.object(feature_view.subprocess, "run", side_effect=run):
            summary = self.call("feature_summary", offset=0)
        options = [part for command in used for part in command if str(part).startswith("--attr-source")]
        return summary, options

    def test_no_option_and_a_warning_below_2_41(self):
        doc(A)
        self.begin([A])
        self.wave()
        self.assertEqual(self.land({A: "1"})["phase"], "REVIEW")
        summary, options = self.looked(False)
        self.assertEqual(options, [])
        self.assertFalse(summary["attributes"]["pinned"])
        warned = [gap for gap in summary["gaps"] if "속성 기준을 커밋에 고정하지 못합니다" in gap]
        self.assertEqual(len(warned), 1, summary["gaps"])
        self.assertIn("2.41 미만", warned[0])
        self.assertNotIn("2.40", warned[0])
        self.assertEqual(summary["feature"], F)

        summary, options = self.looked(True)
        self.assertTrue(options and all(option.startswith("--attr-source=") for option in options))
        self.assertTrue(summary["attributes"]["pinned"])
        self.assertFalse([gap for gap in summary["gaps"] if "고정하지 못합니다" in gap])


class AttributeBasis(Looking):
    """What attributes.basis says must match what was done: pinned to a commit, or left to the working folder."""

    def two(self):
        """Two Tasks in two waves, so the candidate and the first Task commit are different commits."""
        doc(A)
        doc(B, (A,))
        self.begin([A, B])
        self.wave()
        self.assertEqual(self.land({A: "1"})["phase"], "ACTIVE")
        self.wave()
        self.assertEqual(self.land({B: "2"})["phase"], "REVIEW")

    def looked(self, pinned, **which):
        used, real = [], subprocess.run

        def run(command, *args, **more):
            used.append(command)
            return real(command, *args, **more)

        def sources():
            found = [part.split("=", 1)[1] for command in used for part in command
                     if str(part).startswith("--attr-source=")]
            del used[:]
            return found

        with patch.object(feature_view, "_PINS", pinned), patch.object(feature_view.subprocess, "run", side_effect=run):
            summary = self.look("feature_summary", offset=0, **which)
            first = sources()
            task = next(row for row in summary["history"] if row.get("task") == A)
            shown = self.look("feature_show", commit=task["sha"][:9], **which)
            second = sources()
        self.assertNotEqual(summary["tip"], task["sha"])
        return (summary, summary["tip"], first), (shown, task["sha"], second)

    def check(self, **which):
        Path(".gitattributes").write_text("*.py -diff\n", encoding="utf-8")  # Never committed.
        try:
            for view, target, sources in self.looked(True, **which):
                told = view["attributes"]
                self.assertEqual((told["pinned"], told["source"], sources[-1]), (True, target, target))
                self.assertIn("비교 대상 커밋에 들어 있는 .gitattributes만 적용한다", told["basis"])
                self.assertIn("작업 폴더의 미커밋 속성, 사용자 전역 속성, 시스템 속성은 쓰지 않는다", told["basis"])
                self.assertIn(".git/info/attributes", told["basis"])
                self.assertNotIn("Binary files", view["diff"])
                self.assertIn("\n+1\n", view["diff"])
                self.assertFalse([gap for gap in view["gaps"] if "고정하지 못합니다" in gap])
            for view, target, sources in self.looked(False, **which):
                told = view["attributes"]
                self.assertEqual((told["pinned"], told["source"], sources), (False, target, []))
                self.assertNotIn(".gitattributes만 적용한다", told["basis"])
                self.assertNotIn("미커밋 속성, 사용자 전역 속성, 시스템 속성은 쓰지 않는다", told["basis"])
                for part in ("고정하지 못한다", "현재 작업 폴더의 .gitattributes", "미커밋", "바이너리 판정",
                             "사용자 전역 속성과 시스템 속성은 쓰지 않는다", ".git/info/attributes"):
                    self.assertIn(part, told["basis"])
                self.assertIn("Binary files", view["diff"])  # The uncommitted rule decided what is shown.
                self.assertNotIn("\n+1\n", view["diff"])
                self.assertEqual(len([gap for gap in view["gaps"] if "고정하지 못합니다" in gap]), 1, view["gaps"])
        finally:
            Path(".gitattributes").unlink()

    def test_basis_says_what_was_done_while_running_and_after_the_end(self):
        self.two()
        self.check()
        self.assertEqual(self.call("feature_accept")["phase"], "LOCAL_REVIEWED")
        self.check(feature=F)


if __name__ == "__main__":
    unittest.main()
