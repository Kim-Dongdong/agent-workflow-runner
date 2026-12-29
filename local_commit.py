"""Optional, explicitly confirmed local commit. The index is never reset on error."""
import hashlib
from pathlib import Path
import re

from approval import form, listing, names, tail
from awr import changes, closed_tasks, contract, digest, encoded, git, head, read, require, scope


def _file(name):
    for part in name.split("/"):
        require(re.fullmatch(r"[\w@][\w@.+-]*", part) and not part.endswith(".")
                and not re.fullmatch(r"(?i)con|prn|aux|nul|com\d|lpt\d", part.split(".")[0]),
                "일반 상대 경로만 지원합니다. 숨김 파일과 특수 경로는 직접 확인하세요.")
    p = Path(name)
    require(p.is_file() and p.resolve() == p.absolute()
            and not any(a.is_symlink() for a in (p, *p.parents)),
            "일반 파일만 커밋합니다. 삭제·링크·디렉터리는 직접 확인하세요.")
    return [p.stat().st_mode, hashlib.sha256(p.read_bytes()).hexdigest()]


def _public_test(path):
    # Be conservative. Unconventional test names can still be committed by hand.
    p = Path(path)
    return (p.suffix.lower() in {".py", ".java", ".kt", ".js", ".jsx", ".ts", ".tsx",
                                ".go", ".rb", ".rs", ".cs", ".cpp", ".swift", ".php"}
            and re.fullmatch(r"(?:test_.+|.+[._](?:test|spec)|.+(?:Tests?|Spec|IT))", p.stem))


def _snapshot(task, kind, files, staged=False, group=None):
    require(Path(git("rev-parse", "--show-toplevel").strip()).resolve() == Path.cwd().resolve(),
            "Git 저장소 루트에서 실행하세요.")
    root = Path(git("rev-parse", "--absolute-git-dir").strip())
    require(not any((root / marker).exists() for marker in
                    ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-apply",
                     "rebase-merge", "sequencer", "BISECT_LOG")), "진행 중인 Git 작업이 있습니다.")
    sha, branch = head(), git("symbolic-ref", "-q", "HEAD").strip()
    status = git("status", "--porcelain=v1", "--no-renames", "-z", "--untracked-files=all",
                 "--ignore-submodules=none").split("\0")[:-1]
    allowed = ("A ", "M ") if staged else ("??", " M")
    require(sorted(line[3:] for line in status) == files and all(s[:2] in allowed for s in status),
            "변경 목록 또는 스테이징 상태가 다릅니다. git status를 확인하세요.")
    hashes = {f: _file(f) for f in files}
    directory = root / "awr-claude" / task
    revision = None
    if kind == "baseline":
        tasks = group or [task]
        require(not set(tasks).intersection(closed_tasks(directory.parent)), "종료한 작업 번호입니다.")
        drafts = {f"docs/awr/{t}.md" for t in tasks}
        require(all(not (directory.parent / t).exists() for t in tasks) and drafts.issubset(files),
                "각 새 작업의 공개 기준 파일이 필요합니다.")
        locks = set()
        for draft in drafts:
            locks.update(contract(Path(draft).read_text(encoding="utf-8"))[2])
        require(all(f in drafts or (f in locks and _public_test(f)) for f in files),
                "기준과 LOCK에 명시한 개별 공개 테스트 파일만 허용합니다.")
    else:
        history = sorted(directory.glob("[0-9]*.json"))
        require(history and all(p.name == f"{i:05d}.json" for i, p in enumerate(history, 1)),
                "작업 검사 기록이 누락됐습니다.")
        state = read(history[-1])
        require(state["task"] == task and state["phase"] == "TESTED" and state["work_sha"] == sha
                and state["local"]["exit_code"] == 0 and digest(state["criteria"]) == state["criteria_hash"]
                and read(directory.parent / "project.json") == state["profile"],
                "현재 HEAD에 대한 이 작업의 TESTED 기록이 필요합니다.")
        require(scope(state) and scope(dict(state, base_sha=sha)) == files, "변경 범위를 확인하세요.")
        if state.get("tested_hash"):
            require(changes(state) == state["tested_hash"], "검사 이후 작업 파일이 변경됐습니다.")
        revision = [len(history), digest(encoded(state))]
    return dict(repo=str(Path.cwd()), task=task, kind=kind, branch=branch, head=sha,
                files=hashes, revision=revision)


