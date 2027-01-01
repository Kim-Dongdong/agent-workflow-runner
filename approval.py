"""Approval form text and the append-only approval audit log.

The log holds what the MCP client answered and what the server decided.
It cannot prove that a person saw the form or answered it.
"""
import json
import os
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

TARGET = ("tasks", "kind", "pr", "ac", "files", "repo")  # Identifiers only. Never text, keys or evidence.
COLUMNS = 78  # A client may show only the first lines of a form. Each must fit one terminal row.
MORE = " …(이하 상세)"


def _width(text):
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def clip(text, limit=COLUMNS, more=MORE):
    """One line no wider than limit. A cut is always marked, never silent."""
    text = " ".join(str(text).split())
    if _width(text) <= limit:
        return text
    while _width(text) + _width(more) > limit:
        text = text[:-1]
    return text.rstrip() + more


def tail(path, limit=40):
    """A long path keeps its end, where the file name is."""
    path = str(path)
    while _width(path) > limit:
        path = "…" + path[2:]
    return path


def listing(items, limit=3, sep=", "):
    items = [str(i) for i in items]
    extra = len(items) - limit
    return sep.join(items[:limit]) + (f" 외 {extra}건" if extra > 0 else "")


def names(tasks):
    return listing(tasks, 3, " + ")


class Form(str):
    """Form text. The transport writes the request ID at request_id_at, never by searching the text."""
    request_id_at = None


def form(kind, subject, what, impact, rows, *, files, sends="없음", adopts="없음", detail=""):
    """Three lines say what runs, on what, and with what effect. Everything else follows them."""
    head = "\n".join(clip(line) for line in
                     ("[AWR 승인] " + kind + (f" · {subject}" if subject else ""), what, impact))
    rows = [("요청 ID", ""), *rows, ("파일 변경", files), ("외부 전송", sends), ("채택 기록", adopts)]
    pad = max(_width(label) for label, _ in rows) + 2
    table = [label + " " * (pad - _width(label)) + " ".join(str(value).split()) for label, value in rows]
    text = Form("\n".join([head, "", "── 상세 ──", *table]) + ("\n\n" + detail if detail else ""))
    text.request_id_at = len(head) + len("\n\n── 상세 ──\n") + len(table[0])
    return text


def record(folder, tool, args, event):
    """Append one line to <folder>/audit/approvals.jsonl, or raise so that the caller stops."""
    try:
        row = dict(event=event["event"], request_id=event["request_id"])
        now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        if event["event"] == "request":
            try:
                batch = json.loads((folder / "batches" / "active.json").read_text(encoding="utf-8"))["id"]
            except (OSError, ValueError, KeyError, TypeError):
                batch = None  # No active assignment, or one that the tool itself will refuse.
            operation = tool[4:] if tool.startswith("awr_") else tool
            if operation == "commit":
                operation += "_" + str(args.get("kind"))
            row.update(requested_at=now, tool=tool, operation=operation, task_id=args.get("task"),
                       batch_id=batch, target={k: args[k] for k in TARGET if k in args},
                       workdir=str(Path.cwd()), message_hash=event["message_hash"])
        else:
            row.update(responded_at=now, duration_ms=event["duration_ms"], action=event["action"],
                       confirmed=event["confirmed"], approved=event["approved"], reason=event["reason"])
        if event.get("channel"):  # Only a request that did not come through the conversation says so.
            row["channel"] = event["channel"]
        _append(folder, "approvals.jsonl", row)
    except Exception:
        raise ValueError("승인 감사 기록을 저장하지 못해 이번 요청을 중단했습니다. "
                         "Git 관리 폴더의 awr-claude/audit 쓰기 권한과 남은 공간을 확인하세요.") from None


def fault(folder, tool, exc, kit):
    """Append where an error nobody expected came from to <folder>/audit/errors.jsonl.

    The tool, the time, the kind of error and the places in AWR's own code it passed through: file
    name, line and function. Never the arguments, the message of the error or any line of source:
    those may hold what a person typed or what a file says."""
    frames, step = [], exc.__traceback__
    while step is not None:
        code = step.tb_frame.f_code
        try:
            ours = Path(code.co_filename).resolve().parent == kit
        except (OSError, ValueError):  # Not a file at all, such as code given as text.
            ours = False
        if ours:
            frames.append(dict(file=Path(code.co_filename).name, line=step.tb_lineno, function=code.co_name))
        step = step.tb_next
    _append(folder, "errors.jsonl", dict(at=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                                          tool=tool, error=type(exc).__name__, where=frames[-12:]))


def faults(folder, limit=3):
    """How many errors the record holds and the last few, newest last. Lines that cannot be read, or
    that are not a record of this shape, are counted apart. A line the last error could not write is
    not here at all: the newest row is the newest that was written."""
    try:
        lines = (folder / "audit" / "errors.jsonl").read_bytes().splitlines()
    except OSError:
        return dict(count=0, unread=0, last=[])
    rows, unread = [], 0
    for line in lines:
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            row = None
        if not isinstance(row, dict):
            unread += 1
            continue
        where = row.get("where")
        rows.append(dict({k: row.get(k) for k in ("at", "tool", "error")},
                         where=[f for f in where if isinstance(f, dict)] if isinstance(where, list) else []))
    return dict(count=len(rows), unread=unread, last=rows[-limit:])


def _append(folder, name, row):
    row["pid"] = os.getpid()
    line = json.dumps(row, ensure_ascii=False).encode("utf-8") + b"\n"
    audit = folder / "audit"
    audit.mkdir(parents=True, exist_ok=True)
    with (audit / name).open("a+b") as f:
        if f.seek(0, os.SEEK_END):
            f.seek(-1, os.SEEK_END)
            if f.read(1) != b"\n":  # A line cut short by an earlier crash stays on its own.
                line = b"\n" + line
        f.write(line)
        f.flush()
        os.fsync(f.fileno())


def automate(folder, event, **facts):
    """Append what ran under an approved plan to <folder>/audit/automation.jsonl, or raise.

    These lines are not approvals. No person answered a form for them, so they never go
    into approvals.jsonl. Mostly identifiers, hashes and file names. An automatic commit also
    stores its commit message, the requested message and whether they met the commit rule.
    The rule itself stays in the plan record."""
    try:
        _append(folder, "automation.jsonl", dict(
            event=event, at=datetime.now(timezone.utc).isoformat(timespec="milliseconds"), **facts))
    except Exception:
        raise ValueError("자동 실행 기록을 저장하지 못해 이번 요청을 중단했습니다. "
                         "Git 관리 폴더의 awr-claude/audit 쓰기 권한과 남은 공간을 확인하세요.") from None


def rows(folder, name):
    """Stored lines of one audit file. A line cut short by a crash is skipped."""
    try:
        text = (folder / "audit" / name).read_text(encoding="utf-8")
    except OSError:
        return []
    found = []
    for line in text.splitlines():
        try:
            found.append(json.loads(line))
        except ValueError:
            continue
    return [row for row in found if isinstance(row, dict)]


def approved(folder, request_id, tool):
    """True when the log holds this request for this tool and the server's approved outcome for it."""
    log = [r for r in rows(folder, "approvals.jsonl") if r.get("request_id") == request_id]
    return (any(r.get("event") == "request" and r.get("tool") == tool for r in log)
            and any(r.get("event") == "response" and r.get("approved") is True for r in log))
