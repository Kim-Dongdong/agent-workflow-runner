"""The check commands a diagnosis proposes before a repository is registered.

Real Git repositories, asked through the tool as a client would ask. The marker files are written by
the test and the tools are stand-ins put on PATH: what this machine has installed is not what is
found, except the Python that runs the tests. A stand-in that is a command file leaves a file behind
if it is ever started, and every file of the repository is compared before and after.
"""
import contextlib
import io
import json
import os
import shutil
import sys
from pathlib import Path
from unittest.mock import patch

import candidates
import check_runner
import launch

import test_check_launch as base
import test_diagnosis as asked

WINDOWS = os.name == "nt"
USE = "등록할 때 이 가운데 고르거나 다른 명령을 알려 주세요."


def named(tool, extension):
    return tool + extension if WINDOWS else tool


def same(one, other):
    return os.path.normcase(os.path.realpath(one)) == os.path.normcase(os.path.realpath(other))


class Proposed(asked.Asked):
    def setUp(self):
        super().setUp()
        # Only the stand-ins of this test are on PATH, beside what Windows itself always looks in.
        only = patch.dict(os.environ, PATH=str(self.bin))
        only.start()
        self.addCleanup(only.stop)

    def put(self, name):
        """A program of this name on PATH that can be started, and that nothing here may start."""
        target = self.bin / name
        if name.endswith((".cmd", ".bat")):
            target.write_text("@echo started> \"%~dp0started-" + name + ".txt\"\r\n")
        elif WINDOWS:
            shutil.copyfile(Path(os.environ["SystemRoot"], "System32", "hostname.exe"), target)
        else:
            target.write_text("#!/bin/sh\ntouch \"$(dirname \"$0\")/started-" + name + ".txt\"\n")
            target.chmod(0o755)
        return target

    def mark(self, name, text=""):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        if not WINDOWS and name in ("mvnw", "gradlew"):
            path.chmod(0o755)
        return path

    def ask(self):
        told, items = self.look()
        self.assertEqual(sorted(p.name for p in self.bin.glob("started-*")), [], "a candidate was started")
        return told, items

    def found(self):
        return [(c["test"], c["basis"]) for c in self.ask()[0]["candidates"]]

    def test_added_one_marker_gives_one_candidate_with_its_ground(self):
        cargo = self.put("cargo.exe" if WINDOWS else "cargo")
        self.mark("Cargo.toml", "[package]\nname = \"x\"\n")
        told, items = self.ask()
        one, = told["candidates"]
        self.assertTrue(same(one.pop("program"), cargo))
        self.assertEqual(one, dict(test=["cargo", "test"], basis="Cargo.toml", registers=True, rule=None,
                                   starts=True, missing=None))
        self.assertEqual((items["candidates"]["state"], items["candidates"]["detail"]),
                         ("info", "cargo test (근거 Cargo.toml)"))
        self.assertIn(USE, items["candidates"]["action"])
        self.assertIn("실행해 보지 않았습니다", items["candidates"]["action"])
        self.assertEqual(told["verdict"], "저장소를 등록하면 시작할 수 있습니다.")

    def test_added_repository_without_a_marker_gets_no_candidate_and_is_told_to_say_the_command(self):
        told, items = self.ask()
        self.assertEqual(told["candidates"], [])
        self.assertEqual(items["candidates"]["detail"], "빌드 도구의 표식 파일에서 찾은 후보 없음")
        self.assertIn("검사 명령을 직접 알려 주세요.", items["candidates"]["action"])
        self.assertNotIn(USE, items["candidates"]["action"])

    def test_added_several_markers_are_all_shown_for_the_person_to_choose(self):
        self.mark("pyproject.toml", "[tool.pytest.ini_options]\naddopts = \"-q\"\n")
        self.mark("package.json", json.dumps({"scripts": {"test": "jest"}}))
        self.mark("go.mod", "module x\n")
        told, items = self.ask()
        self.assertEqual([(c["test"], c["basis"]) for c in told["candidates"]],
                         [(["python", "-m", "pytest"], "pyproject.toml의 tool.pytest 설정"),
                          ([named("npm", ".cmd"), "test"], "package.json의 scripts.test"),
                          (["go", "test", "./..."], "go.mod")])
        self.assertEqual(items["candidates"]["detail"].count(" / "), 2)
        for part in ("python -m pytest (근거 pyproject.toml의 tool.pytest 설정)",
                     "test (근거 package.json의 scripts.test · ", "go test ./... (근거 go.mod · `go`을(를) 찾지 못함)"):
            self.assertIn(part, items["candidates"]["detail"])

    def test_added_candidate_whose_program_is_not_found_says_so_and_is_still_shown(self):
        self.mark("Cargo.toml")
        told, items = self.ask()
        one, = told["candidates"]
        self.assertEqual((one["registers"], one["starts"], one["program"], one["missing"]),
                         (True, False, None, "`cargo`을(를) 찾지 못함"))
        self.assertEqual(items["candidates"]["detail"], "cargo test (근거 Cargo.toml · `cargo`을(를) 찾지 못함)")
        self.assertTrue(told["ready"], "a candidate that cannot start is nothing in the way: nothing is registered yet")

    def test_added_tool_that_is_a_command_file_is_proposed_with_its_extension_on_windows(self):
        """A bare name is only ever tried as an .exe there, so npm and a go that is go.cmd differ."""
        self.put(named("npm", ".cmd"))
        self.mark("package.json", json.dumps({"scripts": {"test": "node --test"}}))
        one, = self.ask()[0]["candidates"]
        self.assertEqual((one["test"], one["starts"]), ([named("npm", ".cmd"), "test"], True))
        if WINDOWS:
            self.put("go.cmd")
            self.mark("go.mod")
            go = self.ask()[0]["candidates"][1]
            self.assertEqual((go["test"], go["starts"]), (["go", "test", "./..."], False))
            self.assertEqual(go["missing"], "`go.cmd`은(는) 있지만 `go`처럼 확장자 없이 적으면 실행되지 않음")

    def test_added_python_is_proposed_only_on_what_the_files_say(self):
        self.mark("tests/test_x.py", "import unittest\n")
        self.assertEqual(self.found(), [], "a folder of tests alone names no tool")
        self.mark("pyproject.toml", "[project]\nname = \"x\"\n")
        self.assertEqual(self.found(), [(["python", "-m", "unittest", "discover", "-s", "tests"],
                                         "pyproject.toml, tests 폴더의 test*.py")])
        one, = self.ask()[0]["candidates"]
        self.assertTrue(same(one["program"], sys.executable), "the name python is the server's own interpreter")
        self.mark("setup.cfg", "[tool:pytest]\n")
        self.assertEqual(self.found(), [(["python", "-m", "pytest"], "setup.cfg의 tool:pytest 설정")])
        self.mark("pytest.ini", "")
        self.assertEqual(self.found(), [(["python", "-m", "pytest"], "pytest.ini")])
        for name in ("pytest.ini", "setup.cfg", "tests/test_x.py"):
            (self.home / name).unlink()
        self.assertEqual(self.found(), [], "a project file with neither a pytest section nor tests beside it")

    def test_added_package_without_a_test_script_of_its_own_gets_no_candidate(self):
        for text in (json.dumps({"scripts": {"test": "echo \"Error: no test specified\" && exit 1"}}),
                     json.dumps({"scripts": {"build": "tsc"}}), json.dumps({"scripts": {"test": "  "}}),
                     json.dumps({"scripts": ["test"]}), json.dumps(["scripts"]), json.dumps({"name": "x"}),
                     "{ not json", "", "[" * 100000, "x" * (candidates.LIMIT + 1)):
            with self.subTest(text=text[:40]):
                self.mark("package.json", text)
                self.assertEqual(self.found(), [])

    def test_added_lock_file_says_which_package_tool(self):
        self.mark("package.json", json.dumps({"scripts": {"test": "vitest run"}}))
        self.mark("yarn.lock")
        self.assertEqual(self.found(), [([named("yarn", ".cmd"), "test"], "package.json의 scripts.test, yarn.lock")])
        self.mark("pnpm-lock.yaml")
        self.assertEqual(self.found(), [([named("pnpm", ".cmd"), "test"], "package.json의 scripts.test, pnpm-lock.yaml")])

    def test_added_wrapper_in_the_repository_is_proposed_by_its_folder_and_found_there(self):
        maven, gradle = named("mvnw", ".cmd"), named("gradlew", ".bat")
        self.mark("pom.xml", "<project/>\n")
        self.mark("build.gradle.kts")
        self.assertEqual(self.found(), [([named("mvn", ".cmd"), "test"], "pom.xml"),
                                        ([named("gradle", ".bat"), "test"], "build.gradle.kts")])
        self.mark(maven, "@exit /b 0\r\n" if WINDOWS else "#!/bin/sh\n")
        self.mark(gradle, "@exit /b 0\r\n" if WINDOWS else "#!/bin/sh\n")
        first, second = self.ask()[0]["candidates"]
        self.assertEqual((first["test"], first["basis"], first["starts"]), (["./" + maven, "test"], f"pom.xml, {maven}", True))
        self.assertEqual((second["test"], second["basis"], second["starts"]),
                         (["./" + gradle, "test"], f"build.gradle.kts, {gradle}", True))
        self.assertTrue(same(first["program"], self.home / maven))
        self.assertTrue(first["registers"] and second["registers"])

    def test_added_looking_starts_nothing_and_registers_nothing(self):
        for name in (named("npm", ".cmd"), named("gradle", ".bat"), named("mvn", ".cmd")):
            self.put(name)
        self.mark("package.json", json.dumps({"scripts": {"test": "jest"}}))
        self.mark("pom.xml")
        self.mark("build.gradle")
        with patch.object(check_runner, "spawn", side_effect=asked.never("a candidate was started")):
            told, _ = self.ask()  # Compares every file of the repository, Git's own included.
        self.assertEqual([c["starts"] for c in told["candidates"]], [True, True, True])
        self.assertFalse(Path(".git", "awr-claude", "project.json").exists(), "nothing was registered")

    def test_added_candidate_is_registered_as_it_is_written(self):
        self.put("cargo.exe" if WINDOWS else "cargo")
        self.mark("Cargo.toml")
        self.mark("build.gradle")
        self.mark(named("gradlew", ".bat"), "@exit /b 0\r\n" if WINDOWS else "#!/bin/sh\n")
        gradle, cargo = self.ask()[0]["candidates"]
        self.assertTrue(gradle["registers"] and cargo["registers"])
        self.call("setup", repo="local", checks=[], test=gradle["test"])
        told, items = self.ask()
        self.assertNotIn("candidates", told, "a registered repository is proposed nothing")
        self.assertNotIn("candidates", items)
        self.assertIn("./" + named("gradlew", ".bat") + " test", items["settings"]["detail"])
        self.assertEqual(items["check"]["state"], "ok")

    def test_added_command_the_rules_would_refuse_is_marked_and_the_rule_is_said(self):
        for test, why in ((["sh", "-c", "make"], "직접 실행할 테스트 도구와 인수만 등록하세요."),
                          (["npm test"], "로컬 검사에는 공백·셸 기호·비밀값 없이 실행 파일과 인수만 따로 지정하세요."),
                          (["make", "a && b"], "로컬 검사에는 공백·셸 기호·비밀값 없이 실행 파일과 인수만 따로 지정하세요.")):
            with self.subTest(test=test):
                one = candidates.judged(test, "x", self.home)
                self.assertEqual((one["registers"], one["rule"]), (False, why))
        self.assertEqual(candidates.judged(["python", "-m", "pytest"], "x", self.home)["rule"], None)

    def test_added_repository_without_a_commit_is_proposed_to_as_well(self):
        fresh = self.home.parent / "fresh"
        fresh.mkdir()
        os.chdir(fresh)
        base.awr.git("init", "-q")
        Path("go.mod").write_text("module x\n")
        told, items = asked.diagnose()
        self.assertEqual([c["test"] for c in told["candidates"]], [["go", "test", "./..."]])
        self.assertIn("repository", told["blocked"])

    def test_added_doctor_at_a_terminal_shows_the_candidates(self):
        self.mark("Cargo.toml")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            launch.doctor(".")
        self.assertIn("[참고] 검사 명령 후보: cargo test (근거 Cargo.toml · `cargo`을(를) 찾지 못함)", out.getvalue())
        self.assertIn("    조치: " + USE, out.getvalue())
