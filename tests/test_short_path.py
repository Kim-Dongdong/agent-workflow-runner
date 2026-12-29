"""The same repository opened through another spelling of its folder: a Windows 8.3 short name where the
volume has one, otherwise a junction (Windows) or a symbolic link to the folder.

Every case runs twice, from the folder as it is named on disk and from the other spelling, and expects the
same result. Real Git, no network. Form answers are mocked."""
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import awr
import local_commit
import parallel
from test_feature import A, B, FILE, Base, doc


def short_name(folder):
    """The 8.3 spelling of an existing folder, or None where there is none."""
    if os.name != "nt":
        return None
    import ctypes
    buffer = ctypes.create_unicode_buffer(1024)
    size = ctypes.windll.kernel32.GetShortPathNameW(str(folder), buffer, len(buffer))
    return buffer.value if 0 < size < len(buffer) and "~" in buffer.value else None


def link(target, name):
    """A folder link that needs no privilege: a junction on Windows, a symbolic link elsewhere."""
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(name), str(target)], check=True, capture_output=True)
    else:
        os.symlink(str(target), str(name), target_is_directory=True)


def other_spelling(folder):
    """(kind, path): another way to name the same existing folder."""
    short = short_name(folder)
    if short:
        return "short", Path(short)
    name = Path(folder).parent / (Path(folder).name + " linked")
    link(folder, name)
    return "link", name


class Named(Base):
    """Base of test_feature, entered through the folder name on disk or through the other spelling."""
    other = False

    def setUp(self):
        super().setUp()
        self.long = Path.cwd().resolve()  # TEMP itself may be given as a short name, as on the Windows CI runner.
        self.kind, self.alias = other_spelling(self.long)
        self.enter(self.other)

    def enter(self, other):
        os.chdir(self.alias if other else self.long)

    def solo(self, task=A):
        """A solo task up to its approved start."""
        Path("solo_check.py").write_text(
            "import pathlib, sys\nsys.exit(pathlib.Path(%r).read_text().strip() == '0')\n" % FILE[task])
        awr.git("add", "solo_check.py")
        awr.git("commit", "-qm", "check")
        self.call("setup", repo="local", checks=[], test=["python", "-B", "solo_check.py"])
        doc(task)
        self.call("commit", task=task, kind="baseline", files=[f"docs/awr/{task}.md"])
        self.call("start", task=task)


class SpellingOfTheFolder(unittest.TestCase):
    """The helpers of this file do give another spelling, so the cases below are not the same case twice."""

    def test_other_spelling_names_the_same_folder(self):
        with tempfile.TemporaryDirectory(prefix="awr-spelling-") as temp:
            folder = Path(temp) / "a folder with a long name"
            folder.mkdir()
            kind, alias = other_spelling(folder)
            self.assertIn(kind, ("short", "link"))
            self.assertNotEqual(str(alias), str(folder))
            self.assertTrue(alias.is_dir())
            self.assertEqual(alias.resolve(), folder.resolve())
            if kind == "link" and os.name == "nt":
                os.rmdir(alias)  # Remove the junction itself, not the folder behind it.

    def test_short_name_where_the_volume_has_one(self):
        with tempfile.TemporaryDirectory(prefix="awr-spelling-") as temp:
            folder = Path(temp) / "a folder with a long name"
            folder.mkdir()
            short = short_name(folder)
            if short is None:
                # No 8.3 name here (not Windows, or the volume has them turned off). The link is used instead.
                self.assertEqual(other_spelling(folder)[0], "link")
                if os.name == "nt":
                    os.rmdir(Path(str(folder) + " linked"))
            else:
                self.assertNotEqual(Path(short).name, folder.name)
                self.assertEqual(Path(short).resolve(), folder.resolve())