def create_commit(task: str, kind: str, files: list, ask, group=None) -> dict:
    require(re.fullmatch(r"[A-Z][A-Z0-9]{1,15}-[0-9]{1,6}", task)
            and kind in ("baseline", "candidate") and isinstance(files, list) and files
            and all(isinstance(f, str) for f in files) and len(set(files)) == len(files),
            "작업 ID, 커밋 종류와 중복 없는 전체 파일 목록이 필요합니다.")
    files = sorted(files)
    if group is not None:
        require(kind == "baseline" and 2 <= len(group) <= 12 and task in group
                and all(re.fullmatch(r"[A-Z][A-Z0-9]{1,15}-[0-9]{1,6}", t) for t in group),
                "기준 묶음이 올바르지 않습니다.")
    before = _snapshot(task, kind, files, group=group)
    label = f"awr: {', '.join(group or [task])} {kind}"
    branch = before["branch"].replace("refs/heads/", "", 1)
    if kind == "baseline":
        drafts = sum(f.startswith("docs/awr/") for f in files)
        what = f"{tail(branch, 30)} · 기준 문서 {drafts}개" + (
            f" · 공개 시험 {len(files) - drafts}개" if len(files) > drafts else "")
    else:
        what = tail(files[0]) + (f" 외 {len(files) - 1}개" if len(files) > 1 else "") + f" · 변경 파일 {len(files)}개"
    prompt = form("기준 커밋" if kind == "baseline" else "후보 커밋", names(group or [task]),
                  what, "로컬 커밋 생성 · 원격 푸시 없음",
                  [("작업 ID", ", ".join(group or [task])), ("대상 브랜치", branch),
                   ("현재 HEAD", before["head"][:7]), ("변경 파일", listing(files)), ("커밋 메시지", label)],
                  files="없음 · 지정한 파일의 현재 내용만 커밋",
                  detail=f"로컬 커밋만 생성합니다. 원격 전송 없음. {label}\n{before['repo']}\n"
                         f"{before['branch']}  HEAD {before['head']}\n" + "\n".join(files))
    require(ask(prompt) is True, "로컬 커밋을 취소했습니다.")
    require(before == _snapshot(task, kind, files, group=group), "확인 중 변경되었습니다. 다시 검토하세요.")
    try:
        git("--literal-pathspecs", "add", "--", *files)
        require(before == _snapshot(task, kind, files, staged=True, group=group), "스테이징 중 변경됐습니다.")
        git("--literal-pathspecs", "commit", "--only", "-m", label, "--", *files)
        sha = head()
        require(git("rev-parse", f"{sha}^").strip() == before["head"]
                and sorted(git("diff", "--name-only", "--no-renames", "-z",
                               before["head"], sha, "--").split("\0")[:-1]) == files,
                "커밋 결과가 다릅니다.")
    except (OSError, ValueError, KeyError, TypeError, KeyboardInterrupt):
        raise ValueError("커밋 결과 확인 실패. 스테이징이 남아 있거나 커밋이 만들어졌을 수 있습니다. "
                         "git status와 git log -1을 확인하세요. 자동 복구·재시도하지 않습니다.") from None
    return dict(task=task, kind=kind, sha=sha, files=files)


def differences(evidence):
    """Compare HEAD with a recorded commit attempt. An empty list means HEAD is that commit."""
    sha, files = head(), sorted(evidence["files"])
    if git("rev-list", "--parents", "-n", "1", sha).split()[1:] != [evidence["head"]]:
        return ["HEAD가 기록한 부모 커밋 바로 다음이 아닙니다."]
    found = []
    if git("symbolic-ref", "-q", "HEAD").strip() != evidence["branch"]:
        found.append("브랜치가 다릅니다.")
    if sorted(git("diff", "--name-only", "--no-renames", "-z", evidence["head"], sha, "--").split("\0")[:-1]) != files:
        found.append("커밋에 든 파일 목록이 다릅니다.")
    stored = dict(line.split("\t")[::-1] for line in
                  git("ls-tree", "-r", "-z", sha, "--", *files).split("\0")[:-1])
    # Compare what Git stored, so line-ending conversion and attributes are taken into account.
    wrong = [f for f in files if stored.get(f, "").split()[-1:] != [evidence["blobs"][f]]]
    if wrong:
        found.append("Git에 저장된 내용이 검사한 파일과 다릅니다: " + ", ".join(wrong))
    if git("status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none"):
        found.append("커밋 뒤 작업 폴더에 변경이 남아 있습니다.")
    return found


def auto_commit(task: str, kind: str, files: list, message: str, intent, group=None) -> dict:
    """Commit under an approved Feature plan. No form, and no approval flag from the caller.

    The caller has already matched the stored plan. intent(evidence) must store the evidence
    before anything is staged, or raise. Hooks run as usual. Nothing is reset or retried."""
    files = sorted(files)
    require(files, "커밋할 변경이 없습니다.")
    try:
        before, staged = _snapshot(task, kind, files, group=group), False
    except ValueError as first:
        # A hook may have refused an earlier attempt after staging. Only exactly that state continues.
        try:
            before, staged = _snapshot(task, kind, files, staged=True, group=group), True
        except ValueError:
            raise first from None
    blobs = {f: git("hash-object", "--", f).strip() for f in files}
    converted = [f for f in files if git("hash-object", "--no-filters", "--", f).strip() != blobs[f]]
    evidence = dict(before, blobs=blobs, message=message)
    intent(evidence)
    try:
        if not staged:
            git("--literal-pathspecs", "add", "--", *files)
        require(before == _snapshot(task, kind, files, staged=True, group=group), "스테이징 중 변경됐습니다.")
        git("--literal-pathspecs", "commit", "--only", "-m", message, "--", *files)
    except (OSError, ValueError, KeyError, TypeError, KeyboardInterrupt):
        raise ValueError("자동 커밋을 만들지 못했습니다. Git Hook이 거절했거나 스테이징 중 파일이 바뀌었습니다. "
                         "변경과 스테이징은 그대로 두었습니다. 원인을 고친 뒤 같은 요청을 다시 보내거나 "
                         "작업 폴더에서 git status를 확인하세요. 자동 재시도하지 않습니다.") from None
    wrong = differences(evidence)
    require(not wrong, "커밋은 만들어졌지만 검사한 내용과 다릅니다. 통합에 쓰지 않습니다. " + " ".join(wrong))
    return receipt(evidence, converted)


def receipt(evidence, converted=None):
    """What an automatic commit left in Git. A hook may have extended the message, so it is read back."""
    return dict(task=evidence["task"], kind=evidence["kind"], repo=evidence["repo"], sha=head(),
                files=sorted(evidence["files"]),
                blobs=evidence["blobs"], converted=converted, head=evidence["head"], branch=evidence["branch"],
                message=git("log", "-1", "--format=%B").strip(), requested_message=evidence["message"],
                revision=evidence["revision"])
