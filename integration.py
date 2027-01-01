"""Merge two immutable commits and test the resulting tree in a disposable Git repo."""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time

import check_runner
import programs


class _Blocked(Exception):
    pass


def _check(ok, reason):
    if not ok:
        raise _Blocked(reason)


# The disposable repository is a folder of this prefix and eight more characters in the temporary
# folder. The longest path Git then writes in it is its pack: .git/objects/pack/pack-<hash>.pack.
# Windows refuses a path of 260 or more, and Git's core.longpaths did not change that for the pack
# (tried with Git 2.48.1). Neither did naming the temporary folder by a short 8.3 name or a link:
# the folder is made under the real name (resolve() below), and Git given the short one followed it
# to the real name itself before it checked out. So what is left is to keep the name made here
# short, and to say the length when a step fails past the limit.
# The pack is the longest path Git writes of its own. A file of the repository that lies deep enough
# is longer still when it is checked out, and that is not counted here.
PREFIX, WINDOWS_PATH = "awr-", 259


def units(path):
    """The length Windows counts: UTF-16 units. A character outside the basic plane is two of them."""
    return len(str(path).encode("utf-16-le", "surrogatepass")) // 2


def added(hash_length=40):
    """How many characters longer than the temporary folder the longest path Git writes of its own is."""
    return len(os.sep + PREFIX) + 8 + len(os.sep + os.path.join(".git", "objects", "pack", "pack-.pack")) + hash_length


def _too_long(where, hash_length):
    """What to add to a reason when the place may be why: the step failed and the path is past the limit."""
    if os.name != "nt" or where is None or units(where) + added(hash_length) - len(os.sep + PREFIX) - 8 <= WINDOWS_PATH:
        return ""
    return (f" 임시 저장소의 경로가 {units(where)}자라 Windows의 경로 한도(260자)를 넘었을 수 있습니다. "
            "임시 폴더를 더 짧은 경로로 바꾼 뒤 세션을 다시 시작하세요. 임시 폴더는 환경 변수 TMPDIR, TEMP, TMP 가운데 "
            "먼저 있는 것입니다.")


def _git_env():
    # Repository redirects, replacement objects, filters and user hooks must not
    # affect the temporary repository. Only the selected local commits are copied.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_ALLOW_PROTOCOL="file", GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_NO_REPLACE_OBJECTS="1", GIT_AUTHOR_NAME="AWR", GIT_COMMITTER_NAME="AWR",
               GIT_AUTHOR_EMAIL="integration@example.invalid",
               GIT_COMMITTER_EMAIL="integration@example.invalid")
    return env


def _git(repo, *args, allow_conflict=False):
    result = subprocess.run(["git", *args], executable=programs.git(), cwd=repo, env=_git_env(),
                            stdin=subprocess.DEVNULL, capture_output=True)
    _check(result.returncode == 0 or (allow_conflict and result.returncode == 1),
           f"Git {args[0]} 단계에서 통합 근거를 확인할 수 없습니다.")
    if allow_conflict:
        return result.returncode, result.stdout.decode("utf-8").rstrip("\0").split("\0")
    return result.stdout.decode("utf-8").rstrip("\r\n")


def _check_snapshot(repo, snapshot):
    _check((repo / ".git").is_dir() and not (repo / ".git").is_symlink()
           and _git(repo, "rev-parse", "--verify", "HEAD") == snapshot
           and not _git(repo, "status", "--porcelain=v1", "-z", "--untracked-files=all",
                        "--ignore-submodules=none"),
           "통합 검사 사본의 HEAD 또는 파일이 바뀌어 결과를 채택할 수 없습니다.")


COUNTERS = (rb"Ran (\d+) tests? in ", rb"Tests run: (\d+)", rb"Tests:\s[^\n]*?(\d+) total",
            rb"Total tests: (\d+)", rb"=+ (?:no tests ran|[^\n]*?\b(\d+) passed[^\n]*?) in [\d.]+s")


def executed(output: bytes):
    """How many tests a known runner says it ran, or None when its summary is not recognized."""
    for pattern in COUNTERS:
        found = re.findall(pattern, output)
        if found:
            return int(found[-1] or 0)
    return None


PIECE = 8192  # A summary is a short line. A longer line is read in pieces of this size.


