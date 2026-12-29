"""Restricted UTF-8 file operations for one already authenticated, locked lane."""
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile
import unicodedata

from assessment import reject_sensitive
from awr import ALWAYS_LOCKED, contract, matches, require


LIMIT = 95_000
DENIED = "이 작업에서 허용하지 않는 경로 또는 파일입니다."
STALE = "파일이 변경됐습니다. 현재 내용을 다시 읽고 수정하세요."
SECRET = re.compile(
    r"(?:^|[._-])(?:credentials?|secrets?|passwords?|private[-_]?key|api[-_]?key|"
    r"access[-_]?token|tokens?|service[-_]?account|id_rsa|id_ed25519|keystore|"
    r"firebase-adminsdk|kubeconfig|passwd|oauth|client[-_]?secret)(?:[._-]|$)"
    r"|\.(?:pem|key|p8|p12|pfx|jks|der|crt|kdbx|keystore|sqlite3?|db|log|env)$"
    r"|^(?:auth\.json|netrc|npmrc|pip\.conf|gradle\.properties)$"
)
GENERATED = {"node_modules", "build", "target", "dist", "__pycache__", "venv", "coverage"}
DEVICE = re.compile(r"(?:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(?:\.|$)")


def _name(rel, task, directory=False):
    require(isinstance(rel, str) and 0 < len(rel) <= 1024, DENIED)
    for component in rel.split("/"):
        lower = component.casefold()
        require(re.fullmatch(r"[\w@+-][\w@.+-]*", component)
                and not component.endswith(".") and not DEVICE.match(lower)
                and lower not in GENERATED and not SECRET.search(lower), DENIED)
    if rel.casefold().startswith("docs/awr/"):
        require(not directory and rel == f"docs/awr/{task}.md", DENIED)


def _writable(state, rel):
    _, edit, locks = contract(state["criteria"])
    folded = unicodedata.normalize("NFC", rel.casefold())
    protected = [unicodedata.normalize("NFC", p.casefold()) for p in locks + list(ALWAYS_LOCKED)]
    public_test = (set(folded.split("/")[:-1]) & {"test", "tests", "__tests__", "spec", "specs"}
                   or re.search(r"(?:^|/)test_[^/]+$|(?:[._](?:test|spec)|Tests?|Spec|IT)\.\w+$", rel))
    require(matches(rel, edit) and not matches(folded, protected)
            and Path(folded).name not in {"agents.md", "claude.md"} and not public_test, DENIED)


def _plain(path, directory):
    info = path.lstat()
    require(not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT, DENIED)
    require(stat.S_ISDIR(info.st_mode) if directory else
            stat.S_ISREG(info.st_mode) and info.st_nlink == 1, DENIED)
    return info


def _locate(root, rel, directory=False, mkdir=False):
    """Inspect each existing component before following it. No side effects on reads."""
    _plain(root, True)
    current = root
    parts = rel.split("/") if rel else []
    for index, name in enumerate(parts):
        current = current / name
        is_dir = directory or index < len(parts) - 1
        try:
            _plain(current, is_dir)
        except FileNotFoundError:
            if mkdir and is_dir:
                current.mkdir()
                _plain(current, True)
            else:
                return None
        require(current.resolve(strict=True) == current, DENIED)
    return current


def _listing(folder, prefix, task):
    with os.scandir(folder) as entries:
        names = sorted(e.name for e in entries)
    for name in names:
        rel = prefix + name
        try:
            directory = stat.S_ISDIR((folder / name).lstat().st_mode)
            _name(rel, task, directory)
            _plain(folder / name, directory)
        except (OSError, ValueError):
            continue
        if directory:
            yield from _listing(folder / name, rel + "/", task)
        else:
            yield rel


def _load(path):
    if path is None:
        return None, "NEW"
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as source:
        info = os.fstat(source.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, DENIED)
        data = source.read(LIMIT + 1)
    require(len(data) <= LIMIT, "파일이 95,000바이트를 초과합니다.")
    text = data.decode("utf-8")
    reject_sensitive(text)
    return text, hashlib.sha256(data).hexdigest()


def _store(root, rel, expected, text, before):
    if before is not None:
        if before.startswith("\ufeff") and not text.startswith("\ufeff"):
            text = "\ufeff" + text
        if "\r\n" in before and "\n" not in before.replace("\r\n", ""):
            text = text.replace("\r\n", "\n").replace("\n", "\r\n")
    reject_sensitive(text)
    data = text.encode("utf-8")
    target = root / rel
    _locate(root, rel, mkdir=True)
    # Install the complete file in one step. NEW never overwrites an existing path.
    fd, temporary = tempfile.mkstemp(dir=str(target.parent), prefix=".awr-write-")
    try:
        with os.fdopen(fd, "wb") as destination:
            destination.write(data)
            destination.flush()
            os.fsync(destination.fileno())
        current = _locate(root, rel)
        require(_load(current)[1] == expected, STALE)
        if expected == "NEW":
            if os.name == "nt":
                os.rename(temporary, target)
            else:
                os.link(temporary, target)
        else:
            os.chmod(temporary, stat.S_IMODE(_plain(current, False).st_mode))
            os.replace(temporary, target)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
    return {"path": rel, "sha256": hashlib.sha256(data).hexdigest()}


def access(root: Path, state: dict, op: str, args: dict) -> dict:
    """Caller verifies lane binding and holds the lease lock during this call."""
    fields = {"list": {"prefix"}, "read": {"path"}, "write": {"path", "expected", "text"}}
    require(op in fields and isinstance(args, dict) and set(args) == fields[op]
            and all(isinstance(v, str) for v in args.values()), "파일 요청 형식이 잘못됐습니다.")
    try:
        _plain(root, True)
        root = root.resolve(strict=True)
        task = state["task"]
        if op == "list":
            prefix = args["prefix"]
            if prefix:
                prefix = prefix[:-1] if prefix.endswith("/") else prefix
                _name(prefix, task, True)
            folder = _locate(root, prefix, directory=True)
            require(folder is not None, DENIED)
            files = []
            for name in _listing(folder, prefix + "/" if prefix else "", task):
                if len(files) == 200:
                    return {"files": files, "truncated": True}
                files.append(name)
            return {"files": files, "truncated": False}

        rel = args["path"]
        _name(rel, task)
        path = _locate(root, rel)
        if op == "write" or path is None:
            _writable(state, rel)
        before, current = _load(path)
        if op == "read":
            if path is None:
                return {"path": rel, "sha256": "NEW", "missing": True}
            return {"path": rel, "sha256": current, "text": before, "missing": False}
        require(current == args["expected"], STALE)
        return _store(root, rel, current, args["text"], before)
    except (OSError, UnicodeError, RuntimeError):
        raise ValueError("안전한 UTF-8 일반 파일로 처리할 수 없습니다.") from None
