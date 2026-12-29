"""Plan bounded waves from public contracts. No Git, filesystem or model calls."""
import itertools
import re
import unicodedata
from functools import lru_cache

from awr import contract, require


TASK = re.compile(r"[A-Z][A-Z0-9]{1,15}-[0-9]{1,6}")
FIELD = re.compile(r"- \[(DEPENDS|READ|RESOURCE|EDIT|LOCK)\] (\S+)")


def path_key(value):
    return unicodedata.normalize("NFC", value.casefold())


def _path(name):
    # A trailing slash is a segment boundary. A file cannot coexist with its
    # namesake directory in Git, even if one declaration names a new file.
    parts = (name[:-1] if name.endswith("/") else name).split("/")
    require(all(re.fullmatch(r"[\w@.+-]+", p) and not p.endswith(".") for p in parts),
            "경로는 저장소 기준 상대 경로여야 합니다. 디렉터리만 /로 끝냅니다.")
    return path_key("/".join(parts)) + "/"


def _parse(task, body):
    require(isinstance(body, str), f"{task}에 공개 기준 문서가 필요합니다.")
    _, edit, locked = contract(body)
    fields = {"DEPENDS": [], "READ": [], "RESOURCE": [], "EDIT": [], "LOCK": []}
    for number, line in enumerate(body.splitlines(), 1):
        if not re.match(r"^\s*(?:[-*+]\s*)?\[\s*[A-Za-z]", line):
            continue
        if re.match(r"^- \[AC-[0-9]{2}\] \S", line):
            continue
        match = FIELD.fullmatch(line)
        require(match, f"{task} 문서 {number}행의 선언을 확인하세요. 한 줄에 항목 하나만 허용합니다.")
        fields[match[1]].append(match[2])
    require(fields["EDIT"] == edit and fields["LOCK"] == locked, f"{task} 편집·보호 범위가 불명확합니다.")
    deps = fields["DEPENDS"]
    require(deps and len(deps) == len(set(deps))
            and (deps == ["NONE"] or all(TASK.fullmatch(d) for d in deps)),
            f"{task}에 - [DEPENDS] NONE 또는 선행 작업 ID를 한 줄에 하나씩 선언하세요.")
    resources = fields["RESOURCE"]
    require(all(re.fullmatch(r"[\w][\w.:/@+-]*", token) for token in resources),
            f"{task} 공유 자원 이름은 db:users 같은 공백 없는 토큰이어야 합니다.")
    return (set() if deps == ["NONE"] else set(deps),
            sorted({_path(p) for p in edit}),
            sorted({_path(p) for p in locked + fields["READ"]}),
            {path_key(token) for token in resources})


def prerequisites(task, body):
    return _parse(task, body)[0]


def _overlap(left, right):
    """Walk sorted path sets once. Read/read pairs are deliberately not compared."""
    i = j = 0
    while i < len(left) and j < len(right):
        a, b = left[i], right[j]
        if a.startswith(b) or b.startswith(a):
            return f"{a[:-1]} ↔ {b[:-1]}"
        if a < b:
            i += 1
        else:
            j += 1
    return None


def _study(contracts, done, least):
    require(isinstance(contracts, dict) and least <= len(contracts) <= 12,
            f"서로 다른 작업 {least}~12건을 지정하세요.")
    require(all(isinstance(t, str) and TASK.fullmatch(t) for t in contracts),
            "작업 ID 형식은 AUTH-01과 같아야 합니다.")
    tasks = sorted(contracts)
    deps, write, read, resources = {}, {}, {}, {}
    for t in tasks:
        deps[t], write[t], read[t], resources[t] = _parse(t, contracts[t])
        missing = sorted(deps[t] - contracts.keys() - done)
        require(not missing, f"{t}의 선행 작업이 목록에 없습니다. {', '.join(missing)}")
        require(t not in deps[t], f"{t}가 자기 자신을 선행 작업으로 지정했습니다.")

    exclusions = {}
    for a, b in itertools.combinations(tasks, 2):
        reasons = []
        for label, left, right in (("편집 경로 중복", write[a], write[b]),
                                   (f"{a} 편집과 {b} 참조·보호", write[a], read[b]),
                                   (f"{b} 편집과 {a} 참조·보호", write[b], read[a])):
            overlap = _overlap(left, right)
            if overlap:
                reasons.append(f"{label} ({overlap})")
        shared = sorted(resources[a] & resources[b])
        if shared:
            reasons.append("공유 자원 " + ", ".join(shared))
        if reasons:
            exclusions[a, b] = f"{a} · {b} — " + ", ".join(reasons)
    return tasks, deps, exclusions


def _waves(tasks, deps, exclusions, limit, done):
    require(type(limit) is int and 1 <= limit <= 3, "동시 구현 상한은 1, 2, 3 중 하나입니다.")

    @lru_cache(None)
    def schedule(finished):
        if len(finished) == len(tasks):
            return ()
        ready = [t for t in tasks if t not in finished and deps[t] <= finished | done]
        require(ready, "순환 의존성으로 진행할 수 없습니다. " +
                ", ".join(t for t in tasks if t not in finished))
        # Prefer full waves, never at the cost of a pair that must not run together.
        # Among equal sizes minimize total waves, then use task order, so the plan
        # does not depend on input order.
        for size in range(min(limit, len(ready)), 0, -1):
            options = [group for group in itertools.combinations(ready, size)
                       if all(pair not in exclusions for pair in itertools.combinations(group, 2))]
            if options:
                break
        choices = ((group,) + schedule(finished.union(group)) for group in options)
        return min(choices, key=lambda waves: (len(waves), waves))

    return [list(group) for group in schedule(frozenset())]


def analyze(contracts: dict, limit=2, done=(), least=2) -> dict:
    """Return a deterministic plan. A later wave still requires an integrated base.

    limit is how many tasks one wave may hold. done names tasks already integrated:
    they satisfy DEPENDS and are not scheduled again."""
    done = frozenset(done)
    tasks, deps, exclusions = _study(contracts, done, least)
    waves = _waves(tasks, deps, exclusions, limit, done)
    return {"waves": waves, "dependencies": {t: sorted(deps[t]) for t in tasks},
            "conflicts": list(exclusions.values()), "can_parallel": len(waves) == 1}


def waiting(contracts: dict, limit=3, done=(), least=1) -> dict:
    """Why each task outside the first wave waits: an open prerequisite, a conflict, or only capacity."""
    done = frozenset(done)
    tasks, deps, exclusions = _study(contracts, done, least)
    first = _waves(tasks, deps, exclusions, limit, done)[0]
    reasons = {}
    for t in tasks:
        if t in first:
            continue
        why = [dict(kind="dependency", detail=f"선행 작업 미완료 — {', '.join(sorted(deps[t] - done))}")
               ] if deps[t] - done else []
        why += [dict(kind="conflict", detail=exclusions[pair])
                for pair in (tuple(sorted((t, other))) for other in first) if pair in exclusions]
        reasons[t] = why or [dict(kind="capacity",
                                  detail=f"충돌 없음 — 동시 구현 상한 {limit}건이 차서 다음 묶음으로 대기")]
    return reasons
