"""What AWR needs before it can work in this folder, looked at and never changed.

Nothing is written, no lock is taken, nothing is sent and the check command is not run. The only
programs started are Git itself, asked for its version and for what it knows of this folder.
Each item says one thing a person can do about it. Whether a missing tool matters depends on the
project: a local one needs neither gh nor Codex.
"""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import approval
import programs
import settings

OK, WARN, FAIL, INFO, SKIP = "ok", "warn", "fail", "info", "skip"
# Integration makes a repository in the temporary folder. Git then writes a pack there under a name
# about 94 characters longer than the folder's own, and Windows refuses a path past 260.
TEMP_LIMIT, TEMP_CLOSE = 260 - 94, 150
SESSION = ("AWR 서버는 세션을 시작할 때의 PATH와 환경 변수를 씁니다. 도구를 새로 설치했거나 PATH를 고쳤다면 "
           "세션을 다시 시작해야 반영됩니다. 이미 PATH에 있는 폴더에 파일을 놓은 것은 바로 반영됩니다.")


def _item(name, label, state, detail, action=None):
    return dict(id=name, label=label, state=state, detail=detail, action=action)


def _git(*args):
    """Git's answer as text, or None when there is no Git or it refuses. It takes no optional lock."""
    try:
        out = subprocess.run(["git", "--no-optional-locks", *args], executable=programs.git(), stdin=subprocess.DEVNULL,
                             capture_output=True, env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
    except (OSError, ValueError):  # No Git, or one that cannot be started.
        return None
    return None if out.returncode else out.stdout.decode("utf-8", errors="replace").strip()


def _python():
    version = ".".join(map(str, sys.version_info[:3]))
    if sys.version_info < (3, 8):
        return _item("python", "AWR 서버의 Python", FAIL, f"{sys.executable} · {version}",
                     "Python 3.8 이상으로 AWR을 다시 여세요.")
    return _item("python", "AWR 서버의 Python", OK, f"{sys.executable} · {version}")


def _git_item():
    program = programs.path("git")
    if not program:
        return _item("git", "Git", FAIL, "찾지 못함", programs.NO_GIT)
    said = _git("version") or ""
    found = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", said)
    if not found:
        return _item("git", "Git", WARN, f"{program} · 버전을 읽지 못함", "Git 설치를 확인하세요.")
    version = ".".join(part for part in found.groups() if part)
    if (int(found[1]), int(found[2])) < (2, 41):
        return _item("git", "Git", WARN, f"{program} · {version}",
                     "작업은 됩니다. Git 2.41 이상이면 끝난 Feature의 diff를 당시의 속성 기준으로 다시 볼 수 있습니다.")
    return _item("git", "Git", OK, f"{program} · {version}")


def _claude():
    found = programs.look("claude", (".cmd", ".bat"))
    if found:
        return _item("claude", "Claude Code CLI", OK, found)
    return _item("claude", "Claude Code CLI", WARN, "서버의 PATH에서 찾지 못함",
                 "지금 세션에는 영향이 없습니다. 터미널에서 AWR을 새로 열려면 claude가 PATH에 있어야 합니다.")


def _repository():
    """(item, the AWR folder of this repository or None)."""
    top = _git("rev-parse", "--show-toplevel")
    if top is None:
        return _item("repository", "저장소", FAIL, f"{Path.cwd()} · Git 저장소가 아님",
                     "기존 Git 저장소의 루트 폴더에서 AWR을 여세요."), None
    try:
        same = Path(top).resolve() == Path.cwd().resolve()
    except OSError:
        same = False
    if not same:
        return _item("repository", "저장소", FAIL, f"{Path.cwd()} · 저장소 루트가 아님 (루트는 {top})",
                     "저장소의 루트 폴더에서 AWR을 여세요."), None
    folder = _git("rev-parse", "--absolute-git-dir")
    root = Path(folder) / "awr-claude" if folder else None
    head = _git("rev-parse", "--verify", "--quiet", "HEAD")
    if not head:
        return _item("repository", "저장소", FAIL, f"{top} · 커밋이 없음",
                     "첫 커밋을 만든 뒤 다시 확인하세요. AWR은 커밋된 기준에서 작업을 시작합니다."), root
    return _item("repository", "저장소", OK, f"{top} · HEAD {head[:12]}"), root


def _settings(root):
    """(items, the registered settings or None)."""
    config = root / "project.json"
    if not config.is_file():
        return [_item("settings", "등록한 설정", INFO, "아직 등록하지 않음",
                      "검사 명령과 CI 사용 여부를 정해 저장소 등록을 요청하세요.")], None
    try:
        profile = settings.parse(config.read_bytes())
        if not isinstance(profile, dict) or not isinstance(profile.get("test"), list):
            raise ValueError
    except (OSError, ValueError):
        return [_item("settings", "등록한 설정", FAIL, "설정 파일을 읽지 못함",
                      "Git 관리 폴더의 awr-claude/project.json이 손상됐는지 확인하세요. AWR은 이 파일을 고쳐 쓰지 않습니다.")], None
    kind = "로컬 전용" if profile.get("repo") == "local" else f"원격 {profile.get('repo')}"
    if "test_env" in profile:
        kind += " · 병렬 구현용 사본"
    items = [_item("settings", "등록한 설정", OK,
                   f"{kind} · 설정 회차 {profile.get(settings.KEY, 0)} · 검사 명령 {' '.join(map(str, profile['test']))}")]
    starts, where = settings.found(profile["test"])
    items.append(_item("check", "검사 실행 파일", OK, where) if starts else
                 _item("check", "검사 실행 파일", FAIL, where,
                       "검사 프로그램을 설치하거나 PATH를 고치세요. 등록한 명령이 틀렸다면 설정 변경을 요청하세요."))
    try:
        unfinished = settings.report(root)
    except ValueError as unclear:
        unfinished = dict(stage="unclear", reason=str(unclear))
    if unfinished:
        stage = unfinished["stage"]
        does = {"replaced": "같은 시도 ID로 이어서 적용을 요청하세요.", "intent": "같은 시도 ID로 무효 처리한 뒤 다시 요청하세요."}
        items.append(_item("settings_change", "끝나지 않은 설정 변경", FAIL,
                           f"{unfinished.get('attempt', '시도 ID 확인 불가')} · {stage}"
                           + (f" · {unfinished['reason']}" if unfinished.get("reason") else ""),
                           does.get(stage, "기록이 서로 맞지 않습니다. 사유에 적힌 파일을 확인하세요. 그동안 조회만 됩니다.")))
    return items, profile


def _tool(name, label, batch, needed, stops, unused):
    """An outside tool that only some projects need. needed is None before registration."""
    found = programs.look(name, batch)
    if needed is False:
        return _item(name, label, SKIP, unused + (f" ({found})" if found else ""))
    if found:
        return _item(name, label, OK, found)
    if needed is None:
        return _item(name, label, INFO, "찾지 못함", f"로컬 전용으로 등록하면 필요 없습니다. 원격 저장소로 등록하면 {stops}")
    return _item(name, label, FAIL, "찾지 못함", f"{stops} 설치하거나 PATH를 고친 뒤 세션을 다시 시작하세요.")


def _temp():
    try:
        shown = tempfile.gettempdir()
        longest = max(len(shown), len(str(Path(shown).resolve())))
    except OSError:
        return _item("temp", "임시 폴더", WARN, "임시 폴더를 확인하지 못함", "TEMP 환경 변수를 확인하세요.")
    detail = f"{shown} · 경로 {longest}자"
    if os.name != "nt" or longest <= TEMP_CLOSE:
        return _item("temp", "임시 폴더", OK, detail)
    if longest <= TEMP_LIMIT:
        return _item("temp", "임시 폴더", WARN, detail,
                     f"통합 검증은 이 폴더 아래에 저장소를 만듭니다. {TEMP_LIMIT}자를 넘으면 실패합니다. 더 짧은 경로를 권합니다.")
    return _item("temp", "임시 폴더", FAIL, detail,
                 "경로가 길어 통합 검증이 실패합니다. TEMP와 TMP를 짧은 경로로 바꾼 뒤 세션을 다시 시작하세요.")


def report():
    """Every item, and what can be done here as things are. Reads only."""
    repository, root = _repository()
    items = [_python(), _git_item(), _claude(), repository]
    profile = None
    if root is not None:
        found, profile = _settings(root)
        items += found
    local = None if profile is None else profile.get("repo") == "local"
    adapter = bool(profile and profile.get("adapter"))
    items.append(_tool("gh", "GitHub CLI", (), None if profile is None else not local and not adapter,
                       "CI 결과를 확인하지 못합니다.",
                       "별도 CI 어댑터를 쓰므로 필요 없음" if adapter else "로컬 전용이라 필요 없음"))
    items.append(_tool("codex", "Codex CLI", programs.BATCH["codex"], None if profile is None else not local,
                       "독립 평가와 기준 검토를 하지 못합니다.", "로컬 전용이라 필요 없음"))
    items.append(_temp())
    if root is not None:
        seen = approval.faults(root)
        if seen["count"] or seen["unread"]:
            last = seen["last"][-1] if seen["last"] else {}
            place = (last.get("where") or [{}])[-1]
            items.append(_item("errors", "오류 기록", INFO,
                               f"{seen['count']}건" + (f" · 읽지 못한 줄 {seen['unread']}건" if seen["unread"] else "")
                               + (f" · 마지막 {last.get('at')} {last.get('tool')} {last.get('error')} "
                                  f"{place.get('file')}:{place.get('line')} {place.get('function')}" if last else ""),
                               "도구 처리 중 예상하지 못한 오류가 난 위치입니다. 같은 오류가 되풀이되면 이 위치를 알려 주세요. "
                               "인자와 오류 문구는 기록하지 않습니다."))
    state = {item["id"]: item["state"] for item in items}
    blocked = [item["id"] for item in items if item["state"] == FAIL]
    if {"python", "git", "repository"} & set(blocked):
        verdict = "이 폴더에서는 AWR을 쓸 수 없습니다."
    elif profile is None:
        verdict = ("등록한 설정을 읽지 못했습니다." if state.get("settings") == FAIL
                   else "저장소를 등록하면 시작할 수 있습니다.")
    elif "settings_change" in blocked:
        verdict = "끝나지 않은 설정 변경이 있어 조회만 됩니다."
    elif "check" in blocked:
        verdict = "검사를 시작할 수 없습니다. 구현까지는 되지만 검사에서 멈춥니다."
    elif local:
        verdict = "로컬 작업 가능." + (" 통합 검증은 임시 폴더 때문에 실패합니다." if "temp" in blocked else "")
    elif {"gh", "codex"} & set(blocked):
        verdict = "로컬 검사까지는 가능. " + " ".join(item["action"].split(" 설치")[0] for item in items
                                                if item["id"] in ("gh", "codex") and item["state"] == FAIL)
    else:
        verdict = "원격 작업 가능." + (" 통합 검증은 임시 폴더 때문에 실패합니다." if "temp" in blocked else "")
    return dict(ready=not blocked, verdict=verdict, blocked=blocked, items=items, notes=[
        SESSION, "이 진단은 조회만 했습니다. 검사 명령을 실행하지 않았고 네트워크에 접속하지 않았습니다."])
