"""The programs AWR itself starts by name: git, gh and codex.

Each is looked up by AWR and started by that absolute path, and a path that was found is kept for the
rest of the process. Nothing is taken from the current folder, from the repository AWR was started in,
from a folder inside either, or from a PATH entry that is not absolute. A file of the same name that a
task put into the repository or into its own folder therefore cannot stand in for the tool. Left to
itself Windows looks in the current folder before PATH, and AWR's current folder is that repository.
"""
import os
from pathlib import Path

import check_runner

NAMES = ("git", "gh", "codex")
# Only a program that is started by its own path may be a batch file. git and gh are started with
# executable=, and Windows starts a batch file given that way by looking its name up all over again.
BATCH = {"codex": (".cmd", ".bat")}
NO_GIT = ("Git 실행 파일을 찾지 못했습니다. PATH에 절대 경로로 적힌 폴더에서 찾으며 대상 저장소 안의 파일은 "
          "쓰지 않습니다. Git을 설치하거나 PATH를 고친 뒤 세션을 다시 시작하세요.")
_FOUND = {}
_AVOID = []


def avoid(folder):
    """Never search this folder or one inside it: the repository AWR was started in."""
    _AVOID.append(check_runner._same(folder))


def path(name):
    """The absolute path of git, gh or codex, or None. A path that was found is kept; a miss is not,
    so a tool installed later is found by the next request."""
    if name not in _FOUND:
        found = _search(name)
        if not found:
            return None
        _FOUND[name] = found
    return _FOUND[name]


def git():
    """What to pass as executable= when starting ["git", ...]. Without Git the request gets the reason."""
    found = path("git")
    if not found:
        raise ValueError(NO_GIT)
    return found


def start(name):
    """What to pass as executable= when starting [name, ...].

    A program that was not found gets a path nothing can start from. The call then fails the way it
    did when the name was not on PATH. It never falls back to a search by name."""
    return path(name) or os.devnull


def handover():
    """For a process AWR starts in a task's folder: what this process found, so that it does not search."""
    return {"AWR_FOUND_" + name.upper(): _FOUND[name] for name in NAMES if name in _FOUND}


def adopt(env):
    """Take what the starting process found. Only the entry point of such a process calls this."""
    for name in NAMES:
        given = env.get("AWR_FOUND_" + name.upper())
        if given and os.path.isabs(given) and check_runner._runs(Path(given)):
            _FOUND[name] = given


def _inside(entry, folders):
    return any(entry == folder or entry.startswith(folder.rstrip(os.sep) + os.sep) for folder in folders)


def _search(name):
    names = [name + ".exe", *(name + ext for ext in BATCH.get(name, ()))] if os.name == "nt" else [name]
    closed = [check_runner._same(Path.cwd()), *_AVOID]
    for entry in check_runner.places(os.environ):
        entry = entry.strip('"')
        if not entry or not os.path.isabs(entry):
            continue
        try:
            if _inside(check_runner._same(entry), closed):
                continue
            for each in names:
                found = Path(entry, each)
                if check_runner._runs(found):
                    return str(found)
        except OSError:  # A folder that cannot be reached. The search goes on, as the system's own does.
            continue
    return None
