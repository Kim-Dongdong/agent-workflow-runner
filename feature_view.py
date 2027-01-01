"""Read-only review of one Feature, running or ended. Facts come from stored records and Git objects.

Nothing here writes a file, moves a ref, runs a check, asks for an approval or reaches a remote.
An ended Feature is read from its own folder, never through active.json, and stays pinned to the
base and candidate it stored: the current HEAD, branch and working files are not consulted.
What cannot be confirmed is listed as a gap. It is never filled in."""
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import approval
import awr
import programs
from assessment import digest, encoded, parse, reject_sensitive
from awr import require

PAGE = 60000
DIFF = ("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--color=never")
TASK = re.compile(r"[A-Z][A-Z0-9]{1,15}-[0-9]{1,6}")
ENDED = ("LOCAL_REVIEWED", "ACCEPTED", "CLOSED")
MEANING = {
    "PLANNED": "계획 승인됨 · 기준 커밋 전",
    "ACTIVE": "구현·통합 진행 중",
    "REVIEW": "모든 Task 통합 완료 · 최종 검토 대기 · 아직 승인 전",
    "LOCAL_REVIEWED": "로컬 검토 완료 기록 · 공식 채택 아님 · 병합·배포와 별개",
    "ACCEPTED": "원격 정책(필수 CI와 독립 평가)에 따른 공식 채택 기록 · 실제 병합·배포와 별개",
    "CLOSED": "중단 · 최종 승인 기록 없음",
}
SCOPES = ("all", "code", "tests", "docs", "other")
KIND_RULE = ("경로만으로 구분: 폴더 test(s)/spec(s)/__tests__ 또는 파일명 test_*, *_test, *.test, *.spec은 시험, "
             "docs/ 폴더와 md·rst·txt·adoc은 문서, 소스 확장자는 구현, 나머지는 기타")
CODE = frozenset("py pyi js jsx ts tsx mjs cjs java kt kts go rs c h cc cpp hpp cs rb php swift scala sql sh ps1 "
                 "bat cmd lua dart vue svelte html css scss".split())
DOCS = frozenset("md rst txt adoc".split())
GROUPS = dict(feature_start="plan", feature_amend="plan_change", feature_accept="final", feature_close="stop",
              feature_review="external", review="external", criteria="external", commit_candidate="task_commit",
              commit_baseline="task_commit", fix="intervention", batch_reassign="intervention")
COUNTED = ("plan", "plan_change", "task_commit", "intervention", "external", "final", "stop")
# Asked before the Feature began and shown apart from its own: the first registration and each change
# of the settings. Neither can be asked while a Feature is open.
BEFORE = ("setup", "settings")
RERUN = "각 건수는 그 실행 한 번에서 센 값이다. 같은 시험이 여러 실행에 다시 포함되므로 서로 더해 고유 시험 수로 쓰지 않는다."


def _pins():
    """Whether this Git can read attributes from a named commit instead of the working folder.

    The global option --attr-source exists from Git 2.41.0. Git 2.40 does not have it."""
    global _PINS
    if _PINS is None:
        out = subprocess.run(["git", "version"], executable=programs.git(), stdin=subprocess.DEVNULL,
                             capture_output=True).stdout
        found = re.search(rb"(\d+)\.(\d+)", out)
        _PINS = bool(found) and (int(found[1]), int(found[2])) >= (2, 41)
    return _PINS


_PINS = None


def _git(*args, attrs=None):
    """Git output as bytes, or None when Git refuses. It takes no optional lock, so the index stays as it is.

    attrs names the commit whose own .gitattributes decide how its files are compared. Without it a
    stored diff would follow whatever the working folder, the user's or the system's attributes say today."""
    pinned = ["--attr-source=" + attrs] if attrs and _pins() else []
    out = subprocess.run(["git", "--no-optional-locks", "-c", "core.attributesFile=" + os.devnull, *pinned, *args],
                         executable=programs.git(), stdin=subprocess.DEVNULL, capture_output=True,
                         env=dict(os.environ, GIT_ATTR_NOSYSTEM="1"))
    return None if out.returncode else out.stdout


def _text(*args):
    out = _git(*args)
    return None if out is None else out.decode("utf-8", "replace")


def _when(text):
    try:
        at = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def _safe(text):
    try:
        reject_sensitive(text)
    except ValueError:
        return None
    return text[:2000]


def kind(path):
    """Where a changed file counts. By its path alone, so the same file counts the same in every query."""
    parts = path.lower().split("/")
    stem, dot, ext = parts[-1].rpartition(".")
    if not dot or not stem:
        stem, ext = parts[-1], ""
    if (set(parts[:-1]) & {"test", "tests", "__tests__", "spec", "specs", "testing"}
            or re.fullmatch(r"test_.+|.+_test|.+\.test|.+\.spec|.+_spec|conftest", stem)):
        return "tests"
    if parts[0] in ("docs", "doc") or ext in DOCS or stem in ("license", "notice", "changelog", "readme"):
        return "docs"
    return "code" if ext in CODE else "other"


def _changes(old, new):
    """Files that differ between two commits or trees, as Git counts them. None when an object is missing."""
    out = _git("diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--raw", "--numstat", "-z", "--abbrev=40",
               old, new, "--", attrs=new)
    if out is None:
        return None
    found, parts = {}, iter(out.split(b"\0")[:-1])
    for part in parts:
        if part.startswith(b":"):
            fields = part.decode("ascii", "replace").split()
            path = next(parts).decode("utf-8", "replace")
            special = ("symlink" if "120000" in fields[:2] else "submodule" if "160000" in fields[:2] else None)
            found[path] = dict(path=path, status=fields[4][:1], kind=kind(path), added=0, deleted=0, binary=False,
                               **({"special": special} if special else {}))
        else:
            added, deleted, path = part.split(b"\t", 2)
            row = found.get(path.decode("utf-8", "replace"))
            if row is not None:
                row["binary"] = added == b"-"
                row.update(added=0 if added == b"-" else int(added), deleted=0 if deleted == b"-" else int(deleted))
    return [found[path] for path in sorted(found)]


def _patch(old, new, paths=None, changed=()):
    """The diff as text, and whether bytes outside UTF-8 had to be replaced. paths limits it to those files.

    changed is every path that differs. Git takes a path also as a folder, so a file that became a folder
    of the same name would bring that folder's files along: those are excluded by name."""
    groups, chosen = [[]], set(paths or ())
    for path in paths or ():
        if sum(map(len, groups[-1])) > 6000:  # A command line has a size limit. The order of files is kept.
            groups.append([])
        groups[-1].append(":(literal)" + path)
        groups[-1] += [":(exclude,literal)" + other for other in changed
                       if other.startswith(path + "/") and other not in chosen]
    raw = b""
    for group in groups if paths is None or paths else ():
        part = _git(*DIFF, old, new, "--", *group, attrs=new)
        if part is None:
            return None, False
        raw += part
    try:
        return raw.decode("utf-8"), False
    except UnicodeDecodeError:
        return raw.decode("utf-8", "replace"), True


