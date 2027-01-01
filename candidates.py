"""Check commands that a repository's own files point to, for a person to choose from before registering.

Looked at and never run. A file that marks a build tool is the only ground. Nothing is proposed from
the names of folders alone, no dependency is looked for, and the name of a required CI check is never
proposed. Each candidate says the file it rests on, whether the registration rules take it as it is
written, and whether its program is found the way a check's program is found. It says no more than
that: a command whose program is found may still fail when it runs.
"""
import json
import os
from pathlib import Path

import check_runner
import settings

LIMIT = 1024 * 1024  # A marker file larger than this is not read.
PLACEHOLDER = "no test specified"  # What npm init writes as the test script.


def _text(path):
    """What a marker file holds, or None when it is not there, too large or cannot be read."""
    try:
        if not path.is_file() or path.stat().st_size > LIMIT:
            return None
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def _named(name, extension):
    """A tool that Windows has as a command file is registered with its extension there: a bare name
    is only ever tried as an .exe."""
    return name + extension if os.name == "nt" else name


def _wrapper(root, windows, other):
    """The build's own wrapper in the repository, written with a folder so that it is taken from there."""
    name = windows if os.name == "nt" else other
    return "./" + name if (root / name).is_file() else None


def _python(root):
    for name, mark in (("pytest.ini", ""), ("pyproject.toml", "[tool.pytest"), ("setup.cfg", "[tool:pytest]"),
                       ("tox.ini", "[pytest]")):
        text = _text(root / name)
        if text is not None and mark in text:  # pytest.ini says it by being there.
            return [(["python", "-m", "pytest"], name + (f"의 {mark.strip('[]')} 설정" if mark else ""))]
    project = [name for name in ("pyproject.toml", "setup.cfg", "setup.py") if (root / name).is_file()]
    tests = root / "tests"
    if project and tests.is_dir() and any(tests.glob("test*.py")):
        return [(["python", "-m", "unittest", "discover", "-s", "tests"], f"{project[0]}, tests 폴더의 test*.py")]
    return []


def _node(root):
    text = _text(root / "package.json")
    if text is None:
        return []
    try:
        scripts = json.loads(text).get("scripts")
        script = scripts.get("test")
    except (ValueError, AttributeError, RecursionError):  # Not JSON, or not of the shape a package has.
        return []
    if not isinstance(script, str) or not script.strip() or PLACEHOLDER in script:
        return []
    tool, lock = next(((tool, lock) for tool, lock in (("pnpm", "pnpm-lock.yaml"), ("yarn", "yarn.lock"))
                       if (root / lock).is_file()), ("npm", None))
    return [([_named(tool, ".cmd"), "test"], "package.json의 scripts.test" + (f", {lock}" if lock else ""))]


def _maven(root):
    if not (root / "pom.xml").is_file():
        return []
    wrapper = _wrapper(root, "mvnw.cmd", "mvnw")
    return [([wrapper or _named("mvn", ".cmd"), "test"], "pom.xml" + (f", {wrapper[2:]}" if wrapper else ""))]


def _gradle(root):
    build = next((name for name in ("build.gradle", "build.gradle.kts") if (root / name).is_file()), None)
    if not build:
        return []
    wrapper = _wrapper(root, "gradlew.bat", "gradlew")
    return [([wrapper or _named("gradle", ".bat"), "test"], build + (f", {wrapper[2:]}" if wrapper else ""))]


def _cargo(root):
    return [(["cargo", "test"], "Cargo.toml")] if (root / "Cargo.toml").is_file() else []


def _go(root):
    return [(["go", "test", "./..."], "go.mod")] if (root / "go.mod").is_file() else []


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
    """Every candidate for the repository whose root this is. Reads files there and runs nothing."""
    root = Path(root) if root else Path.cwd()
    out = []
    for finder in (_python, _node, _maven, _gradle, _cargo, _go):
        try:
            out += [judged(test, basis, root) for test, basis in finder(root)]
        except OSError:  # A marker that cannot be looked at is no ground for a candidate.
            continue
    return out
