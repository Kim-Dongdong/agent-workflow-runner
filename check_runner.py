"""Find the program of a registered check before it is started, and say why one could not start.

"Not started" is a fact here, never a guess: the program was not found, or the operating system
refused to create its process. Anything that happens after a process exists is not this module's.
"""
import errno
import os
import stat
import subprocess
import sys
from pathlib import Path

# What the child of a lane check tells its parent. Neither is the exit code of the check itself.
EXIT = {"prepare": 3, "spawn": 4}
OUTPUT = 5  # Still "prepare": the file for the check's output could not be made. See exit_code().
TOOL = 6  # Still "prepare": the lane's process could not use the Git its parent handed to it.
ABSENT = {errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP}
ABSENT_WINDOWS = {21, 123, 1921}  # Device not ready, a name that cannot be, a link that cannot be followed.
RETRY = " 작업과 변경은 그대로입니다. 자동으로 다시 실행하지 않습니다. 환경을 고친 뒤 검사를 다시 요청하세요."


class NotStarted(ValueError):
    """The check did not run. stage "prepare": nothing was recorded yet. "spawn": its process was refused."""
    def __init__(self, stage, program, kind, detail=""):
        self.stage, self.program, self.kind, self.detail = stage, program, kind, detail
        super().__init__(describe(self.record()) + RETRY)

    def record(self):
        return dict(stage=self.stage, program=self.program, kind=self.kind, detail=self.detail)


def describe(record):
    program, kind, detail = record["program"], record["kind"], record.get("detail")
    if kind == "missing":
        return f"검사 실행 파일 `{program}`을(를) 찾지 못해 검사를 시작하지 않았습니다."
    if kind == "extension":
        return (f"검사 실행 파일 `{program}`을(를) 찾지 못해 검사를 시작하지 않았습니다. "
                f"`{detail}`은(는) 있지만 확장자 없이 적은 이름으로는 실행되지 않습니다.")
    if kind == "output":
        return "검사 출력을 받을 임시 파일을 만들지 못해 검사를 시작하지 않았습니다."
    if kind == "unreadable":
        return (f"검사 실행 파일 `{program}`을(를) 확인하지 못해 검사를 시작하지 않았습니다"
                + (f" ({detail})" if detail else "") + ". 파일이나 폴더의 접근 권한을 확인하세요.")
    return (f"검사 실행 파일 `{program}`의 프로세스를 만들지 못했습니다" + (f" ({detail})" if detail else "")
            + ". 검사는 실행되지 않았습니다.")


def _file(path):
    """Whether this is a file. "It is not there" is False. "It cannot be looked at" is an OSError.

    Path.is_file() is not used: from Python 3.14 it answers False to every error, and the two differ here.
    The errors that mean "not there" are the ones it treated so from Python 3.9 to 3.13. Python 3.8
    raised for a name that no file can have (WinError 123), which is "not there" here."""
    try:
        return stat.S_ISREG(os.stat(path).st_mode)
    except OSError as exc:
        if exc.errno in ABSENT or getattr(exc, "winerror", None) in ABSENT_WINDOWS:
            return False
        raise
    except ValueError:  # A name no file can have.
        return False


def _runs(path):
    return _file(path) and (os.name == "nt" or os.access(path, os.X_OK))


def absolute(entry):
    """Whether a folder is written out in full. On Windows that takes a drive or a share as well: a
    path that only begins at the root means another folder on every drive, and os.path.isabs took it
    for absolute before Python 3.13. A share named without a closing separator is its own root, which
    os.path.isabs answered differently from one Python to the next. So it is not asked on Windows."""
    if os.name != "nt":
        return bool(entry) and os.path.isabs(entry)
    drive, rest = os.path.splitdrive(entry.replace("/", "\\"))  # Windows takes either separator, mixed too.
    return bool(drive) and (rest[:1] == "\\" if rest else drive[:2] == "\\\\")