def _sum(files):
    total = {k: dict(files=0, added=0, deleted=0) for k in ("code", "tests", "docs", "other")}
    for row in files:
        part = total[row["kind"]]
        part.update(files=part["files"] + 1, added=part["added"] + row["added"], deleted=part["deleted"] + row["deleted"])
    return total


def commit_rows(root, name):
    """Automatic commits of one Feature by key, as the audit file has them, and keys naming two commits.

    The same key with the same SHA is one commit, however often a recovery wrote it down.
    Another SHA under the same key is accepted only when its line says which commit it replaces."""
    last, conflicts = {}, set()
    for row in approval.rows(root, "automation.jsonl"):
        if row.get("feature") == name and row.get("event") in ("auto_commit", "auto_commit_rejected"):
            old = last.get(row.get("key"))
            if old and old.get("sha") != row.get("sha") and row.get("replaces") != old.get("sha"):
                conflicts.add(row.get("key"))
            last[row.get("key")] = row
    return last, sorted(conflicts)


class View:
    def __init__(self, root, name):
        require(isinstance(name, str) and TASK.fullmatch(name), "Feature ID를 확인하세요.")
        self.root, self.id, self.folder = root, name, root / "features" / name
        require((self.folder / "plan-00001.json").is_file(),
                f"{name} Feature의 기록이 이 저장소에 없습니다. 기능 목록에서 ID를 확인하세요.")
        self.gaps = []
        self.plans = self._series("plan-*.json", "plan-{:05d}.json", "계획")
        self.states = self._series("[0-9]*.json", "{:05d}.json", "상태")
        require(self.plans and self.states, f"{name} Feature의 계획이나 상태 기록을 읽을 수 없습니다.")
        self.plan, self.state = self.plans[-1], self.states[-1]
        final, closed = self.folder / "final.json", (self.folder / "closed.json").is_file()
        self.final = self._load(final, "최종 승인") if final.exists() else None
        pointer = root / "features" / "active.json"
        try:
            self.active = pointer.is_file() and parse(pointer.read_bytes()).get("id") == name
        except (ValueError, OSError, AttributeError):
            self.active = False
        self.origin = self.plans[0].get("origin") or self.plans[0].get("base_sha")
        self.phase = (self.final or {}).get("phase") or self.state.get("phase")
        self.tip = self.final["tip"] if self.final and self.final.get("tip") else self.state.get("tip")
        self.waves = self.state.get("integrations") or []
        self.task_commits = self.state.get("commits") or {}
        self._history = self._ledger = self._net = None
        self._inspect(closed)

    def _load(self, path, label):
        try:
            data = parse(path.read_bytes())
            require(isinstance(data, dict), "")
            return data
        except (ValueError, OSError):
            self.gaps.append(f"{label} 기록 {path.name}을(를) 읽을 수 없습니다.")
            return None

    def _series(self, pattern, name, label):
        found = []
        for number, path in enumerate(sorted(self.folder.glob(pattern)), 1):
            if path.name != name.format(number):
                self.gaps.append(f"{label} 기록의 번호가 이어지지 않습니다: {path.name}")
            data = self._load(path, label)
            if data is not None:
                found.append(data)
        return found

    def _inspect(self, closed):
        """Compare the records with each other and with the objects Git still has. Differences become gaps."""
        gaps, final, state = self.gaps, self.final, self.state
        if state.get("plan_hash") != digest(encoded(self.plan)):
            gaps.append("마지막 계획 기록의 지문이 상태 기록과 다릅니다.")
        profile = self.plan.get("profile")
        if not isinstance(profile, dict) or not isinstance(profile.get("test"), list):
            gaps.append("계획 기록에 당시의 검사 명령이 없습니다. 어떤 명령으로 검사했는지 이 기록으로는 알 수 없습니다.")
        if self.active and closed:
            gaps.append("진행 중 표식과 종료 표식이 함께 있습니다.")
        if not self.active and not closed:
            gaps.append("종료 표식(closed.json)이 없습니다.")
        if not self.active and self.phase not in ENDED:
            gaps.append(f"종료 상태가 아닌데({self.phase}) 진행 중 표식이 없습니다.")
        if self.phase in ("LOCAL_REVIEWED", "ACCEPTED") and not final:
            gaps.append("최종 승인 기록(final.json)이 없습니다.")
        if final:
            if (final.get("tip") != state.get("tip") or final.get("commits") != state.get("commits")
                    or final.get("origin") != self.origin or state.get("phase") != final.get("phase")):
                gaps.append("최종 승인 기록과 마지막 상태 기록의 기준·후보·커밋·상태가 서로 다릅니다.")
            if final.get("review_id") != self.review_id():
                gaps.append("최종 승인 때의 검토 식별자를 지금 기록으로 다시 계산한 값과 맞출 수 없습니다.")
        if self.plan.get("home") != str(Path.cwd().resolve()):
            gaps.append("기록한 저장소 경로가 현재 폴더와 다릅니다. 기록과 Git 객체만으로 조회합니다.")
        self.objects = {}
        for label, sha in (("최초 기준", self.origin), ("후보", self.tip)):
            ok = bool(sha) and re.fullmatch(r"[0-9a-f]{40,64}", sha) and _git("cat-file", "-e", sha + "^{commit}") is not None
            self.objects[label] = bool(ok)
            if sha and not ok:
                gaps.append(f"{label} 커밋 {sha[:7]}의 객체가 이 저장소에 없습니다. 기록으로 남은 정보만 보여 줍니다.")
        if not _pins():
            gaps.append("이 Git은 속성 기준을 커밋에 고정하지 못합니다(2.41 미만). 과거 diff와 바이너리 표시가 현재 작업 폴더의 "
                        ".gitattributes에 따라 달라질 수 있습니다.")
        try:
            local = (self.root.parent / "info" / "attributes").read_text(encoding="utf-8", errors="replace")
        except OSError:
            local = ""
        if any(line.strip() and not line.lstrip().startswith("#") for line in local.splitlines()):
            gaps.append("이 저장소의 .git/info/attributes에 규칙이 있습니다. Git이 항상 먼저 적용하는 파일이라 고정할 수 없고, "
                        "과거 diff와 바이너리 표시가 커밋 당시와 다를 수 있습니다.")
        if not self.tip:
            gaps.append("후보 커밋이 없습니다. 기준 커밋 전에 끝난 기록입니다.")
        elif all(self.objects.values()) and _git("merge-base", "--is-ancestor", self.origin, self.tip) is None:
            gaps.append("최초 기준이 후보의 조상이 아닙니다. 이력이 승인 뒤에 바뀌었을 수 있습니다.")

    # Identity

    def review_id(self):
        """The same value the final approval is bound to: base, candidate, task commits, plans and integrations."""
        return digest(encoded([self.origin, self.tip, self.task_commits, [p.get("plan_id") for p in self.plans],
                               [w.get("attempt") for w in self.waves]]))

    def same(self, seen):
        """A later page, or the final approval, must be about exactly what was shown before."""
        now = self.review_id()
        require(seen in (None, now),
                f"검토 대상이 처음 조회한 때와 다릅니다. 이전 검토 식별자 {str(seen)[:12]}, 현재 {now[:12]} "
                f"(기준 {str(self.origin)[:7]}, 후보 {str(self.tip)[:7]}, 상태 {self.phase}). "
                "이어 읽지 말고 처음부터 다시 조회해 달라진 부분을 확인하세요.")

    def tasks(self):
        return sorted({t for plan in self.plans for t in plan.get("tasks", [])} | set(self.state.get("done", [])))

    def declared(self, task):
        """The paths a Task's approved document names: what it edits, reads and must leave alone."""
        scopes = next((p["scopes"][task] for p in reversed(self.plans) if task in p.get("scopes", {})), {})
        return [v for tag in ("EDIT", "READ", "LOCK") for v in scopes.get(tag, [])]

    def card(self):
        ended = self.phase in ENDED and not self.active
        at = (self.final or {}).get("at") or (self.state.get("at") if ended else None)
        return dict(feature=self.id, goal=self.plan.get("goal"), phase=self.phase, meaning=MEANING.get(self.phase),
                    active=self.active, created=self.plans[0].get("created"), ended_at=at, origin=self.origin,
                    tip=self.tip, branch=self.plan.get("branch"), tasks=self.tasks(),
                    done=self.state.get("done", []), official=bool((self.final or {}).get("official")),
                    merged=False, has_candidate=bool(self.tip), incomplete=len(self.gaps))

    def ready(self):
        return bool(self.tip) and all(self.objects.values())

    # Commits

    def records(self):
        found = {}
        for path in sorted((self.folder / "commits").glob("*.json")):
            match = re.fullmatch(r"(.+)\.(result|resolved)\.json", path.name)
            if match:
                data = self._load(path, "커밋")
                if data:
                    found.setdefault(match[1], {})[match[2]] = data
        return {key: parts.get("resolved") or parts["result"] for key, parts in found.items()}

    def history(self):
        """Every commit from the base to the candidate, parents first, numbered the same on every query.

        Among commits that could come next, an earlier wave, then the Task ID, then the SHA decides.
        A row is compared with its real first parent. Nothing is cut out of the whole diff."""
        if self._history is not None:
            return self._history
        self._history = rows = []
        if not self.ready() or self.tip == self.origin:
            return rows
        span = f"{self.origin}..{self.tip}"
        graph = {line.split()[0]: line.split()[1:] for line in (_text("rev-list", "--parents", span) or "").splitlines()}
        told = {}
        for entry in (_text("log", "-z", "--format=%H%x1f%s%x1f%cI", span) or "").split("\0"):
            if entry.count("\x1f") == 2:
                sha, subject, at = entry.split("\x1f")
                told[sha] = (subject, at)
        records, (audit, _) = self.records(), commit_rows(self.root, self.id)
        role = {}
        for number, sha in enumerate(self.state.get("baselines") or [], 1):
            role.setdefault(sha, dict(role="baseline", revision=number, key=f"baseline-{number:02d}"))
        wave_of = {t: n for n, w in enumerate(self.waves, 1) for t in w.get("tasks", [])}
        running = self.state.get("wave") or {}
        for task, shas in self.task_commits.items():
            for seq, sha in enumerate(shas, 1):
                role[sha] = dict(role="task" if seq == 1 else "followup", task=task, seq=seq, of=len(shas),
                                 key=f"{task}-{seq:02d}", wave=wave_of.get(task))
                if sha not in graph and (task in wave_of or task not in running.get("tasks", [])):
                    self.gaps.append(f"기록된 {task} 커밋 {sha[:7]}이(가) 후보 이력에 없습니다.")
        for number, wave in enumerate(self.waves, 1):
            joined, sha = {v: k for k, v in (wave.get("candidates") or {}).items()}, wave.get("tip")
            chain = []
            while sha in graph and len(graph[sha]) == 2 and graph[sha][1] in joined and sha not in role:
                chain.append(sha)
                sha = graph[sha][0]
            combined = [joined[sha]] if sha in joined else []
            for sha in reversed(chain):
                combined = combined + [joined[graph[sha][1]]]
                role[sha] = dict(role="merge", wave=number, joins=combined[-1], combined=combined,
                                 final_of_wave=sha == wave.get("tip"))
        tips = {w.get("tip"): n for n, w in enumerate(self.waves, 1)}

        def order(sha):
            r = role.get(sha, {})
            rank = {"baseline": 0, "task": 1, "followup": 1, "merge": 2}.get(r.get("role"), 3)
            return (r.get("wave") or (0 if rank == 0 else 10 ** 6), rank, r.get("task") or "", r.get("seq") or 0, sha)

        waiting = {sha: sum(p in graph for p in parents) for sha, parents in graph.items()}
        children = {}
        for sha, parents in graph.items():
            for parent in parents:
                children.setdefault(parent, []).append(sha)
        open_ = sorted((sha for sha, left in waiting.items() if not left), key=order)
        number_of = {}
        while open_:
            sha = open_.pop(0)
            number_of[sha] = len(number_of) + 1
            for child in children.get(sha, []):
                waiting[child] -= 1
                if not waiting[child]:
                    open_.append(child)
            open_.sort(key=order)
        empty = None
        for sha in sorted(number_of, key=number_of.get):
            parents, r = graph[sha], dict(role.get(sha) or dict(role="other"))
            if parents:
                against = parents[0]
            else:
                empty = empty or (_text("hash-object", "-t", "tree", "--stdin") or "").strip()
                against = empty
            files = _changes(against, sha) or []
            subject, at = told.get(sha, (None, None))
            row = dict(n=number_of[sha], sha=sha, short=sha[:7], subject=subject, committed=at,
                       parents=[dict(sha=p, n=number_of.get(p), base=p == self.origin) for p in parents],
                       compared_with=against if parents else None,
                       comparison=("first_parent" if len(parents) > 1 else "parent" if parents else "empty_tree"),
                       files=files, added=sum(f["added"] for f in files), deleted=sum(f["deleted"] for f in files), **r)
            record, line = records.get(r.get("key")), audit.get(r.get("key"))
            if r["role"] == "baseline":
                plan = self.plans[r["revision"] - 1] if r["revision"] <= len(self.plans) else {}
                row.update(holds_criteria_of=plan.get("new", []), purpose="기준 문서와 공개 시험을 구현 전에 확정")
            elif r["role"] in ("task", "followup"):
                wave = self.waves[r["wave"] - 1] if r.get("wave") else {}
                row.update(batch=wave.get("batch"), started_together_with=[t for t in wave.get("tasks", []) if t != r["task"]],
                           purpose="Task 구현" if r["seq"] == 1 else "같은 Task의 후속 수정",
                           verification=dict(kind="feature_test", exit_code=0, tests=line.get("tests"),
                                             source="자동 커밋 기록: 기능 검사를 통과한 변경만 커밋됨")
                           if line else dict(kind="feature_test", status="NO_EVIDENCE",
                                             reason="이 커밋의 자동 실행 기록이 없습니다."))
            elif r["role"] == "merge":
                wave = self.waves[r["wave"] - 1]
                row.update(batch=wave.get("batch"), purpose=f"통합 병합: {' + '.join(r['combined'][:-1])}에 {r['joins']} 결합",
                           lines_are="첫 부모 대비 변경. 결합된 Task 커밋의 변경과 같은 내용이므로 코드량에 다시 더하지 않는다.")
                if not r["final_of_wave"]:
                    row["verification"] = dict(kind="none", status="NOT_APPLICABLE",
                                               reason="중간 병합. 통합 검사는 묶음의 모든 후보를 합친 마지막 결과에서만 실행했다.")
            else:
                self.gaps.append(f"커밋 {sha[:7]}은(는) 후보 이력에 있지만 AWR 기록에 없습니다.")
                row["purpose"] = None
            if sha in tips:  # The tested result of a wave: its last merge, or its only candidate.
                wave = self.waves[tips[sha] - 1]
                row["integration"] = dict(kind="wave_integration", wave=tips[sha], batch=wave.get("batch"),
                                          tasks=wave.get("tasks"), exit_code=wave.get("exit_code"),
                                          tests=wave.get("tests"), final=tips[sha] == len(self.waves))
            if record:
                same = sorted(record.get("files", [])) == [f["path"] for f in files] and record.get("head") in parents[:1]
                row["record"] = dict(key=r.get("key"), matches_git=same, recovered=bool(record.get("recovered")),
                                     requested_subject=(record.get("requested_message") or "").split("\n")[0] or None,
                                     replaces=record.get("replaces"))
                if not same:
                    self.gaps.append(f"커밋 {sha[:7]}의 기록된 부모·파일이 실제 Git 내용과 다릅니다.")
            elif r["role"] in ("baseline", "task", "followup"):
                row["record"] = None
                self.gaps.append(f"커밋 {sha[:7]}({r.get('key')})의 자동 커밋 기록이 없습니다.")
            rows.append(row)
        return rows

    def net(self):
        """The whole change of the Feature: one diff from the base to the candidate, not a sum of commits."""
        if self._net is None:
            self._net = (_changes(self.origin, self.tip) or []) if self.ready() else []
        return self._net

    def pick(self, scope, path=None, files=None):
        """The files a diff is limited to, or None for all of them."""
        require(scope in SCOPES, "scope는 all, code, tests, docs, other 중 하나입니다.")
        files = self.net() if files is None else files
        if path is not None:
            require(any(f["path"] == path for f in files), "이 대상에서 바뀐 파일이 아닙니다. 파일 목록의 경로를 그대로 쓰세요.")
            return [path]
        return None if scope == "all" else [f["path"] for f in files if f["kind"] == scope]

    @staticmethod
    def attributes(source):
        """What decided how files were compared. source is the compared commit whether or not Git pinned to it."""
        limits = " 저장소의 .git/info/attributes와 diff 관련 Git 설정은 고정하지 못한다."
        if _pins():
            return dict(pinned=True, source=source,
                        basis="비교 대상 커밋에 들어 있는 .gitattributes만 적용한다. 작업 폴더의 미커밋 속성, 사용자 전역 속성, "
                              "시스템 속성은 쓰지 않는다." + limits)
        return dict(pinned=False, source=source,
                    basis="이 Git은 속성을 커밋에 고정하지 못한다(2.41 미만). source는 비교 대상 커밋일 뿐이고, 속성은 현재 작업 폴더의 "
                          ".gitattributes를 미커밋 변경까지 포함해 따른다. 그래서 diff와 바이너리 판정이 달라질 수 있다. "
                          "사용자 전역 속성과 시스템 속성은 쓰지 않는다." + limits)

    def page(self, old, new, offset, paths, notes, changed=()):
        diff, replaced = _patch(old, new, paths, changed)
        if diff is None:
            notes.append("diff를 만들 수 없습니다. 필요한 Git 객체가 없습니다.")
            diff = ""
        if replaced:
            notes.append("UTF-8이 아닌 바이트가 있어 그 부분을 \ufffd로 바꿔 표시했습니다. 정확한 내용은 터미널에서 확인하세요.")
        require(offset <= len(diff), "offset이 diff 길이를 넘습니다.")
        end = offset + PAGE
        return dict(diff=diff[offset:end], diff_chars=len(diff), offset=offset,
                    next_offset=end if end < len(diff) else None,
                    read_through=min(end, len(diff)), complete=end >= len(diff))

    # Checks and requirements

    def archived(self):
        """What was kept of this Feature's own waves, each read by itself. Other assignments are not opened:
        a broken record of something else, or of one wave, takes nothing away from the rest."""
        found = {}
        for wave in self.waves:
            batch = str(wave.get("batch"))
            try:
                require(re.fullmatch(r"[0-9a-f]{6,64}", batch), "")
                kept = parse((self.root / "batches" / batch / "summary.json").read_bytes())
                require(kept["batch"] == batch and kept.get("feature", self.id) == self.id, "")
                for task in wave.get("tasks", []):
                    found[task] = dict(batch=batch, lane=dict(kept["lanes"][task]))
            except (ValueError, KeyError, TypeError, OSError, AttributeError):
                self.gaps.append(f"종료한 배정 {batch}의 보관 기록을 읽을 수 없습니다. 그 묶음의 기능 검사 결과를 확인하지 못했습니다.")
        return found

    def attempts(self):
        """Every integration run of this Feature that the audit file has, passed or not."""
        found = {}
        for row in approval.rows(self.root, "automation.jsonl"):
            if row.get("event") == "integrate" and row.get("feature") == self.id:
                item = {k: row.get(k) for k in ("at", "attempt", "status", "exit_code", "tests")}
                stored = self.root / "batches" / str(row.get("batch")) / f"integration-{row.get('attempt')}.json"
                if TASK.fullmatch(self.id) and re.fullmatch(r"[0-9a-f]+", str(row.get("batch"))) and stored.is_file():
                    report = self._load(stored, "통합") or {}
                    item.update(reason=report.get("reason"), conflicts=report.get("conflicts") or [],
                                conflict_at=report.get("conflict_at"))
                found.setdefault(row.get("batch"), []).append(item)
        return found

    def checks(self, archived):
        local = (self.plan.get("profile") or {}).get("repo") == "local"
        review, attempts = self.state.get("review"), self.attempts()
        feature_tests = []
        for task in self.tasks():
            lane = archived.get(task, {}).get("lane", {}).get("local") if task in self.state.get("done", []) else None
            if lane:
                status = "PASS" if lane.get("exit_code") == 0 and lane.get("tests") != 0 else "FAIL"
                feature_tests.append(dict(task=task, status=status, exit_code=lane.get("exit_code"),
                                          tests=lane.get("tests"), batch=archived[task].get("batch")))
            else:
                feature_tests.append(dict(task=task, status="NOT_RUN" if task not in self.state.get("done", [])
                                          else "NO_EVIDENCE", exit_code=None, tests=None))
        waves = []
        for number, wave in enumerate(self.waves, 1):
            failed = [a for a in attempts.get(wave.get("batch"), []) if a["attempt"] != wave.get("attempt")]
            waves.append(dict(wave=number, batch=wave.get("batch"), tasks=wave.get("tasks"), base=wave.get("base"),
                              tip=wave.get("tip"), status="PASS", exit_code=wave.get("exit_code"),
                              tests=wave.get("tests"), attempt=wave.get("attempt"), earlier_attempts=failed,
                              final=number == len(self.waves) and set(self.tasks()) <= set(self.state.get("done", []))))
        last = next((w for w in waves if w["final"]), None)
        if local:
            ci = dict(status="NOT_APPLICABLE", reason="로컬 전용 프로젝트라 필수 CI가 없습니다.")
            judged = dict(status="NOT_APPLICABLE", reason="로컬 전용 프로젝트는 독립 평가를 진행하지 않습니다.")
        else:
            current = bool(review and review.get("tip") == self.tip)
            seen = (self.final or {}).get("final_ci") or (review.get("ci") if current else None)
            ci = dict(status="PASS", pr=seen.get("pr"), checks=seen.get("checks"),
                      rechecked_at_final=bool((self.final or {}).get("final_ci"))) if seen else dict(
                          status="NOT_RUN", reason="이 후보의 필수 CI 확인 기록이 없습니다.")
            judged = dict(status=review.get("verdict"), tip=review.get("tip")) if current else dict(
                status="NOT_RUN", reason="이 후보에 대한 독립 평가 기록이 없습니다."
                + (" 이전 후보의 평가는 적용되지 않습니다." if review else ""))
        return dict(feature_tests=feature_tests, wave_integrations=waves,
                    final_integration=last or dict(status="NOT_RUN", reason="모든 Task를 합친 통합 검사 기록이 없습니다."),
                    ci=ci, independent_review=judged, counting=RERUN)

    def requirements(self, archived, checks):
        """Each acceptance criterion with what is on record for it. A passed suite is not a criterion confirmed."""
        review = self.state.get("review") or {}
        confirmed = {}
        if review.get("tip") == self.tip and isinstance(review.get("report"), dict):
            confirmed = {c.get("id"): c for c in review["report"].get("coverage") or [] if isinstance(c, dict)}
        tested = {row["task"]: row for row in checks["feature_tests"]}
        history, found = self.history(), []
        for task in self.tasks():
            body = _text("show", f"{self.tip}:docs/awr/{task}.md") if self.ready() else None
            if body is None and task in self.state.get("done", []):
                self.gaps.append(f"{task}의 기준 문서를 후보에서 읽을 수 없습니다.")
            suite = tested.get(task, {})
            for ac, text in re.findall(r"(?m)^- \[(AC-\d\d)\] ([^\r\n]+)", body or ""):
                one = confirmed.get(f"{task}/{ac}")
                if one:
                    result = dict(result="CONFIRMED" if one.get("status") == "met" else "NOT_CONFIRMED",
                                  basis="독립 평가가 이 기준을 개별로 판정", evidence=one.get("evidence"))
                elif suite.get("status") == "PASS":
                    result = dict(result="SUITE_PASSED", basis="이 Task의 기능 검사 묶음이 통과. 이 기준 하나에 대응하는 "
                                                              "시험이 무엇인지는 기록에 없음")
                else:
                    result = dict(result=suite.get("status") or "NO_EVIDENCE", basis="기능 검사 통과 기록 없음")
                found.append(dict(id=f"{task}/{ac}", task=task, ac=ac, text=text, **result))
            if body is not None and not re.search(r"(?m)^- \[AC-\d\d\] ", body):
                self.gaps.append(f"{task}의 기준 문서에서 인수 기준을 찾지 못했습니다.")
        files = {}
        for task in self.tasks():
            patterns, rows = self.declared(task), []
            for row in history:
                for f in row["files"]:
                    if awr.matches(f["path"], patterns):
                        rows.append(dict(path=f["path"], kind=f["kind"], commit=row["n"], in_commit=row["role"]))
            files[task] = dict(tests=[r for r in rows if r["kind"] == "tests"],
                               code=[r for r in rows if r["kind"] == "code"],
                               feature_test=tested.get(task))
        return dict(criteria=found, by_task=files,
                    reading="CONFIRMED만 기준 하나가 개별로 확인된 경우다. SUITE_PASSED는 시험 묶음 통과만 확인됐다. "
                            "시험 수와 기준 수가 같아도 일대일 대응으로 읽지 않는다.")

    def revisions(self):
        """For a Task committed more than once: its commits, the failed runs between them and the rerun, in time."""
        audit, attempts, number = commit_rows(self.root, self.id)[0], self.attempts(), {r["sha"]: r["n"] for r in self.history()}
        asked = [r for r in approval.rows(self.root, "approvals.jsonl")
                 if r.get("event") == "request" and r.get("operation") == "fix"]
        answers = {r.get("request_id"): r for r in approval.rows(self.root, "approvals.jsonl") if r.get("event") == "response"}
        found = {}
        for task, shas in self.task_commits.items():
            if len(shas) < 2:
                continue
            wave = next((w for w in self.waves if task in w.get("tasks", [])), self.state.get("wave") or {})
            events = []
            for seq, sha in enumerate(shas, 1):
                line = audit.get(f"{task}-{seq:02d}", {})
                events.append(dict(at=line.get("at"), what="commit", stage="initial" if seq == 1 else "followup",
                                   commit=number.get(sha), sha=sha, feature_tests=line.get("tests")))
            for run in attempts.get(wave.get("batch"), []):
                events.append(dict(run, what="integration", stage="recheck" if run["status"] == "PASS" else "failure"))
            for row in asked:
                if row.get("task_id") == task:
                    events.append(dict(at=row.get("requested_at"), what="fix_request", stage="fix_request",
                                       ac=(row.get("target") or {}).get("ac"),
                                       approved=answers.get(row.get("request_id"), {}).get("approved") is True,
                                       text="수정 근거와 가설의 원문은 감사 기록에 저장하지 않는다. 기준 ID와 승인 결과만 있다."))
            dated = [e for e in events if _when(e.get("at"))]
            if len(dated) != len(events):
                self.gaps.append(f"{task}의 수정 이력 일부에 시각 기록이 없어 순서를 확정하지 못했습니다.")
            found[task] = sorted(dated, key=lambda e: _when(e["at"])) + [e for e in events if not _when(e.get("at"))]
        return found

    # Approvals

    def ledger(self):
        """Forms asked for this Feature only, from its plan approval to its end. What cannot be tied to it is unverified."""
        if self._ledger is not None:
            return self._ledger
        log = approval.rows(self.root, "approvals.jsonl")
        answers = {r.get("request_id"): r for r in log if r.get("event") == "response"}
        own = [p.get("approval") for p in self.plans]
        final = (self.final or {}).get("approval")
        since = _when(self.plans[0].get("created"))
        end = None
        if not self.active:
            end = _when(answers.get(final, {}).get("responded_at")) or _when((self.final or {}).get("at")) or _when(
                self.state.get("at"))
        tasks, notes = set(self.tasks()), []
        count = {k: dict(asked=0, approved=0, declined=0) for k in (*COUNTED, *BEFORE)}
        outcomes = {k: dict(approved=0, declined=0, cancelled=0, other=0, unanswered=0) for k in count}
        asked = {r.get("request_id"): r for r in log if r.get("event") == "request"}
        unverified = 0

        def add(group, row):
            """A request and the response with the same ID. No response is unknown, never a refusal."""
            answer = answers.get(row.get("request_id"))
            how = ("unanswered" if answer is None else "approved" if answer.get("approved") is True
                   else "declined" if answer.get("action") == "decline"
                   else "cancelled" if answer.get("action") == "cancel" or answer.get("reason") == "request_cancelled"
                   else "other")
            outcomes[group][how] += 1
            part = count[group]
            part.update(asked=part["asked"] + 1, approved=part["approved"] + (how == "approved"),
                        declined=part["declined"] + (how in ("declined", "cancelled", "other")))

        def proof(what, label, rid, tool, **more):
            """What the log holds for an approval that the records of this Feature name."""
            request, answer = asked.get(rid), answers.get(rid)
            status = ("NO_ID" if not rid else "BOTH_MISSING" if not request and not answer
                      else "REQUEST_MISSING" if not request else "RESPONSE_MISSING" if not answer
                      else "OTHER_TOOL" if tool and request.get("tool") != tool
                      else "CONFIRMED" if answer.get("approved") is True else "NOT_APPROVED")
            said = {"NO_ID": f"{label}에는 승인 요청 ID가 기록돼 있지 않습니다.",
                    "BOTH_MISSING": f"{label}의 승인 기록을 감사 로그에서 확인할 수 없습니다." if what == "plan"
                    else f"{label}의 요청·응답 기록을 감사 로그에서 확인할 수 없습니다.",
                    "REQUEST_MISSING": f"{label}의 요청 기록이 감사 로그에 없습니다. 응답 기록만 있어 요청 횟수에 넣지 않았습니다.",
                    "RESPONSE_MISSING": f"{label}의 응답 기록이 감사 로그에 없습니다. 승인인지 거절인지 로그로 확인할 수 없어 "
                                        "응답 미확인으로 두었습니다.",
                    "OTHER_TOOL": f"{label}의 요청 ID가 감사 로그에서는 다른 도구의 요청입니다.",
                    "NOT_APPROVED": f"{label}의 기록된 응답이 승인이 아닙니다."}.get(status)
            if said:
                notes.append(said)
            return dict(what=what, request_id=rid, request=bool(request), response=bool(answer),
                        action=(answer or {}).get("action"), reason=(answer or {}).get("reason"),
                        approved=answer.get("approved") if answer else None, status=status, **more)

        for row in log:
            if row.get("event") != "request":
                continue
            rid, op, at = row.get("request_id"), row.get("operation"), _when(row.get("requested_at"))
            if rid and rid in own:
                add("plan" if own.index(rid) == 0 else "plan_change", row)
            elif rid and rid == final:
                add("final", row)
            elif at is None or since is None:
                unverified += op not in BEFORE
            elif at < since:
                if op in BEFORE:
                    add(op, row)
            elif end is None or at <= end:
                # Only one Feature is open at a time, so a Feature form inside this window is this Feature's.
                ours = str(op).startswith("feature_") or row.get("task_id") in tasks
                if op in GROUPS and ours:
                    add(GROUPS[op], row)
                else:
                    unverified += 1
        commits, conflicts = commit_rows(self.root, self.id)
        made = [r for r in commits.values() if r.get("event") == "auto_commit"]
        runs = [a for group in self.attempts().values() for a in group]
        evidence = [proof("plan", f"계획 {number}차", rid, self.plans[number - 1].get("tool"), revision=number)
                    for number, rid in enumerate(own, 1)]
        if self.final:
            evidence.append(proof("final", "최종 승인", final, "awr_feature_accept"))
            if evidence[-1]["status"] == "NO_ID":
                notes[-1] = "최종 승인의 요청·응답 기록을 감사 로그에서 확인할 수 없습니다."
        # The automation log against what this Feature's own records hold. A hole in the log is not a zero.
        wanted = set(self.records()) | {f"{t}-{i:02d}" for t, shas in self.task_commits.items()
                                        for i in range(1, len(shas) + 1)}
        attempts = [w.get("attempt") for w in self.waves if w.get("attempt")]
        lost = sorted(wanted - set(commits))
        unrun = [a for a in attempts if a not in {r["attempt"] for r in runs if r["status"] == "PASS"}]
        elsewhere = dict(baseline=sum(k.startswith("baseline-") for k in wanted),
                         task=sum(not k.startswith("baseline-") for k in wanted), integrations_passed=len(attempts))
        path = self.root / "audit" / "automation.jsonl"
        state = ("NONE" if not wanted and not attempts else "COMPLETE" if not lost and not unrun
                 else "MISSING" if len(lost) == len(wanted) and len(unrun) == len(attempts) else "PARTIAL")
        kept = (f"이 Feature의 상태 기록에는 기준 커밋 {elsewhere['baseline']}개, Task 커밋 {elsewhere['task']}개, "
                f"통과한 통합 {elsewhere['integrations_passed']}회가 남아 있습니다.")
        if state == "MISSING":
            notes.append("자동 실행 기록(automation.jsonl)에 이 Feature의 줄이 없습니다. " + kept
                         + " 자동 커밋·통합 횟수를 0회로 볼 수 없습니다. 누가 어떻게 실행했는지는 이 기록 없이 확인할 수 없습니다.")
        elif state == "PARTIAL":
            notes.append("자동 실행 기록의 일부가 없습니다: " + ", ".join(lost + [f"통합 {a}" for a in unrun]) + ". " + kept
                         + " 표시한 횟수는 로그에서 확인된 것만이며 빠진 항목을 0회로 볼 수 없습니다.")
        if not self.active and end is None:
            notes.append("종료 시각을 확인할 수 없어 이후 기록과의 경계를 정하지 못했습니다.")
        if unverified:
            notes.append(f"이 Feature의 기간에 있지만 귀속을 확인할 수 없는 승인 요청 {unverified}건은 세지 않았습니다.")
        self.gaps.extend(notes)
        self._ledger = dict(
            count, auto_commits=dict(baseline=sum(r.get("kind") == "baseline" for r in made),
                                     task=sum(r.get("kind") == "candidate" for r in made),
                                     rejected=sum(r.get("event") == "auto_commit_rejected" for r in commits.values())),
            integration_runs=dict(passed=sum(a["status"] == "PASS" for a in runs),
                                  not_passed=sum(a["status"] != "PASS" for a in runs)),
            commit_conflicts=conflicts, unverified=unverified, recorded=bool(log), outcomes=outcomes,
            evidence=evidence,
            completion=dict(recorded_phase=self.phase, final_record=bool(self.final),
                            final_approval=evidence[-1]["status"] if self.final else None),
            automation=dict(status=state, log="missing" if not path.is_file() else "present" if approval.rows(
                self.root, "automation.jsonl") else "empty", recorded_elsewhere=elsewhere, missing_keys=lost,
                missing_attempts=unrun,
                reading="auto_commits와 integration_runs는 자동 실행 기록에서 확인된 횟수다. status가 MISSING이나 PARTIAL이면 "
                        "0이나 적은 수는 실행이 없었다는 뜻이 아니라 근거가 없다는 뜻이다. recorded_elsewhere는 상태 기록에 "
                        "남은 수이며, 그것만으로 자동 실행이었는지나 누가 승인했는지를 말하지 않는다."),
            window=dict(since=self.plans[0].get("created"), until=end.isoformat() if end else None),
            reading="asked는 요청 기록이 있는 것만 센다. declined는 응답이 있고 승인이 아닌 것이며, 거절·취소·응답 미확인의 "
                    "구분은 outcomes에 있다. 완료 상태(completion)와 로그로 확인되는 승인 수는 따로 읽는다. "
                    "setup은 이 Feature 이전의 저장소 초기 설정, settings는 이 Feature 이전의 설정 변경 요청(이어서 적용과 "
                    "무효 처리 포함)이며 합계에 넣지 않는다. 자동 커밋과 통합은 계획 승인에 "
                    "따른 자동 실행이고 사람이 그때마다 승인한 것이 아니다. 감사 로그는 클라이언트의 응답과 서버 판정의 "
                    "기록이다.", notes=notes)
        return self._ledger

    # What the tools return

    def front(self):
        final, profile = self.final or {}, self.plan.get("profile")
        profile = profile if isinstance(profile, dict) else {}
        # The check command and the revision of the settings this Feature was planned under, as its plan
        # record has them. The registered settings may have been changed since.
        held = dict(test=profile.get("test"), settings_revision=profile.get("revision", 0)
                    if isinstance(profile.get("test"), list) else None)
        return dict(held, feature=self.id, phase=self.phase, meaning=MEANING.get(self.phase), active=self.active,
                    goal=self.plan.get("goal"), branch=self.plan.get("branch"), origin=self.origin,
                    origin_ref=self.plans[0].get("origin_ref"), tip=self.tip, review_id=self.review_id(),
                    ended_at=final.get("at") or (self.state.get("at") if not self.active else None),
                    official=bool(final.get("official")), merged=False)

    def unresolved(self):
        found, done = [], self.state.get("done", [])
        pending = [t for t in self.tasks() if t not in done]
        if pending:
            found.append("아직 통합하지 않은 Task: " + ", ".join(pending))
        found += [f"묶음 {w.get('batch')}의 통합 검사 실행 건수를 확인하지 못했습니다."
                  for w in self.waves if w.get("tests") is None]
        review, local = self.state.get("review"), (self.plan.get("profile") or {}).get("repo") == "local"
        if local:
            found.append("로컬 전용이라 필수 CI와 독립 평가가 없습니다. 최종 승인은 공식 채택이 아닙니다.")
        elif not (review and review.get("tip") == self.tip and review.get("verdict") == "PASS"):
            found.append("이 후보에 대한 필수 CI 확인과 독립 평가 PASS가 없습니다.")
        return found

    def summary(self, offset=0, scope="all", seen=None, brief=False):
        """Material for the final review, or for looking back at it. The first page carries the whole record."""
        self.same(seen)
        if self.active:
            require(self.tip, "아직 기준 커밋 전입니다.")
        state, done, notes = self.state, self.state.get("done", []), []
        archived = self.archived() if done else {}
        rows = {}
        for task in self.tasks():
            row = dict(state="INTEGRATED" if task in done else "PENDING", commits=self.task_commits.get(task, []))
            if task in done:
                body = _text("show", f"{self.tip}:docs/awr/{task}.md") if self.ready() else None
                row["criteria"] = re.findall(r"(?m)^- \[(AC-\d\d)\] ([^\r\n]+)", body or "")
                row["feature_test"] = archived.get(task, {}).get("lane", {}).get("local")
            rows[task] = row
        net, span = self.net(), f"{self.origin}..{self.tip}"
        review = state.get("review")
        log = [line.split("\t", 1) for line in (_text("log", "--format=%H%x09%s", span) or "").splitlines()
               ] if self.ready() else []
        page = self.page(self.origin, self.tip, offset, self.pick(scope), notes, [f["path"] for f in net]
                         ) if self.ready() else dict(
            diff="", diff_chars=0, offset=0, next_offset=None, read_through=0, complete=True)
        result = dict(
            self.front(), attributes=self.attributes(self.tip), tasks=rows,
            commits=[dict(sha=sha, subject=subject) for sha, subject in log],
            files=[f"{f['status']}\t{f['path']}" for f in net],
            integrations=[{k: w.get(k) for k in ("batch", "tasks", "base", "tip", "exit_code", "tests")}
                          for w in self.waves],
            review={k: review[k] for k in ("tip", "verdict") if k in review} if review else None,
            unresolved=self.unresolved() + notes, scope=scope, **page,
            commands=[f"git diff {self.origin}..{self.tip}", f"git log --stat {self.origin}..{self.tip}"]
            if self.tip else [])
        if offset or brief:  # Later pages are the same review: only the next part of the diff is new.
            return dict(result, gaps=list(dict.fromkeys(self.gaps)))
        history, checks = self.history(), self.checks(archived)
        by_kind = _sum(net)
        result.update(
            plan=dict(revisions=[dict(revision=p.get("revision"), base=p.get("base_sha"), added=p.get("new"),
                                      waves=p.get("waves"), waiting=p.get("waiting"), limit=p.get("limit"),
                                      approved_through=p.get("tool"), created=p.get("created"),
                                      replaces=p.get("supersedes")) for p in self.plans],
                      dependencies=self.plan.get("dependencies"), limit=self.plan.get("limit"),
                      waves_run=[dict(wave=n, batch=w.get("batch"), tasks=w.get("tasks"), base=w.get("base"),
                                      tip=w.get("tip")) for n, w in enumerate(self.waves, 1)]),
            totals=dict(commits=len(history), merges=sum(r["role"] == "merge" for r in history), files=len(net),
                        new_files=sum(f["status"] == "A" for f in net), deleted_files=sum(f["status"] == "D" for f in net),
                        added=sum(f["added"] for f in net), deleted=sum(f["deleted"] for f in net), by_kind=by_kind,
                        binary=[f["path"] for f in net if f["binary"]],
                        special=[f["path"] for f in net if f.get("special")],
                        renames=self.renames(), kind_rule=KIND_RULE,
                        basis="최초 기준과 후보 사이의 Git diff 한 번으로 센 순변경. 커밋별 수치의 합이 아니다. "
                              "이름 변경은 삭제와 추가로 센다."),
            net_files=net, history=history,
            history_reading="번호는 부모가 먼저 오는 순서이고 같은 후보에서는 늘 같다. 번호가 앞선다고 뒤 커밋의 선행 "
                            "작업인 것은 아니다. 같은 wave의 Task는 같은 기준에서 함께 출발했다. 의존 관계는 parents와 "
                            "plan.dependencies로만 읽는다.",
            revisions=self.revisions(), checks=checks, requirements=self.requirements(archived, checks),
            approvals=self.ledger(), next=self.following())
        result["gaps"] = list(dict.fromkeys(self.gaps))
        return result

    def renames(self):
        out = _text("diff", "--no-ext-diff", "--no-textconv", "-M", "--name-status", "-z", "--diff-filter=R",
                    self.origin, self.tip, "--") if self.ready() else None
        parts = (out or "").split("\0")[:-1]
        return [dict(old=parts[i + 1], new=parts[i + 2], similarity=parts[i][1:]) for i in range(0, len(parts) - 2, 3)]

    def following(self):
        if self.active and self.phase == "REVIEW":
            return dict(state="REVIEW", stop_after_showing=True,
                        say="검토 자료를 보여 준 뒤 멈춘다. 조회나 검토 요청은 최종 승인 요청이 아니다.",
                        final_approval=dict(only_when="사용자가 최종 승인을 명시적으로 요청할 때",
                                            pass_back=dict(feature=self.id, review_id=self.review_id(),
                                                           origin=self.origin, tip=self.tip)),
                        outcome="LOCAL_REVIEWED" if (self.plan.get("profile") or {}).get("repo") == "local" else "ACCEPTED")
        if self.active:
            return dict(state=self.phase, stop_after_showing=False, say="아직 진행 중인 Feature다. 최종 승인 단계가 아니다.")
        return dict(state=self.phase, stop_after_showing=True, read_only=True,
                    say="이미 끝난 Feature의 기록이다. 다시 활성화하거나 승인창을 열지 않는다.")

    def show(self, commit, offset=0, scope="all", path=None, seen=None):
        """One commit of this Feature against its real first parent. A commit outside its history is refused."""
        self.same(seen)
        require(self.ready(), "후보 커밋이나 최초 기준의 Git 객체가 없어 커밋별 내용을 보여 줄 수 없습니다. "
                + " ".join(dict.fromkeys(self.gaps)))
        history = self.history()
        if commit.isdigit() and len(commit) <= 4:
            found = [r for r in history if r["n"] == int(commit)]
            require(found, f"이 Feature의 커밋은 1번부터 {len(history)}번까지입니다.")
        else:
            found = [r for r in history if r["sha"].startswith(commit)]
            require(len(found) < 2, "같은 접두사의 커밋이 둘 이상입니다: " + ", ".join(r["short"] for r in found))
            require(found, f"{commit[:12]}은(는) {self.id}의 이력(기준 {self.origin[:7]} 이후 후보 {self.tip[:7]}까지)에 "
                    "속한 커밋이 아닙니다. 이 Feature의 커밋만 조회합니다.")
        row, notes = found[0], []
        against = row["compared_with"] or (_text("hash-object", "-t", "tree", "--stdin") or "").strip()
        paths = self.pick(scope, path, row["files"])
        page = self.page(against, row["sha"], offset, paths, notes, [f["path"] for f in row["files"]])
        body = _text("log", "-1", "--format=%b", row["sha"]) or ""
        if body.strip() and _safe(body) is None:
            notes.append("커밋 메시지 본문에 민감값으로 보이는 문자열이 있어 표시하지 않았습니다.")
        related = []
        if row.get("task"):
            patterns = self.declared(row["task"])
            for other in history:
                for f in other["files"]:
                    if f["kind"] == "tests" and awr.matches(f["path"], patterns):
                        related.append(dict(path=f["path"], commit=other["n"], sha=other["sha"], status=f["status"],
                                            where="이 커밋" if other["n"] == row["n"] else
                                            "기준 커밋" if other["role"] == "baseline" else "다른 커밋"))
            if not related:
                notes.append("이 Task 문서의 범위에 연결된 시험 파일을 Feature 이력에서 찾지 못했습니다.")
        if len(row["parents"]) > 1:
            notes.append("병합 커밋이다. 아래 diff는 첫 부모 대비 변경이고, 둘째 부모로 들어온 Task 커밋의 변경과 같은 내용이다.")
        if any(f["binary"] for f in row["files"]):
            notes.append("바이너리 파일은 내용 대신 바뀌었다는 사실만 표시된다.")
        return dict(self.front(), attributes=self.attributes(row["sha"]), commit=row, of=len(history), body=_safe(body.strip()) or None, scope=scope, path=path,
                    related_tests=related, notes=notes, gaps=list(dict.fromkeys(self.gaps)), **page)

    def status(self):
        """An ended Feature as its records have it. No Git object is needed for this."""
        state = self.state
        return dict(self.front(), ended=True, limit=self.plan.get("limit"), tasks=self.tasks(),
                    done=state.get("done", []), commits=self.task_commits,
                    integrations=[{k: w.get(k) for k in ("batch", "tasks", "tip", "exit_code", "tests")}
                                  for w in self.waves],
                    review={k: state["review"].get(k) for k in ("tip", "verdict")} if state.get("review") else None,
                    approvals=self.ledger(), gaps=list(dict.fromkeys(self.gaps)),
                    notes=["이미 끝난 Feature의 기록이다. 조회만 한다."])


def listing(root):
    """Every Feature this repository has a record of, ended or not, oldest first. Reads records only."""
    pointer, rows = root / "features" / "active.json", []
    folders = sorted(p for p in (root / "features").iterdir() if p.is_dir()) if (root / "features").is_dir() else []
    for folder in folders:
        if not TASK.fullmatch(folder.name):
            continue
        try:
            rows.append(View(root, folder.name).card())
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
            rows.append(dict(feature=folder.name, phase="UNREADABLE", active=False, created=None, ended_at=None,
                             reason=str(exc) or "기록을 읽을 수 없습니다."))
    rows.sort(key=lambda r: (r.get("created") or "", r["feature"]))
    for number, row in enumerate(rows, 1):
        row["n"] = number
    try:
        current = parse(pointer.read_bytes()).get("id") if pointer.is_file() else None
    except (ValueError, OSError, AttributeError):
        current = None
    return dict(features=rows, active=current, count=len(rows),
                reading="n은 시작한 순서다. LOCAL_REVIEWED는 로컬 검토 완료, ACCEPTED는 공식 채택 기록, CLOSED는 중단이다. "
                        "조회는 어떤 Feature도 다시 활성화하지 않는다.")
