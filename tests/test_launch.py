"""The command line entry: awr, awr --pick and awr doctor.

No real window and no live AI conversation. The one call that would open Claude Code is replaced,
and whether claude and a python are to be found is said by the test and not by what this machine
has. Git and the repositories are real. These tests may themselves be run from inside an AI session
or a CI run, so the signs of one are taken out of the environment first.

`test_control_*` describe what stays as it was. `test_added_*` cover what did not exist before.
"""
import contextlib
import hashlib
import io
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import awr
import diagnosis
import launch
import manager
import programs

import test_check_launch as base

WINDOWS = os.name == "nt"
KIT = Path(launch.__file__).resolve().parent
START = launch.start  # The real one. Every test gets a stand-in for it.
CLAUDE = os.path.join(os.sep, "tools", "claude")
OPENED = ["--plugin-dir", str(KIT), "--agent", "awr:manager"]


def tree(folder):
    """Every file under the folder and what it holds, Git's own included, and every folder."""
    return {p.as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
            for p in sorted(Path(folder).rglob("*"))}


def names(env):
    return {key.upper(): value for key, value in env.items()}


class Entry(base.Repo):
    """A repository with a commit and a folder beside it that is none. Nothing can open a conversation."""
    def setUp(self):
        super().setUp()
        self.plain = self.home.parent / "plain"
        self.deep = self.home / "src" / "deep"
        self.plain.mkdir()
        self.deep.mkdir()
        for name in (*launch.INSIDE, *launch.ELSEWHERE, launch.RULE):
            os.environ.pop(name, None)
        self.claude, self.python = True, True
        real = programs.look
        for stub in (patch.dict(programs._FOUND), patch.object(programs, "_AVOID", []),
                     patch.object(programs, "look", side_effect=lambda name, batch=():
                                  (CLAUDE if self.claude else None) if name == "claude" else real(name, batch)),
                     patch.object(diagnosis, "_named", side_effect=lambda name: self.python)):
            stub.start()
            self.addCleanup(stub.stop)
        for name, answer in (("start", 0), ("choose", str(self.home))):
            stub = patch.object(launch, name, return_value=answer)
            setattr(self, name, stub.start())
            self.addCleanup(stub.stop)

    def run_awr(self, *words, **env):
        """(exit code, what was printed, what was said as an error), as the command gives them."""
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", ["launch.py", *words]), patch.dict(os.environ, env), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = launch.run()
        return code, out.getvalue(), err.getvalue()

    def assert_opened_once_at(self, root):
        self.start.assert_called_once()
        argv, folder, env = self.start.call_args.args
        self.assertEqual((argv[0], argv[1:]), (CLAUDE, OPENED))
        self.assertEqual(folder, Path(root).resolve())
        self.assertEqual(names(env)["CLAUDE_CODE_FORK_SUBAGENT"], "0")