class RegularFile(Named):
    """awr.regular: what is refused below the repository stays refused, however the repository is reached."""

    def test_file_named_as_on_disk_is_accepted(self):
        self.assertTrue(awr.regular(FILE[A]))
        self.assertTrue(awr.regular(Path(FILE[A])))

    def test_folder_and_missing_file_are_refused(self):
        self.assertFalse(awr.regular("src"))
        self.assertFalse(awr.regular("src/none.py"))

    def test_file_behind_a_link_below_the_repository_is_refused(self):
        outside = self.long.parent / "outside"
        outside.mkdir()
        (outside / "x.py").write_bytes(b"0\n")
        link(outside, self.long / "linked")
        self.addCleanup(lambda: os.name == "nt" and os.rmdir(self.long / "linked"))
        self.assertTrue(Path("linked/x.py").is_file())
        self.assertFalse(awr.regular("linked/x.py"))

    def test_other_spelling_below_the_repository_is_refused(self):
        self.assertFalse(awr.regular("src/../" + FILE[A]))
        Path("a folder with a long name").mkdir()
        Path("a folder with a long name/x.py").write_bytes(b"0\n")
        short = short_name(Path.cwd() / "a folder with a long name")
        if short:
            self.assertTrue(Path(Path(short).name, "x.py").is_file())
            self.assertFalse(awr.regular(Path(short).name + "/x.py"))

    def test_same_answers_as_the_earlier_comparison(self):
        """From the folder as named on disk, the earlier rule (resolved path equals absolute path) and
        awr.regular agree on every name. From the other spelling they agree with the answers given there."""
        outside = self.long.parent / "elsewhere"
        outside.mkdir()
        (outside / "x.py").write_bytes(b"0\n")
        link(outside, self.long / "joined")
        self.addCleanup(lambda: os.name == "nt" and os.rmdir(self.long / "joined"))
        names = [FILE[A], FILE[A].upper(), "src", "src/none.py", "src/../" + FILE[A], "./" + FILE[A],
                 "joined/x.py", "proof.py", "PROOF.PY", str(self.long.resolve() / FILE[A])]
        self.enter(False)
        earlier = {n: Path(n).is_file() and Path(n).resolve() == Path(n).absolute() for n in names}
        self.assertEqual({n: awr.regular(n) for n in names}, earlier)
        self.assertTrue(earlier[FILE[A]] and not earlier["joined/x.py"] and not earlier["src"])
        self.enter(self.other)
        self.assertEqual({n: awr.regular(n) for n in names}, earlier)

    def test_absolute_path_is_judged_as_before(self):
        self.assertTrue(awr.regular(Path.cwd().resolve() / FILE[A]))
        if self.other:
            self.assertFalse(awr.regular(self.alias / FILE[A]))


class RegularFileOtherSpelling(RegularFile):
    other = True


