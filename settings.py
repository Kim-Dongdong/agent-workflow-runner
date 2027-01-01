"""A change of the registered settings, written so that a stop at any point can be told apart and finished.

The order is fixed: an intent record, the settings file, one record for each task that waits at READY,
a completion record. Each of them is whole or absent, and none is written twice. What was done is read
back from those files, never from where the code stopped.

Nothing here asks a person or takes the lock. The caller holds the lock of the working copy, shows the
plan, and calls begin() only after the approval.
"""
import contextlib
import os
import re
import secrets
from datetime import datetime, timezone

from assessment import digest, encoded, parse

FOLDER = "changes"
KEY = "revision"  # Absent means 0. It is written by the first change, never before: old records lack it.
MOVED = "settings_change"
TASK = re.compile(r"[A-Z][A-Z0-9]{1,15}-[0-9]{1,6}")
INTENT = re.compile(r"([0-9]{5})-([0-9a-f]{12})\.json")
UNFINISHED = ("설정 변경이 끝나지 않았습니다. 그 변경을 이어서 적용하거나 무효로 한 뒤에 요청하세요. "
              "그때까지 조회만 할 수 있습니다.")
UNCLEAR = "설정 변경 기록을 판별할 수 없습니다. 자동으로 고르지 않습니다. 기록을 지우거나 고치지 말고 확인하세요: "
WAITING = ("TESTING", "REVIEWING")


def require(ok, why):
    if not ok:
        raise ValueError(why)


def number(profile):
    """The revision of these settings. True is not 1 here, and a negative or missing-type value is refused."""
    value = profile.get(KEY, 0)
    require(type(value) is int and value >= 0, "설정 회차가 올바르지 않습니다.")
    return value


def _move(source, target):
    """Give the file its final name only when that name is free. Neither call replaces an existing file."""
    if os.name == "nt":
        os.rename(source, target)
    else:
        os.link(source, target)
        os.unlink(source)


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
        os.replace(temp, path)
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


def _names(root):
    folder = root / FOLDER
    return {p.name for p in folder.iterdir()} if folder.is_dir() else set()


def _sound(intent, name):
    found = INTENT.fullmatch(name)
    try:
        return bool(
            found and intent["attempt"] == found[2] and intent["revision"] == int(found[1])
            and isinstance(intent["before"], dict) and isinstance(intent["after"], dict)
            and number(intent["after"]) == intent["revision"] == number(intent["before"]) + 1
            and intent["before_hash"] == _mark(intent["before"]) and intent["after_hash"] == _mark(intent["after"])
            and isinstance(intent["at"], str) and isinstance(intent["tasks"], list)
            and all(isinstance(t, dict) and TASK.fullmatch(t["task"]) and type(t["last"]) is int
                    and t["last"] >= 1 and t["next"] == t["last"] + 1
                    and isinstance(t["last_hash"], str) and isinstance(t["next_hash"], str)
                    for t in intent["tasks"])
            and len({t["task"] for t in intent["tasks"]}) == len(intent["tasks"]))
    except (KeyError, TypeError, ValueError):
        return False


def pending(root):
    """The change that was begun and neither completed nor set aside, or None. More than one is refused."""
    names = _names(root)
    unfinished = sorted(n for n in names if INTENT.fullmatch(n) and n[:-5] + ".done.json" not in names)
    require(len(unfinished) <= 1, UNCLEAR + "끝나지 않은 변경이 둘 이상입니다.")
    if not unfinished:
        return None
    intent = _load(root / FOLDER / unfinished[0])
    require(_sound(intent, unfinished[0]), UNCLEAR + unfinished[0])
    return intent


def guard(root):
    """Refuse while a change is unfinished. Every entry that is not a query asks this inside the lock."""
    require(pending(root) is None, UNFINISHED)


def _applied(root):
    """The highest revision that a completed change reached, read from the change records alone."""
    names, top = _names(root), 0
    for name in sorted(n for n in names if n.endswith(".done.json")):
        done, stem = _load(root / FOLDER / name), name[:-len(".done.json")]
        require(stem + ".json" in names, UNCLEAR + name)
        intent = _load(root / FOLDER / (stem + ".json"))
        require(_sound(intent, stem + ".json") and done.get("attempt") == intent["attempt"]
                and done.get("revision") == intent["revision"] and done.get("after_hash") == intent["after_hash"],
                UNCLEAR + name)
        top = max(top, intent["revision"])
    return top


def draft(root, values):
    """What a change to these values would do now: the settings before and after, and every task that
    waits at READY with the record it stands on. The caller shows this, then passes it to begin()."""
    config = root / "project.json"
    require(config.is_file(), "등록된 설정이 없습니다. 먼저 저장소를 등록하세요.")
    before = _load(config)
    require("test_env" not in before, "병렬 작업 사본의 설정은 원래 저장소에서 바꿉니다.")
    guard(root)
    require(not (root / "batches" / "active.json").exists(),
            "진행 중인 병렬 배정이 있습니다. 배정을 끝낸 뒤 설정을 바꾸세요.")
    require(not (root / "features" / "active.json").exists(),
            "진행 중인 Feature가 있습니다. Feature를 끝내거나 중단한 뒤 설정을 바꾸세요.")
    require(isinstance(values, dict) and KEY not in values and "test_env" not in values,
            "바꿀 설정 값을 확인하세요.")
    current = number(before)
    require(_applied(root) == current, UNCLEAR + "설정의 회차와 변경 기록이 맞지 않습니다.")
    require({k: v for k, v in before.items() if k != KEY} != values, "바뀌는 값이 없습니다.")
    tasks = []
    for folder in sorted(root.iterdir()):
        if not (TASK.fullmatch(folder.name) and folder.is_dir()):
            continue
        history = _history(folder)
        phase = history[-1].get("phase")
        require(phase not in WAITING, f"{folder.name} 작업이 {phase} 상태입니다. 실행 여부를 알 수 없어 "
                                       "설정을 바꾸지 않습니다.")
        if phase == "READY":
            require(history[-1].get("profile") == before,
                    f"{folder.name} 작업의 설정이 현재 설정과 다릅니다. 기록을 확인하세요.")
            tasks.append(dict(task=folder.name, last=len(history), last_hash=_mark(history[-1])))
    return dict(before=before, after=dict(values, **{KEY: current + 1}), tasks=tasks)


