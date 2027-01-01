"""What AWR needs before it can work in this folder, looked at and never changed.

Nothing is written, no lock is taken, no outside service is asked and the check command is not
run. The only programs started are Git itself, asked for its version and for what it knows of this
folder. Files are looked for where the settings and PATH say, which may be a network share.
Each item says one thing a person can do about it. Whether a missing tool matters depends on the
project: a local one needs neither gh nor Codex.

An item that cannot be looked at says so. The diagnosis itself answers: it is what a person asks
when the other tools do not.

It is asked from two places. The server is asked in a conversation, by the tool. The command line
asks before there is a conversation (entry): there the Claude Code CLI is what opens one, so its
absence stops everything, and the Python looked at is the one that runs the command.
"""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import approval
import assessment
import candidates
import check_runner
import integration
import programs
import provider
import settings

OK, WARN, FAIL, INFO, SKIP = "ok", "warn", "fail", "info", "skip"
# Integration makes a repository in the temporary folder, and Git writes a pack there. Windows refuses
# the pack's path when it is too long. How much longer than the folder it is, integration knows, and
# it depends on how long the repository's object names are. A folder this close to the limit is warned of.
TEMP_CLOSE = 20
WHICH_TEMP = "임시 폴더는 환경 변수 TMPDIR, TEMP, TMP 가운데 먼저 있는 것입니다."
SESSION = ("AWR 서버는 세션을 시작할 때의 PATH와 환경 변수를 씁니다. 도구를 새로 설치했거나 PATH를 고쳤다면 "
           "세션을 다시 시작해야 반영됩니다. 이미 PATH에 있는 폴더에 파일을 놓은 것은 대개 바로 반영됩니다. "
           "다만 이 세션이 찾아 둔 도구가 사라진 뒤에는 다른 위치의 것을 다시 찾지 않으므로 세션을 다시 시작하세요.")
READ_ONLY = ("이 진단은 조회만 했습니다. 검사 명령을 실행하지 않았고 GitHub·Codex 같은 외부 서비스를 호출하지 않았습니다. "
             "gh와 Codex의 로그인 상태는 보지 않았습니다. 등록한 실행 파일이나 PATH가 네트워크 공유를 가리키면 "
             "그 위치에 파일이 있는지는 확인합니다.")


ENTRY = ("이 점검은 지금 터미널의 PATH와 환경 변수로 했습니다. AWR 세션은 열릴 때의 값을 이어받습니다. 도구를 새로 "
         "설치했거나 PATH를 고쳤다면 새 터미널에서 다시 실행하세요. 위의 Python은 이 명령을 실행한 것입니다. "
         "AWR 서버는 Claude Code가 PATH의 python으로 시작하므로 다른 것일 수 있습니다.")


def _item(name, label, state, detail, action=None):
    return dict(id=name, label=label, state=state, detail=detail, action=action)


def _unseen(name, label, state, exc):
    """The item for something that could not be looked at. The kind of error and never its words."""
    return _item(name, label, state, f"확인하지 못함 ({type(exc).__name__})",
                 "이 항목을 읽을 권한과 파일 상태를 확인하세요. 진단은 아무것도 고치지 않았습니다.")


def _git(*args):
    """Git's answer as text, or None when it refuses or cannot be started. It takes no optional lock."""
    try:
        out = subprocess.run(["git", "--no-optional-locks", *args], executable=programs.git(), stdin=subprocess.DEVNULL,
                             capture_output=True, env=dict(os.environ, GIT_OPTIONAL_LOCKS="0"))
    except (OSError, ValueError):  # No Git, or one that cannot be started.
        return None
    return None if out.returncode else out.stdout.decode("utf-8", errors="replace").strip()


def _named(name):
    """Whether a bare name leads to a file in a folder of PATH. No folder is closed here: this is not
    a program AWR starts, and a python of the project's own environment is a python. Only PATH is
    walked, since the one who starts it is another program and not this one."""
    names = [name + ext for ext in (".exe", ".cmd", ".bat")] if os.name == "nt" else [name]
    for place in os.environ.get("PATH", "").split(os.pathsep):
        if not place:
            continue
        for each in names:
            try:
                if check_runner._file(Path(place.strip('"'), each)):
                    return True
            except OSError:  # A folder that cannot be looked at. The next one is tried, as the system does.
                continue
    return False


