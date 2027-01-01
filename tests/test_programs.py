"""git, gh and codex are never taken from the folder AWR works in. Real files, real Git, no network.

A file named like the tool is put into the current folder, which is where AWR's server runs: the
root of the repository it works on. Windows looks there before PATH unless the environment variable
NoDefaultCurrentDirectoryInExePath is set, so these tests take that variable away.

`test_regression_*` reproduce a defect of the code before the change. Those that start a real program
failed there on Windows only: other systems never search the current folder. `test_added_*` cover
behaviour that did not exist before. Some of those close a gap of an earlier version of this change
and are named so all the same: they use functions that version did not have, so they cannot run on it.

No test here depends on a git, gh, codex or node that the machine may have, except for the real Git
that a few of them start on purpose and find before anything is planted.
"""
import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import assessment
import awr
import check_runner
import ci_gate
import feature
import feature_view
import integration
import manager
import programs
from mcp_wire import serve

ROOT = Path(__file__).resolve().parent.parent
WINDOWS = os.name == "nt"
VARIABLE = "NoDefaultCurrentDirectoryInExePath"
HELP = (b"--ephemeral --skip-git-repo-check --ignore-user-config --web-search --no-read-memories "
        b"--no-subagents --output-schema --output-last-message")
# launch.py opens Claude Code from the user's own folder. Its lookups belong to the command line entry.
LATER = {"launch.py"}
# Any small program of the system. Given what these tests give it, it ends with a code that is not 0.
STARTS = Path(os.environ["SystemRoot"], "System32", "where.exe") if WINDOWS else None
KEYS = ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL")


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
        for name in (VARIABLE, programs.HANDED, *KEYS):
            os.environ.pop(name, None)
        os.chdir(self.repo)

    def only(self, *folders):
        """From here on a tool can be found in these folders and nowhere else, by the search of
        this change and by the one before it."""
        stub = patch.object(check_runner.sys, "executable", str(self.other / "none" / "python"))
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
        """Every start of git, gh or codex by name passes executable=programs.git() or programs.start(..),
        and no module asks shutil.which for one.

        Only a command written out as a list at the call is seen. One built elsewhere is not. That the
        path is the right one is what the tests that start a real program show."""
        bare, asked, seen = [], [], 0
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
                        and isinstance(first.elts[0], ast.Constant) and first.elts[0].value in programs.NAMES:
                    seen += 1
                    name = first.elts[0].value
                    wanted = ("git", []) if name == "git" else ("start", [name])  # start() of that very tool.
                    if not any(k.arg == "executable" and isinstance(k.value, ast.Call)
                               and isinstance(k.value.func, ast.Attribute)
                               and isinstance(k.value.func.value, ast.Name)
                               and (k.value.func.value.id, k.value.func.attr) == ("programs", wanted[0])
                               and [getattr(a, "value", None) for a in k.value.args] == wanted[1]
                               for k in node.keywords):
                        bare.append(where)
                if node.func.attr == "which":
                    asked.append(where)
        self.assertEqual((bare, asked), ([], []))
        self.assertGreaterEqual(seen, 9)  # The walk does see the calls: eight of git and one of gh.

    def test_regression_request_without_git_gets_the_reason(self):
        """Before the change a missing Git was an operating system error, which a request shows as a
        general failure. Now every caller gets the reason, and it is one a request passes on."""
        fake(self.repo, "git")
        self.only(self.other)
        for call in (lambda: awr.git("version"), lambda: feature._quiet("version"),
                     lambda: feature_view._git("version"), lambda: integration._git(self.other, "version")):
            with self.assertRaises(ValueError) as caught:
                call()
            self.assertEqual(str(caught.exception), programs.NO_GIT)

    def test_regression_request_without_git_reaches_the_client_as_the_reason(self):
        fake(self.repo, "git")
        self.only(self.other)
        frames = [{"id": 0, "method": "initialize",
                   "params": {"protocolVersion": "2025-11-25", "capabilities": {"elicitation": {"form": {}}}}},
                  {"method": "notifications/initialized"},
                  {"id": 5, "method": "tools/call", "params": {"name": "awr_status", "arguments": {"task": "CORE-01"}}}]
        raw = "".join(json.dumps(dict(jsonrpc="2.0", **frame)) + "\n" for frame in frames)
        out = BytesIO()
        serve(manager.TOOLS, manager.dispatch, BytesIO(raw.encode()), out)
        reply = [json.loads(line) for line in out.getvalue().splitlines()][-1]["result"]
        self.assertTrue(reply["isError"])
        self.assertEqual(reply["content"][0]["text"], programs.NO_GIT)

    def test_added_git_that_is_gone_is_a_reason_and_no_other_git_is_taken(self):
        wanted = fake(self.bin, "git")
        fake(self.other, "git")
        self.only(self.bin, self.other)
        self.assertEqual(programs.git(), str(wanted))
        wanted.unlink()
        self.assertIsNone(programs.path("git"))
        self.assertEqual(programs.start("git"), os.devnull)
        for call in (programs.git, lambda: awr.git("version"), lambda: programs.handover(os.environ)):
            with self.assertRaises(ValueError) as caught:
                call()
            self.assertEqual(str(caught.exception), programs.GIT_GONE)
        fake(self.bin, "git")  # Put back where it was: the same path works again.
        self.assertEqual(programs.git(), str(wanted))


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

    def test_added_entry_without_a_drive_is_not_an_absolute_folder(self):
        """On Windows a PATH entry that begins at the root but names no drive means another folder on
        every drive. os.path.isabs took it for absolute before Python 3.13, and so did the search."""
        wanted = fake(self.bin, "git")
        rooted = os.path.splitdrive(str(self.bin))[1]  # The same folder, as long as the drive is this one.
        self.assertTrue(check_runner.absolute(str(self.bin)))
        for entry in ("", ".", "bin", os.path.join("..", "bin")):
            self.assertFalse(check_runner.absolute(entry), entry)
        if WINDOWS:
            self.assertTrue(Path(rooted, wanted.name).is_file())
            self.assertFalse(check_runner.absolute(rooted))
            self.assertFalse(check_runner.absolute(str(self.bin)[:2] + "bin"))
            self.assertTrue(check_runner.absolute("\\\\server\\share\\bin"))
            self.assertTrue(check_runner.absolute("\\\\server\\share"))
            self.only(rooted)
            self.assertIsNone(programs.path("git"))
            with self.assertRaises(check_runner.NotStarted) as caught:
                check_runner.resolve(["git"], cwd=self.repo, env={"PATH": rooted})
            self.assertEqual(caught.exception.kind, "missing")
            with self.assertRaises(ValueError):  # Nor is such a path taken from the starting process.
                programs.adopt({programs.HANDED: os.path.splitdrive(str(wanted))[1]})
        self.only(self.bin)
        self.assertEqual(programs.path("git"), str(wanted))

    def test_regression_closed_folder_written_in_the_extended_form_stays_closed(self):
        """The repository and a folder inside it, on PATH with the prefix of the Windows extended form.
        The real comparison of the two spellings is used: nothing answers for it here."""
        inside = self.repo / "tools"
        inside.mkdir()
        for folder in (self.repo, inside):
            fake(folder, "git")
        wanted = fake(self.bin, "git")
        if not WINDOWS:
            self.only(self.repo, inside, self.bin)
            self.assertEqual(programs.path("git"), str(wanted))
            return
        long = "\\\\?\\" + str(self.repo)
        self.assertTrue(Path(long, "git.exe").is_file())
        for closed in ([], [self.repo]):  # Closed as the current folder, then as the repository AWR began in.
            with patch.object(programs, "_AVOID", []):
                if closed:
                    programs.avoid(long.upper())
                    os.chdir(self.other)
                self.only(long, long + "\\tools", long.upper())
                self.assertIsNone(programs.path("git"))
                self.only(long, long + "\\tools", "\\\\?\\" + str(self.bin))
                self.assertEqual(check_runner._same(programs.path("git")), check_runner._same(wanted))
        with self.assertRaises(ValueError):  # Handed to a lane's process, it is a full path and no file.
            programs.adopt({programs.HANDED: long + "\\absent.exe"})

    def test_added_file_that_leads_into_a_closed_folder_is_not_taken(self):
        """A link in an open folder to a file in the repository. Making a real link needs a right that
        Windows gives few accounts, so what the link leads to is answered for it here. That two
        spellings of one real folder compare equal is what the test above shows."""
        planted, link = fake(self.repo, "git"), fake(self.bin, "git")
        wanted = fake(self.other, "git")
        real = check_runner._same

        def same(path):
            return real(planted) if Path(str(path)) == link else real(path)

        with patch.object(check_runner, "_same", side_effect=same):
            self.only(self.bin, self.other)
            self.assertEqual(programs.path("git"), str(wanted))
            self.only(self.bin)
            self.assertIsNone(programs.path("git"))
        self.only(self.bin)
        self.assertEqual(programs.path("git"), str(link))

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
        real = check_runner._same

        def same(folder):
            if Path(str(folder)).name == "offline":
                raise FileNotFoundError(2, "the network path was not found")
            return real(folder)

        with patch.object(check_runner, "_same", side_effect=same):
            self.only(offline, self.bin)
            self.assertEqual(programs.path("git"), str(wanted))
            self.only(offline)
            self.assertIsNone(programs.path("git"))
            # The same for the program of a registered check.
            found = check_runner.resolve(["git"], cwd=self.repo, env={"PATH": f"{offline}{os.pathsep}{self.bin}"})
            self.assertEqual(found, [str(wanted)])
            with self.assertRaises(check_runner.NotStarted) as caught:
                check_runner.resolve(["git"], cwd=self.repo, env={"PATH": str(offline)})
            self.assertEqual(caught.exception.kind, "unreadable")

    def test_added_file_that_cannot_be_looked_at_is_not_a_file_that_is_missing(self):
        """What the operating system answers when the file itself is examined decides the reason, on
        every Python: Path.is_file() answers False to "access denied" from Python 3.14."""
        wanted = fake(self.bin, "git")
        real = os.stat

        def denied(path, *args, **kwargs):
            if Path(str(path)).parent == self.other:
                raise PermissionError(13, "access denied")
            return real(path, *args, **kwargs)

        with patch.object(check_runner.os, "stat", side_effect=denied):
            with self.assertRaises(PermissionError):
                check_runner._runs(self.other / wanted.name)
            self.assertFalse(check_runner._runs(self.bin / "absent"))
            self.assertTrue(check_runner._runs(wanted))
            with self.assertRaises(check_runner.NotStarted) as caught:
                check_runner.resolve(["git"], cwd=self.repo, env={"PATH": str(self.other)})
            self.assertEqual(caught.exception.kind, "unreadable")
            found = check_runner.resolve(["git"], cwd=self.repo, env={"PATH": f"{self.other}{os.pathsep}{self.bin}"})
            self.assertEqual(found, [str(wanted)])
            self.only(self.other, self.bin)  # The search for AWR's own tools goes on past it.
            self.assertEqual(programs.path("git"), str(wanted))
        with self.assertRaises(check_runner.NotStarted) as caught:
            check_runner.resolve(["git"], cwd=self.repo, env={"PATH": str(self.other)})
        self.assertEqual(caught.exception.kind, "missing")
        self.assertFalse(check_runner._runs(self.bin))  # A folder is not a file.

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


