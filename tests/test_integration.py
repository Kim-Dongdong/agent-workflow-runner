"""Offline integration checks against disposable real Git repositories."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import integration
from integration import executed, integrate, publish
from test_short_path import link, short_name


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


class LongTemporaryFolder(Integration):
    """The disposable repository is made in the temporary folder, and on Windows a path of 260 or
    more is refused. Nothing is skipped elsewhere: there every length passes."""
    def at(self, folder):
        with patch("integration.tempfile.gettempdir", return_value=str(folder)):
            receipt = integrate(self.base, self.pair, ["python", "-B", "-c", "print('Ran 2 tests in 0.1s')"], {})
        self.assertEqual(list(Path(folder).iterdir()), [], "the disposable repository is gone")
        return receipt

    def folder(self, length):
        """A folder whose own path is exactly this long, by its real name: the one integration uses.
        The temporary folder of this machine may itself be named by a short spelling or a link."""
        real = Path(os.path.realpath(self.parent))
        fill = length - len(str(real)) - 1
        self.assertGreater(fill, 0, "the test's own folder is already longer than that")
        made = real / ("t" * fill)
        made.mkdir(exist_ok=True)
        self.assertEqual((len(str(made)), str(made.resolve())), (length, str(made)))
        return made

    def test_regression_folder_that_failed_at_the_earlier_name_length_passes(self):
        """170 characters failed with the folder named awr-integration-<8>: the pack's path came to 264."""
        for length in (170, integration.WINDOWS_PATH - integration.added()):
            with self.subTest(length=length):
                r = self.at(self.folder(length))
                self.assertEqual((r["status"], r["tests"]), ("PASS", 2), r)

    def test_added_folder_past_the_limit_is_blocked_with_the_length_as_the_likely_reason(self):
        """Past the limit the step either works, where the system allows long paths, or the reason says why.
        It is never blocked with no word of the path."""
        for length in (integration.WINDOWS_PATH - integration.added() + 1, 200, 235):
            with self.subTest(length=length):
                r = self.at(self.folder(length))
                if r["status"] != "PASS":
                    self.assertEqual((r["status"], r["exit_code"]), ("BLOCKED", None), r)
                    self.assertIn("Windows의 경로 한도(260자)를 넘었을 수 있습니다", r["reason"])
                    self.assertIn("임시 폴더를 더 짧은 경로로 바꾼 뒤 세션을 다시 시작하세요.", r["reason"])
                    self.assertIn("TMPDIR, TEMP, TMP 가운데 먼저 있는 것", r["reason"])
                self.assertEqual(os.name == "nt" or r["status"] == "PASS", True, r)

    def test_added_failure_that_the_length_cannot_explain_says_nothing_of_it(self):
        short = len(os.path.realpath(self.parent)) + 2  # One character more than the folder these tests are in.
        r = self.at(self.folder(short))
        self.assertEqual(r["status"], "PASS", r)
        self.base = "d" * len(self.base)
        r = self.at(self.folder(short))
        self.assertEqual(r["status"], "BLOCKED", r)
        self.assertNotIn("경로 한도", r["reason"])

    def test_control_short_spelling_of_a_long_folder_is_no_way_around_and_the_reason_counts_the_real_name(self):
        """An 8.3 name or a link to a long folder does not help: Git follows it to the real name.
        So the length in the reason is the real one, which is the one a person has to shorten."""
        long = self.folder(210)
        for short in filter(None, (short_name(long), self.parent / "s")):
            if not Path(short).exists():
                link(long, short)
                self.addCleanup(os.rmdir if os.name == "nt" else os.unlink, str(short))
            with self.subTest(short=str(short)):
                self.assertLess(len(str(short)), len(str(long)))
                r = self.at(short)
                if r["status"] != "PASS":
                    self.assertEqual(r["status"], "BLOCKED", r)
                    self.assertIn(f"임시 저장소의 경로가 {210 + len(os.sep + integration.PREFIX) + 8}자", r["reason"])
                self.assertEqual(os.name == "nt" or r["status"] == "PASS", True, r)

    def test_added_lengths_are_the_ones_counted_by_hand(self):
        """The numbers here are written out, not taken from the code they check.
        <temp>\\awr-12345678\\.git\\objects\\pack\\pack-<40 or 64>.pack, and 259 is the longest path Windows takes."""
        self.assertEqual((integration.added(), integration.added(64), integration.WINDOWS_PATH), (82, 106, 259))
        self.assertEqual(len(os.sep + "awr-12345678" + os.sep + os.path.join(".git", "objects", "pack", "pack-" + "0" * 40 + ".pack")), 82)
        self.assertEqual((integration.units("abc"), integration.units("가나"), integration.units("a\U0001F600")), (3, 2, 3))

        def said(temp, width=40):
            return integration._too_long(temp + "\\awr-12345678", width)
        with patch.object(integration.os, "name", "nt"):
            for width, last in ((40, 177), (64, 153)):
                with self.subTest(width=width):
                    fits, over = "C:\\" + "t" * (last - 3), "C:\\" + "t" * (last - 2)
                    self.assertEqual((len(fits), len(over)), (last, last + 1))
                    self.assertEqual(said(fits, width), "")
                    self.assertIn(f"임시 저장소의 경로가 {last + 1 + 13}자", said(over, width))
            # As many characters as fit, and one of them is two units to Windows.
            wide = "C:\\" + "t" * 173 + "\U0001F600"
            self.assertEqual((len(wide), integration.units(wide)), (177, 178))
            self.assertIn("임시 저장소의 경로가 191자", said(wide))
            self.assertEqual(integration._too_long(None, 40), "")
        with patch.object(integration.os, "name", "posix"):
            self.assertEqual(said("/" + "t" * 400), "")

    def test_control_temporary_folder_inside_the_repository_is_refused_under_any_spelling(self):
        inside = self.repo / "tmp"
        inside.mkdir()
        alias = self.parent / "i"
        link(inside, alias)
        self.addCleanup(os.rmdir if os.name == "nt" else os.unlink, str(alias))
        for place in (inside, alias, self.repo):
            with self.subTest(place=place), patch("integration.tempfile.gettempdir", return_value=str(place)):
                r = integrate(self.base, self.pair, ["python", "-B", "-c", "pass"], {})
                self.assertEqual(r["status"], "BLOCKED", r)
                self.assertIn("임시 디렉터리가 작업 저장소 안에 있습니다", r["reason"])
        inside.rmdir()


for inherited in [name for name in dir(Integration) if name.startswith("test_")]:
    setattr(LongTemporaryFolder, inherited, None)  # The repository of that class, not its tests a second time.


if __name__ == "__main__":
    unittest.main()
