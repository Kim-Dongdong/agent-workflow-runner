"""A change of the registered settings, written so that a stop at any point can be told apart and finished.

The order is fixed: an intent record, the settings file, one record for each task that waits at READY,
a completion record. Each of them is whole or absent, and none is written twice. What was done is read
back from those files, never from where the code stopped and never from what a caller still holds.

Nothing here asks a person or takes the lock. The caller holds the lock of the working copy, shows the
plan, and calls begin() only after the approval.
"""
import contextlib
import json
import os
import re
import secrets
import time
from datetime import datetime, timezone

import check_runner
from assessment import digest, encoded, parse

FOLDER = "changes"
KEY = "revision"  # Absent means 0. It is written by the first change, never before: old records lack it.
MOVED = "settings_change"
LIMIT = 99999  # The names of the change records hold five digits.
LINKS = os.name != "nt"  # How a file gets its final name without replacing one that is there.
TASK = re.compile(r"[A-Z][A-Z0-9]{1,15}-[0-9]{1,6}")
NAME = re.compile(r"([0-9]{5})-([0-9a-f]{12})(\.done|\.void)?\.json")
UNFINISHED = ("설정 변경이 끝나지 않았습니다. 그 변경을 이어서 적용하거나 무효로 한 뒤에 요청하세요. "
              "그때까지 조회만 할 수 있습니다.")
UNCLEAR = "설정 변경 기록을 판별할 수 없습니다. 자동으로 고르지 않습니다. 기록을 지우거나 고치지 말고 확인하세요: "
NOTHING = "적용된 것이 없는 변경입니다. 무효로 하고 다시 요청하세요."
WAITING = ("TESTING", "REVIEWING")
SHELLS = ("bash", "sh", "zsh", "cmd", "powershell", "pwsh", "wscript", "cscript")
LABELS = dict(repo="저장소", required="필수 CI", test="검사 명령", adapter="CI 어댑터",
              feature_limit="Feature 동시 구현 상한")


def require(ok, why):
    if not ok:
        raise ValueError(why)


def number(profile):
    """The revision of these settings. True is not 1 here, and a negative or missing-type value is refused."""
    value = profile.get(KEY, 0)
    require(type(value) is int and value >= 0, "설정 회차가 올바르지 않습니다.")
    return value


def direct(test):
    """The conversation path registers a program to run, never a shell that would run a line of text."""
    require(test and test[0].lower().split(".")[0] not in SHELLS, "직접 실행할 테스트 도구와 인수만 등록하세요.")


