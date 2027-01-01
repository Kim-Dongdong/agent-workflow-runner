"""Developer-side Git checks for the AWR Claude Code plugin. No server or auto-retry."""
import argparse
import codecs
import hashlib
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import check_runner
import locks
import programs
import settings
import approval
from approval import form
from assessment import command, digest, encoded, evaluate, parse, reject_sensitive, validate
from integration import counted
from provider import adapter_spec, verify

ALWAYS_LOCKED = (".github/", ".claude/", ".codex/", ".git/", "docs/awr/", "AGENTS.md",
                 "CLAUDE.md", ".gitattributes", ".gitmodules", ".gitignore")


def require(ok, why):
    if not ok:
        raise ValueError(why)


def git(*args):
    out = subprocess.run(["git", *args], executable=programs.git(), stdin=subprocess.DEVNULL,
                         capture_output=True)
    require(not out.returncode, "Git 작업 실패. 저장소 루트, 기준 파일, 커밋과 이력을 확인하세요.")
    return out.stdout.decode("utf-8")


def head():
    return git("rev-parse", "--verify", "HEAD").strip()


def clean():
    require(not git("status", "--porcelain=v1", "-z", "--untracked-files=all",
                    "--ignore-submodules=none"), "스테이징·작업 폴더·새 파일을 먼저 확인하세요.")


def human():
    require(sys.stdin.isatty() and sys.stdout.isatty()
            and not any(os.getenv(k) for k in ("CLAUDECODE", "CODEX_THREAD_ID", "CI")),
            "개발자 전용입니다. AI 세션 밖의 별도 대화형 터미널에서 실행하세요.")


def confirm(label):
    human()
    require(input(f"계속하려면 {label} 입력 > ").strip() == label, "취소했습니다.")


def read(path):
    require(path.is_file(), "로컬 기록이 없습니다. setup과 start 진행 여부를 확인하세요.")
    return parse(path.read_bytes())


def closed_tasks(root):
    """Include completed pairs after a restart, even when their worktrees are later removed."""
    archived = {}
    for marker in (root / "batches").glob("*/closed.json"):
        snapshot = read(marker.parent / "summary.json")
        require(read(marker)["id"] == snapshot["batch"] == marker.parent.name,
                "종료한 병렬 작업 기록이 일치하지 않습니다.")
        for task, row in snapshot["lanes"].items():
            require(task not in archived, "작업 번호가 둘 이상의 배정에서 사용됐습니다.")
            archived[task] = dict(task=task, batch=snapshot["batch"],
                                  phase="ACCEPTED" if snapshot["accepted"] else
                                  "INTEGRATED" if snapshot.get("integrated") else "CLOSED",
                                  lane=row, at=snapshot["closed_at"], base_sha=snapshot["base_sha"],
                                  last_integration=snapshot["last_integration"])
    return archived


