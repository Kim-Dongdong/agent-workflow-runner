"""The command line of AWR: open a dedicated Claude Code conversation, or say what stands in the way.

    awr [folder]          open the Manager at the Git root of the folder (this folder when none is given)
    awr --pick            the same, with the folder chosen in a window (what AWR.cmd does)
    awr doctor [folder]   look at what AWR needs there and say it. Nothing is opened, nothing is changed

Never edits user or project settings. What is looked at before a conversation is opened is what the
diagnosis looks at, and the same closed folders hold for every program found: nothing is taken from
the repository. A conversation is not opened from inside one.
"""
import argparse
import os
from pathlib import Path
import subprocess
import sys

import diagnosis
import programs

INSIDE = ("CLAUDECODE", "CODEX_THREAD_ID", "CI")  # The signs awr.human() reads.
# With this set, cmd.exe does not look in the current folder for a command named without a path.
# Claude Code is started in the repository, and where it is installed as a command file (claude.cmd)
# that file starts node by its bare name: a node lying in the repository would be what runs.
# cli/awr.cmd sets the same for its own start of Python.
RULE = "NoDefaultCurrentDirectoryInExePath"
# Git takes the repository from these and not from the folder. AWR goes by the folder, and a path
# in them that is relative no longer leads anywhere once the root has been gone to.
ELSEWHERE = ("GIT_DIR", "GIT_WORK_TREE")
STOPS = ("python", "git", "claude", "repository")  # Without any of these there is no conversation to open.
MARK = {diagnosis.OK: "확인", diagnosis.WARN: "주의", diagnosis.FAIL: "실패", diagnosis.INFO: "참고",
        diagnosis.SKIP: "해당 없음"}
USAGE = """awr [폴더]            폴더가 속한 Git 저장소의 루트에서 AWR Manager 세션을 엽니다. 폴더를 적지 않으면 현재 폴더입니다.
awr --pick            폴더 선택 창에서 대상을 고릅니다.
awr doctor [폴더]     AWR에 필요한 것을 점검해 보여 줍니다. 세션을 열지 않고 아무것도 바꾸지 않습니다.

이름이 doctor인 폴더는 .\\doctor처럼 경로로 적습니다."""


def choose():
    try:
        import tkinter as tk
        from tkinter import filedialog
        window = tk.Tk()
        window.withdraw()
        try:
            return filedialog.askdirectory(title="AWR · Git 저장소 폴더 선택", mustexist=True)
        finally:
            window.destroy()
    except Exception:
        return input("대상 Git 저장소 폴더를 입력하세요 > ").strip().strip('"')


def _top(directory):
    """The root Git names for this folder, or None: no Git, no repository, or a root that is not there."""
    try:
        said = subprocess.run(["git", "rev-parse", "--show-toplevel"], executable=programs.git(), cwd=directory,
                              capture_output=True, stdin=subprocess.DEVNULL)
        if said.returncode:
            return None
        return Path(said.stdout.decode("utf-8", errors="replace").strip()).resolve(strict=True)
    except (OSError, ValueError):
        return None


def settle(folder):
    """Go to the folder, and on to the root of its repository when it is in one. The root, or None.

    The repository is closed to every search for a program before the first search is made, so the
    Git that is asked where the root is does not come from it. Where the root turns out to be another
    folder than the one closed, a Git that was found inside it is forgotten and looked for again."""
    try:
        directory = Path(folder).resolve(strict=True)
        os.chdir(directory)
    except OSError:
        raise ValueError(f"폴더를 열 수 없습니다: {folder}") from None
    for parent in (directory, *directory.parents):
        if (parent / ".git").exists():  # The nearest one is the root Git will name, in all but odd cases.
            programs.avoid(parent)
            break
    root = _top(directory)
    if root is None:
        return None  # The diagnosis says which it is.
    programs.avoid(root)
    programs.recheck("git")
    if _top(directory) != root:  # No Git outside the repository, or one that names another root.
        return None
    try:
        os.chdir(root)
    except OSError:
        return None
    return root