class Lane(Base):
    """The process of a lane's check runs in a task's folder. It is handed Git and never searches."""
    def test_added_lane_process_is_handed_git_and_nothing_else(self):
        wanted = fake(self.bin, "git")
        fake(self.bin, "gh")
        self.only(self.bin)
        programs.path("gh")
        stale = {"AWR_FOUND_GH": "x", "awr_found_codex": "y", programs.HANDED: str(self.other / "stale")}
        given = programs.handover(dict(os.environ, **stale))
        self.assertEqual({k: v for k, v in given.items() if k.upper().startswith("AWR_FOUND_")},
                         {programs.HANDED: str(wanted)})
        self.assertEqual(given["PATH"], os.environ["PATH"])
        planted = fake(self.other, "git")
        self.only(self.other)  # All that the lane's process could find by itself.
        self.assertEqual(programs.path("git"), str(planted))
        programs._FOUND.clear()
        programs.adopt(given)
        self.assertEqual(programs.git(), str(wanted))
        self.assertNotIn(programs.HANDED, given)  # What the check itself is started with does not carry it.

    def test_added_lane_process_does_not_search_for_git(self):
        """The Git handed over is missing, not a full path, or not a file. In the first version of this module the lane's
        process then searched from the task's folder and used what it found."""
        fake(self.other, "git")
        for given in (None, "", "git", os.path.join("bin", "git"), str(self.bin / "absent"), str(self.bin)):
            self.only(self.other)
            with self.assertRaises(ValueError) as caught:
                programs.adopt({} if given is None else {programs.HANDED: given})
            self.assertEqual(str(caught.exception), programs.GIT_GONE)
            self.assertEqual(programs._FOUND, {})

    def test_added_lane_process_without_a_usable_git_ends_before_it_does_anything(self):
        """The real entry point, started as its parent starts it. It ends with the code that says so.

        The code tells that nothing usable was handed over. A file that is there and cannot be started
        is not seen at this point: the first start of Git fails then, as an ordinary error."""
        planted = fake(self.other, "git")
        for given in (None, "", str(self.bin / "absent"), str(self.bin)):
            env = dict(os.environ, PATH=str(self.other), PYTHONIOENCODING="utf-8")
            if given is not None:
                env[programs.HANDED] = given
            done = subprocess.run([sys.executable, "-B", str(ROOT / "parallel.py"), "0" * 12, "AA-01"],
                                  cwd=self.other, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                                  timeout=120)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (check_runner.TOOL, b"", b""))
        self.assertEqual(sorted(p.name for p in self.other.iterdir()), [planted.name])
        self.assertNotIn(check_runner.TOOL, {0, 1, 2, check_runner.OUTPUT, *check_runner.EXIT.values()})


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
        real, refused = subprocess.run, []

        def run(*args, **kwargs):
            try:
                return real(*args, **kwargs)
            except OSError as exc:  # The operating system made no process.
                refused.append(kwargs.get("executable"))
                raise exc

        with patch.object(ci_gate.subprocess, "run", side_effect=run), self.assertRaises(ValueError) as caught:
            ci_gate._get("repos/o/r/pulls/1")
        self.assertIn("GitHub 조회 실패", str(caught.exception))
        self.assertEqual(refused, [os.devnull])

    def test_regression_codex_in_the_current_folder_is_not_chosen(self):
        name = "codex.cmd" if WINDOWS else "codex"
        fake(self.repo, name)
        wanted = fake(self.bin, name)
        self.only(self.bin)
        os.environ["PATHEXT"] = ".COM;.EXE;.BAT;.CMD"
        answers = [subprocess.CompletedProcess([], 0, HELP, b""),
                   subprocess.CompletedProcess([], 0, b"Logged in using ChatGPT", b"")]
        with patch.object(assessment.subprocess, "run", side_effect=answers) as run:
            found = assessment.command()
        self.assertEqual(os.path.normcase(found), os.path.normcase(str(wanted)))
        self.assertEqual([call.args[0][0] for call in run.call_args_list], [found, found])
        for call in run.call_args_list:  # Asked from a folder of AWR's own, not from the repository.
            self.assertNotIn(os.path.normcase(str(self.repo)), os.path.normcase(str(call.kwargs.get("cwd"))))
            self.assertEqual(call.kwargs["env"].get(VARIABLE), "1")

    def test_regression_program_a_batch_codex_starts_is_not_taken_from_the_repository(self):
        """A codex installed as a batch file starts `node` by name. One planted in the repository ran.

        The codex is one made here and the only one on PATH, and no `node` is on it, so the code before
        the change finds the same file and the machine's own tools take no part."""
        marker, began = self.repo / "planted-ran.txt", self.bin / "codex-began.txt"
        if WINDOWS:
            (self.bin / "codex.cmd").write_text('@echo began> "%~dp0codex-began.txt"\r\n@node %*\r\n')
            (self.repo / "node.cmd").write_text('@echo ran> "%~dp0planted-ran.txt"\r\n')
        else:
            script = self.bin / "codex"
            script.write_text('#!/bin/sh\necho began > "$(dirname "$0")/codex-began.txt"\nnode "$@"\n')
            script.chmod(0o755)
            planted = self.repo / "node"
            planted.write_text('#!/bin/sh\necho ran > "$(dirname "$0")/planted-ran.txt"\n')
            planted.chmod(0o755)
        self.only(self.bin)
        os.environ["PATHEXT"] = ".COM;.EXE;.BAT;.CMD"
        with self.assertRaises(ValueError) as caught:  # No `node` answers: not a Codex that can be used.
            assessment.command()
        self.assertIn("exec 옵션", str(caught.exception))
        self.assertTrue(began.exists())  # The codex made here did start.
        self.assertFalse(marker.exists())
        self.assertEqual(os.path.normcase(programs._FOUND["codex"]),
                         os.path.normcase(str(self.bin / ("codex.cmd" if WINDOWS else "codex"))))

    def test_added_assessment_runs_with_the_same_guard_as_the_questions_before_it(self):
        answer = subprocess.CompletedProcess([], 1, b"", b"")
        with patch.object(assessment.subprocess, "run", return_value=answer) as run, self.assertRaises(ValueError):
            assessment.isolated(str(self.bin / "codex"), "prompt", {}, {})
        self.assertEqual(run.call_args.kwargs["env"].get(VARIABLE), "1")
        self.assertNotIn(os.path.normcase(str(self.repo)), os.path.normcase(str(run.call_args.kwargs["cwd"])))


class ServerStart(Base):
    def test_added_server_that_is_asked_nothing_ends_without_an_error_with_or_without_git(self):
        """A missing Git does not keep the server from starting. What a request then gets is tested above."""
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