class Open(Entry):
    def test_control_folder_chosen_once_opens_a_single_manager(self):
        with patch.object(sys, "argv", ["launch.py", "--pick"]), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(launch.main(), 0)
        self.choose.assert_called_once()
        self.assert_opened_once_at(self.home)

    def test_control_folder_cancellation_never_starts_claude(self):
        self.choose.return_value = ""
        with patch.object(sys, "argv", ["launch.py", "--pick"]):
            self.assertEqual(launch.main(), 0)
        self.start.assert_not_called()

    def test_control_what_claude_ends_with_is_what_the_command_ends_with(self):
        self.start.return_value = 3
        self.assertEqual(self.run_awr()[0], 3)

    def test_added_typed_in_a_subfolder_it_opens_once_at_the_root(self):
        os.chdir(self.deep)
        code, out, err = self.run_awr()
        self.assertEqual((code, err), (0, ""))
        self.assertIn(str(self.home), out)
        self.choose.assert_not_called()
        self.assert_opened_once_at(self.home)
        self.assertEqual(Path.cwd(), self.home)

    def test_added_folder_named_from_elsewhere_opens_at_its_root(self):
        os.chdir(self.plain)
        self.assertEqual(self.run_awr(str(self.deep))[0], 0)
        self.assert_opened_once_at(self.home)

    def test_added_nothing_is_opened_from_inside_a_session(self):
        for name in launch.INSIDE:
            for words in ((), ("--pick",), (str(self.home),)):
                with self.subTest(name=name, words=words):
                    code, out, err = self.run_awr(*words, **{name: "1"})
                    self.assertEqual((code, out), (1, ""))
                    self.assertIn("AWR 세션을 새로 열지 않습니다", err)
                    self.assertIn(name, err)
        self.start.assert_not_called()
        self.choose.assert_not_called()

    def test_added_folder_that_is_no_repository_is_told_and_nothing_opens(self):
        os.chdir(self.plain)
        code, out, err = self.run_awr()
        self.assertEqual((code, out), (1, ""))
        self.assertIn("AWR 세션을 열 수 없습니다.", err)
        self.assertIn("[실패] 저장소", err)
        self.assertIn("Git 저장소가 아님", err)
        self.assertIn("awr doctor", err)
        self.start.assert_not_called()

    def test_added_repository_without_a_commit_is_told_and_nothing_opens(self):
        empty = self.home.parent / "empty"
        empty.mkdir()
        os.chdir(empty)
        awr.git("init", "-q")
        code, _, err = self.run_awr()
        self.assertEqual(code, 1)
        self.assertIn("커밋이 없음", err)
        self.assertIn("첫 커밋을 만든 뒤", err)
        self.start.assert_not_called()

    def test_added_missing_claude_is_told_and_nothing_opens(self):
        self.claude = False
        code, _, err = self.run_awr()
        self.assertEqual(code, 1)
        self.assertIn("[실패] Claude Code CLI: PATH에서 찾지 못함", err)
        self.assertNotIn("[실패] 저장소", err, "what is in order is not listed as a reason")
        self.start.assert_not_called()

    def test_added_name_python_that_leads_nowhere_is_told_and_nothing_opens(self):
        self.python = False
        code, _, err = self.run_awr()
        self.assertEqual(code, 1)
        self.assertIn("[실패] Python", err)
        self.assertIn("PATH에 python이라는 이름이 없음", err)
        self.start.assert_not_called()

    def test_added_folder_that_is_not_there_is_a_reason_and_no_bare_error(self):
        for missing in ("nowhere", "proof.py"):  # Not there, and a file.
            with self.subTest(missing=missing):
                code, out, err = self.run_awr(missing)
                self.assertEqual((code, out, err.strip()), (1, "", f"폴더를 열 수 없습니다: {missing}"))
        self.start.assert_not_called()

    def test_added_nothing_in_the_repository_is_changed_by_opening_or_by_looking(self):
        def seen():
            return (tree(self.home), awr.git("status", "--porcelain=v1", "--untracked-files=all"),
                    awr.git("for-each-ref"))
        before = seen()
        for words in ((), ("doctor",), ("--pick",)):
            os.chdir(self.deep)
            code, out, err = self.run_awr(*words)
            os.chdir(self.home)
            self.assertEqual((code, err), (0, ""), words)
            self.assertIn(str(self.home), out.splitlines()[0])  # It got as far as the repository.
            self.assertEqual(seen(), before, words)
        self.assertEqual(self.start.call_count, 2)

    def test_added_repository_named_by_the_environment_is_refused_before_anything_is_looked_at(self):
        """Git would take the repository from these, and a relative one leads nowhere from the root."""
        for name, value in (("GIT_DIR", "../.git"), ("GIT_WORK_TREE", str(self.plain)), ("GIT_DIR", str(self.home / ".git"))):
            with self.subTest(name=name, value=value):
                os.chdir(self.deep)
                code, out, err = self.run_awr(**{name: value})
                self.assertEqual((code, out), (1, ""))
                self.assertIn(f"환경 변수 {name}이(가) 설정돼 있습니다.", err)
        self.start.assert_not_called()

    def test_added_git_found_before_its_folder_was_closed_is_forgotten_and_looked_for_again(self):
        """Where the root is not the folder closed at first, the Git kept from the first search may lie in it."""
        real = programs.git()
        inside = self.home / "held"
        inside.mkdir()
        planted = inside / Path(real).name
        planted.write_bytes(b"")
        planted.chmod(0o755)
        programs._FOUND["git"] = str(planted)
        programs.avoid(self.home)
        programs.recheck("git")
        self.assertNotIn("git", programs._FOUND)
        self.assertEqual(os.path.normcase(programs.git()), os.path.normcase(real))
        programs.recheck("git")  # One that lies outside every closed folder is kept.
        self.assertEqual(os.path.normcase(programs._FOUND["git"]), os.path.normcase(real))

    def test_added_conversation_gets_the_person_s_environment_with_the_current_folder_closed_to_cmd(self):
        for had in (None, "1", "0"):
            with self.subTest(had=had):
                self.run_awr(MINE="kept", **({} if had is None else {launch.RULE: had}))
                env = self.start.call_args.args[2]
                given = names(env)
                self.assertEqual(given["MINE"], "kept")
                self.assertEqual(len(given), len(env), "no name is there twice in two spellings")
                if WINDOWS:
                    self.assertEqual(given[launch.RULE.upper()], "1")
                else:
                    self.assertEqual(given.get(launch.RULE.upper()), had)

    def test_regression_node_lying_in_the_repository_is_not_what_a_claude_command_file_starts(self):
        """claude installed as a command file starts node by its bare name, and it is started in the
        repository. Without the rule cmd.exe takes a node that lies there."""
        if not WINDOWS:  # The current folder is searched for a bare name by cmd.exe only.
            return
        (self.bin / "claude.cmd").write_text("@echo off\r\nnode %*\r\n")  # What such a file comes to.
        (self.bin / "node.cmd").write_text("@exit /b 5\r\n")  # The node on PATH.
        (self.home / "node.cmd").write_text("@exit /b 7\r\n")  # One that lies in the repository.
        argv = [str(self.bin / "claude.cmd"), "--agent", "awr:manager"]
        bare = {k: v for k, v in os.environ.items() if k.upper() != launch.RULE.upper()}
        self.assertEqual(START(argv, self.home, bare), 7, "what the folder does to a start that takes no care")
        self.assertEqual(START(argv, self.home, launch.passed(bare)), 5)

    def test_added_git_asked_for_the_root_is_not_one_lying_in_the_repository(self):
        """PATH names a folder in the repository that holds a git. The search is closed to it before it is made."""
        held = self.home / "held"  # In the repository, and not in the folder the command is typed in.
        held.mkdir()
        planted = held / ("git.exe" if WINDOWS else "git")
        planted.write_bytes(Path(programs.git()).read_bytes())  # A file that can be found. It is never started.
        planted.chmod(0o755)
        programs._FOUND.clear()
        os.chdir(self.deep)
        code, _, err = self.run_awr(PATH=str(held) + os.pathsep + os.environ["PATH"])
        self.assertEqual((code, err), (0, ""))
        self.assertNotEqual(Path(programs._FOUND["git"]).resolve().parent, held.resolve())
        self.assert_opened_once_at(self.home)

    def test_added_more_words_than_one_folder_is_a_usage_error(self):
        for words in (("a", "b"), ("doctor", "a", "b"), ("--pick", "a"), ("--pick", "doctor")):
            with self.subTest(words=words), self.assertRaises(SystemExit) as stopped:
                self.run_awr(*words)
            self.assertEqual(stopped.exception.code, 2)
        self.start.assert_not_called()
        self.choose.assert_not_called()