def _python(label, entry):
    version = ".".join(map(str, sys.version_info[:3]))
    if sys.version_info < (3, 8):
        return _item("python", label, FAIL, f"{sys.executable} · {version}",
                     "Python 3.8 이상으로 AWR을 다시 여세요.")
    # The server is started as "python". Whether that name leads anywhere is all that is looked at here.
    if entry and not _named("python"):
        return _item("python", label, FAIL, f"{sys.executable} · {version} · PATH에 python이라는 이름이 없음",
                     "AWR 서버는 python이라는 이름으로 시작됩니다. PATH의 python이 Python 3.8 이상을 가리키게 한 뒤 "
                     "새 터미널에서 다시 실행하세요.")
    return _item("python", label, OK, f"{sys.executable} · {version}")


def _git_item():
    """(item, whether Git can be asked at all)."""
    try:
        program = programs.git()
    except ValueError as why:  # Never found, or found by this session and gone since: the reason says which.
        return _item("git", "Git", FAIL, "쓸 수 없음", str(why)), False
    said = _git("version")
    if said is None:
        return _item("git", "Git", FAIL, f"{program} · 실행하지 못함", "Git 설치를 확인하세요."), False
    found = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", said)
    if not found:
        return _item("git", "Git", WARN, f"{program} · 버전을 읽지 못함", "Git 설치를 확인하세요."), True
    version = ".".join(part for part in found.groups() if part)
    if (int(found[1]), int(found[2])) < (2, 41):
        return _item("git", "Git", WARN, f"{program} · {version}",
                     "작업은 됩니다. Git 2.41 이상이면 끝난 Feature의 diff를 당시의 속성 기준으로 다시 볼 수 있습니다."), True
    return _item("git", "Git", OK, f"{program} · {version}"), True


def _claude(entry):
    found = programs.look("claude", (".cmd", ".bat"))
    if found:
        return _item("claude", "Claude Code CLI", OK, found)
    if entry:
        return _item("claude", "Claude Code CLI", FAIL, "PATH에서 찾지 못함",
                     "claude 없이는 AWR 세션을 열 수 없습니다. Claude Code를 설치하거나 PATH를 고친 뒤 새 터미널에서 "
                     "다시 실행하세요.")
    return _item("claude", "Claude Code CLI", WARN, "서버의 PATH에서 찾지 못함",
                 "지금 세션에는 영향이 없습니다. 터미널에서 AWR을 새로 열려면 claude가 PATH에 있어야 합니다.")


def _repository(usable):
    """(item, the AWR folder of this repository or None)."""
    if not usable:
        return _item("repository", "저장소", FAIL, f"{Path.cwd()} · Git을 쓸 수 없어 확인하지 못함",
                     "Git 항목의 조치를 먼저 하세요."), None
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
    if not folder:
        return _item("repository", "저장소", FAIL, f"{top} · Git 관리 폴더를 확인하지 못함",
                     "저장소의 .git 상태를 확인하세요. 등록 여부는 이 진단에서 알 수 없습니다."), None
    root = Path(folder) / "awr-claude"
    head = _git("rev-parse", "--verify", "--quiet", "HEAD")
    if not head:
        return _item("repository", "저장소", FAIL, f"{top} · 커밋이 없음",
                     "첫 커밋을 만든 뒤 다시 확인하세요. AWR은 커밋된 기준에서 작업을 시작합니다."), root
    return _item("repository", "저장소", OK, f"{top} · HEAD {head[:12]}"), root