def rules(repo, checks, test, adapter, limit):
    """What settings may hold. The first registration and every change ask the same questions.

    adapter is only asked whether there is one: the file it names is pinned by the caller."""
    local = repo == "local"
    require(local or re.fullmatch(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+", repo)
            and not set(repo.split("/")) & {"..", "."}, "예시는 owner/repo 또는 local입니다.")
    require((local and not adapter and not checks) or
            (not local and checks and (adapter or repo.count("/") == 1)),
            "local은 CI를 사용하지 않습니다. 원격 저장소는 --check를 지정하세요.")
    require(test and all(n.strip() == n and n for n in checks)
            and len(set(checks)) == len(checks), "검사 이름과 로컬 검사 명령을 확인하세요.")
    require(all(re.fullmatch(r"[\w.\\/:@=,+-]+", a) for a in test),
            "로컬 검사에는 공백·셸 기호·비밀값 없이 실행 파일과 인수만 따로 지정하세요.")
    if limit is not None:  # Only lowers the cap for new Features. Absent means the default of three.
        require(type(limit) is int and 1 <= limit <= 3, "동시 구현 상한은 1, 2, 3 중 하나입니다.")


def _quoted(name):
    """A name as a form can show it with nothing lost: two names that differ never read the same.

    In quotes, so that one name with a comma in it is not read as two. The form joins every run of
    white space into one space, and many characters cannot be seen, or look like another. Whether a
    character is seen is not something its category tells, so only a short list is written as it
    is: the ASCII characters that print, and Hangul syllables. Every other character is written as
    its number, and each space of a run of spaces as a sign."""
    def shown(c):
        if " " <= c <= "~" or "\uac00" <= c <= "\ud7a3":
            return c
        return f"\\u{ord(c):04x}" if ord(c) < 0x10000 else f"\\U{ord(c):08x}"
    text = "".join(map(shown, json.dumps(str(name), ensure_ascii=False)))
    return re.sub(r" {2,}", lambda run: "\u2420" * len(run.group()), text)


def _said(key, value):
    if value is None:
        return "3건 (기본값)" if key == "feature_limit" else "없음"
    if key == "test" and isinstance(value, list):
        return " ".join(map(str, value)) or "없음"
    if key == "required" and isinstance(value, list):
        return ", ".join(map(_quoted, value)) or "없음"
    if key == "adapter" and isinstance(value, dict):
        return f"{value.get('path')} · {str(value.get('sha256'))[:12]}"
    return f"{value}건" if key == "feature_limit" else str(value)


def differences(before, after):
    """The settings that differ, as [label, before, after]. The revision is the procedure's own."""
    keys = [*LABELS, *sorted((set(before) | set(after)) - set(LABELS))]
    return [[LABELS.get(key, key), _said(key, before.get(key)), _said(key, after.get(key))]
            for key in keys if key != KEY and before.get(key) != after.get(key)]


def found(test):
    """(whether the program of this check can be started from here now, where it is or why not)."""
    try:
        return True, str(check_runner.resolve(list(test))[0])
    except check_runner.NotStarted as stop:
        return False, check_runner.describe(stop.record())
    except (OSError, ValueError, TypeError, IndexError):
        return False, "검사 실행 파일을 확인하지 못했습니다."


def held(root, plan):
    """While a task waits at READY, a change may not lessen what checks it.

    Such a task was given leave to go on under the settings it saw, and one that waits after a failed
    check must still meet the check that failed. The repository, the CI adapter and the required
    checks therefore stay, but for checks that are added. The check command may be corrected only
    when the old one never started: no waiting task has a result of a check from it, and either its
    program cannot be found now or every waiting task's record says why it was not started. That the
    program is gone now does not undo a check that once ran. That the old one did not start says nothing of how strict the new
    one is. A person reads that on the form."""
    if not plan["tasks"]:
        return
    before, after = plan["before"], plan["after"]
    why = "허가를 받고 기다리는 작업이 있습니다(" + ", ".join(row["task"] for row in plan["tasks"]) + "). "
    later = " 그 작업들을 끝내거나 검사를 실행한 뒤에 요청하세요."
    require(after.get("repo") == before.get("repo") and after.get("adapter") == before.get("adapter"),
            why + "저장소와 CI 어댑터는 바꿀 수 없습니다." + later)
    require(set(before.get("required") or []) <= set(after.get("required") or []),
            why + "필수 CI는 더할 수만 있습니다." + later)
    if after.get("test") == before.get("test"):
        return
    only = "검사 명령은 기존 명령이 시작되지 못한 경우에만 고칠 수 있습니다."
    past = {row["task"]: _history(root / row["task"]) for row in plan["tasks"]}
    # A result that this command once gave a waiting task stands, wherever its program is now.
    ran = [task for task, rows in past.items()
           if any("local" in r and (r.get("profile") or {}).get("test") == before.get("test") for r in rows)]
    require(not ran, why + only + " 이 명령으로 이미 검사 결과를 받은 작업이 있습니다(" + ", ".join(ran) + ")." + later)
    if found(before.get("test") or [])[0]:
        require(all("launch" in rows[-1] for rows in past.values()), why + only + later)


def _move(source, target):
    """Give the file its final name only when that name is free. Neither way replaces an existing file."""
    if LINKS:
        os.link(source, target)
        os.unlink(source)
    else:
        os.rename(source, target)


def publish(path, data):
    """Write a record that is whole or absent. The name appears only after every byte is on disk.

    A stop while writing leaves a .tmp file that nothing reads, not an empty or cut record under the name."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(secrets.token_hex(10) + ".tmp")
    try:
        with temp.open("x", encoding="utf-8") as out:
            out.write(encoded(data) + "\n")
            out.flush()
            os.fsync(out.fileno())
        _move(temp, path)
    except FileExistsError:
        raise ValueError("이미 있는 기록입니다. 덮어쓰지 않습니다: " + path.name) from None
    finally:
        with contextlib.suppress(OSError):
            temp.unlink()


def _swap(path, data):
    """Replace the settings file. This is the one file of a change whose purpose is to be replaced."""
    temp = path.with_name(secrets.token_hex(10) + ".tmp")
    try:
        with temp.open("x", encoding="utf-8") as out:
            out.write(encoded(data) + "\n")
            out.flush()
            os.fsync(out.fileno())
        for left in reversed(range(5)):  # On Windows another program that has the file open refuses this.
            try:
                os.replace(temp, path)
                break
            except PermissionError:
                if not left:
                    raise  # Nothing was replaced. The change stays at its intent.
                time.sleep(0.1)
    finally:
        with contextlib.suppress(OSError):
            temp.unlink()


def _load(path):
    try:
        data = parse(path.read_bytes())
    except (OSError, ValueError):
        data = None
    require(isinstance(data, dict), UNCLEAR + path.name)
    return data


def _history(folder):
    """A task's records in order. A gap, a stray name or a record that cannot be read is refused."""
    files = sorted(folder.glob("[0-9]*.json"))
    require(files and all(p.name == f"{i:05d}.json" for i, p in enumerate(files, 1)),
            f"{folder.name} 작업의 기록이 없거나 번호가 이어지지 않습니다.")
    return [_load(p) for p in files]


def _mark(record):
    return digest(encoded(record))


def _carried(last, intent):
    """The record a waiting task gets: the one before it with the new settings. Its time is the intent's,
    so the same record is built again on every resume. Why an earlier check did not start belonged to
    the old command and stays in the earlier record only."""
    moved = {k: v for k, v in last.items() if k != "launch"}
    moved.update({"profile": intent["after"], "at": intent["at"], MOVED: intent["attempt"]})
    return moved


def _file(root, revision, attempt, kind=""):
    return root / FOLDER / f"{revision:05d}-{attempt}{kind}.json"


def _book(root):
    """Every attempt in the change records with the kinds of record it has: '' (intent), '.done', '.void'.

    An attempt always keeps its intent. It ends with one of the other two, never both. A name that is
    none of these is not guessed at."""
    book, folder = {}, root / FOLDER
    if not folder.is_dir():
        return book
    for name in sorted(p.name for p in folder.iterdir()):
        if name.endswith(".tmp"):
            continue  # Left by a write that stopped. It never had a record's name.
        found = NAME.fullmatch(name)
        require(found, UNCLEAR + name)
        book.setdefault((int(found[1]), found[2]), set()).add(found[3] or "")
    for (revision, attempt), kinds in book.items():
        require("" in kinds and len(kinds) <= 2, UNCLEAR + f"{revision:05d}-{attempt}")
    attempts = [attempt for _, attempt in book]  # An id names one attempt, whatever its revision.
    require(len(set(attempts)) == len(attempts), UNCLEAR + "같은 시도 ID가 둘 이상의 회차에 있습니다.")
    return book


def _intent(root, revision, attempt):
    """The intent of this attempt as it is on disk, checked in every field that is later relied on."""
    path = _file(root, revision, attempt)
    intent = _load(path)
    try:
        sound = (
            intent["attempt"] == attempt and type(intent["revision"]) is int and intent["revision"] == revision
            and isinstance(intent["before"], dict) and isinstance(intent["after"], dict)
            and number(intent["after"]) == revision == number(intent["before"]) + 1
            and intent["before_hash"] == _mark(intent["before"]) and intent["after_hash"] == _mark(intent["after"])
            and isinstance(intent["at"], str) and isinstance(intent["tasks"], list)
            and all(isinstance(t, dict) and isinstance(t["task"], str) and TASK.fullmatch(t["task"])
                    and type(t["last"]) is int and t["last"] >= 1
                    and type(t["next"]) is int and t["next"] == t["last"] + 1
                    and isinstance(t["last_hash"], str) and isinstance(t["next_hash"], str)
                    for t in intent["tasks"])
            and len({t["task"] for t in intent["tasks"]}) == len(intent["tasks"]))
    except (KeyError, TypeError, ValueError):
        sound = False
    require(sound, UNCLEAR + path.name)
    return intent


def _kept(root, row):
    """A completed change left this task exactly the record it set.

    Only those two records are read. What the task wrote afterwards is its own, a record that was cut
    while it was written included: the paths that work on the task judge that, not every request."""
    try:
        return all(_mark(_load(root / row["task"] / f"{row[at]:05d}.json")) == row[at + "_hash"]
                   for at in ("last", "next"))
    except ValueError:
        return False


def _read(root):
    """(how many changes were completed, the intent of the one that is unfinished or None).

    Every record of every attempt is checked against the others and against the files they speak of:
    completed changes number 1, 2, 3 without a gap, each starts from the settings the one before it
    left, each completion agrees with its intent and with the two task records it speaks of, the
    settings file is the one the last of them wrote, and every attempt, one that was set aside
    included, started from the settings its revision started from. Anything else is not a state this
    procedure can have left, and is refused as it is."""
    book = _book(root)
    if not book:
        # Settings with a revision and no record of a change: the records are gone. A lane's copy is
        # not that: it carries the revision of the settings it was copied from. Whether the file can
        # be read at all is judged by the paths that use it.
        try:
            current = parse((root / "project.json").read_bytes())
        except (OSError, ValueError):
            current = None
        require(not isinstance(current, dict) or "test_env" in current or KEY not in current,
                UNCLEAR + "설정에 회차가 있는데 변경 기록이 없습니다.")
        return 0, None
    intents = {key: _intent(root, *key) for key in book}
    done = sorted(key for key, kinds in book.items() if ".done" in kinds)
    require([revision for revision, _ in done] == list(range(1, len(done) + 1)),
            UNCLEAR + "완료한 변경의 회차가 이어지지 않습니다.")
    last, started = None, {}  # started: the settings each revision started from, by their mark.
    for key in done:
        intent, path = intents[key], _file(root, *key, ".done")
        record = _load(path)
        require((last is None or intent["before_hash"] == last["after_hash"])
                and record.get("attempt") == key[1] and type(record.get("revision")) is int
                and record["revision"] == key[0] and record.get("after_hash") == intent["after_hash"]
                and record.get("tasks") == [t["task"] for t in intent["tasks"]]
                and all(_kept(root, row) for row in intent["tasks"]), UNCLEAR + path.name)
        started[key[0]], last = intent["before_hash"], intent
    unfinished = sorted(key for key, kinds in book.items() if kinds == {""})
    require(len(unfinished) <= 1, UNCLEAR + "끝나지 않은 변경이 둘 이상입니다.")
    if unfinished:
        found = intents[unfinished[0]]
        require(found["revision"] == len(done) + 1
                and (last is None or found["before_hash"] == last["after_hash"]),
                UNCLEAR + _file(root, *unfinished[0]).name)
        started[len(done) + 1] = found["before_hash"]
    else:
        found, current = None, _load(root / "project.json")
        require(number(current) == len(done) and (last is None or _mark(current) == last["after_hash"]),
                UNCLEAR + "설정 파일이 완료한 변경의 기록과 맞지 않습니다.")
        started[len(done) + 1] = _mark(current)
    for key, kinds in book.items():
        require(started.get(key[0]) == intents[key]["before_hash"], UNCLEAR + _file(root, *key).name)
        if ".void" in kinds:
            path = _file(root, *key, ".void")
            record = _load(path)
            require(record.get("attempt") == key[1] and type(record.get("revision")) is int
                    and record["revision"] == key[0]
                    and record.get("before_hash") == intents[key]["before_hash"], UNCLEAR + path.name)
    return len(done), found


def pending(root):
    """The change that was begun and neither completed nor set aside, or None."""
    return _read(root)[1]


def guard(root):
    """Refuse while a change is unfinished or its records disagree. Every entry that is not a query asks
    this inside the lock."""
    require(pending(root) is None, UNFINISHED)


def draft(root, values):
    """What a change to these values would do now: the settings before and after, every task that
    waits at READY with the record it stands on, and every other task with its state. The caller shows
    this, then passes it to begin()."""
    config = root / "project.json"
    require(config.is_file(), "등록된 설정이 없습니다. 먼저 저장소를 등록하세요.")
    before = _load(config)
    require("test_env" not in before, "병렬 작업 사본의 설정은 원래 저장소에서 바꿉니다.")
    completed, unfinished = _read(root)
    require(unfinished is None, UNFINISHED)
    require(not (root / "batches" / "active.json").exists(),
            "진행 중인 병렬 배정이 있습니다. 배정을 끝낸 뒤 설정을 바꾸세요.")
    require(not (root / "features" / "active.json").exists(),
            "진행 중인 Feature가 있습니다. Feature를 끝내거나 중단한 뒤 설정을 바꾸세요.")
    try:  # Only values that a JSON file gives back unchanged: what is compared later is what was stored.
        plain = isinstance(values, dict) and parse(encoded(values).encode("utf-8")) == values
    except (TypeError, ValueError):
        plain = False
    require(plain and KEY not in values and "test_env" not in values, "바꿀 설정 값을 확인하세요.")
    current = number(before)
    require(current == completed, UNCLEAR + "설정의 회차와 변경 기록이 맞지 않습니다.")
    require(current < LIMIT, "설정을 더 바꿀 수 없습니다. 회차의 한도에 이르렀습니다.")
    require({k: v for k, v in before.items() if k != KEY} != values, "바뀌는 값이 없습니다.")
    tasks, others = [], []
    for folder in sorted(root.iterdir()):
        if not (TASK.fullmatch(folder.name) and folder.is_dir()):
            continue
        history = _history(folder)
        phase = history[-1].get("phase")
        require(phase not in WAITING, f"{folder.name} 작업이 {phase} 상태입니다. 실행 여부를 알 수 없어 "
                                       "설정을 바꾸지 않습니다.")
        row = dict(task=folder.name, last=len(history), last_hash=_mark(history[-1]))
        if phase == "READY":
            held = history[-1].get("profile")  # Compared by content: True is not the revision 1.
            require(isinstance(held, dict) and _mark(held) == _mark(before),
                    f"{folder.name} 작업의 설정이 현재 설정과 다릅니다. 기록을 확인하세요.")
            require(len(history) < LIMIT, f"{folder.name} 작업에 기록을 더 쓸 수 없습니다. 기록 번호의 한도에 "
                                          "이르렀습니다. 설정을 바꾸지 않습니다.")
            tasks.append(row)
        else:
            others.append(dict(row, phase=phase))
    return dict(before=before, after=dict(values, **{KEY: current + 1}), tasks=tasks, others=others)


def begin(root, plan, *, channel, request=None, shown=None):
    """Write the intent of an approved plan and apply it. Refused when anything the plan was drawn from
    has changed, a task that is not moved included.

    The intent keeps both settings whole, what the person was shown, and for each task the record it
    stands on and the exact record it will get, so a later resume compares whole records, not a field.
    When this stops part way the intent stays on disk: resume() or void() goes on from there."""
    stale = "승인을 기다리는 동안 설정이나 작업 상태가 바뀌었습니다. 저장하지 않았습니다."
    try:  # Compared as they would be stored, so a value that only compares equal is a difference.
        fresh = draft(root, {k: v for k, v in plan["after"].items() if k != KEY})
        same = encoded(fresh) == encoded(plan)
    except (AttributeError, KeyError, TypeError):
        same = False
    require(same, stale)
    plan = fresh  # What is written comes from the files as they are, not from what was handed in.
    used = {found for _, found in _book(root)}
    attempt = secrets.token_hex(6)
    while attempt in used:
        attempt = secrets.token_hex(6)
    intent = dict(attempt=attempt, revision=plan["after"][KEY],
                  at=datetime.now(timezone.utc).isoformat(), channel=channel, request=request, shown=shown,
                  before=plan["before"], after=plan["after"], before_hash=_mark(plan["before"]),
                  after_hash=_mark(plan["after"]), others=plan["others"])
    intent["tasks"] = [dict(t, next=t["last"] + 1,
                            next_hash=_mark(_carried(_history(root / t["task"])[-1], intent)))
                       for t in plan["tasks"]]
    publish(_file(root, intent["revision"], intent["attempt"]), intent)
    return _apply(root, intent)


def _task(root, intent, row):
    """'old': still on the record the plan saw, and the record it is to get is the one the intent set.
    'moved': has exactly that record. Else 'conflict'.

    The record to write is built and compared here, before any is written: an intent that no longer
    yields the records it promised stops the change with nothing added."""
    try:
        history = _history(root / row["task"])
    except ValueError:
        return "conflict"
    if len(history) == row["last"] and _mark(history[-1]) == row["last_hash"]:
        return "old" if _mark(_carried(history[-1], intent)) == row["next_hash"] else "conflict"
    if (len(history) == row["next"] and _mark(history[-2]) == row["last_hash"]
            and _mark(history[-1]) == row["next_hash"]):
        return "moved"
    return "conflict"


def stage(root, intent):
    """How far an unfinished change got, and each task's state. Read from the files as they are now.

    'intent': nothing applied yet. 'replaced': the settings are the new ones and the rest is to do.
    'conflict': a combination the order cannot produce. The settings file is told apart by its whole
    content and its revision must be a real number, so a value that only compares equal is not taken."""
    try:
        current = _load(root / "project.json")
        number(current)
        mark = _mark(current)
    except ValueError:
        mark = None
    rows = [dict(task=t["task"], state=_task(root, intent, t)) for t in intent["tasks"]]
    states = {r["state"] for r in rows}
    if "conflict" in states or mark not in (intent["before_hash"], intent["after_hash"]):
        where = "conflict"
    elif mark == intent["before_hash"]:
        where = "intent" if states <= {"old"} else "conflict"
    else:
        where = "replaced"
    return where, rows


def _told(intent, where, moved, waiting=()):
    return dict(attempt=intent["attempt"], revision=intent["revision"], stage=where, moved=list(moved),
                waiting=list(waiting))


def _stuck(intent, rows):
    named = [r["task"] for r in rows if r["state"] == "conflict"]
    return (UNCLEAR + f"변경 {intent['attempt']} (회차 {intent['revision']}). "
            + ("기록이 예정과 다른 작업: " + ", ".join(named) if named
               else "설정 파일이 이전 값도 새 값도 아닙니다."))


def _apply(root, intent):
    """Do what is left of the change, from the first step that is not done."""
    where, rows = stage(root, intent)
    require(where != "conflict", _stuck(intent, rows))
    if where == "intent":
        _swap(root / "project.json", intent["after"])
    for row in intent["tasks"]:
        if _task(root, intent, row) == "old":
            publish(root / row["task"] / f"{row['next']:05d}.json",
                    _carried(_history(root / row["task"])[-1], intent))
    where, rows = stage(root, intent)
    require(where == "replaced" and all(r["state"] == "moved" for r in rows), _stuck(intent, rows))
    publish(_file(root, intent["revision"], intent["attempt"], ".done"),
            dict(attempt=intent["attempt"], revision=intent["revision"], after_hash=intent["after_hash"],
                 at=datetime.now(timezone.utc).isoformat(), tasks=[r["task"] for r in rows]))
    return _told(intent, "done", [r["task"] for r in rows])


def _named(root, attempt):
    """The kinds of record this attempt has on disk, with its revision. None when it is not there."""
    for (revision, found), kinds in _book(root).items():
        if found == attempt:
            return revision, kinds
    return None


def report(root):
    """The unfinished change as a person needs it to decide: how far it got and which task is where."""
    intent = pending(root)
    if intent is None:
        return None
    where, rows = stage(root, intent)
    told = dict(_told(intent, where, [r["task"] for r in rows if r["state"] == "moved"],
                      [r["task"] for r in rows if r["state"] == "old"]),
                conflict=[r["task"] for r in rows if r["state"] == "conflict"])
    if where == "conflict":  # Also when no task is named: the settings file itself is neither value.
        told["reason"] = _stuck(intent, rows)
    return told


def settled(root, attempt, action):
    """Answer a request about a change that is not the one waiting to be finished. Nothing is written.

    The result of one already complete for 'resume', and of one already set aside for 'void'. Any
    other is refused, and so is one whose records cannot be told apart."""
    intent = pending(root)
    if intent is not None and intent["attempt"] == attempt:
        where, rows = stage(root, intent)
        require(where != "conflict", _stuck(intent, rows))
        require(False, "변경의 상태가 확인하는 사이에 달라졌습니다. 다시 요청하세요.")
    known = _named(root, attempt)
    if action == "resume":
        require(known and ".done" in known[1], "이어서 적용할 변경이 아닙니다. 무효가 됐거나 없는 변경입니다.")
        finished = _intent(root, known[0], attempt)
        return _told(finished, "done", [t["task"] for t in finished["tasks"]])
    require(known and ".void" in known[1], "무효로 할 변경이 아닙니다. 끝났거나 없는 변경입니다.")
    return dict(attempt=attempt, revision=known[0], stage="void")


def resume(root, attempt):
    """Go on with the change of this id after a stop. The intent is read from disk, so one that was set
    aside or replaced by another cannot be applied from a copy somebody still holds.

    A change that applied nothing is not resumed: it is set aside and asked for again. One that is
    already complete is answered with its result and nothing is written."""
    intent = pending(root)
    if intent is None or intent["attempt"] != attempt:
        known = _named(root, attempt)
        require(known and ".done" in known[1], "이어서 적용할 변경이 아닙니다. 무효가 됐거나 없는 변경입니다.")
        finished = _intent(root, known[0], attempt)
        return _told(finished, "done", [t["task"] for t in finished["tasks"]])
    where, rows = stage(root, intent)
    require(where != "intent", NOTHING)
    return _apply(root, intent)


def void(root, attempt):
    """Set aside the change of this id when it applied nothing. Its intent is kept and a record beside
    it says that it was set aside. Asking again for one already set aside does nothing."""
    known = _named(root, attempt)
    if known and ".void" in known[1]:
        pending(root)  # The records are still checked as a whole.
        return
    intent = pending(root)
    require(intent is not None and intent["attempt"] == attempt, "무효로 할 변경이 아닙니다. 끝났거나 없는 변경입니다.")
    where, rows = stage(root, intent)
    require(where != "replaced", "이미 적용되기 시작한 변경은 무효로 할 수 없습니다. 이어서 적용하세요.")
    require(where == "intent", _stuck(intent, rows))
    publish(_file(root, intent["revision"], attempt, ".void"),
            dict(attempt=attempt, revision=intent["revision"], before_hash=intent["before_hash"],
                 at=datetime.now(timezone.utc).isoformat()))
