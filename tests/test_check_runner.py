"""Unit tests of the program lookup. New behaviour: none of these reproduces a defect of the code before
this module existed. The `test_regression_*` reproduce defects of its own earlier versions: two of the
first, and the extended form of a Windows path of the one that was merged.

Real files in a temporary folder. The lookup is given its own PATH, so the machine's tools do not matter.
"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import check_runner
from check_runner import NotStarted, resolve
from test_check_launch import TOOL, install

WINDOWS = os.name == "nt"
FILE = TOOL + (".exe" if WINDOWS else "")


class Lookup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="awr-lookup-")
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        top = Path(tmp.name).resolve()
        self.bin, self.work, self.other = top / "bin", top / "work", top / "other"
        for folder in (self.bin, self.work, self.other):
            folder.mkdir()
        os.chdir(self.other)

    def env(self, *folders):
        return {"PATH": os.pathsep.join(map(str, folders))}

    def missing(self, argv, **where):
        with self.assertRaises(NotStarted) as caught:
            resolve(argv, **where)
        stop = caught.exception
        self.assertEqual((stop.stage, stop.program), ("prepare", argv[0]))
        self.assertIsInstance(stop, ValueError)
        self.assertIn(argv[0], str(stop))
        return stop

    def test_python_is_the_running_interpreter(self):
        self.assertEqual(resolve(["python", "-B", "proof.py"], env=self.env()), [sys.executable, "-B", "proof.py"])

    def test_bare_name_is_found_on_path_and_keeps_its_arguments(self):
        install(self.bin, "good")
        found = resolve([TOOL, "-q", "tests"], cwd=self.work, env=self.env(self.other, self.bin))
        self.assertEqual(found, [str(self.bin / FILE), "-q", "tests"])
        self.assertEqual(subprocess.run(found[:1], stdout=subprocess.DEVNULL).returncode, 0)

    def test_bare_name_is_not_taken_from_the_folder_the_check_runs_in(self):
        install(self.work, "good")
        self.assertEqual(self.missing([TOOL], cwd=self.work, env=self.env(self.bin)).kind, "missing")
        # Not even when that folder, the current folder, "." or an empty entry is on PATH.
        os.chdir(self.work)
        for path in (self.env(self.work), {"PATH": "."}, {"PATH": os.pathsep}, {"PATH": "work"}):
            self.missing([TOOL], cwd=self.work, env=path)
            self.missing([TOOL], cwd=self.other, env=path)

    def alias(self, target):
        """Another name for the same folder: a junction on Windows, a symbolic link elsewhere."""
        link = target.parent / (target.name + "-alias")
        if WINDOWS:
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True,
                           stdout=subprocess.DEVNULL)
        else:
            os.symlink(target, link, target_is_directory=True)
        self.addCleanup(os.rmdir if WINDOWS else os.unlink, link)
        return link

    def test_regression_folder_the_check_runs_in_is_skipped_under_another_name(self):
        install(self.work, "good")
        link = self.alias(self.work)
        self.assertTrue((link / FILE).is_file())
        self.missing([TOOL], cwd=self.work, env=self.env(link))
        self.missing([TOOL], cwd=link, env=self.env(self.work))

    def test_regression_folder_written_in_the_extended_form_is_the_same_folder(self):
        """Windows takes a path with the prefix of the extended form as well. The folder the check runs
        in, written that way on PATH, was not known for the same folder and its file was taken."""
        install(self.work, "good")
        inside = self.work / "tools"
        inside.mkdir()
        self.assertEqual(check_runner._same(self.work), check_runner._same(self.alias(self.work)))
        if WINDOWS:
            long, unc = "\\\\?\\" + str(self.work), "\\\\?\\UNC\\localhost\\share\\x"
            self.assertTrue(Path(long, FILE).is_file())
            self.assertEqual(check_runner._same(long), check_runner._same(self.work))
            self.assertEqual(check_runner._same(long + "\\tools"), check_runner._same(inside))
            self.assertEqual(check_runner._same(long.upper()), check_runner._same(self.work))
            with patch.object(check_runner.os.path, "realpath", side_effect=lambda path: path):
                self.assertEqual(check_runner._same(unc), "\\\\localhost\\share\\x")  # A share: no drive.
            self.missing([TOOL], cwd=self.work, env=self.env(long))
            self.missing([TOOL], cwd=long, env=self.env(self.work))
            self.missing([TOOL], cwd=self.other, env=self.env(long), avoid=[self.work])
            install(self.bin, "good")  # An open folder written that way is used as any other.
            found = resolve([TOOL], cwd=self.work, env=self.env(long, "\\\\?\\" + str(self.bin)))
            self.assertEqual(check_runner._same(found[0]), check_runner._same(self.bin / FILE))

    def test_added_share_root_is_a_full_path_on_every_python(self):
        """os.path.isabs answered differently for a share named without a closing separator."""
        self.assertTrue(check_runner.absolute(str(self.bin)))
        for entry in ("", ".", "bin", os.path.join("..", "bin")):
            self.assertFalse(check_runner.absolute(entry), entry)
        if WINDOWS:
            for entry in ("\\bin", "/bin", "C:", "C:bin", "C:..\\bin"):
                self.assertFalse(check_runner.absolute(entry), entry)
            for entry in ("C:\\bin", "C:/bin", "\\\\server\\share", "\\\\server\\share\\", "\\\\server\\share\\bin",
                          "//server/share", "\\/server/share", "/\\server\\share", "/\\server\\share\\",
                          "//server/share/bin", "\\\\?\\C:\\bin", "\\\\?\\UNC\\server\\share"):
                self.assertTrue(check_runner.absolute(entry), entry)

    def test_control_folder_inside_the_repository_that_is_put_on_path_is_used(self):
        """A virtual environment kept inside the repository works as it did: its folder was named on PATH."""
        scripts = self.work / ".venv" / "Scripts"
        scripts.mkdir(parents=True)
        install(scripts, "good")
        self.assertEqual(resolve([TOOL], cwd=self.work, env=self.env(scripts)), [str(scripts / FILE)])

    def test_added_named_folders_are_skipped_wherever_the_check_runs(self):
        """A lane check runs in the lane's folder. The repository root is named so that it is skipped too."""
        install(self.other, "good")
        os.chdir(self.bin)
        self.assertEqual(resolve([TOOL], cwd=self.work, env=self.env(self.other))[0], str(self.other / FILE))
        self.missing([TOOL], cwd=self.work, env=self.env(self.other), avoid=[self.other])
        self.missing([TOOL], cwd=self.work, env=self.env(self.alias(self.other)), avoid=[self.other])
        install(self.bin, "good")
        os.chdir(self.work)
        found = resolve([TOOL], cwd=self.work, env=self.env(self.other, self.bin), avoid=[self.other])
        self.assertEqual(found, [str(self.bin / FILE)])

    def test_regression_file_that_cannot_be_examined_is_a_reason_and_not_a_crash(self):
        install(self.bin, "good")
        install(self.other, "good")
        os.chdir(self.work)
        real = check_runner._runs

        def denied(folder):
            def runs(path):
                if Path(os.path.realpath(path)).parent == folder:
                    raise PermissionError(13, "access denied")
                return real(path)
            return runs

        with patch.object(check_runner, "_runs", side_effect=denied(self.bin)):
            # Written with its folder: this file and no other was asked for.
            stop = self.missing(["../bin/" + FILE], cwd=self.work, env=self.env())
            self.assertEqual((stop.kind, stop.detail), ("unreadable", "EACCES"))
            self.assertIn("확인하지 못", str(stop))
            self.assertNotIn(str(self.bin), str(stop))  # Only what was registered is repeated.
            # A bare name: the search goes on to the next folder, as the system's own search does.
            found = resolve([TOOL], cwd=self.work, env=self.env(self.bin, self.other))
            self.assertEqual(found, [str(self.other / FILE)])
            # Nothing else has it: say that a candidate could not be examined, not that there was none.
            stop = self.missing([TOOL], cwd=self.work, env=self.env(self.bin))
            self.assertEqual(stop.kind, "unreadable")

    def test_folder_of_the_interpreter_is_searched_only_where_the_system_does(self):
        install(self.bin, "good")
        with patch.object(check_runner.sys, "executable", str(self.bin / "python-here")):
            if WINDOWS:
                self.assertEqual(resolve([TOOL], cwd=self.work, env=self.env()), [str(self.bin / FILE)])
                # The folder the check runs in stays excluded even when the interpreter lives there.
                self.missing([TOOL], cwd=self.bin, env=self.env())
            else:
                self.missing([TOOL], cwd=self.work, env=self.env())

    def test_program_written_with_a_folder_is_relative_to_where_the_check_runs(self):
        (self.work / "tools").mkdir()
        install(self.work / "tools", "good")
        found = resolve(["tools/" + FILE], cwd=self.work, env=self.env())
        self.assertEqual(Path(found[0]), self.work / "tools" / FILE)
        self.missing(["tools/" + FILE], cwd=self.other, env=self.env(self.work / "tools"))
        absolute = str(self.work / "tools" / FILE)
        self.assertEqual(resolve([absolute], cwd=self.other, env=self.env()), [absolute])
        self.missing([str(self.work / "tools" / "absent")], cwd=self.work, env=self.env())

    def test_folder_or_unusable_file_is_not_a_program(self):
        (self.bin / FILE).mkdir()
        self.assertEqual(self.missing([TOOL], cwd=self.work, env=self.env(self.bin)).kind, "missing")
        (self.bin / FILE).rmdir()
        if WINDOWS:
            # A batch file runs only when its extension is written. The lookup says so instead of guessing.
            (self.bin / (TOOL + ".cmd")).write_text("@exit /b 0\r\n")
            stop = self.missing([TOOL], cwd=self.work, env=self.env(self.bin))
            self.assertEqual((stop.kind, stop.detail), ("extension", TOOL + ".cmd"))
            self.assertIn(TOOL + ".cmd", str(stop))
            named = resolve([TOOL + ".cmd"], cwd=self.work, env=self.env(self.bin))
            self.assertEqual(subprocess.run(named, stdout=subprocess.DEVNULL).returncode, 0)
        else:
            (self.bin / TOOL).write_text("#!/bin/sh\nexit 0\n")  # No execute permission.
            self.assertEqual(self.missing([TOOL], cwd=self.work, env=self.env(self.bin)).kind, "missing")

    def test_refused_process_is_reported_without_a_local_path(self):
        install(self.bin, "broken")
        found = resolve([TOOL], cwd=self.work, env=self.env(self.bin))
        with self.assertRaises(NotStarted) as caught:
            check_runner.spawn(found, TOOL, stdout=subprocess.DEVNULL)
        stop = caught.exception
        self.assertEqual((stop.stage, stop.kind, stop.program), ("spawn", "refused", TOOL))
        self.assertTrue(stop.detail)
        self.assertNotIn(str(self.bin), str(stop))
        self.assertNotIn(str(self.bin), str(stop.record()))
        self.assertEqual(set(stop.record()), {"stage", "program", "kind", "detail"})
        self.assertEqual(set(check_runner.EXIT), {"prepare", "spawn"})
        self.assertFalse(set(check_runner.EXIT.values()) & {0, 1, 2})

    def test_created_process_gives_its_exit_code(self):
        process = check_runner.spawn([sys.executable, "-c", "raise SystemExit(7)"], "python")
        self.assertEqual(check_runner.wait(process), 7)


if __name__ == "__main__":
    unittest.main()
