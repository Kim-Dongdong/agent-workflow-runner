"""Check commands that a repository's own files point to, for a person to choose from before registering.

Looked at and never run. A file that marks a build tool is the only ground. Nothing is proposed from
the names of folders alone, no dependency is looked for, and the name of a required CI check is never
proposed. Each candidate says the file it rests on, whether the registration rules take it as it is
written, and whether its program is found the way a check's program is found. It says no more than
that: a command whose program is found may still fail when it runs.

Only files of the repository itself are looked at. A marker that is a link, a junction or anything
but a plain file is no marker: what it leads to may lie outside.
"""
import json
import os
import stat
import subprocess
from pathlib import Path

import check_runner
import programs
import settings

LIMIT = 1024 * 1024  # No more of a marker file than this is read, and a larger one is no marker.
TESTS = 200  # A tests folder with more test files than this is not read through.
PLACEHOLDER = 'echo "Error: no test specified" && exit 1'  # What npm init writes as the test script.


def _plain(path, directory=False):
    """Whether this is a file (or a folder) of its own: there, and no link or reparse point."""
    try:
        info = path.lstat()
    except OSError:
        return False
    if getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
        return False
    return stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)


def _text(path):
    """What a marker file holds, or None: not a plain file, larger than the limit, unreadable or not UTF-8."""
    if not _plain(path):
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        with os.fdopen(os.open(path, flags), "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                return None
            data = source.read(LIMIT + 1)  # Never more than this, whatever size the file says it has.
    except OSError:
        return None
    if len(data) > LIMIT:
        return None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None


def _sections(text):
    """The section names of an INI or TOML text, without the spaces inside the brackets. Comments are no sections."""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("[") and not line.startswith("[[") and "]" in line:
            yield "".join(line[1:line.index("]")].split())


def _tracked(root, name):
    """Whether Git has this file. Only such a file is there in every working copy a check runs in."""
    try:
        done = subprocess.run(["git", "ls-files", "--error-unmatch", "--", name], executable=programs.git(),
                              cwd=root, capture_output=True, stdin=subprocess.DEVNULL)
    except (OSError, ValueError):
        return False
    return done.returncode == 0


def _named(name, extension):
    """A tool that Windows has as a command file is registered with its extension there: a bare name
    is only ever tried as an .exe."""
    return name + extension if os.name == "nt" else name


def _wrapper(root, windows, other):
    """The build's own wrapper, written with a folder so that it is taken from the repository. Only one
    that Git has: a lane's working copy and the integration have the committed files and no others."""
    name = windows if os.name == "nt" else other
    return "./" + name if _plain(root / name) and _tracked(root, name) else None


def _pytest(root):
    if _plain(root / "pytest.ini"):  # It says it by being there.
        return "pytest.ini"
    for name, said, shown in (
            ("pyproject.toml", lambda s: s == "tool.pytest" or s.startswith("tool.pytest."), "tool.pytest"),
            ("setup.cfg", lambda s: s == "tool:pytest", "tool:pytest"),
            ("tox.ini", lambda s: s == "pytest", "pytest")):
        text = _text(root / name)
        if text is not None and any(said(section) for section in _sections(text)):
            return f"{name}의 {shown} 설정"
    return None


def _unittest(root):
    """Whether every test file in the tests folder names unittest. One that does not may be written for
    another runner, which unittest would pass over without a word."""
    tests = root / "tests"
    if not _plain(tests, directory=True):
        return False
    with os.scandir(tests) as entries:
        names = sorted(e.name for e in entries if e.name.startswith("test") and e.name.endswith(".py"))
    if not names or len(names) > TESTS:
        return False
    for name in names:
        text = _text(tests / name)
        if text is None or "unittest" not in text:
            return False
    return True


def _python(root):
    basis = _pytest(root)
    if basis:
        return [(["python", "-B", "-m", "pytest"], basis)]
    project = [name for name in ("pyproject.toml", "setup.cfg", "setup.py") if _plain(root / name)]
    if project and _unittest(root):
        return [(["python", "-B", "-m", "unittest", "discover", "-s", "tests"], f"{project[0]}, tests 폴더의 test*.py")]
    return []


def _refuse(constant):
    raise ValueError(constant)


def _node(root):
    text = _text(root / "package.json")
    if text is None:
        return []
    try:
        scripts = json.loads(text, parse_constant=_refuse).get("scripts")
        script = scripts.get("test")
    except (ValueError, AttributeError, RecursionError):  # Not JSON, or not of the shape a package has.
        return []
    if not isinstance(script, str) or not script.strip() or script.strip() == PLACEHOLDER:
        return []
    tool, lock = next(((tool, lock) for tool, lock in (("pnpm", "pnpm-lock.yaml"), ("yarn", "yarn.lock"))
                       if _plain(root / lock)), ("npm", None))
    return [([_named(tool, ".cmd"), "test"], "package.json의 scripts.test" + (f", {lock}" if lock else ""))]


def _maven(root):
    if not _plain(root / "pom.xml"):
        return []
    wrapper = _wrapper(root, "mvnw.cmd", "mvnw")
    return [([wrapper or _named("mvn", ".cmd"), "test"], "pom.xml" + (f", {wrapper[2:]}" if wrapper else ""))]


def _gradle(root):
    build = next((name for name in ("build.gradle", "build.gradle.kts") if _plain(root / name)), None)
    if not build:
        return []
    wrapper = _wrapper(root, "gradlew.bat", "gradlew")
    return [([wrapper or _named("gradle", ".bat"), "test"], build + (f", {wrapper[2:]}" if wrapper else ""))]


def _cargo(root):
    return [(["cargo", "test"], "Cargo.toml")] if _plain(root / "Cargo.toml") else []


def _go(root):
    return [(["go", "test", "./..."], "go.mod")] if _plain(root / "go.mod") else []


def _missing(record):
    program, kind, detail = record["program"], record["kind"], record.get("detail")
    if kind == "extension":
        return f"`{detail}`은(는) 있지만 `{program}`처럼 확장자 없이 적으면 실행되지 않음"
    if kind == "unreadable":
        return f"`{program}`을(를) 확인하지 못함" + (f" ({detail})" if detail else "")
    return f"`{program}`을(를) 찾지 못함"


def judged(test, basis, root):
    """One candidate: what it rests on, whether it may be registered as written, whether its program is found."""
    try:
        settings.rules("local", [], test, None, None)
        settings.direct(test)
        rule = None
    except ValueError as why:
        rule = str(why)
    try:
        program, missing = check_runner.resolve(test, cwd=root)[0], None
    except check_runner.NotStarted as stop:
        program, missing = None, _missing(stop.record())
    return dict(test=test, basis=basis, registers=rule is None, rule=rule,
                starts=program is not None, program=program, missing=missing)


def found(root=None):
    """Every candidate for the repository whose root this is. Reads files there and runs none of them."""
    root = Path(root) if root else Path.cwd()
    out = []
    for finder in (_python, _node, _maven, _gradle, _cargo, _go):
        try:
            out += [judged(test, basis, root) for test, basis in finder(root)]
        except OSError:  # A marker that cannot be looked at is no ground for a candidate.
            continue
    return out