def _profile(root):
    """(item, the registered settings or None). None with an item of INFO is a project not registered yet."""
    broken = _item("settings", "등록한 설정", FAIL, "설정 파일을 읽지 못함",
                   "Git 관리 폴더의 awr-claude/project.json이 손상됐는지, 읽을 권한이 있는지 확인하세요. "
                   "AWR은 이 파일을 고쳐 쓰지 않습니다.")
    config = root / "project.json"
    try:
        if not config.is_file():
            return _item("settings", "등록한 설정", INFO, "아직 등록하지 않음",
                         "검사 명령과 CI 사용 여부를 정해 저장소 등록을 요청하세요."), None
        profile = settings.parse(config.read_bytes())
    except (OSError, ValueError, RecursionError):
        return broken, None
    test = profile.get("test") if isinstance(profile, dict) else None
    if (not isinstance(test, list) or not test or not all(isinstance(part, str) and part for part in test)
            or not isinstance(profile.get("repo"), str) or not isinstance(profile.get("required"), list)):
        return broken, None
    kind = "로컬 전용" if profile["repo"] == "local" else f"원격 {profile['repo']}"
    return _item("settings", "등록한 설정", OK,
                 f"{kind} · 설정 회차 {profile.get(settings.KEY, 0)} · 검사 명령 {' '.join(test)}"), profile


def _candidates(out):
    """The item for the check commands this repository's files point to. out is given the candidates."""
    out += candidates.found()
    if not out:
        return _item("candidates", "검사 명령 후보", INFO, "빌드 도구의 표식 파일에서 찾은 후보 없음",
                     "등록할 검사 명령을 직접 알려 주세요. 파일 이름만 보고 지어내지 않습니다.")

    def one(each):
        flaws = ([] if each["registers"] else ["등록 규칙에 맞지 않음"]) + ([] if each["starts"] else [each["missing"]])
        return f"{' '.join(each['test'])} (근거 {each['basis']}" + "".join(" · " + flaw for flaw in flaws) + ")"
    return _item("candidates", "검사 명령 후보", INFO, " / ".join(map(one, out)),
                 "등록할 때 이 가운데 고르거나 다른 명령을 알려 주세요. 후보는 파일을 보고 찾았을 뿐 실행해 보지 않았습니다. "
                 "실행 파일을 찾은 후보도 실행하면 실패할 수 있습니다.")


def _check(profile):
    starts, where = settings.found(profile["test"])
    if starts:
        return _item("check", "검사 실행 파일", OK, where)
    return _item("check", "검사 실행 파일", FAIL, where,
                 "검사 프로그램을 설치하거나 PATH를 고치세요. 등록한 명령이 틀렸다면 설정 변경을 요청하세요.")


def _change(root):
    """The item of a change of settings that did not finish, or None."""
    try:
        unfinished = settings.report(root)
    except ValueError as unclear:
        unfinished = dict(stage="unclear", reason=str(unclear))
    if not unfinished:
        return None
    stage = unfinished["stage"]
    does = {"replaced": "같은 시도 ID로 이어서 적용을 요청하세요.", "intent": "같은 시도 ID로 무효 처리한 뒤 다시 요청하세요."}
    return _item("settings_change", "끝나지 않은 설정 변경", FAIL,
                 f"{unfinished.get('attempt', '시도 ID 확인 불가')} · {stage}"
                 + (f" · {unfinished['reason']}" if unfinished.get("reason") else ""),
                 does.get(stage, "기록이 서로 맞지 않습니다. 사유에 적힌 파일을 확인하세요. 그동안 조회만 됩니다."))


def _adapter(profile):
    """The registered CI adapter is still the file that was registered. It is read and not run."""
    kept = profile["adapter"]
    try:
        same = isinstance(kept, dict) and isinstance(kept.get("path"), str) and provider.adapter_spec(kept["path"]) == kept
    except ValueError:
        same = False
    where = kept.get("path") if isinstance(kept, dict) else "경로 확인 불가"
    if same:
        return _item("adapter", "CI 어댑터", OK, str(where))
    return _item("adapter", "CI 어댑터", FAIL, f"{where} · 등록한 파일이 없거나 내용이 바뀜",
                 "CI 결과를 확인하지 못합니다. 파일을 등록한 때의 것으로 되돌리거나, 터미널에서 설정 변경으로 다시 등록하세요.")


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


