"""git, gh and codex are never taken from the folder AWR works in. Real files, real Git, no network.

A file named like the tool is put into the current folder, which is where AWR's server runs: the
root of the repository it works on. Windows looks there before PATH unless the environment variable
NoDefaultCurrentDirectoryInExePath is set, so these tests take that variable away.

`test_regression_*` reproduce a defect of the code before the change. Those that start a real program
failed there on Windows only: other systems never search the current folder. `test_added_*` cover
behaviour that did not exist before.
"""
import ast
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import assessment
import awr
import ci_gate
import feature
import feature_view
import integration
import programs

ROOT = Path(__file__).resolve().parent.parent
WINDOWS = os.name == "nt"
VARIABLE = "NoDefaultCurrentDirectoryInExePath"
HELP = (b"--ephemeral --skip-git-repo-check --ignore-user-config --web-search --no-read-memories "
        b"--no-subagents --output-schema --output-last-message")
# launch.py opens Claude Code from the user's own folder. Its lookups belong to the command line entry.
LATER = {"launch.py"}
# Any small program of the system. Given what these tests give it, it ends with a code that is not 0.
STARTS = Path(os.environ["SystemRoot"], "System32", "where.exe") if WINDOWS else None


def fake(folder, name):
    """A file that starts but is not the tool: every call of it ends with a code that is not 0."""
    if WINDOWS and name.endswith((".cmd", ".bat")):
        target = folder / name
        target.write_text("@exit /b 3\r\n")
    elif WINDOWS:
        target = folder / (name + ".exe")
        shutil.copyfile(STARTS, target)
    else:
        target = folder / name
        target.write_text("#!/bin/sh\nexit 3\n")
        target.chmod(0o755)
    return target


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="awr-programs-")
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        top = Path(tmp.name).resolve()
        self.repo, self.bin, self.other = top / "repo", top / "bin", top / "other"
        for folder in (self.repo, self.bin, self.other):
            folder.mkdir()
        self.git = programs.path("git")  # The machine's own, found before anything is planted.
        for stub in (patch.dict(os.environ), patch.dict(programs._FOUND, clear=True),
                     patch.object(programs, "_AVOID", [])):
            stub.start()
            self.addCleanup(stub.stop)
        os.environ.pop(VARIABLE, None)
        os.chdir(self.repo)

    def only(self, *folders):
        """From here on a tool can be found in these folders and nowhere else."""
        stub = patch.object(programs.check_runner.sys, "executable", str(self.other / "none" / "python"))
        stub.start()
        self.addCleanup(stub.stop)
        os.environ["PATH"] = os.pathsep.join(map(str, folders))
        os.environ.pop("SystemRoot", None)
        programs._FOUND.clear()

    def real(self, *args, cwd):
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_COMMITTER_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                   GIT_COMMITTER_EMAIL="t@example.invalid", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        return subprocess.run([self.git, *args], cwd=cwd, env=env, check=True, stdin=subprocess.DEVNULL,
                              capture_output=True).stdout.decode("utf-8").strip()


class Git(Base):
    def test_regression_git_in_the_current_folder_is_not_started(self):
        fake(self.repo, "git")
        self.assertTrue(awr.git("version").startswith("git version"))
        self.assertTrue(feature._quiet("version").stdout.startswith(b"git version"))
        self.assertTrue(feature_view._git("version").startswith(b"git version"))
        self.assertTrue(integration._git(self.other, "version").startswith("git version"))
        with patch.object(feature_view, "_PINS", None):
            major, minor = map(int, self.real("version", cwd=self.other).split()[2].split(".")[:2])
            self.assertEqual(feature_view._pins(), (major, minor) >= (2, 41))

    def test_regression_commits_are_copied_by_the_real_git(self):
        source, target = self.other / "source", self.other / "target"
        for folder in (source, target):
            folder.mkdir()
            self.real("init", "-q", cwd=folder)
        (source / "a.txt").write_text("a\n")
        self.real("add", "a.txt", cwd=source)
        self.real("commit", "-q", "-m", "one", cwd=source)
        sha = self.real("rev-parse", "HEAD", cwd=source)
        fake(self.repo, "git")
        integration._copy_objects(source, target, [sha])
        self.assertEqual(self.real("cat-file", "-t", sha, cwd=target), "commit")

    def test_regression_every_start_by_name_names_the_program_it_found(self):
        """No module starts git, gh or codex by a bare name alone, and none asks shutil.which for one.

        Only a command written out as a list at the call is seen. One built elsewhere is not."""
        bare, asked = [], []
        for file in sorted(ROOT.glob("*.py")):
            if file.name in LATER:
                continue
            for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
                if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                    continue
                first = node.args[0] if node.args else None
                where = f"{file.name}:{node.lineno}"
                if node.func.attr in ("run", "Popen", "call", "check_call", "check_output") \
                        and isinstance(first, ast.List) and first.elts \
                        and isinstance(first.elts[0], ast.Constant) and first.elts[0].value in programs.NAMES \
                        and not any(k.arg == "executable" for k in node.keywords):
                    bare.append(where)
                if node.func.attr == "which":
                    asked.append(where)
        self.assertEqual((bare, asked), ([], []))

    def test_regression_request_without_git_gets_the_reason(self):
        """Before the change a missing Git was an operating system error, which a request shows as a
        general failure. Now every caller gets the reason, and it is one a request passes on."""
        fake(self.repo, "git")
        self.only(self.other)
        for call in (lambda: awr.git("version"), lambda: feature._quiet("version"),
                     lambda: feature_view._git("version"), lambda: integration._git(self.other, "version")):
            with self.assertRaises(ValueError) as caught:
                call()
            self.assertIn("Git 실행 파일을 찾지 못했습니다", str(caught.exception))