class Doctor(Entry):
    def test_added_doctor_says_every_item_and_opens_nothing(self):
        code, out, err = self.run_awr("doctor")
        self.assertEqual((code, err), (0, ""))
        first, verdict = out.splitlines()[:2]
        self.assertEqual(first, f"AWR 환경 점검 · {self.home}")
        self.assertEqual(verdict, "판정: 저장소를 등록하면 시작할 수 있습니다.")
        for part in ("[확인] Python: ", f"[확인] Claude Code CLI: {CLAUDE}", "[확인] 저장소: ",
                     "[참고] 등록한 설정: ", "참고: " + diagnosis.ENTRY, "참고: " + diagnosis.READ_ONLY):
            self.assertIn(part, out)
        self.assertRegex(out, r"(?m)^\[(확인|주의)\] Git: ")  # A Git older than 2.41 works and is warned of.
        self.assertNotIn(diagnosis.SESSION, out)
        self.start.assert_not_called()
        self.choose.assert_not_called()

    def test_added_doctor_in_a_subfolder_looks_at_the_root(self):
        os.chdir(self.deep)
        code, out, _ = self.run_awr("doctor")
        self.assertEqual((code, out.splitlines()[0]), (0, f"AWR 환경 점검 · {self.home}"))
        os.chdir(self.plain)
        code, out, _ = self.run_awr("doctor", str(self.deep))
        self.assertEqual((code, out.splitlines()[0]), (0, f"AWR 환경 점검 · {self.home}"))

    def test_added_doctor_where_awr_cannot_work_says_why_and_ends_with_a_failure(self):
        os.chdir(self.plain)
        code, out, err = self.run_awr("doctor")
        self.assertEqual((code, err), (1, ""))
        self.assertIn("판정: 이 폴더에서는 AWR을 쓸 수 없습니다.", out)
        self.assertIn("[실패] 저장소: ", out)
        self.assertIn("    조치: 기존 Git 저장소의 루트 폴더에서 AWR을 여세요.", out)
        self.start.assert_not_called()

    def test_added_doctor_says_that_claude_is_missing(self):
        self.claude = False
        code, out, _ = self.run_awr("doctor")
        self.assertEqual(code, 1)
        self.assertIn("판정: Claude Code CLI를 찾지 못해 AWR 세션을 열 수 없습니다.", out)
        self.assertIn("[실패] Claude Code CLI: PATH에서 찾지 못함", out)

    def test_added_doctor_says_that_the_name_python_leads_nowhere(self):
        self.python = False
        code, out, _ = self.run_awr("doctor")
        self.assertEqual(code, 1)
        self.assertIn("[실패] Python: ", out)
        self.assertIn("AWR 서버는 python이라는 이름으로 시작됩니다.", out)

    def test_added_doctor_answers_inside_a_session_too(self):
        for name in launch.INSIDE:
            with self.subTest(name=name):
                self.assertEqual(self.run_awr("doctor", **{name: "1"})[0], 0)
        self.start.assert_not_called()

    def test_control_diagnosis_asked_in_a_conversation_is_as_it_was(self):
        self.claude = False
        with contextlib.redirect_stdout(io.StringIO()):
            told = manager.dispatch("awr_diagnose", {}, None)
        items = {item["id"]: item for item in told["items"]}
        self.assertEqual((items["claude"]["state"], items["python"]["label"]), (diagnosis.WARN, "AWR 서버의 Python"))
        self.assertIn("지금 세션에는 영향이 없습니다.", items["claude"]["action"])
        self.assertEqual(told["notes"], [diagnosis.SESSION, diagnosis.READ_ONLY])
        self.assertNotIn("claude", told["blocked"])
        self.python = False  # Only the command line asks whether the name python leads anywhere.
        with contextlib.redirect_stdout(io.StringIO()):
            told = manager.dispatch("awr_diagnose", {}, None)
        self.assertEqual(told["items"][0]["state"], diagnosis.OK)