def create(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as f:
            f.write(encoded(data) + "\n")
            f.flush()
            os.fsync(f.fileno())
    except FileExistsError:
        raise ValueError("이미 처리됐거나 다른 요청이 먼저 실행됐습니다. status를 확인하세요.") from None


def contract(body):
    reject_sensitive(body)
    entries = re.findall(r"^- \[(AC-\d\d|EDIT|LOCK)\] ([^\r\n]+)", body, re.M)
    ids = [tag for tag, value in entries if tag.startswith("AC-") and value.strip()]
    edit = [v.strip() for tag, v in entries if tag == "EDIT"]
    lock = [v.strip() for tag, v in entries if tag == "LOCK"]
    require(len(ids) >= 2 and len(set(ids)) == len(ids) and edit,
            "고유한 AC 두 건 이상과 EDIT 경로가 필요합니다. examples/AUTH-01.md를 확인하세요.")
    require(len(entries) == len(re.findall(r"^\s*-\s*\[(?:AC|EDIT|LOCK)", body, re.M))
            and len(ids) + len(edit) + len(lock) == len(entries), "잘못된 계약 항목이 있습니다.")
    for entry in edit + lock:
        parts = (entry[:-1] if entry.endswith("/") else entry).split("/")
        require(all(p not in ("", ".", "..") and re.fullmatch(r"[\w@.+-]+", p)
                    for p in parts), "경로는 상대 경로여야 합니다. 공백과 와일드카드는 허용하지 않습니다.")
    return ids, edit, lock


def matches(path, patterns):
    return any(path.startswith(p) if p.endswith("/") else path == p for p in patterns)


def scope(state, revision=None):
    base = state["base_sha"]
    git("merge-base", "--is-ancestor", base, head())
    paths = git("diff", "--name-only", "-z", "--no-renames", "--ignore-submodules=none",
                base, *([revision] if revision else []), "--")
    if not revision:
        paths += git("ls-files", "-z", "--others", "--exclude-standard")
    files = sorted(set(filter(None, paths.split("\0"))))
    _, edit, lock = contract(state["criteria"])
    for path in files:
        lower = path.casefold()
        require(matches(path, edit) and not matches(lower, [p.casefold() for p in lock + list(ALWAYS_LOCKED)])
                and not any(p.startswith(".env") or p in (".git", ".claude", ".codex")
                            or p.endswith((".pem", ".p12", ".key", ".jks")) for p in lower.split("/"))
                and not Path(path).is_symlink(), "허용 범위 밖이거나 보호 대상인 변경이 있습니다. git status를 확인하세요.")
    return files


def regular(path):
    """An existing regular file whose path below the working directory is spelled as it is on disk.

    A link, a junction or any other spelling of a name below the working directory is refused. Only the
    working directory itself is normalised, since the same folder can be reached by another spelling,
    such as a Windows 8.3 short name."""
    p = Path(path)
    return p.is_file() and p.resolve() == Path.cwd().resolve() / p


def changes(state):
    """Bind a local test to paths and bytes, including untracked source files."""
    records = {}
    for path in scope(state):
        p = Path(path)
        if p.exists():
            require(regular(p), "일반 파일만 검사할 수 있습니다.")
            records[path] = [p.stat().st_mode, hashlib.sha256(p.read_bytes()).hexdigest()]
        else:
            records[path] = None
    return digest(encoded(records))


def initial(task, sha, profile, body):
    contract(body)
    return dict(task=task, base_sha=sha, criteria=body, criteria_hash=digest(body),
                profile=profile, mode="implement", ticket=None, fixes=0, work_sha=sha)


def check_report(state, sha):
    bindings = dict(candidate_sha=sha, criteria_hash=state["criteria_hash"], input_hash=state["input_hash"])
    require(state["candidate"] == sha and state["ci"]["sha"] == sha
            and validate(state["report"], bindings, contract(state["criteria"])[0]) == "PASS",
            "저장된 보고서의 후보 및 기준을 확인하세요.")


def registered_root(batch):
    """The folder AWR was started in, asked from one of that assignment's lane worktrees.

    It is the worktree whose own records hold the assignment and name that folder as its home. Git's
    main worktree is not assumed: AWR may have been started in a linked worktree of the repository."""
    require(isinstance(batch, str) and re.fullmatch("[0-9a-f]{12}", batch), "병렬 작업의 배정 정보가 다릅니다.")
    for line in git("worktree", "list", "--porcelain").splitlines():
        if not line.startswith("worktree "):
            continue
        folder = Path(line.split(" ", 1)[1])
        found = subprocess.run(["git", "-C", str(folder), "rev-parse", "--absolute-git-dir"],
                               executable=programs.git(), stdin=subprocess.DEVNULL, capture_output=True)
        if found.returncode:
            continue  # A worktree whose folder is gone.
        plan = Path(found.stdout.decode("utf-8").strip()) / "awr-claude" / "batches" / batch / "plan.json"
        try:
            data = read(plan)
        except (OSError, ValueError):  # Not this worktree's assignment, or not readable.
            continue
        if isinstance(data, dict) and data.get("id") == batch and data.get("home") == str(folder.resolve()):
            return str(folder.resolve())
    require(False, "병렬 작업을 배정한 작업 폴더를 찾지 못했습니다.")


def _terminal():
    """This process's output is a terminal that a person is reading."""
    try:
        return sys.stdout.isatty() and sys.stderr.isatty()
    except (AttributeError, ValueError):
        return False


def _replay(sink):
    """Pass on what the check printed, once it has ended, to an output that is no terminal."""
    sink.seek(0)
    out, text = getattr(sys.stdout, "buffer", None), codecs.getincrementaldecoder("utf-8")(errors="replace")
    for chunk in iter(lambda: sink.read(65536), b""):
        if out is not None:
            out.write(chunk)
        else:  # A stream of text only.
            sys.stdout.write(text.decode(chunk))
    sys.stdout.flush()


def check_test(profile, quiet=False, before=None, home=None):
    """Run the registered check once. The result says how many tests ran: tests is a number, or None
    when that is not known. A caller does not pass a run known to be of none.

    The check writes to a file of its own and the count is read from that file, with one exception.
    quiet: nothing the check prints reaches this process's output, which under MCP is the channel.
    Not quiet, and this process's output is no terminal (a pipe, a file, a log): what the check
    printed is passed on once it has ended.
    The exception is a person at a terminal. The check is then given the terminal itself, exactly as
    before, and what it prints is theirs to read as it comes. It is not read here, so the count is
    not known, and that is said. A pipe in between would change what the check sees (no terminal,
    another encoding) and would wait on any process the check leaves behind.

    Everything that can fail without running the check happens first. before() is then called, which
    is where the caller records that the check is under way. NotStarted with stage "prepare" therefore
    means nothing was recorded, and stage "spawn" means the record exists but no process ever did."""
    program = profile["test"][0]
    # home: the folder AWR was started in, when this check runs in a lane of it. Otherwise it is this folder.
    argv = check_runner.resolve(profile["test"], avoid=[home] if home else ())
    env = dict(os.environ, **profile.get("test_env", {}))
    try:
        # The output is kept only long enough to read how many tests ran.
        sink = tempfile.TemporaryFile() if quiet or not _terminal() else None
    except OSError:
        raise check_runner.NotStarted("prepare", program, "output") from None
    try:
        if before:
            before()
        print("로컬 검사를 실행합니다.", flush=True)
        start = time.monotonic()
        # Do not let a child process inject output into the MCP stdio channel.
        process = check_runner.spawn(argv, program, stdin=subprocess.DEVNULL, stdout=sink,
                                     stderr=None if sink is None else subprocess.STDOUT, env=env)
        result = {"exit_code": check_runner.wait(process), "seconds": round(time.monotonic() - start, 2)}
        result["tests"] = None if sink is None else counted(sink)
        if sink is None:
            print("검사 출력을 터미널에 그대로 보냈습니다. 실행 건수는 확인하지 않았습니다.", flush=True)
        elif not quiet:
            _replay(sink)
        return result
    finally:
        if sink is not None:
            sink.close()


def same_head(sha):
    clean()
    require(sha == head(), "검사 도중 HEAD가 변경됐습니다.")


def records():
    """This working copy's AWR folder. Asked only from the root of the repository."""
    require(Path(git("rev-parse", "--show-toplevel").strip()).resolve() == Path.cwd().resolve(),
            "대상 Git 저장소의 루트에서 실행하세요.")
    return Path(git("rev-parse", "--absolute-git-dir").strip()) / "awr-claude"


def approved(root, ask, label, kind, what, impact, rows, note):
    """Ask for a change of the settings, or for going on with one. Returns the id of the request.

    The conversation path shows a form. The terminal path asks a person to type the label, and for
    these requests only it writes the request and the answer to the approval log as the form does."""
    text = form(kind, Path.cwd().name, what, impact, rows, files="없음 · Git 관리 폴더의 설정과 작업 기록만 변경",
                detail=f"{label}  ·  {Path.cwd()}\n{note}")
    if ask is not None:
        require(ask(text) is True, "확인이 취소됐습니다.")
        return getattr(ask, "request_id", None)
    human()
    request = "awr-" + secrets.token_hex(12)
    text = text[:text.request_id_at] + request + text[text.request_id_at:]
    approval.record(root, "awr_settings", {}, dict(
        event="request", request_id=request, channel="terminal",
        message_hash=hashlib.sha256(text.encode("utf-8", errors="backslashreplace")).hexdigest()))
    print(text, flush=True)
    began, typed = time.monotonic(), False
    try:
        typed = input(f"계속하려면 {label} 입력 > ").strip() == label
    except (EOFError, KeyboardInterrupt):
        pass
    approval.record(root, "awr_settings", {}, dict(
        event="response", request_id=request, channel="terminal", action="accept" if typed else "decline",
        confirmed=typed or None,
        approved=typed, reason=None if typed else "declined", duration_ms=round((time.monotonic() - began) * 1000)))
    require(typed, "취소했습니다.")
    return request


def _tasks(names):
    return ", ".join(names) if names else "없음"  # All of them: a person approves each one that is moved.


def change(root, args, ask):
    """Ask for new settings and, when approved, apply them. The caller holds the lock until this returns."""
    config = root / "project.json"
    require(config.is_file(), "등록된 설정이 없습니다. 먼저 저장소를 등록하세요.")
    before = read(config)
    values = {k: v for k, v in before.items() if k != settings.KEY}
    given = {k: getattr(args, k, None) for k in ("repo", "check", "test", "adapter", "feature_limit")}
    require(getattr(args, "action", None) is None, "이어서 적용과 무효 처리는 시도 ID와 함께 지정합니다.")
    require(any(v is not None for v in given.values()), "바꿀 설정을 하나 이상 지정하세요.")
    require(given["test"] is None or given["test"], "검사 명령이 비어 있습니다. 실행 파일과 인수를 지정하세요.")
    if given["repo"] is not None:
        values["repo"] = given["repo"]
        if given["repo"] == "local" and values.get("adapter"):
            # A local project has no CI to ask, so its pinned adapter goes with the repository. That is
            # a change of the adapter, and only a person at a terminal changes it. The form shows it.
            require(ask is None, "이 프로젝트에는 CI 어댑터가 고정돼 있습니다. 로컬 전용으로 바꾸면 어댑터 고정이 "
                                 "사라지므로 터미널에서만 바꿀 수 있습니다.")
            values["adapter"] = None
    if given["check"] is not None:
        values["required"] = list(given["check"])
    if given["test"]:
        values["test"] = list(given["test"])
    if given["feature_limit"] is not None:
        values["feature_limit"] = given["feature_limit"]
    settings.rules(values.get("repo"), values.get("required"), values.get("test"),
                   given["adapter"] or values.get("adapter"), values.get("feature_limit"))
    if ask is not None and given["test"]:
        settings.direct(values["test"])
    if given["adapter"]:  # Only a person at a terminal names the file. Unnamed, the pinned one stays as it is.
        require(ask is None, "CI 어댑터는 터미널에서만 바꿀 수 있습니다.")
        values["adapter"] = adapter_spec(given["adapter"])
    reject_sensitive(encoded(values))
    plan = settings.draft(root, values)
    settings.held(root, plan)
    moved = [row["task"] for row in plan["tasks"]]
    others = [f"{row['task']}({row['phase']})" for row in plan["others"]]
    starts, where = settings.found(plan["after"]["test"])
    rows = [["프로젝트", Path.cwd().name],
            ["설정 회차", f"{settings.number(plan['before'])} → {plan['after'][settings.KEY]}"],
            *[[label, f"{old} → {new}"] for label, old, new in settings.differences(plan["before"], plan["after"])],
            ["검사 실행 파일", where if starts else "지금 찾지 못함 · " + where],
            ["새 설정으로 옮기는 작업", _tasks(moved)],
            ["옮기지 않는 작업", _tasks(others)]]
    note = ("등록한 설정을 위 값으로 바꿉니다. 검사를 실행하지 않습니다.\n"
            "허가를 받고 기다리는 작업(READY)은 새 설정으로 옮깁니다. 그 밖의 작업이 이전 설정에서 얻은 검사·평가 결과는 "
            "새 설정에서 쓰지 못하며, 이어 가려면 새 작업 번호로 다시 시작합니다.\n"
            "새 검사 명령이 이전 명령만큼 엄격한지는 AWR이 판단하지 못합니다. 위 값을 직접 확인하세요.\n"
            "도중에 끊기면 조회만 할 수 있고, 같은 도구에 시도 ID를 지정해 이어서 적용하거나 무효로 합니다.")
    request = approved(root, ask, "SETTINGS", "프로젝트 설정 변경",
                       " · ".join(f"{label}: {new}" for label, _, new in
                                  settings.differences(plan["before"], plan["after"])),
                       f"설정과 READY 작업 {len(moved)}건의 기록 변경 · 검사 실행 없음", rows, note)
    settings.held(root, plan)  # Again: a program that was not there may have come back while the form waited.
    told = settings.begin(root, plan, channel="terminal" if ask is None else "conversation", request=request,
                          shown=rows)
    print(encoded(told))
    return told


def recover(root, args, ask):
    """Go on with the unfinished change of this id, or set it aside. It takes no new values: what is
    applied is the intent on disk, shown again and approved again."""
    attempt, action = args.attempt, getattr(args, "action", None)
    require(action in ("resume", "void") and all(getattr(args, k, None) is None for k in
                                                 ("repo", "check", "test", "adapter", "feature_limit")),
            "끝나지 않은 변경에는 시도 ID와 이어서 적용(resume) 또는 무효(void)만 지정합니다. 새 값은 받지 않습니다.")
    config = root / "project.json"
    require(not config.is_file() or "test_env" not in read(config), "병렬 작업 사본의 설정은 원래 저장소에서 바꿉니다.")
    told = settings.report(root)
    if told is None or told["attempt"] != attempt or told["stage"] == "conflict":
        # Already complete, already set aside, not this one, or unclear: settings answers or refuses. No form.
        result = settings.settled(root, attempt, action)
        print(encoded(result))
        return result
    require(action != "resume" or told["stage"] == "replaced", settings.NOTHING)
    require(action != "void" or told["stage"] == "intent",
            "이미 적용되기 시작한 변경은 무효로 할 수 없습니다. 이어서 적용하세요.")
    intent = settings.pending(root)
    moved_on = "확인을 기다리는 사이에 변경의 기록이 달라졌습니다. 상태를 다시 조회한 뒤 요청하세요."
    rows = [["프로젝트", Path.cwd().name], ["시도 ID", attempt],
            ["설정 회차", f"{settings.number(intent['before'])} → {intent['revision']}"],
            *[[label, f"{old} → {new}"] for label, old, new in settings.differences(intent["before"], intent["after"])],
            ["처음 승인 뒤 기록", f"{intent.get('at')} · {intent.get('channel')} · {intent.get('request') or '요청 ID 없음'}"],
            ["이미 옮긴 작업", _tasks(told["moved"])], ["아직 옮기지 않은 작업", _tasks(told["waiting"])]]
    if action == "resume":
        request = approved(root, ask, "RESUME", "프로젝트 설정 변경 · 이어서 적용",
                           f"끊긴 변경 {attempt}의 남은 기록을 씁니다", "설정은 이미 새 값 · 남은 작업 기록과 완료 기록 작성",
                           rows, "처음 승인한 변경을 디스크의 기록 그대로 끝까지 적용합니다. 새 값은 받지 않습니다.")
        require(settings.pending(root) == intent and settings.report(root) == told, moved_on)
        result = settings.resume(root, attempt)
    else:
        request = approved(root, ask, "VOID", "프로젝트 설정 변경 · 무효 처리",
                           f"적용된 것이 없는 변경 {attempt}를 무효로 남깁니다", "설정과 작업 기록은 그대로 · 무효 기록만 추가",
                           rows, "이 변경은 아무것도 적용하지 않은 채 끊겼습니다. 무효로 한 뒤 필요하면 다시 요청합니다.")
        require(settings.pending(root) == intent and settings.report(root) == told, moved_on)
        settings.void(root, attempt)
        result = dict(attempt=attempt, stage="void")
    result = dict(result, request=request)
    print(encoded(result))
    return result


def run(args, ask=None, *, integration_failure=False, batch=None):
    """'ask' is a local client callback supplied by the server, never a tool argument."""
    def decision(label, message, kind, what, impact, rows, **effects):
        if ask is None:
            confirm(label)
        else:
            prompt = form(kind, getattr(args, "task", None) or Path.cwd().name, what, impact, rows,
                          detail=f"{label}  ·  {Path.cwd()}\n{message}", **effects)
            require(ask(prompt) is True, "확인이 취소됐습니다.")

    root = records()
    config = root / "project.json"
    op = args.op
    if op == "settings":
        if getattr(args, "attempt", None):
            return recover(root, args, ask)  # The one request that an unfinished change does not stop.
        settings.guard(root)
        return change(root, args, ask)
    if op != "status":
        settings.guard(root)  # An unfinished change of the settings stops everything but a query.
        require(not (root / "batches" / "active.json").exists(),
                "병렬 작업이 진행 중입니다. 매니저의 해당 작업 도구를 사용하세요.")
        require(not (root / "features" / "active.json").exists(),
                "Feature가 진행 중입니다. 매니저의 Feature 도구를 사용하세요.")
        if config.is_file() and "test_env" in read(config):
            require(batch and op in ("test", "fix", "review"),
                    "병렬 작업 사본은 원래 저장소의 매니저에서 관리하세요.")
    if op == "setup":
        if ask is None:
            human()
        require(not config.exists(), "이미 등록된 작업 사본입니다. 프로젝트 설정을 덮어쓰지 않습니다.")
        local = args.repo == "local"
        limit = getattr(args, "feature_limit", None)
        settings.rules(args.repo, args.check, args.test, args.adapter, limit)
        profile = {"repo": args.repo, "required": args.check, "test": args.test,
                   "adapter": adapter_spec(args.adapter) if args.adapter else None}
        if limit is not None:
            profile["feature_limit"] = limit
        reject_sensitive(encoded(profile))
        print(encoded(profile))
        decision("SETUP", "이 저장소에 다음 검사 명령과 CI 설정을 등록합니다. 테스트는 사용자 권한으로 실행됩니다.\n" + encoded(profile),
                 "프로젝트 초기 설정",
                 ("Local · CI 없음" if local else
                  f"{'외부 CI' if args.adapter else 'GitHub'} · {args.repo} · 필수 CI {len(args.check)}개")
                 + " · " + " ".join(args.test),
                 "설정 등록만 수행 · 검사 실행 없음" if local else "검사 및 CI 설정 등록 · 즉시 실행 없음",
                 [("프로젝트", Path.cwd().name), ("저장소 유형", "Local" if local else f"원격 · {args.repo}"),
                  ("검사 명령", " ".join(args.test)), ("필수 CI", ", ".join(args.check) or "없음")]
                 + ([("Feature 동시 구현 상한", f"{limit}건")] if limit else []),
                 files="없음 · Git 관리 폴더에 설정 기록만 저장")
        create(config, profile)
        print("이 작업 사본에만 설정을 저장했습니다.", config)
        return

    task = args.task
    require(re.fullmatch(r"[A-Z][A-Z0-9]{1,15}-[0-9]{1,6}", task), "작업 ID 예시는 AUTH-01입니다.")
    if op in ("start", "status"):
        closed = closed_tasks(root)
        if task in closed:
            require(op == "status", "이미 종료한 배정입니다. 새 작업 번호를 사용하세요.")
            print(encoded(closed[task]))
            return closed[task]
    directory = root / task
    history = sorted(directory.glob("[0-9]*.json"))
    # Exclusive versioned receipts prevent two requests using the same revision.
    def save(phase, **changes):
        state.update(changes, phase=phase, at=datetime.now(timezone.utc).isoformat())
        create(directory / f"{len(history)+1:05d}.json", state)
        history.append(None)
        print(phase, flush=True)

    if op == "start":
        if ask is None:
            human()
        require(not directory.exists(), "기존 작업 ID는 다시 시작하지 않습니다. status를 확인하세요.")
        clean()
        sha = head()
        profile = read(config)
        body = git("show", f"{sha}:docs/awr/{task}.md")
        if re.search(r"(?im)^\s*[-*+]\s*\[DEPENDS", body):
            from dependencies import prerequisites
            require(not prerequisites(task, body), "선행 작업을 반영한 뒤 기준과 의존성을 다시 확인하세요.")
        state = initial(task, sha, profile, body)
        print(encoded(profile), sha, body, sep="\n")
        decision(f"START {task} {sha[:8]}", f"구현 한 건과 지정된 로컬 검사를 시작합니다.\n{sha}\n{encoded(profile)}\n{body}",
                 "구현 시작", f"기준 커밋 {sha[:7]} · 기준 문서의 EDIT 범위 구현 한 건",
                 "소스 수정 허용 · 로컬 검사 1회 허가",
                 [("작업 ID", task), ("기준 커밋", sha[:7]), ("검사 명령", " ".join(profile["test"]))],
                 files="있음 · 구현자가 기준의 EDIT 범위에서 수정")
        same_head(sha)
        save("READY")
        print("구현을 허가했습니다. 같은 매니저 대화에서 진행할 수 있습니다.")
        return

    require(history and all(p.name == f"{i:05d}.json" for i, p in enumerate(history, 1)),
            "작업이 없거나 기록이 누락됐습니다. 자동 재시도하지 않습니다.")
    state = read(history[-1])
    phase = state["phase"]
    if op != "status":
        require(state.get("batch") == batch, "병렬 작업의 배정 정보가 다릅니다.")
    require(state["task"] == task and digest(state["criteria"]) == state["criteria_hash"],
            "기준 기록이 올바르지 않습니다.")
    if op == "status":
        summary = {k: v for k, v in state.items() if k not in ("criteria", "ticket")}
        print(encoded(summary))
        return summary
    profile = state["profile"]
    require(read(config) == profile, "진행 중인 작업의 프로젝트 설정이 바뀌었습니다.")
    sha = head()
    if op in ("brief", "test"):
        require(phase == "READY" and sha == state["work_sha"], "시작 또는 수정 허가와 현재 HEAD를 확인하세요.")
        paths = scope(state)
        if op == "brief":
            if state["mode"] == "implement":
                clean()
            brief = dict(task=task, base_sha=state["base_sha"], mode=state["mode"],
                         criteria=state["criteria"], test=profile["test"], ticket=state["ticket"])
            print(encoded(brief))
            return brief
        require(paths, "변경된 파일이 없습니다.")
        tested = changes(state)

        def under_way():
            state.pop("launch", None)  # Why an earlier attempt did not start stays in its own record.
            save("TESTING")

        try:
            # A lane's check has no terminal of its own: its process was started with none.
            result = check_test(profile, quiet=ask is not None or bool(batch), before=under_way,
                                home=registered_root(batch) if batch else None)
        except check_runner.NotStarted as stop:
            if stop.stage == "spawn":
                # Known not to have run: this permission's one check is still unused. Nothing is retried.
                save("READY", launch=stop.record())
            raise
        require(tested == changes(state), "검사 중 작업 파일이 바뀌었습니다. 검사를 채택하지 않습니다.")
        require(sha == head(), "검사 도중 HEAD가 변경됐습니다.")
        empty = result.get("tests") == 0  # Known to have run nothing. An unknown count stays unknown.
        save("LOCAL_FAILED" if result["exit_code"] or empty else "TESTED", local=result, tested_hash=tested)
        require(not empty, "검사가 0건 실행됐습니다. 통과로 인정하지 않습니다.")
        require(not result["exit_code"], "로컬 검사가 실패했습니다. 개발자가 원인을 확인하세요.")
        return

    if ask is None:
        human()
    if op == "fix":
        require(phase in ("FAIL", "LOCAL_FAILED", "TESTED") or
                (integration_failure and phase == "PASS"), "확인한 코드 결함이 있을 때만 수정할 수 있습니다.")
        require(state["fixes"] < 3, "이 작업의 수정 3회를 모두 사용했습니다.")
        if phase in ("FAIL", "PASS"):
            same_head(state["candidate"])
        scope(state)
        print("개발자가 재현한 결함 하나만 허가합니다. 환경 장애·추정·판정 보류에는 허가하지 마세요.")
        ac = input("기준 ID > ").strip() if ask is None else args.ac
        require(ac in contract(state["criteria"])[0], "계약에 없는 기준입니다.")
        if phase == "FAIL":
            require(any(c["id"] == ac and c["status"] == "violated"
                        for c in state["report"]["coverage"]), "위반으로 보고된 기준을 선택하세요.")
        if ask is None:
            evidence = input("검사 근거·위치·재현 순서·기대/실제 > ").strip()
            hypothesis = input("이번에 검증할 원인 가설과 허용 범위 > ").strip()
            seconds = int(input("지금까지 누적한 수정 및 로컬 검사 활동 시간(초) > "))
        else:
            evidence, hypothesis, seconds = args.evidence.strip(), args.hypothesis.strip(), args.seconds
        require(evidence and hypothesis and state.get("spent", 0) <= seconds < 1200,
                "근거·가설 누락 또는 수정 시간 한도 초과입니다.")
        ticket = dict(ac=ac, evidence=evidence, hypothesis=hypothesis,
                      remaining_seconds=1200-seconds, attempt=state["fixes"]+1)
        reject_sensitive(encoded(ticket))
        print(sha, encoded(ticket))
        decision(f"FIX {task} {sha[:8]}", f"재현한 결함 한 건과 로컬 검사를 허가합니다.\n{sha}\n{encoded(ticket)}",
                 "수정 허가", f"{ac} · 재현한 결함 한 건 수정 · {ticket['attempt']}/3회차",
                 "소스 수정 허용 · 로컬 재검사 1회 허가",
                 [("작업 ID", task), ("현재 HEAD", sha[:7]), ("대상 기준", ac),
                  ("수정 회차", f"{ticket['attempt']}/3")],
                 files="있음 · 수정자가 기준의 EDIT 범위에서 수정")
        require(head() == sha, "HEAD가 변경됐습니다.")
        for key in ("candidate", "ci", "report", "usage", "local", "review_seconds", "input_hash", "tested_hash",
                    "launch"):
            state.pop(key, None)
        save("READY", mode="fix", ticket=ticket, spent=seconds, fixes=ticket["attempt"], work_sha=sha)
        return

    clean()
    require(profile["repo"] != "local", "로컬 전용입니다. CI 근거 없이 평가·최종 채택은 진행하지 않습니다.")
    if op == "accept":
        require(phase == "PASS" and sha == state["candidate"], "검토 가능한 PASS와 동일한 SHA가 필요합니다.")
        check_report(state, sha)
        print(sha, state["criteria"], encoded(state["report"]), sep="\n")
        decision(f"ACCEPT {task} {sha[:8]}", f"최신 CI 재확인 후 로컬에서만 채택합니다. 병합하지 않습니다.\n{sha}\n{state['criteria']}\n{encoded(state['report'])}",
                 "최종 채택", f"후보 {sha[:7]} · PR #{state['ci']['pr']} · 최신 CI 상태 재확인",
                 "로컬 채택 기록 · 원격 병합 없음",
                 [("작업 ID", task), ("후보 SHA", sha[:7]), ("PR", state["ci"]["pr"])], files="없음",
                 sends="없음 · CI 상태 조회만", adopts="있음 · 로컬 기록만, 병합하지 않음")
        receipt = verify(profile, state["ci"]["pr"], sha)
        require(receipt == state["ci"], "평가 후 CI 실행 근거가 바뀌었습니다. 수동 검토하세요.")
        same_head(sha)
        save("ACCEPTED", final_ci=receipt)
        print("로컬 채택 기록만 저장했습니다. GitHub 병합은 개발자가 직접 합니다.")
        return

    require(phase == "TESTED", "직전 로컬 검사 통과가 필요합니다. 중복·미결 평가는 실행하지 않습니다.")
    require(args.pr > 0, "양의 정수 PR/MR 번호를 지정하세요.")
    reservation = directory / f"call-{sha}.lock"
    require(not reservation.exists(), "이 후보의 호출 기록이 있습니다. 자동 재호출하지 않습니다.")
    require(state["work_sha"] != sha, "변경을 검토하고 새 후보를 직접 커밋하세요.")
    git("merge-base", "--is-ancestor", state["work_sha"], sha)
    require(scope(state, sha), "기준 커밋과 변경 차이가 없습니다.")
    if state.get("profile", {}).get("test_env"):
        require(state.get("tested_hash") == changes(state), "검사 이후 후보 내용이 바뀌었습니다.")
    patch = git("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--color=never",
                state["base_sha"], sha, "--")
    require(not re.search(r"(?m)^(?:Binary files |GIT binary patch|.*mode (?:120000|160000)$)", patch),
            "바이너리, 심볼릭 링크와 하위 모듈은 수동 검토하세요.")
    reject_sensitive(patch)
    result = check_test(profile, quiet=ask is not None, home=registered_root(batch) if batch else None)
    same_head(sha)
    if result["exit_code"] or result["tests"] == 0:  # Known to have run nothing. An unknown count stays unknown.
        save("LOCAL_FAILED", local=result)
        raise ValueError("현재 후보의 검사가 실패했습니다. Codex 미호출." if result["exit_code"] else
                         "현재 후보의 검사가 0건 실행됐습니다. 통과로 인정하지 않습니다. Codex 미호출.")
    proposed = verify(profile, args.pr, sha)
    payload = dict(criteria=state["criteria"], base_sha=state["base_sha"], diff=patch,
                   local={"argv": profile["test"], "exit_code": 0, "tests": result["tests"],
                          "test_env": profile.get("test_env", {})}, ci=proposed)
    reject_sensitive(encoded(payload))
    anchors = dict(candidate_sha=sha, criteria_hash=state["criteria_hash"], input_hash=digest(encoded(payload)))
    print("Codex로 보낼 전체 작업 자료입니다. 비밀값과 공개 가능 범위를 직접 확인하세요.")
    print(encoded(payload), encoded(anchors), sep="\n")
    decision(f"REVIEW {task} {sha[:8]}", "다음 자료를 별도 Codex 세션에 전송합니다. 비밀값이 있거나 내용을 확인하기 어려우면 거절하세요.\n" + encoded(anchors) + "\n" + encoded(payload),
             "독립 평가", f"후보 {sha[:7]} · PR #{args.pr} · 기준, diff, 검사·CI 결과",
             "Codex 외부 전송 · 채택은 별도 승인",
             [("작업 ID", task), ("후보 SHA", sha[:7]), ("PR", args.pr)], files="없음",
             sends="있음 · 아래 기준, diff, 검사·CI 결과를 Codex로 전송", adopts="없음 · 채택은 별도 승인")
    exe = command()
    require(verify(profile, args.pr, sha) == proposed, "확인 중 CI가 바뀌었습니다. 다시 점검하세요.")
    same_head(sha)
    create(reservation, anchors)
    save("REVIEWING", candidate=sha, ci=proposed, local=result, input_hash=anchors["input_hash"])
    started = time.monotonic()
    raw, usage = evaluate(exe, payload, anchors)
    seconds = round(time.monotonic() - started, 2)
    try:
        report = parse(raw)
        verdict = validate(report, anchors, contract(state["criteria"])[0])
    except (ValueError, TypeError):
        verdict, report = "INCONCLUSIVE", None
    save(verdict, report=report, usage=usage, review_seconds=seconds)
    print(encoded(report) if report else "평가 형식·근거 불일치. 자동 재호출하지 않습니다.")
    require(verdict == "PASS", "사람의 근거 검토가 필요합니다. 자동 수정·병합하지 않습니다.")
    print("모델의 PASS입니다. 사람이 결과를 검토한 후 accept에서 최신 CI를 다시 확인합니다.")


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    cli = argparse.ArgumentParser(description="AWR · Git 루트에서 사용. 원격 쓰기 없음.")
    sub = cli.add_subparsers(dest="op", required=True)
    setup = sub.add_parser("setup", help="현재 작업 사본에 저장소, 필수 검사, 로컬 명령 등록")
    setup.add_argument("repo")
    setup.add_argument("--check", action="append", default=[])
    setup.add_argument("--adapter", help="별도 CI용 외부 Python 검증 스크립트")
    setup.add_argument("--test", nargs=argparse.REMAINDER, required=True)
    change_ = sub.add_parser("settings", help="등록한 설정 변경. 끝나지 않은 변경은 --resume 또는 --void로만")
    change_.add_argument("--repo")
    change_.add_argument("--check", action="append", default=None)
    change_.add_argument("--no-checks", action="store_true", help="필수 CI를 비움 (local로 바꿀 때)")
    change_.add_argument("--adapter", help="별도 CI용 외부 Python 검증 스크립트. 지정하지 않으면 그대로 둠")
    change_.add_argument("--feature-limit", type=int, dest="feature_limit")
    change_.add_argument("--resume", metavar="시도ID")
    change_.add_argument("--void", metavar="시도ID")
    change_.add_argument("--test", nargs=argparse.REMAINDER)
    for name, help_text in (
        ("start", "커밋한 공개 기준, 편집 범위와 검사 명령 확인 후 시작"),
        ("brief", "현재 허용된 작업 한 건만 출력"),
        ("test", "허용 경로 검사 후 등록된 로컬 테스트 한 번 실행"),
        ("status", "저장된 상태와 근거만 조회"),
        ("review", "후보 재검사와 CI 대조 후 별도 Codex 평가"),
        ("fix", "재현한 위반 한 건에 대한 수정 허가"),
        ("accept", "평가와 최신 CI 재확인 후 로컬 채택만 기록"),
    ):
        parser = sub.add_parser(name, help=help_text)
        parser.add_argument("task")
        if name == "review":
            parser.add_argument("pr", type=int)
    try:
        args = cli.parse_args()
        if args.op == "settings":
            require(not (args.resume and args.void) and not (args.no_checks and args.check),
                    "--resume과 --void, --check와 --no-checks는 함께 쓸 수 없습니다.")
            args.attempt = args.resume or args.void
            args.action = "resume" if args.resume else "void" if args.void else None
            if args.no_checks:
                args.check = []
            args.test = args.test or None  # No --test at all. An empty one cannot be typed.
        if args.op == "status":
            run(args)
        else:  # The lock the conversation path takes, so the two paths never change records at once.
            with locks.exclusive(records()):
                run(args)
    except (ValueError, KeyError, OSError, TypeError, EOFError, subprocess.SubprocessError, KeyboardInterrupt) as e:
        print("중단 —", str(e) or "외부 실행 상태를 먼저 확인하세요.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