def lines(items):
    for item in items:
        yield f"[{MARK[item['state']]}] {item['label']}: {item['detail']}"
        if item["action"]:
            yield f"    조치: {item['action']}"


def doctor(folder):
    settle(folder)
    report = diagnosis.report(entry=True)
    print(f"AWR 환경 점검 · {Path.cwd()}", f"판정: {report['verdict']}", "", *lines(report["items"]), "",
          *("참고: " + note for note in report["notes"]), sep="\n", flush=True)
    return 0 if report["ready"] else 1


def passed(env):
    """The environment for the conversation. On Windows the current folder is closed to cmd.exe there."""
    env = dict(env, CLAUDE_CODE_FORK_SUBAGENT="0")
    if os.name == "nt":
        for name in [key for key in env if key.upper() == RULE.upper()]:  # Windows gives the names in capitals.
            del env[name]
        env[RULE] = "1"
    return env


def start(argv, folder, env):
    """The one place a conversation is opened."""
    return subprocess.run(argv, cwd=folder, env=env).returncode


def manager(folder, pick):
    inside = [name for name in INSIDE if os.getenv(name)]
    if inside:
        raise ValueError(f"AI 세션이나 자동 실행 환경 안에서는 AWR 세션을 새로 열지 않습니다({', '.join(inside)}). "
                         "별도 터미널에서 실행하세요. 환경 점검은 여기서도 awr doctor로 볼 수 있습니다.")
    elsewhere = [name for name in ELSEWHERE if os.getenv(name)]
    if elsewhere:
        raise ValueError(f"환경 변수 {', '.join(elsewhere)}이(가) 설정돼 있습니다. AWR은 폴더로 저장소를 찾습니다. "
                         "이 변수가 없는 터미널에서 실행하세요.")
    kit = Path(__file__).resolve().parent
    if os.name == "nt" and any(ch in str(kit) for ch in "%&|^<>"):
        raise ValueError("플러그인은 셸 특수문자가 없는 경로에 두세요.")
    folder = choose() if pick else folder
    if not folder:
        return 0
    root = settle(folder)
    report = diagnosis.report(entry=True)
    stops = [item for item in report["items"] if item["id"] in STOPS and item["state"] == diagnosis.FAIL]
    cli = programs.look("claude", (".cmd", ".bat"))
    if stops or root is None or not cli:
        print("AWR 세션을 열 수 없습니다.", *lines(stops), "전체 점검: awr doctor", sep="\n", file=sys.stderr, flush=True)
        return 1
    print("AWR ·", root, "\nClaude Code에서 평소처럼 말하면 됩니다.", flush=True)
    return start([cli, "--plugin-dir", str(kit), "--agent", "awr:manager"], root, passed(dict(os.environ)))


def main():
    for stream in (sys.stdout, sys.stderr):  # A path this terminal cannot show is shown as far as it can be.
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(prog="awr", usage="awr [--pick] [doctor] [폴더]", description=USAGE,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pick", action="store_true", help="폴더 선택 창에서 대상을 고른다")
    parser.add_argument("words", nargs="*", metavar="[doctor] [폴더]", help="doctor는 점검만 한다. 폴더는 하나")
    args = parser.parse_args()
    check = bool(args.words) and args.words[0] == "doctor"
    rest = args.words[1:] if check else args.words
    if len(rest) > 1 or (rest and args.pick) or (check and args.pick):
        parser.error("폴더는 하나만 적습니다. --pick은 폴더나 doctor와 함께 쓰지 않습니다.")
    folder = rest[0] if rest else "."
    return doctor(folder) if check else manager(folder, args.pick)


def run():
    """main(), with a refusal told as its reason."""
    try:
        return main()
    except (ValueError, OSError) as exc:
        print(exc, file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(run())