def _codex(needed):
    item = _tool("codex", "Codex CLI", programs.BATCH["codex"], needed,
                 "독립 평가와 기준 검토를 하지 못합니다.", "로컬 전용이라 필요 없음")
    switched = [name for name in assessment.API_ENV if os.environ.get(name)]
    if needed and item["state"] == OK and switched:  # The names, never what they hold.
        return _item("codex", "Codex CLI", FAIL, f"{item['detail']} · 환경 변수 {', '.join(switched)} 설정됨",
                     "독립 평가와 기준 검토를 하지 못합니다. AWR은 ChatGPT 로그인만 씁니다. 이 환경 변수를 지운 뒤 "
                     "세션을 다시 시작하세요.")
    return item


def _temporary():
    """Where temporary files would go, or None. tempfile is not asked unless it has already decided:
    the first time it is asked, it writes a file in each place to find one that works."""
    if tempfile.tempdir:
        return os.fsdecode(tempfile.tempdir)
    for name in ("TMPDIR", "TEMP", "TMP"):
        value = os.environ.get(name)
        if value and os.path.isdir(value):
            return os.path.abspath(value)
    return None


def _temp(inside):
    """inside: this folder is the root of a repository, so a temporary folder in it stops integration."""
    shown = _temporary()
    if shown is None:
        return _item("temp", "임시 폴더", WARN, "환경 변수 TMPDIR·TEMP·TMP가 가리키는 폴더를 찾지 못함",
                     "통합 검증이 쓸 임시 폴더를 이 진단에서 알 수 없습니다. TMPDIR, TEMP, TMP를 확인하세요.")
    real, here = Path(shown).resolve(), Path.cwd().resolve()
    longest = max(integration.units(shown), integration.units(real))
    detail = f"{shown} · 경로 {longest}자"
    if inside and (real == here or here in real.parents):
        return _item("temp", "임시 폴더", FAIL, detail + " · 저장소 안에 있음",
                     "통합 검증은 저장소 밖의 임시 폴더가 필요합니다. 임시 폴더를 저장소 밖으로 바꾼 뒤 세션을 다시 "
                     "시작하세요. " + WHICH_TEMP)
    # A repository of SHA-256 has longer object names, so its pack has a longer name.
    long_names = inside and _git("rev-parse", "--show-object-format") == "sha256"
    limit = integration.WINDOWS_PATH - integration.added(64 if long_names else 40)
    if long_names:
        detail += " · SHA-256 저장소"
    if os.name != "nt" or longest <= limit - TEMP_CLOSE:
        return _item("temp", "임시 폴더", OK, detail)
    if longest <= limit:
        return _item("temp", "임시 폴더", WARN, detail,
                     f"통합 검증은 이 폴더 아래에 저장소를 만듭니다. {limit}자를 넘으면 실패합니다. 더 짧은 경로를 권합니다. "
                     "저장소의 파일 경로가 깊으면 그보다 짧아도 실패할 수 있습니다.")
    return _item("temp", "임시 폴더", FAIL, detail,
                 "경로가 길어 통합 검증이 실패합니다. 임시 폴더를 짧은 경로로 바꾼 뒤 세션을 다시 시작하세요. " + WHICH_TEMP)


def _errors(root):
    """The item of the record of unexpected errors, or None when it holds nothing."""
    seen = approval.faults(root)
    if not (seen["count"] or seen["unread"]):
        return None
    last = seen["last"][-1] if seen["last"] else None
    place = (last["where"] or [{}])[-1] if last else {}
    return _item("errors", "오류 기록", INFO,
                 f"{seen['count']}건" + (f" · 읽지 못한 줄 {seen['unread']}건" if seen["unread"] else "")
                 + (f" · 기록에 남은 마지막 오류 {last.get('at')} {last.get('tool')} {last.get('error')} "
                    f"{place.get('file')}:{place.get('line')} {place.get('function')}" if last else ""),
                 "도구 처리 중 예상하지 못한 오류가 난 위치입니다. 기록하지 못한 오류가 있을 수 있으니 시각을 보고 방금 것인지 "
                 "확인하세요. 같은 오류가 되풀이되면 이 위치를 알려 주세요. 인자와 오류 문구는 기록하지 않습니다.")


