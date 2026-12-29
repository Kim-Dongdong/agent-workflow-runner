"""Only disposable local repositories, isolated from all user Git settings."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import awr
import local_commit
from local_commit import create_commit


TASK = "PAY-01"
DRAFT = "docs/awr/PAY-01.md"
TEST = "src/test/PayTest.java"
CODE = "src/Pay.java"
BODY = ("- [AC-01] valid\n- [AC-02] invalid\n- [EDIT] src/\n"
        f"- [LOCK] {TEST}\n- [LOCK] src/test/\n")


class LocalCommit(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="awr-commit-")
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(temp.name)
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0",
                   GIT_AUTHOR_NAME="Offline", GIT_COMMITTER_NAME="Offline",
                   GIT_AUTHOR_EMAIL="test@example.invalid", GIT_COMMITTER_EMAIL="test@example.invalid")
        isolated = patch.dict(os.environ, env, clear=True)
        isolated.start()
        self.addCleanup(isolated.stop)
        awr.git("init", "-q")
        Path("src/test").mkdir(parents=True)
        Path(CODE).write_text("old\n")
        awr.git("add", CODE)
        awr.git("commit", "-qm", "initial")
        Path("docs/awr").mkdir(parents=True)
        Path(DRAFT).write_text(BODY)
        self.ask = Mock(return_value=True)

    def candidate(self, phase="TESTED"):
        awr.git("add", DRAFT)
        awr.git("commit", "-qm", "baseline")
        directory = Path(".git/awr-claude")
        awr.create(directory / "project.json", {"repo": "local"})
        awr.create(directory / TASK / "00001.json", dict(
            task=TASK, phase=phase, profile={"repo": "local"}, work_sha=awr.head(),
            base_sha=awr.head(), criteria=BODY, criteria_hash=awr.digest(BODY), local={"exit_code": 0}))
        Path(CODE).write_text("new\n")

    def test_baseline_with_explicit_public_test(self):
        sha = awr.head()
        Path(TEST).write_text("test\n")
        receipt = create_commit(TASK, "baseline", [TEST, DRAFT], self.ask)
        for field in (sha, "baseline", TEST, DRAFT):
            self.assertIn(field, self.ask.call_args.args[0])
        branch = awr.git("symbolic-ref", "--short", "HEAD").strip()
        self.assertEqual(self.ask.call_args.args[0].split("\n")[:3], [
            f"[AWR 승인] 기준 커밋 · {TASK}", f"{branch} · 기준 문서 1개 · 공개 시험 1개",
            "로컬 커밋 생성 · 원격 푸시 없음"])
        self.assertEqual(receipt["sha"], awr.head())
        self.assertNotEqual(receipt["sha"], sha)
        awr.clean()

    def test_candidate_modified_and_new(self):
        self.candidate()
        Path("src/Part.java").write_text("part\n")
        receipt = create_commit(TASK, "candidate", [CODE, "src/Part.java"], self.ask)
        self.assertEqual(receipt["sha"], awr.head())
        self.assertEqual(self.ask.call_args.args[0].split("\n")[:3], [
            f"[AWR 승인] 후보 커밋 · {TASK}", "src/Part.java 외 1개 · 변경 파일 2개", "로컬 커밋 생성 · 원격 푸시 없음"])
        self.assertIn(CODE, self.ask.call_args.args[0])  # The second file is in the detail.
        self.assertEqual(awr.git("show", "HEAD:" + CODE).splitlines(), ["new"])
        awr.clean()

    def test_no_implicit_files_or_non_test_lock(self):
        Path(CODE).write_text("bad\n")
        Path(DRAFT).write_text(BODY + f"- [LOCK] {CODE}\n")
        for files in [[DRAFT], [DRAFT, CODE]]:
            with self.assertRaises(ValueError):
                create_commit(TASK, "baseline", files, self.ask)
        self.ask.assert_not_called()

    def test_previous_task(self):
        Path(".git/awr-claude", TASK).mkdir(parents=True)
        with self.assertRaises(ValueError):
            create_commit(TASK, "baseline", [DRAFT], self.ask)
        self.ask.assert_not_called()

    def test_existing_index_not_touched(self):
        awr.git("add", DRAFT)
        index = awr.git("diff", "--cached")
        with self.assertRaises(ValueError):
            create_commit(TASK, "baseline", [DRAFT], self.ask)
        self.assertEqual(awr.git("diff", "--cached"), index)
        self.ask.assert_not_called()

    def test_decline_and_stale_contents_before_staging(self):
        original = awr.head()
        for answer in (False, 1):
            with self.assertRaises(ValueError):
                create_commit(TASK, "baseline", [DRAFT], lambda _: answer)
        def changed(_):
            Path(DRAFT).write_text(BODY + "# changed\n")
            return True
        with self.assertRaises(ValueError):
            create_commit(TASK, "baseline", [DRAFT], changed)
        self.assertEqual(awr.head(), original)
        self.assertEqual(awr.git("diff", "--cached"), "")

    def test_failed_commit_warns_and_keeps_staged_files(self):
        def fail_commit(*args):
            if "commit" in args:
                raise ValueError("simulated hook failure")
            return awr.git(*args)
        with patch.object(local_commit, "git", side_effect=fail_commit), self.assertRaisesRegex(
                ValueError, "git status"):
            create_commit(TASK, "baseline", [DRAFT], self.ask)
        self.assertEqual(awr.git("diff", "--cached", "--name-only").strip(), DRAFT)

    def test_reject_untested_or_hidden(self):
        self.candidate("READY")
        with self.assertRaises(ValueError):
            create_commit(TASK, "candidate", [CODE], self.ask)
        for name in ["src/.hidden", ".git/config", "a/../b", "src/b\nc", "src/CON.java"]:
            with self.assertRaises(ValueError):
                local_commit._file(name)
        self.ask.assert_not_called()
