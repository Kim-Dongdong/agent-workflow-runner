"""Offline integration checks against disposable real Git repositories."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from integration import executed, integrate, publish


def git(*args):
    return subprocess.check_output(["git", *args], stderr=subprocess.PIPE).decode().strip()


def commit(path, text):
    Path(path).write_text(text, encoding="utf-8")
    git("add", "--", path)
    git("commit", "-qm", "fixture")
    return git("rev-parse", "HEAD")


class Integration(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="awr-merge-test-")
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        self.parent = Path(temp.name)
        self.repo = self.parent / "repo with spaces"
        self.repo.mkdir()
        os.chdir(self.repo)
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
                   GIT_AUTHOR_NAME="Offline", GIT_COMMITTER_NAME="Offline",
                   GIT_AUTHOR_EMAIL="test@example.invalid", GIT_COMMITTER_EMAIL="test@example.invalid")
        clean = patch.dict(os.environ, env, clear=True)
        clean.start()
        self.addCleanup(clean.stop)
        git("init", "--template=", "-q")
        self.base = commit("shared file.txt", "base\n")
        git("checkout", "-qb", "side-a")
        left = commit("a.txt", "alpha\n")
        git("checkout", "-qb", "side-b", self.base)
        right = commit("b.txt", "beta\n")
        self.pair = {"AA-01": left, "BB-01": right}

    def check(self, script, pair=None, **options):
        # An unrelated dirty worktree and index must stay exactly as we found them.
        Path("dirty.txt").write_text("keep")
        git("add", "dirty.txt")
        def before():
            return (git("show-ref"), git("rev-parse", "HEAD"), git("worktree", "list"),
                    git("diff", "--cached"), git("status", "--porcelain"),
                    Path(".git/config").read_bytes())
        source = before()
        with patch("integration.tempfile.gettempdir", return_value=str(self.parent)):
            with patch.dict(os.environ, {"GIT_DIR": str(self.parent / "unrelated"),
                                         "GIT_WORK_TREE": str(self.parent / "elsewhere")}):
                receipt = integrate(self.base, self.pair if pair is None else pair,
                                    ["python", "-B", "-c", script], {"AWR_RUN": "combined"}, **options)
        self.assertEqual(source, before())
        self.assertEqual(list(self.parent.iterdir()), [self.repo])
        self.assertNotIn("HIDDEN_TEST_OUTPUT", json.dumps(receipt))
        return receipt

    def test_combined_success_and_isolation(self):
        r = self.check("import os, pathlib as p\n"
                       "assert p.Path('a.txt').read_text()=='alpha\\n'\n"
                       "assert p.Path('b.txt').read_text()=='beta\\n'\n"
                       "assert not p.Path('dirty.txt').exists()\n"
                       "assert os.getenv('AWR_RUN')=='combined'\n"
                       "print('HIDDEN_TEST_OUTPUT')")
        self.assertEqual(r["status"], "PASS", r)
        self.assertEqual(r["candidates"], self.pair)
        self.assertEqual(r["exit_code"], 0)
        self.assertEqual(len(r["merged_tree"]), len(self.base))
        self.assertGreaterEqual(r["elapsed_seconds"], 0)

    def test_text_conflict_does_not_run_tests(self):
        left = commit("shared file.txt", "beta\n")
        git("checkout", "-q", "side-a")
        right = commit("shared file.txt", "alpha\n")
        marker = self.parent / "must-not-run"
        r = self.check(f"import pathlib; pathlib.Path({str(marker)!r}).touch()",
                       {"AA-01": right, "BB-01": left})
        self.assertEqual(r["status"], "CONFLICT", r)
        self.assertEqual(r["conflicts"], ["shared file.txt"])
        self.assertIsNone(r["exit_code"])
        self.assertIsNone(r["merged_tree"])

    def test_failure_only_after_combination(self):
        script = ("from pathlib import Path\n"
                  "raise SystemExit(29 if Path('a.txt').exists() and Path('b.txt').exists() else 0)")
        for branch in ("side-a", "side-b"):
            git("checkout", "-q", branch)
            subprocess.run([sys.executable, "-B", "-c", script], check=True, capture_output=True)
        r = self.check(script)
        self.assertEqual(r["status"], "TEST_FAILED", r)
        self.assertEqual(r["exit_code"], 29)

    def test_mutating_tests_do_not_pass(self):
        r = self.check("from pathlib import Path; Path('a.txt').write_text('changed')")
        self.assertEqual(r["status"], "BLOCKED", r)
        self.assertEqual(r["exit_code"], 0)

    def third(self, path="c.txt", text="gamma\n"):
        git("checkout", "-qb", "side-c", self.base)
        return dict(self.pair, **{"CC-01": commit(path, text)})

    def test_three_candidates_give_one_tested_tree_that_the_real_repository_rebuilds(self):
        trio = self.third()
        r = self.check("import pathlib as p\nassert all(p.Path(n + '.txt').exists() for n in 'abc')\n"
                       "print('HIDDEN_TEST_OUTPUT Ran 3 tests in 0.1s')", trio, feature=True)
        self.assertEqual((r["status"], r["tests"], r["candidates"]), ("PASS", 3, trio), r)
        refs, branches = git("show-ref"), {t: "awr/x/" + t for t in trio}
        tip = publish(trio, branches, r["merged_tree"], git)
        self.assertEqual(git("rev-parse", tip + "^{tree}"), r["merged_tree"])  # The tested tree, built again here.
        self.assertEqual(git("log", "--format=%s", "--merges", tip).splitlines(),
                         ["Merge branch 'awr/x/CC-01'", "Merge branch 'awr/x/BB-01'"])
        self.assertTrue(all(git("merge-base", "--is-ancestor", sha, tip) == "" for sha in trio.values()))
        self.assertEqual(git("show-ref"), refs)  # Objects only. No branch moved.
        with self.assertRaises(ValueError):
            publish(trio, branches, self.base, git)
        # The earlier pair mode still takes exactly two.
        for bad in (trio, {"AA-01": trio["AA-01"]}):
            self.assertEqual(integrate(self.base, bad, ["python"], {})["status"], "BLOCKED")

    def test_single_candidate_of_a_feature_wave(self):
        one = {"AA-01": self.pair["AA-01"]}
        r = self.check("import pathlib as p\nassert p.Path('a.txt').exists() and not p.Path('b.txt').exists()",
                       one, feature=True)
        self.assertEqual((r["status"], r["tests"]), ("PASS", None), r)  # A count that is not known is not zero.
        self.assertEqual(r["merged_tree"], git("rev-parse", one["AA-01"] + "^{tree}"))
        self.assertEqual(publish(one, {}, r["merged_tree"], git), one["AA-01"])
        self.assertEqual(integrate(self.base, {"AA-01": self.base}, ["python"], {}, feature=True)["status"], "BLOCKED")

    def test_conflict_at_the_third_candidate_leaves_no_partial_result(self):
        trio = self.third("a.txt", "not alpha\n")
        marker = self.parent / "must-not-run"
        r = self.check(f"import pathlib; pathlib.Path({str(marker)!r}).touch()", trio, feature=True)
        self.assertEqual((r["status"], r["conflict_at"], r["combined"]), ("CONFLICT", "CC-01", ["AA-01", "BB-01"]), r)
        self.assertEqual((r["conflicts"], r["merged_tree"], r["exit_code"]), (["a.txt"], None, None))
        self.assertFalse(marker.exists())

    def test_a_run_of_zero_tests_does_not_pass_a_feature_wave(self):
        r = self.check("print('Ran 0 tests in 0.000s')", feature=True)
        self.assertEqual((r["status"], r["exit_code"], r["tests"]), ("TEST_FAILED", 0, 0), r)
        pair = self.check("print('Ran 0 tests in 0.000s')")  # The same rule for a pair that is not a Feature.
        self.assertEqual((pair["status"], pair["exit_code"], pair["tests"]), ("TEST_FAILED", 0, 0), pair)
        self.assertEqual(self.check("print('ok')")["tests"], None)
        for text, count in ((b"Ran 12 tests in 0.3s\n\nOK", 12), (b"Ran 1 test in 0.0s", 1),
                            (b"===== 3 passed, 1 skipped in 0.12s =====", 3),
                            (b"============ no tests ran in 0.01s ============", 0),
                            (b"Tests run: 2, Failures: 0\nTests run: 5, Failures: 0, Errors: 0", 5),
                            (b"Tests:       4 passed, 4 total", 4), (b"Total tests: 9", 9), (b"ok", None), (b"", None)):
            self.assertEqual(executed(text), count, text)

    def test_wrong_base_or_non_commits(self):
        self.base = "d" * len(self.base)
        self.assertEqual(self.check("pass")["status"], "BLOCKED")
        for bad in [None, {}, {"a": "HEAD", "b": "HEAD"}, self.pair]:
            r = integrate(self.base, bad, ["python"], {"GIT_DIR": "bad"})
            self.assertEqual(r["status"], "BLOCKED")
            self.assertIsNone(r["exit_code"])


if __name__ == "__main__":
    unittest.main()
