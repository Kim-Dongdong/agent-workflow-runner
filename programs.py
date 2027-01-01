"""The programs AWR itself starts by name: git, gh and codex.

Each is looked up by AWR and started by that absolute path, and a path that was found is kept for the
rest of the process. No folder is searched that is the current folder, the repository AWR was started
in or a folder inside either, and no PATH entry that is not a full absolute path. A file found
elsewhere that leads into one of those folders is not taken either. A file of the same name that a
task put into the repository or into its own folder therefore does not stand in for the tool. Left to
itself Windows looks in the current folder before PATH, and AWR's current folder is that repository.

What is kept is the path, not the file: a file that is replaced where it lies is started as before.
"""
import os
from pathlib import Path

import check_runner

NAMES = ("git", "gh", "codex")
# Only a program that is started by its own path may be a batch file. git and gh are started with
# executable=, and Windows starts a batch file given that way by looking its name up all over again.
BATCH = {"codex": (".cmd", ".bat")}
HANDED = "AWR_FOUND_GIT"
NO_GIT = ("Git 실행 파일을 찾지 못했습니다. PATH에 절대 경로로 적힌 폴더에서 찾으며 대상 저장소 안의 파일은 "
          "쓰지 않습니다. Git을 설치하거나 PATH를 고친 뒤 세션을 다시 시작하세요.")
GIT_GONE = ("이 세션이 찾아 둔 Git 실행 파일을 더는 쓸 수 없습니다. 옮겨졌거나 지워졌을 수 있습니다. "
            "다른 위치에서 다시 찾지 않습니다. Git 설치를 확인한 뒤 세션을 다시 시작하세요.")
_FOUND = {}
_AVOID = []


def avoid(folder):
    """Never search this folder or one inside it: the repository AWR was started in."""
    _AVOID.append(check_runner._same(folder))


def recheck(name):
    """Forget a kept path that lies in a folder closed since it was found. The next lookup searches again."""
    kept = _FOUND.get(name)
    if kept and _inside(check_runner._same(kept), _AVOID):
        del _FOUND[name]


def path(name):
    """The absolute path of git, gh or codex, or None.

    A path that was found is kept; a miss is not, so a tool installed later is found by the next
    request. A kept path whose file can no longer be started is None as well, and it is not looked for
    anywhere else: the tool a session began with is the only one it uses."""
    kept = _FOUND.get(name)
    if kept:
        return kept if _usable(kept) else None
    found = _search(name)
    if found:
        _FOUND[name] = found
    return found


def look(name, batch=()):
    """Where a program of this name is, for telling a person. The same search and the same closed
    folders as for the tools AWR starts, and nothing is kept: what AWR starts is decided by path()."""
    kept = _FOUND.get(name)
    if kept:
        return kept if _usable(kept) else None
    return _search(name, batch)


def git():
    """What to pass as executable= when starting ["git", ...]. Without Git the request gets the reason."""
    found = path("git")
    if not found:
        raise ValueError(GIT_GONE if "git" in _FOUND else NO_GIT)
    return found


def start(name):
    """What to pass as executable= when starting [name, ...].

    A program that was not found gets a path nothing can start from. The call then fails the way it
    did when the name was not on PATH. It never falls back to a search by name."""
    return path(name) or os.devnull


def handover(env):
    """The environment for a process AWR starts in a task's folder. It carries the Git this process
    uses, and nothing of that kind that this process was itself given."""
    passed = {key: value for key, value in env.items() if not key.upper().startswith("AWR_FOUND_")}
    passed[HANDED] = git()
    return passed


def adopt(env):
    """Take the Git the starting process uses. Only the entry point of such a process calls this.

    That process never searches for Git: handed none, or a path that is not a full one or not a file,
    it does not go on. Whether the file can be started is only known when Git is first started."""
    given = env.pop(HANDED, None)
    if not (given and check_runner.absolute(given) and _usable(given)):
        raise ValueError(GIT_GONE)
    _FOUND["git"] = given


def _runs(found):
    return check_runner._file(found) and (os.name == "nt" or os.access(found, os.X_OK))


def _usable(found):
    try:
        return _runs(Path(found))
    except OSError:
        return False


def _inside(entry, folders):
    return any(entry == folder or entry.startswith(folder.rstrip(os.sep) + os.sep) for folder in folders)


def _search(name, batch=None):
    batch = BATCH.get(name, ()) if batch is None else batch
    names = [name + ".exe", *(name + ext for ext in batch)] if os.name == "nt" else [name]
    closed = [check_runner._same(Path.cwd()), *_AVOID]
    for entry in check_runner.places(os.environ):
        entry = entry.strip('"')
        if not check_runner.absolute(entry):
            continue
        try:
            if _inside(check_runner._same(entry), closed):
                continue
            for each in names:
                found = Path(entry, each)
                # The file itself may be a link that leads into a closed folder.
                if _runs(found) and not _inside(check_runner._same(found), closed):
                    return str(found)
        except OSError:  # A folder that cannot be reached. The search goes on, as the system's own does.
            continue
    return None