def begin(root, plan, *, channel, request=None, shown=None):
    """Write the intent of an approved plan. Refused when anything the plan was drawn from has changed.

    The intent keeps both settings whole, what the person was shown, and for each task the record it
    stands on and the exact record it will get, so a later resume compares whole records, not a field."""
    fresh = draft(root, {k: v for k, v in plan["after"].items() if k != KEY})
    require(fresh == plan, "승인을 기다리는 동안 설정이나 작업 상태가 바뀌었습니다. 저장하지 않았습니다.")
    intent = dict(attempt=secrets.token_hex(6), revision=plan["after"][KEY],
                  at=datetime.now(timezone.utc).isoformat(), channel=channel, request=request, shown=shown,
                  before=plan["before"], after=plan["after"], before_hash=_mark(plan["before"]),
                  after_hash=_mark(plan["after"]))
    intent["tasks"] = [dict(t, next=t["last"] + 1,
                            next_hash=_mark(_carried(_history(root / t["task"])[-1], intent)))
                       for t in plan["tasks"]]
    publish(_file(root, intent), intent)
    return intent


def _file(root, intent, kind=""):
    return root / FOLDER / f"{intent['revision']:05d}-{intent['attempt']}{kind}.json"


def _task(root, intent, row):
    """'old': still on the record the plan saw. 'moved': has exactly the record the intent set. Else 'conflict'."""
    try:
        history = _history(root / row["task"])
    except ValueError:
        return "conflict"
    if len(history) == row["last"] and _mark(history[-1]) == row["last_hash"]:
        return "old"
    if (len(history) == row["next"] and _mark(history[-2]) == row["last_hash"]
            and _mark(history[-1]) == row["next_hash"]):
        return "moved"
    return "conflict"


def stage(root, intent):
    """How far the change got, and each task's state. Read from the files as they are now.

    'intent': nothing applied yet. 'replaced': the settings are the new ones and the rest is to do.
    'done': all of it, with the completion record. 'conflict': a combination the order cannot produce."""
    try:
        current = _load(root / "project.json")
    except ValueError:
        current = None
    rows = [dict(task=t["task"], state=_task(root, intent, t)) for t in intent["tasks"]]
    states = {r["state"] for r in rows}
    finished = _file(root, intent, ".done").name in _names(root)
    if "conflict" in states or current not in (intent["before"], intent["after"]):
        where = "conflict"
    elif current == intent["before"]:
        where = "intent" if states <= {"old"} and not finished else "conflict"
    elif finished:
        where = "done" if states <= {"moved"} else "conflict"
    else:
        where = "replaced"
    return where, rows


def _told(intent, where, rows):
    return dict(attempt=intent["attempt"], revision=intent["revision"], stage=where,
                moved=[r["task"] for r in rows if r["state"] == "moved"],
                waiting=[r["task"] for r in rows if r["state"] == "old"],
                conflict=[r["task"] for r in rows if r["state"] == "conflict"])


def finish(root, intent):
    """Do what is left of the change, from the first step that is not done. Doing it twice adds nothing."""
    where, rows = stage(root, intent)
    require(where != "conflict", UNCLEAR + f"변경 {intent['attempt']} (회차 {intent['revision']}). "
            + ("다른 기록이 끼어든 작업: " + ", ".join(r["task"] for r in rows if r["state"] == "conflict")
               if any(r["state"] == "conflict" for r in rows) else "설정 파일이 이전 값도 새 값도 아닙니다."))
    if where == "done":
        return _told(intent, where, rows)
    if where == "intent":
        _swap(root / "project.json", intent["after"])
    for row in intent["tasks"]:
        if _task(root, intent, row) == "old":
            publish(root / row["task"] / f"{row['next']:05d}.json",
                    _carried(_history(root / row["task"])[-1], intent))
    where, rows = stage(root, intent)
    require(where == "replaced" and all(r["state"] == "moved" for r in rows),
            UNCLEAR + f"변경 {intent['attempt']}의 적용 결과가 예정과 다릅니다.")
    publish(_file(root, intent, ".done"),
            dict(attempt=intent["attempt"], revision=intent["revision"], after_hash=intent["after_hash"],
                 at=datetime.now(timezone.utc).isoformat(), tasks=[r["task"] for r in rows]))
    return _told(intent, "done", rows)


def void(root, intent):
    """Set aside a change that applied nothing. The intent is kept under another name, never removed."""
    where, _ = stage(root, intent)
    require(where == "intent", "이미 적용되기 시작한 변경은 무효로 할 수 없습니다. 이어서 적용하세요."
            if where == "replaced" else UNCLEAR + f"변경 {intent['attempt']}")
    try:
        _move(_file(root, intent), _file(root, intent, ".void"))
    except FileExistsError:
        raise ValueError(UNCLEAR + _file(root, intent, ".void").name) from None