def counted(sink):
    """executed() of everything in a file the check wrote to, held one line at a time: however much
    was printed and wherever in it the summary is, the answer is the same and the memory is small."""
    sink.seek(0)
    last = [None] * len(COUNTERS)
    for line in iter(lambda: sink.readline(PIECE), b""):
        if b"est" not in line and b"passed" not in line:  # Every summary this reads has one of the two.
            continue
        for at, pattern in enumerate(COUNTERS):
            found = re.findall(pattern, line)
            if found:
                last[at] = int(found[-1] or 0)
    return next((count for count in last if count is not None), None)


def _copy_objects(source, repo, commits):
    # No remote, alternate object store, source worktree registration or hardlinks.
    # Stream via a temporary file so large repositories do not fill Python memory.
    with tempfile.TemporaryFile(dir=str(repo)) as pack:
        copied = subprocess.run(["git", "pack-objects", "--revs", "--stdout", "--quiet"],
                                executable=programs.git(),
                                input="".join(sha + "\n" for sha in commits).encode("ascii"), cwd=source,
                                env=_git_env(), stdout=pack, stderr=subprocess.DEVNULL)
        _check(not copied.returncode, "통합 후보의 커밋 기록을 확인할 수 없습니다.")
        pack.seek(0)
        indexed = subprocess.run(["git", "index-pack", "--stdin"], executable=programs.git(),
                                 cwd=repo, env=_git_env(),
                                 stdin=pack, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _check(not indexed.returncode, "임시 저장소에서 후보 객체를 읽을 수 없습니다.")


def integrate(base_sha: str, candidates: dict, test: list, env: dict, feature=False) -> dict:
    """No source checkout, commit or ref updates. Run trusted tests as the current user.

    A Feature wave passes one to three candidates. They are combined in the given order,
    and only the tree that holds all of them is tested."""
    report = dict(status="BLOCKED", base_sha=None, candidates={}, merged_tree=None,
                  conflicts=[], exit_code=None, elapsed_seconds=None, reason="")
    where, width = None, len(base_sha) if isinstance(base_sha, str) else 40
    try:
        _check(isinstance(base_sha, str) and re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", base_sha)
               and isinstance(candidates, dict) and len(candidates) in ((1, 2, 3) if feature else (2,))
               and all(isinstance(k, str) and k and isinstance(v, str)
                       and len(v) == len(base_sha) and re.fullmatch("[0-9a-f]+", v)
                       for k, v in candidates.items())
               and len({base_sha, *candidates.values()}) == len(candidates) + 1,
               "기준과 구별되는 후보 전체 SHA " + ("1~3개가" if feature else "두 개가") + " 필요합니다.")
        report.update(base_sha=base_sha, candidates=dict(candidates))
        _check(isinstance(test, list) and test
               and all(isinstance(a, str) and a and "\0" not in a for a in test)
               and isinstance(env, dict) and all(
                   isinstance(k, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k)
                   and not k.upper().startswith("GIT_") and isinstance(v, str) and "\0" not in v
                   for k, v in env.items()), "통합 검사 명령 또는 환경 설정을 확인하세요.")
        source = Path.cwd().resolve()
        _check(Path(_git(source, "rev-parse", "--show-toplevel")).resolve() == source,
               "기준 저장소의 루트가 필요합니다.")
        temp_root = Path(tempfile.gettempdir()).resolve()
        _check(source != temp_root and source not in temp_root.parents,
               "임시 디렉터리가 작업 저장소 안에 있습니다.")
        where = temp_root / (PREFIX + "x" * 8)  # As long as the folder about to be made.
        with tempfile.TemporaryDirectory(prefix=PREFIX, dir=str(temp_root)) as tmp:
            repo = where = Path(tmp)
            (first, tip), *others = candidates.items()
            fmt = "sha1" if len(base_sha) == 40 else "sha256"
            _git(repo, "init", "-q", "--template=", f"--object-format={fmt}")
            _copy_objects(source, repo, candidates.values())
            for sha in candidates.values():
                _check(_git(repo, "cat-file", "-t", sha) == "commit", "후보가 커밋이 아닙니다.")
            tree, combined = None, [first]
            if not others:
                _check(_git(repo, "merge-base", "--all", tip, base_sha) == base_sha,
                       "후보가 승인된 기준 커밋에서 출발하지 않았습니다.")
                tree = _git(repo, "rev-parse", "--verify", tip + "^{tree}")
            for task, sha in others:
                # An earlier partial combination is only a parent here. It is never reported as a result.
                _check(_git(repo, "merge-base", "--all", tip, sha) == base_sha,
                       "두 후보의 유일한 공통 병합 기준이 승인된 커밋과 다릅니다.")
                code, output = _git(repo, "merge-tree", "--write-tree", "--name-only",
                                    "--no-messages", "-z", tip, sha, allow_conflict=True)
                tree, *paths = output
                _check(len(tree) == len(base_sha) and re.fullmatch("[0-9a-f]+", tree),
                       "병합 트리 지문을 읽지 못했습니다.")
                if code:
                    report.update(status="CONFLICT", conflicts=sorted(set(filter(None, paths))),
                                  reason="Git 병합 충돌이 있어 통합 검사를 실행하지 않았습니다.")
                    if feature:
                        report.update(conflict_at=task, combined=combined, reason=(
                            f"{' + '.join(combined)}에 {task}를 합칠 때 Git 병합 충돌이 났습니다. "
                            "일부만 합친 결과는 남기지 않았고 통합 검사도 실행하지 않았습니다."))
                    return report
                combined.append(task)
                tip = _git(repo, "commit-tree", tree, "-p", tip, "-p", sha, "-m", "AWR disposable integration")
            report["merged_tree"] = tree
            modes = _git(repo, "ls-tree", "-r", "-z", tree).split("\0")
            _check(all(not m or m.startswith(("100644 ", "100755 ")) for m in modes),
                   "심볼릭 링크와 하위 모듈은 별도 통합 확인이 필요합니다.")
            # A single detached snapshot gives build tools an accurate HEAD.
            # Neither the temporary commit nor the integration tree is published.
            snapshot = _git(repo, "commit-tree", tree, "-m", "AWR disposable integration")
            _git(repo, "checkout", "-q", "--detach", snapshot)
            _check_snapshot(repo, snapshot)
            run_env = {**_git_env(), **env}
            # Looked up as the check itself will run: in the combined tree, with the check's own PATH.
            argv = check_runner.resolve(list(test), cwd=repo, env=run_env, avoid=[source])
            started = time.monotonic()
            # Output never reaches the caller. It is kept only to read the test count.
            try:
                kept = tempfile.TemporaryFile(dir=str(temp_root))
            except OSError:  # Known not to have run, and said as that.
                raise check_runner.NotStarted("prepare", test[0], "output") from None
            with kept as sink:
                process = check_runner.spawn(argv, test[0], cwd=repo, env=run_env, stdin=subprocess.DEVNULL,
                                             stdout=sink, stderr=subprocess.STDOUT)
                code = check_runner.wait(process)
                report["tests"] = counted(sink)
            report.update(exit_code=code, elapsed_seconds=round(time.monotonic() - started, 3))
            _check_snapshot(repo, snapshot)
            if code:
                report.update(status="TEST_FAILED", reason="두 후보를 합친 상태에서 검사가 실패했습니다."
                              if not feature else "모든 후보를 합친 상태에서 검사가 실패했습니다.")
            elif report["tests"] == 0:  # Known to have run nothing. An unknown count stays unknown.
                report.update(status="TEST_FAILED", reason="통합 검사가 0건 실행됐습니다. 통과로 인정하지 않습니다.")
            else:
                report.update(status="PASS", reason="임시 통합 트리에서 지정한 검사가 통과했습니다.")
    except _Blocked as exc:
        report.update(status="BLOCKED", reason=str(exc) + _too_long(where, width))
    except check_runner.NotStarted as stop:
        # The combined tree was built but its check never ran. Nothing is retried.
        report.update(status="BLOCKED", launch=stop.record(), reason=(
            "통합 검사를 시작하지 못했습니다. " + check_runner.describe(stop.record())
            + " 후보와 원래 브랜치는 그대로입니다. 환경을 고친 뒤 통합을 다시 요청하세요."))
    except (OSError, ValueError, subprocess.SubprocessError):
        report.update(status="BLOCKED", reason="임시 저장소 생성·검사·정리 중 오류가 발생했습니다." + _too_long(where, width))
    return report


def publish(candidates: dict, branches: dict, tree: str, git) -> str:
    """Rebuild the tested combination as commits in the real repository. No ref or worktree changes.

    The tested tree lived only in a deleted temporary repository, so it is merged again here
    and must come out identical. git(*args) runs in the real repository and raises on failure."""
    (_, tip), *others = candidates.items()
    for task, sha in others:
        merged = git("merge-tree", "--write-tree", "--no-messages", tip, sha).split()[0]
        tip = git("commit-tree", merged, "-p", tip, "-p", sha, "-m", f"Merge branch '{branches[task]}'").strip()
    if git("rev-parse", "--verify", tip + "^{tree}").strip() != tree:
        raise ValueError("실제 저장소에서 다시 합친 결과가 검사한 통합 트리와 다릅니다. 반영하지 않았습니다.")
    return tip