class Solo(Named):
    def test_check_of_changed_and_new_files_reaches_tested(self):
        self.solo()
        Path(FILE[A]).write_bytes(b"1\n")
        self.assertEqual(self.call("test", task=A)["phase"], "TESTED")

    def test_baseline_and_candidate_commits(self):
        self.solo()
        base = awr.head()
        self.assertEqual(awr.git("show", "--name-only", "--format=", "HEAD").split(), [f"docs/awr/{A}.md"])
        Path(FILE[A]).write_bytes(b"1\n")
        self.assertEqual(self.call("test", task=A)["phase"], "TESTED")
        receipt = self.call("commit", task=A, kind="candidate", files=[FILE[A]])
        self.assertEqual(receipt["sha"], awr.head())
        self.assertEqual(awr.git("rev-parse", "HEAD^").strip(), base)
        self.assertEqual(self.asked(), ["setup", "commit", "start", "commit"])

    def test_protected_and_out_of_scope_files_stay_refused(self):
        self.solo()
        Path("proof.py").write_text(Path("proof.py").read_text() + "\n")  # [LOCK] proof.py
        self.denied("test", "허용 범위 밖이거나 보호 대상", task=A)
        awr.git("checkout", "--", "proof.py")
        Path(FILE[B]).write_bytes(b"1\n")  # Not in [EDIT].
        self.denied("test", "허용 범위 밖이거나 보호 대상", task=A)
        awr.git("checkout", "--", FILE[B])
        Path(".env").write_bytes(b"0\n")
        self.denied("test", "허용 범위 밖이거나 보호 대상", task=A)

    def test_commit_refuses_what_it_refused_before(self):
        self.solo()
        Path(FILE[A]).write_bytes(b"1\n")
        self.call("test", task=A)
        for name, said in ((".hidden", "일반 상대 경로만"), ("src/../" + FILE[A], "일반 상대 경로만"),
                           ("src", "일반 파일만 커밋"), ("src/none.py", "일반 파일만 커밋")):
            with self.assertRaisesRegex(ValueError, said, msg=name):
                local_commit._file(name)

    def test_draft_review_finds_the_draft(self):
        self.call("setup", repo="local", checks=[], test=["python", "-B", "proof.py"])
        doc(A)
        sent = []

        def external(exe, payload, anchors=None, *more):
            sent.append(payload)
            return b'{"gaps":[],"cases":["T1","T2"]}', None

        with patch("assessment.command", return_value="mock"), patch("assessment.isolated", side_effect=external):
            report = self.call("criteria", task=A)
        self.assertEqual(report["report"]["cases"], ["T1", "T2"])
        self.assertEqual(len(sent), 1)


class SoloOtherSpelling(Solo):
    other = True


class Several(Named):
    def test_parallel_plan_reads_the_criteria_documents(self):
        self.call("setup", repo="local", checks=[], test=["python", "-B", "proof.py"])
        doc(A)
        doc(B)
        self.assertEqual(sorted(parallel._contracts([A, B])), [A, B])
        plan = self.call("batch_plan", tasks=[A, B])
        self.assertEqual(sorted(t for wave in plan["waves"] for t in wave), [A, B])
        self.call("batch_baseline", tasks=[A, B], files=[f"docs/awr/{A}.md", f"docs/awr/{B}.md"])
        self.assertTrue(self.call("batch_plan", tasks=[A, B])["clean"])
        os.remove(f"docs/awr/{B}.md")
        self.denied("batch_plan", "공개 기준이 필요합니다", tasks=[A, B])

    def test_feature_from_plan_to_local_review(self):
        for task in (A, B):
            doc(task)
        self.begin([A, B])
        self.wave()
        self.assertEqual(sorted(self.keys), [A, B])
        self.assertEqual(self.land({A: "1", B: "2"})["phase"], "REVIEW")
        self.assertEqual(self.call("feature_accept")["phase"], "LOCAL_REVIEWED")
        self.assertEqual(awr.git("show", f"HEAD:{FILE[A]}").strip(), "1")

    def test_feature_goes_on_after_reopening_through_the_other_spelling(self):
        """Started from one spelling of the folder, continued from the other one, and back."""
        for task in (A, B):
            doc(task)
        self.begin([A, B])
        self.enter(not self.other)
        self.assertEqual(self.call("feature_status")["phase"], "ACTIVE")
        self.wave()
        self.assertEqual(sorted(self.keys), [A, B])
        self.submit(A, "1")
        self.enter(self.other)
        self.submit(B, "2")
        self.assertEqual({t: row["phase"] for t, row in self.call("batch_test")["lanes"].items()},
                         {A: "TESTED", B: "TESTED"})
        self.call("feature_commit", task=A, message="feat(aa-01): implement value")
        self.enter(not self.other)
        self.call("feature_commit", task=B, message="feat(bb-01): implement value")
        self.assertEqual(self.call("feature_integrate")["phase"], "REVIEW")
        self.enter(self.other)
        self.assertEqual(self.call("feature_accept")["phase"], "LOCAL_REVIEWED")


class SeveralOtherSpelling(Several):
    other = True


if __name__ == "__main__":
    unittest.main()