class Named(TestCase):
    def test_added_name_is_looked_for_in_the_folders_of_path_and_nowhere_else(self):
        """Not beside the running Python and not in the current folder: the server is started by another program."""
        tmp = tempfile.TemporaryDirectory(prefix="awr-named-")
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        holds, empty = Path(tmp.name, "holds"), Path(tmp.name, "empty")
        holds.mkdir()
        empty.mkdir()
        (holds / ("python.exe" if WINDOWS else "python")).write_bytes(b"")
        os.chdir(holds)
        for path, found in ((str(empty), False), ("", False), (str(empty) + os.pathsep + str(holds), True),
                            (os.pathsep + '"' + str(holds) + '"', True), (str(Path(tmp.name, "gone")), False)):
            with self.subTest(path=path), patch.dict(os.environ, PATH=path):
                self.assertEqual(diagnosis._named("python"), found)


class Script(TestCase):
    """cli/awr.cmd, the file a person puts on PATH."""
    SCRIPT = KIT / "cli" / "awr.cmd"

    def test_added_entry_script_has_a_folder_of_its_own_that_is_not_bin(self):
        """Beside AWR.cmd the name awr would be the same file to Windows, and a plugin's bin folder is
        on the PATH of the tools inside a session."""
        self.assertTrue(self.SCRIPT.is_file())
        self.assertEqual([p.name for p in self.SCRIPT.parent.iterdir()], ["awr.cmd"])
        self.assertFalse((KIT / "bin").exists())
        self.assertTrue((KIT / "AWR.cmd").is_file())
        text = self.SCRIPT.read_text(encoding="ascii")
        self.assertIn('python -B "%~dp0..\\launch.py" %*', text)
        self.assertEqual(text.rstrip().splitlines()[-1], 'python -B "%~dp0..\\launch.py" %*')
        self.assertNotIn("%errorlevel%", text.lower().replace("rem %errorlevel%", ""))
        self.assertIn('set "NoDefaultCurrentDirectoryInExePath=1"', text)
        self.assertLess(text.index("NoDefaultCurrentDirectoryInExePath=1"), text.index("python -B"))
        self.assertNotIn("--pick", text)
        self.assertNotIn("pause", text)

    def test_added_entry_script_does_not_start_a_python_lying_in_the_project_folder(self):
        if not WINDOWS:  # A command file of Windows. Elsewhere there is nothing of it to start.
            return
        tmp = tempfile.TemporaryDirectory(prefix="awr-entry-")
        self.addCleanup(tmp.cleanup)
        project = Path(tmp.name).resolve()
        (project / "python.cmd").write_text("@echo PLANTED\r\n@exit /b 7\r\n")
        env = {k: v for k, v in os.environ.items()
               if k.upper() not in (launch.RULE.upper(), *launch.INSIDE) and not k.upper().startswith("GIT_")}
        env.update(PYTHONIOENCODING="utf-8", ERRORLEVEL="0")  # A variable of that name must not be what is returned.
        shell = os.environ.get("ComSpec", "cmd.exe")
        # What the folder does to a command file that takes no care: the planted file is what starts.
        bare = subprocess.run([shell, "/d", "/c", "python", "-c", "pass"], cwd=project, env=env,
                              capture_output=True, stdin=subprocess.DEVNULL)
        self.assertEqual((bare.returncode, bare.stdout.strip()), (7, b"PLANTED"))
        done = subprocess.run([shell, "/d", "/c", str(self.SCRIPT), "doctor"], cwd=project, env=env,
                              capture_output=True, stdin=subprocess.DEVNULL)
        said = done.stdout.decode("utf-8", errors="replace")
        self.assertNotIn(b"PLANTED", done.stdout + done.stderr)
        self.assertIn("AWR 환경 점검", said)
        self.assertIn("Git 저장소가 아님", said)
        self.assertEqual(done.returncode, 1, "a folder that is no repository: the doctor's own answer")
        self.assertEqual(sorted(p.name for p in project.iterdir()), ["python.cmd"])