def report(entry=False):
    """Every item, and what can be done here as things are. Reads only, and does not raise.

    entry: asked from the command line, before a conversation is opened."""
    items = []

    def look(name, label, state, find, *args):
        """Add what find() says. Something that cannot be looked at becomes an item of that state."""
        try:
            found = find(*args)
        except Exception as exc:  # A folder that cannot be read, a record of an unknown shape.
            found = _unseen(name, label, state, exc)
        if found is not None:
            items.append(found)
        return found

    python = "Python" if entry else "AWR 서버의 Python"
    look("python", python, WARN, _python, python, entry)
    try:
        git, usable = _git_item()
    except Exception as exc:
        git, usable = _unseen("git", "Git", FAIL, exc), False
    items.append(git)
    look("claude", "Claude Code CLI", WARN, _claude, entry)
    try:
        repository, root = _repository(usable)
    except Exception as exc:
        repository, root = _unseen("repository", "저장소", FAIL, exc), None
    items.append(repository)
    profile, proposed = None, None
    if root is not None:
        try:
            registered, profile = _profile(root)
        except Exception as exc:
            registered = _unseen("settings", "등록한 설정", FAIL, exc)
        items.append(registered)
        if profile is None and registered["state"] == INFO:  # Not registered yet: what could be.
            proposed = []
            look("candidates", "검사 명령 후보", INFO, _candidates, proposed)
    lane = profile is not None and "test_env" in profile
    if lane:  # Made by AWR for one task of a batch. Every tool but the status ones refuses here.
        items.append(_item("lane", "병렬 구현용 사본", FAIL, "이 폴더는 AWR이 병렬 작업에 만든 작업 사본",
                           "원래 저장소의 매니저에서 진행하세요. 이 폴더에서는 상태 조회만 됩니다."))
    if profile is not None:
        look("check", "검사 실행 파일", FAIL, _check, profile)
        look("settings_change", "끝나지 않은 설정 변경", FAIL, _change, root)
    local = None if profile is None else profile["repo"] == "local"
    adapter = bool(profile and profile.get("adapter"))
    look("gh", "GitHub CLI", WARN, _tool, "gh", "GitHub CLI", (), None if profile is None else not local and not adapter,
         "CI 결과를 확인하지 못합니다.", "별도 CI 어댑터를 쓰므로 필요 없음" if adapter else "로컬 전용이라 필요 없음")
    if adapter and not local:
        look("adapter", "CI 어댑터", FAIL, _adapter, profile)
    look("codex", "Codex CLI", WARN, _codex, None if profile is None else not local)
    look("temp", "임시 폴더", WARN, _temp, repository["state"] == OK)
    if root is not None:
        look("errors", "오류 기록", WARN, _errors, root)
    state = {item["id"]: item["state"] for item in items}
    blocked = [item["id"] for item in items if item["state"] == FAIL]
    outside = [item for item in items if item["id"] in ("gh", "adapter", "codex") and item["state"] == FAIL]
    temp = " 통합 검증은 임시 폴더 때문에 실패합니다." if "temp" in blocked else ""
    if {"python", "git", "repository"} & set(blocked):
        verdict = "이 폴더에서는 AWR을 쓸 수 없습니다."
    elif "claude" in blocked:
        verdict = "Claude Code CLI를 찾지 못해 AWR 세션을 열 수 없습니다."
    elif profile is None:
        verdict = ("등록한 설정을 읽지 못했습니다." if state.get("settings") == FAIL
                   else "저장소를 등록하면 시작할 수 있습니다.")
    elif lane:
        verdict = "병렬 구현용 사본입니다. 원래 저장소의 매니저에서 진행하세요."
    elif "settings_change" in blocked:
        verdict = "끝나지 않은 설정 변경이 있어 조회만 됩니다."
    elif "check" in blocked:
        verdict = "검사를 시작할 수 없습니다. 구현까지는 되지만 검사에서 멈춥니다."
    elif local:
        verdict = "로컬 작업 가능." + temp
    elif outside:
        verdict = "로컬 검사까지는 가능. " + " ".join(item["action"].split(". ")[0] + "." for item in outside) + temp
    else:
        verdict = "원격 작업 가능." + temp
    told = dict(ready=not blocked, verdict=verdict, blocked=blocked, items=items,
                notes=[ENTRY if entry else SESSION, READ_ONLY])
    if proposed is not None:
        told["candidates"] = proposed
    return told
