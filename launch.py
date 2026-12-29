"""Open a dedicated Claude Code conversation. Never edit user or project settings."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys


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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--pick", action="store_true")
    parser.add_argument("folder", nargs="?", default=".")
    args = parser.parse_args()
    folder = choose() if args.pick else args.folder
    if not folder:
        return 0
    cli = shutil.which("claude.cmd" if os.name == "nt" else "claude") or shutil.which("claude")
    if not cli or not shutil.which("git") or not shutil.which("python"):
        raise ValueError("PATH에 claude, git, python(Python 3)이 필요합니다.")
    directory = Path(folder).resolve(strict=True)
    result = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=directory,
                            capture_output=True, stdin=subprocess.DEVNULL)
    if result.returncode:
        raise ValueError("기존 Git 저장소 폴더를 선택하세요.")
    root = Path(result.stdout.decode("utf-8").strip()).resolve(strict=True)
    kit = Path(__file__).resolve().parent
    if os.name == "nt" and any(ch in str(kit) for ch in "%&|^<>"):
        raise ValueError("플러그인은 셸 특수문자가 없는 경로에 두세요.")
    print("AWR ·", root, "\nClaude Code에서 평소처럼 말하면 됩니다.", flush=True)
    return subprocess.run([cli, "--plugin-dir", str(kit), "--agent", "awr:manager"],
                          cwd=root, env=dict(os.environ, CLAUDE_CODE_FORK_SUBAGENT="0")).returncode


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError) as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