class Lookup(Base):
    def test_added_current_folder_is_skipped_however_path_names_it(self):
        planted, wanted = fake(self.repo, "git"), fake(self.bin, "git")
        inside = self.repo / "tools"
        inside.mkdir()
        fake(inside, "git")
        self.only(".", "", self.repo, "repo", inside, self.bin)
        self.assertEqual(programs.path("git"), str(wanted))
        self.assertEqual(programs.git(), str(wanted))
        self.assertEqual(programs.start("git"), str(wanted))
        self.only(".", self.repo, inside)
        self.assertIsNone(programs.path("git"))
        self.assertEqual(programs.start("git"), os.devnull)
        self.assertTrue(planted.is_file())

    def test_added_repository_awr_was_started_in_is_skipped_from_a_task_folder(self):
        """A task's folder is beside the repository, not inside it. The repository stays closed there."""
        inside = self.repo / "tools"
        inside.mkdir()
        for folder in (self.repo, inside):
            fake(folder, "gh")
        programs.avoid(self.repo)
        os.chdir(self.other)
        self.only(self.repo, inside)
        self.assertIsNone(programs.path("gh"))
        wanted = fake(self.bin, "gh")
        self.only(self.repo, inside, self.bin)
        self.assertEqual(programs.path("gh"), str(wanted))
        with patch.object(programs, "_AVOID", []):  # What the lookup did before it was told.
            programs._FOUND.clear()
            self.assertEqual(Path(programs.path("gh")).parent, self.repo)

    def test_added_path_that_was_found_is_kept_and_a_miss_is_not(self):
        self.only(self.bin)
        self.assertIsNone(programs.path("git"))
        wanted = fake(self.bin, "git")  # Installed after the first request.
        self.assertEqual(programs.path("git"), str(wanted))
        fake(self.other, "git")
        os.environ["PATH"] = str(self.other)
        os.chdir(self.bin)
        self.assertEqual(programs.path("git"), str(wanted))

    def test_regression_path_entry_that_cannot_be_examined_does_not_stop_the_search(self):
        """A folder on PATH that cannot be reached, such as a network share that is offline, raised
        an operating system error out of the lookup. The first version of this module had that too."""
        wanted = fake(self.bin, "git")
        offline = self.other / "offline"
        real = programs.check_runner._same

        def same(folder):
            if Path(str(folder)).name == "offline":
                raise FileNotFoundError(2, "the network path was not found")
            return real(folder)

        with patch.object(programs.check_runner, "_same", side_effect=same):
            self.only(offline, self.bin)
            self.assertEqual(programs.path("git"), str(wanted))
            self.only(offline)
            self.assertIsNone(programs.path("git"))
            # The same for the program of a registered check.
            found = programs.check_runner.resolve(["git"], cwd=self.repo, env={"PATH": f"{offline}{os.pathsep}{self.bin}"})
            self.assertEqual(found, [str(wanted)])
            with self.assertRaises(programs.check_runner.NotStarted) as caught:
                programs.check_runner.resolve(["git"], cwd=self.repo, env={"PATH": str(offline)})
            self.assertEqual(caught.exception.kind, "unreadable")

    def test_added_only_codex_may_be_a_batch_file(self):
        if WINDOWS:
            for name in programs.NAMES:
                fake(self.bin, name + ".cmd")
            self.only(self.bin)
            self.assertIsNone(programs.path("git"))
            self.assertIsNone(programs.path("gh"))
            self.assertEqual(programs.path("codex"), str(self.bin / "codex.cmd"))
        else:
            wanted = fake(self.bin, "codex")
            self.only(self.bin)
            self.assertEqual(programs.path("codex"), str(wanted))

    def test_added_program_that_was_not_found_cannot_start(self):
        with self.assertRaises(OSError):
            subprocess.run(["gh", "--version"], executable=os.devnull, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def test_added_task_process_takes_what_its_parent_found(self):
        wanted = fake(self.bin, "git")
        self.only(self.bin)
        self.assertEqual(programs.handover(), {})
        programs.path("git")
        given = programs.handover()
        self.assertEqual(given, {"AWR_FOUND_GIT": str(wanted)})
        planted = fake(self.other, "git")
        os.chdir(self.repo)
        self.only(self.other)  # All that the task's process could find by itself.
        self.assertEqual(programs.path("git"), str(planted))
        programs._FOUND.clear()
        programs.adopt(given)
        self.assertEqual(programs.path("git"), str(wanted))
        programs._FOUND.clear()
        for refused in ("git", "bin/git", str(self.bin / "absent")):
            programs.adopt({"AWR_FOUND_GIT": refused})
            self.assertEqual(programs._FOUND, {})


class Others(Base):
    def test_regression_gh_is_started_by_the_path_that_was_found(self):
        fake(self.repo, "gh")
        wanted = fake(self.bin, "gh")
        self.only(self.bin)
        answer = subprocess.CompletedProcess([], 0, b"{}")
        with patch.object(ci_gate.subprocess, "run", return_value=answer) as run:
            self.assertEqual(ci_gate._get("repos/o/r/pulls/1"), {})
        self.assertEqual(run.call_args.args[0][:2], ["gh", "api"])
        self.assertEqual(run.call_args.kwargs.get("executable"), str(wanted))

    def test_added_gh_that_is_missing_is_a_refusal_and_no_process(self):
        fake(self.repo, "gh")
        self.only(self.other)
        with self.assertRaises(ValueError) as caught:
            ci_gate._get("repos/o/r/pulls/1")
        self.assertIn("GitHub 조회 실패", str(caught.exception))

    def test_regression_codex_in_the_current_folder_is_not_chosen(self):
        name = "codex.cmd" if WINDOWS else "codex"
        fake(self.repo, name)
        wanted = fake(self.bin, name)
        answers = [subprocess.CompletedProcess([], 0, HELP, b""),
                   subprocess.CompletedProcess([], 0, b"Logged in using ChatGPT", b"")]
        clean = {"PATH": str(self.bin), "PATHEXT": ".COM;.EXE;.BAT;.CMD"}
        with patch.dict(os.environ, clean, clear=True), \
                patch.object(assessment.subprocess, "run", side_effect=answers) as run:
            found = assessment.command()
        self.assertEqual(os.path.normcase(found), os.path.normcase(str(wanted)))
        self.assertEqual([call.args[0][0] for call in run.call_args_list], [found, found])
        for call in run.call_args_list:  # Asked from a folder of AWR's own, not from the repository.
            self.assertNotIn(os.path.normcase(str(self.repo)), os.path.normcase(str(call.kwargs.get("cwd"))))
            self.assertEqual(call.kwargs["env"].get(VARIABLE), "1")

    def test_regression_program_a_batch_codex_starts_is_not_taken_from_the_repository(self):
        """A codex installed as a batch file starts `node` by name. One planted in the repository ran."""
        marker = self.repo / "planted-ran.txt"
        if WINDOWS:
            (self.bin / "codex.cmd").write_text("@node %*\r\n")
            (self.repo / "node.cmd").write_text('@echo ran> "%~dp0planted-ran.txt"\r\n')
        else:
            script = self.bin / "codex"
            script.write_text('#!/bin/sh\nnode "$@"\n')
            script.chmod(0o755)
            planted = self.repo / "node"
            planted.write_text('#!/bin/sh\necho ran > "$(dirname "$0")/planted-ran.txt"\n')
            planted.chmod(0o755)
        programs._FOUND.clear()
        programs._FOUND["codex"] = str(self.bin / ("codex.cmd" if WINDOWS else "codex"))
        for name in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL"):
            os.environ.pop(name, None)
        with self.assertRaises(ValueError):  # Whatever `node` this machine has, it is not Codex.
            assessment.command()
        self.assertFalse(marker.exists())


class ServerStart(Base):
    def test_added_server_finds_the_tools_in_the_project_folder_before_it_serves(self):
        """A server asked nothing ends at once and without an error, with or without Git."""
        names = ("git.exe",) if WINDOWS else ("git",)
        kept = [entry for entry in os.environ.get("PATH", "").split(os.pathsep)
                if entry and not any(Path(entry.strip('"'), name).is_file() for name in names)]
        for path in (os.environ.get("PATH", ""), os.pathsep.join(kept)):
            done = subprocess.run([sys.executable, "-B", str(ROOT / "manager.py"), "--project", str(self.repo)],
                                  env=dict(os.environ, PATH=path, PYTHONIOENCODING="utf-8"),
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b"", b""))


if __name__ == "__main__":
    unittest.main()
