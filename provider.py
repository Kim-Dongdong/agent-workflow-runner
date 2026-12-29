"""Use GitHub by default, or a developer-reviewed, external CI reader."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import ci_gate


def adapter_spec(path):
    """Pin a trusted file outside the working tree. The adapter is not sandboxed."""
    try:
        source = Path(path).expanduser().absolute()
        script = source.resolve(strict=True)
        if (script.suffix != ".py" or not script.is_file()
                or any(p.is_symlink() for p in (source, *source.parents))
                or Path.cwd().resolve() in script.parents
                or (hasattr(os, "getuid") and script.stat().st_uid != os.getuid())):
            raise ValueError
        return {"path": str(script), "sha256": hashlib.sha256(script.read_bytes()).hexdigest()}
    except (OSError, RuntimeError, TypeError, ValueError):
        raise ValueError("저장소 외부에 있는 본인 소유의 일반 .py 파일을 지정하세요.") from None


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def verify(profile, pr, sha):
    """Validate a point-in-time receipt against all and only the requested checks."""
    repo, names, adapter = profile["repo"], profile["required"], profile.get("adapter")
    if repo == "local":
        raise ValueError("로컬 모드에는 PR 및 CI 증거가 없어 독립 평가를 진행할 수 없습니다.")
    if adapter is None:
        return ci_gate.check_ci(repo, pr, sha, names)
    if (type(pr) is not int or pr < 1 or not isinstance(repo, str) or not repo.strip()
            or not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", sha)
            or not isinstance(names, list) or not names
            or not all(isinstance(n, str) and n and n.strip() == n for n in names)
            or len(set(names)) != len(names)):
        raise ValueError("저장소, PR 번호, 전체 SHA 또는 필수 검사 목록이 올바르지 않습니다.")
    if (not isinstance(adapter, dict) or not isinstance(adapter.get("path"), str)
            or adapter_spec(adapter["path"]) != adapter):
        raise ValueError("등록된 CI 어댑터 경로 또는 내용이 바뀌었습니다.")

    request = {"repo": repo, "pr": pr, "sha": sha, "required": names}
    try:
        result = subprocess.run(
            [sys.executable, "-I", adapter["path"]], timeout=30, check=True,
            input=json.dumps(request, ensure_ascii=False).encode("utf-8"),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        data = json.loads(result.stdout.decode("utf-8"), object_pairs_hook=_unique)
        if (not isinstance(data, dict) or set(data) != {"repo", "pr", "sha", "state", "checks"}
                or type(data["pr"]) is not int or data["pr"] != pr or data["repo"] != repo
                or data["sha"] != sha or data["state"] != "open"
                or not isinstance(data["checks"], list) or len(data["checks"]) != len(names)):
            raise ValueError
        ids = {}
        for c in data["checks"]:
            if (not isinstance(c, dict) or set(c) != {"name", "id", "sha", "status", "conclusion"}
                    or c["name"] not in names or c["name"] in ids or c["sha"] != sha
                    or type(c["id"]) is not int or c["id"] < 1 or c["id"] in ids.values()
                    or c["status"] != "completed" or c["conclusion"] != "success"):
                raise ValueError
            ids[c["name"]] = c["id"]
    except (OSError, subprocess.SubprocessError, RecursionError, ValueError, TypeError):
        raise ValueError("CI 어댑터 조회 실패 또는 필수 검사 증거 불일치") from None
    return {"repo": repo, "pr": pr, "sha": sha, "checks": [
        {"name": name, "id": ids[name], "conclusion": "success"} for name in names]}