def _same(path):
    """One spelling for a folder, whatever link, junction, short name or letter case named it.

    On Windows a path may also be written in the extended form, with a prefix that the ordinary form
    of the same folder does not have. The prefix is taken away."""
    spelled = os.path.normcase(os.path.realpath(str(path)))
    if os.name == "nt":
        if spelled.startswith("\\\\?\\unc\\"):
            return "\\\\" + spelled[8:]
        if spelled.startswith("\\\\?\\"):
            return spelled[4:]
    return spelled


def _error(exc):
    code = getattr(exc, "winerror", None)
    return f"WinError {code}" if code else errno.errorcode.get(exc.errno, "")


def exit_code(stop):
    """What a lane check's own process ends with. The one cause its parent cannot look up again has its own."""
    return OUTPUT if stop.kind == "output" else EXIT[stop.stage]


def places(source):
    """The folders a bare name is looked up in, in order: those of PATH in source, and on Windows first
    the ones Windows itself looks in before PATH. The current folder is not among them."""
    folders = source.get("PATH", os.defpath).split(os.pathsep)
    if os.name == "nt":
        # Windows looks beside the running program and in its system folders before PATH. Those stay.
        system = os.environ.get("SystemRoot")
        folders = [str(Path(sys.executable).parent),
                   *([os.path.join(system, "System32"), system] if system else []), *folders]
    return folders


def resolve(argv, cwd=None, env=None, avoid=()):
    """The command with its program as an absolute path, or NotStarted("prepare").

    A bare name is looked up on PATH (on Windows also beside the interpreter and in the system folders,
    as Windows itself does). The folder the check runs in, the current folder and the folders in avoid
    are never searched for a bare name, under any spelling, so a file dropped into the repository
    cannot stand in for the tool. A program written with a folder is taken relative to the folder the
    check runs in. A candidate the operating system will not let us look at is a reason, not a crash.
    """
    program = argv[0]
    if program == "python":
        return [sys.executable, *argv[1:]]
    windows = os.name == "nt"
    where = Path(cwd) if cwd else Path.cwd()
    # Windows adds ".exe" to a name that has no extension and nothing else.
    names = [program, program + ".exe"] if windows and not Path(program).suffix else [program]
    if os.path.isabs(program) or "/" in program or (windows and ("\\" in program or Path(program).drive)):
        for name in names:
            found = where / name
            try:
                if _runs(found):
                    return [str(found), *argv[1:]]
            except OSError as exc:  # This file and no other was asked for.
                raise NotStarted("prepare", program, "unreadable", _error(exc)) from None
        raise NotStarted("prepare", program, "missing")
    names = names[-1:]
    skipped = {_same(folder) for folder in (where, Path.cwd(), *avoid)}
    other = blocked = ""
    source = os.environ if env is None else env
    for entry in places(source):
        entry = entry.strip('"')
        if not absolute(entry):
            continue
        try:
            if _same(entry) in skipped:  # A folder that cannot be reached raises here: it is remembered too.
                continue
            for name in names:
                found = Path(entry, name)
                if _runs(found):
                    return [str(found), *argv[1:]]
            if windows and not other and not Path(program).suffix:
                for ext in source.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(os.pathsep):
                    if ext and ext.lower() != ".exe" and _file(Path(entry, program + ext)):
                        other = program + ext.lower()
                        break
        except OSError as exc:  # The search goes on, as the system's own search does. It is remembered.
            blocked = blocked or _error(exc) or "OSError"
    if blocked:
        raise NotStarted("prepare", program, "unreadable", blocked)
    raise NotStarted("prepare", program, "extension" if other else "missing", other)


def spawn(argv, program, **options):
    """Create the process once. A refusal by the operating system is NotStarted("spawn")."""
    try:
        return subprocess.Popen(argv, **options)
    except OSError as exc:
        raise NotStarted("spawn", program, "refused", _error(exc)) from None


def wait(process):
    """The exit code of a created process. If waiting fails the process is stopped and the error is kept."""
    with process:
        try:
            return process.wait()
        except BaseException:
            process.kill()
            raise
