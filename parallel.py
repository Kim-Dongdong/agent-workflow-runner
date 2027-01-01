"""One approved pair of isolated worktrees per controller. No automatic merges."""
import contextlib
import hmac
import os
import re
import secrets
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import awr
import check_runner
import dependencies
import integration
import lane_files
import programs
from approval import automate, form, listing, names
from awr import clean, create, digest, encoded, git, head, read, require, scope
from local_commit import create_commit


def now():
    return datetime.now(timezone.utc).isoformat()


def _replace(path, content):
    tmp = path.with_name(secrets.token_hex(10)+".tmp")
    create(tmp, content)
    os.replace(tmp, path)


@contextlib.contextmanager
def exclusive(root):
    """A nonblocking OS lock prevents two local MCP sessions racing the same batch."""
    root.mkdir(exist_ok=True, parents=True)
    with (root / "control.lock").open("a+b") as f:
        f.seek(0)
        if os.name == "nt":
            import msvcrt
            lock = lambda: msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            unlock = lambda: msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            lock = lambda: fcntl.flock(f, fcntl.LOCK_NB | fcntl.LOCK_EX)
            unlock = lambda: fcntl.flock(f, fcntl.LOCK_UN)
        try:
            lock()
        except OSError:
            raise ValueError("같은 저장소에서 다른 매니저가 처리 중입니다. 상태를 먼저 확인하세요.") from None
        try:
            yield
        finally:
            unlock()


def _contracts(tasks, revision=None, least=2):
    require(least <= len(tasks) <= 12 and len(tasks) == len(set(tasks))
            and all(dependencies.TASK.fullmatch(t) for t in tasks), f"중복 없는 작업 {least}~12건이 필요합니다.")
    docs = {}
    for t in sorted(tasks):
        name = f"docs/awr/{t}.md"
        p = Path(name)
        require(awr.regular(p), f"{name} 공개 기준이 필요합니다.")
        docs[t] = (git("show", f"{revision}:{name}") if revision else p.read_text(encoding="utf-8"))
    return docs


def plan(tasks):
    docs = _contracts(tasks)
    result = dependencies.analyze(docs)
    base = head()
    ready = not git("status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none")
    return dict(result, base_sha=base, clean=ready, tasks=list(docs),
                plan_id=digest(encoded([base, docs, result])))


def active(root):
    return (root / "batches" / "active.json").exists()


def start(root, tasks, plan_id, parallel_tests, ask):
    require(not active(root), "먼저 현재 병렬 작업을 확인하세요.")
    require((root / "project.json").is_file(), "저장소의 로컬 검사와 CI 설정을 먼저 확인하세요.")
    result = plan(tasks)
    require(result["plan_id"] == plan_id and result["clean"], "기준 커밋 후 계획을 다시 확인하세요.")
    require(result["can_parallel"] and len(tasks) == 2,
            "현재 기준에서 서로 독립적인 두 건만 시작할 수 있습니다. 선행 작업을 먼저 처리하세요.")
    base = result["base_sha"]
    tasks = result["tasks"]
    docs = _contracts(tasks, base)
    require(dependencies.analyze(docs)["can_parallel"], "커밋 기준으로 병렬 실행할 수 없습니다.")
    unused(root, tasks)
    profile = read(root / "project.json")
    code = secrets.token_hex(6)
    home = Path.cwd().resolve()
    folder = home.parent / (".awr-"+code)
    branches = {t: f"awr/{code}/{t}" for t in tasks}
    msg = (f"독립 작업 두 건의 구현과 로컬 검사를 시작합니다.\n{home}\n공통 기준 {base}\n"
           f"새 작업 폴더 {folder}\n{encoded(branches)}\n검사 {encoded(profile)}\n"
           + ("동시 검사 · DB, 포트, 캐시가 분리됐는지 확인하세요." if parallel_tests
              else "구현은 병렬, 테스트는 차례로 실행합니다.")
           + "\n" + "\n".join(t+"\n"+docs[t] for t in tasks))
    prompt = form("병렬 시작", names(tasks),
                  f"기준 {base[:7]} · 독립 브랜치와 작업 폴더 2개 생성",
                  "격리된 병렬 구현 허용 · 기능 검사 " + ("동시 실행" if parallel_tests else "순차 실행"),
                  [("작업 ID", ", ".join(tasks)), ("공통 기준", base[:7]), ("새 작업 폴더", folder),
                   ("브랜치", ", ".join(branches.values())),
                   ("로컬 검사", "동시 실행" if parallel_tests else "순차 실행")],
                  files="있음 · 새 작업 폴더 안에서만 수정, 원래 폴더는 그대로", detail=msg)
    require(ask(prompt) is True, "병렬 시작을 취소했습니다.")
    awr.same_head(base)
    require(not active(root) and profile == read(root / "project.json")
            and plan(tasks) == result, "승인 중 설정이나 계획이 변경됐습니다.")
    return open_batch(root, code, tasks, base, docs, profile, parallel_tests, plan_id)


def unused(root, tasks):
    require(all(not (root / t).exists() for t in tasks) and not set(tasks).intersection(awr.closed_tasks(root)),
            "이미 사용한 작업 번호가 포함됐습니다.")
    for item in root.iterdir():
        if dependencies.TASK.fullmatch(item.name):
            snapshots = sorted(item.glob("[0-9]*.json"))
            require(snapshots and read(snapshots[-1])["phase"] not in ("READY","TESTING","REVIEWING"),
                    f"{item.name} 단독 작업이 진행 중입니다. 상태를 확인하세요.")


def open_batch(root, code, tasks, base, docs, profile, parallel_tests, plan_id, feature=None):
    """Create the worktrees, branches and write keys of one assignment. The caller holds the approval:
    a form answered for this pair, or the stored plan of a Feature that this function does not judge."""
    home = Path.cwd().resolve()
    folder = home.parent / (".awr-"+code)
    branches = {t: f"awr/{code}/{t}" for t in tasks}
    run_dir = root / "batches" / code
    group = dict(id=code, created=now(), home=str(home), base=base, profile=profile,
                 tasks=tasks, branches=branches, contracts={t: digest(docs[t]) for t in tasks},
                 parallel_tests=parallel_tests, plan_id=plan_id)
    mark = {"feature": feature} if feature else {}
    create(run_dir / "plan.json", dict(group, **mark))
    create(root / "batches" / "active.json", {"id": code})
    try:
        folder.mkdir()
        for t in tasks:
            path = folder / t
            git("worktree", "add", "-q", "-b", branches[t], str(path), base)
            meta = Path(git("-C", str(path), "rev-parse", "--absolute-git-dir").strip()) / "awr-claude"
            subprofile = dict(profile, test_env=test_env(code, t))
            create(meta / "project.json", subprofile)
            state = awr.initial(t, base, subprofile, docs[t])
            create(meta / t / "00001.json", dict(state, phase="READY", at=now(), batch=code, **mark))
        b = Batch(root)
        b.base_ok()
        assignments = [b.assign(t) for t in tasks]
        create(run_dir / "ready.json", {"at": now()})
        return dict(batch=code, base_sha=base, branches=branches, assignments=assignments)
    except (OSError, ValueError, KeyError):
        raise ValueError("배정 준비 중단. 일부 로컬 브랜치가 남을 수 있습니다. 상태를 확인한 뒤 종료하세요.") from None


def test_env(code, t):
    return dict(AWR_TASK_ID=t, AWR_TEST_PHASE="integration" if t == "INTEGRATION" else "feature",
                AWR_TEST_NAMESPACE=f"awr_{code}_{t.lower().replace('-', '_')}")


class Batch:
    def __init__(self, root):
        self.root = root.resolve()
        self.pointer = self.root / "batches" / "active.json"
        self.id = read(self.pointer)["id"]
        require(re.fullmatch("[0-9a-f]{12}", self.id), "실행 ID를 확인하세요.")
        self.folder = self.pointer.parent / self.id
        self.data = read(self.folder / "plan.json")
        self.home = Path.cwd().resolve()
        self.workspace = self.home.parent / (".awr-"+self.id)
        self.tasks = self.data["tasks"]
        self.base = self.data["base"]
        self.feature = self.data.get("feature")  # A Feature wave holds one to three lanes. A pair holds two.
        require(self.data["id"] == self.id and self.data["home"] == str(self.home)
                and len(set(self.tasks)) == len(self.tasks) and
                len(self.tasks) in ((1, 2, 3) if self.feature else (2,)) and
                all(dependencies.TASK.fullmatch(t) for t in self.tasks), "작업 소유 정보가 다릅니다.")

    def base_ok(self):
        require(self.home == Path.cwd().resolve() and self.data["profile"] == read(self.root / "project.json"),
                "기준 프로젝트 또는 검사 설정 불일치")
        awr.same_head(self.base)

    @contextlib.contextmanager
    def lane(self, task):
        # The stdio server dispatches serially. Parallel tests run in separate
        # processes with their own cwd. Threads never enter this context.
        require(task in self.tasks and Path.cwd().resolve() == self.home, "작업 배정 불일치")
        path = self.workspace / task
        require(path.is_dir() and path.resolve() == path, "작업 사본이 없거나 이동했습니다.")
        common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir").strip()).resolve()
        try:
            os.chdir(path)
            require(Path(git("rev-parse", "--show-toplevel").strip()).resolve() == path
                    and Path(git("rev-parse", "--path-format=absolute", "--git-common-dir").strip()).resolve() == common
                    and git("symbolic-ref", "--short", "HEAD").strip() == self.data["branches"][task],
                    "작업 폴더, 브랜치 또는 저장소가 바뀌었습니다.")
            meta = Path(git("rev-parse", "--absolute-git-dir").strip()) / "awr-claude"
            files = sorted((meta / task).glob("[0-9]*.json"))
            require(files and all(p.name == f"{i:05d}.json" for i, p in enumerate(files, 1)),
                    "작업 기록이 누락됐습니다.")
            state = read(files[-1])
            expected = dict(self.data["profile"], test_env=test_env(self.id, task))
            require(state["task"] == task and state["base_sha"] == self.base and state["batch"] == self.id
                    and expected == state["profile"] == read(meta / "project.json")
                    and digest(state["criteria"]) == state["criteria_hash"] == self.data["contracts"][task],
                    "작업 기준·설정·실행 기록이 일치하지 않습니다.")
            yield state
        finally:
            os.chdir(self.home)

    def pair(self, candidates):
        return " + ".join(f"{t} {candidates[t][:7]}" for t in self.tasks)

    def rows(self, candidates):
        return [("작업 ID", ", ".join(self.tasks)), ("배정 ID", self.id), ("후보", self.pair(candidates))]

    def lease_file(self, t):
        return self.folder / (t+".lease")

    def assign(self, t, ask=None):
        with self.lane(t) as state:
            require(state["phase"] == "READY" and state["work_sha"] == head(), "재배정 가능한 상태가 아닙니다.")
            files = scope(state)
            if ask is not None:
                require(ask(form(
                    "작업 재배정", t, f"기존 작업 폴더와 변경 내용 유지 · 현재 변경 파일 {len(files)}개",
                    "이전 작업 키 폐기 · 새 작업자에게 쓰기 권한 부여",
                    [("작업 ID", t), ("배정 ID", self.id), ("현재 변경", listing(files) or "없음")],
                    files="있음 · 새 작업자가 이어서 수정",
                    detail=f"{t}의 이전 작업 키를 폐기하고 현재 파일부터 다시 맡깁니다.\n"
                           f"이전 작업자가 종료됐는지 확인하세요.\n{encoded(files)}")) is True, "재배정 취소")
            else:
                if state["mode"] == "implement":
                    clean()
            token = secrets.token_hex(20)
            initial = awr.changes(state)
            if ask is not None and self.lease_file(t).is_file():
                old = read(self.lease_file(t))
                if old["attempt"] == state["fixes"]:
                    initial = old["initial_hash"]
            _replace(self.lease_file(t), {"hash": digest(token), "attempt": state["fixes"],
                                         "initial_hash": initial, "done": False})
            return dict(task=t, batch=self.id, lease=token, base_sha=self.base, mode=state["mode"],
                        criteria=state["criteria"], ticket=state["ticket"], existing_changes=files)

    def access(self, op, args):
        t = args["task"]
        with self.lane(t) as state:
            record = read(self.lease_file(t))
            require(state["phase"] == "READY" and state["fixes"] == record["attempt"]
                    and head() == state["work_sha"] and not record["done"]
                    and hmac.compare_digest(digest(args["lease"]), record["hash"]),
                    "할당 키가 만료됐거나 다른 작업의 요청입니다.")
            if op == "done":
                require(scope(dict(state, base_sha=state["work_sha"])), "실제 변경이 없습니다.")
                fp = awr.changes(state)
                require(fp != record.get("initial_hash"), "작업자가 제출한 새 변경이 없습니다.")
                _replace(self.lease_file(t), dict(record, done=True, fingerprint=fp))
                return dict(task=t, submitted=True)
            return lane_files.access(Path.cwd(), state, op,
                                     {k:v for k,v in args.items() if k not in ("task","lease")})

    def status(self):
        rows = {}
        for t in self.tasks:
            try:
                with self.lane(t) as state:
                    row = {k: state[k] for k in ("phase", "mode", "fixes", "at", "local", "candidate", "launch")
                           if k in state}
                    row.update(head=head(), changes=scope(state), branch=self.data["branches"][t],
                               uncommitted=scope(dict(state, base_sha=head())), working_dir=str(Path.cwd()))
                    if state["phase"] == "READY":
                        row["submitted"] = read(self.lease_file(t))["done"]
                    rows[t] = row
            except (KeyError, ValueError, OSError):
                rows[t] = {"phase": "BLOCKED", "reason": "작업 범위 또는 기록, 브랜치와 폴더를 확인하세요."}
        try:
            self.base_ok()
            fresh = True
        except (ValueError, OSError):
            fresh = False
        result = self.folder / "integration.json"
        previous = read(result) if result.exists() else None
        matches = bool(fresh and previous and all(
            row.get("phase") in ("TESTED", "PASS") and not row.get("uncommitted")
            and row.get("head") == previous["candidates"].get(t) for t,row in rows.items()))
        return dict(batch=self.id, base_sha=self.base, base_current=fresh,
                    initialized=(self.folder/"ready.json").exists(), lanes=rows,
                    last_integration=previous, matches_last_integration=matches,
                    accepted=(self.folder/"accepted.json").exists(), parallel_tests=self.data["parallel_tests"],
                    **({"feature": self.feature} if self.feature else {}))

    def tests(self):
        ready, seen, absent = [], {}, []
        for t in self.tasks:
            with self.lane(t) as s:
                if s["phase"] != "READY":
                    continue
                record = read(self.lease_file(t))
                require(record["done"] and record["attempt"] == s["fixes"]
                        and record["fingerprint"] == awr.changes(s), "두 작업의 제출과 변경 내용을 확인하세요.")
                ready.append(t)
                seen[t] = s["at"]
                try:  # The same look a lane check takes, from inside that lane, before any of them runs.
                    check_runner.resolve(s["profile"]["test"], avoid=[self.home])
                except check_runner.NotStarted as stop:
                    absent.append(f"{t}: {check_runner.describe(stop.record())}")
        require(ready, "새로 제출한 작업이 없습니다. 진행 중인 검사는 반복하지 않습니다.")
        require(not absent, "어떤 작업의 검사도 시작하지 않았습니다. " + " ".join(absent) + check_runner.RETRY)
        handed = programs.handover(os.environ)  # Each lane's process uses this Git and does not search.

        def execute(t):
            cmd = [sys.executable, "-B", str(Path(__file__).resolve()), self.id, t]
            try:
                process = subprocess.Popen(cmd, cwd=self.workspace / t, stdin=subprocess.DEVNULL,
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=handed)
            except OSError:
                return None, False  # No process was created, so this lane's check cannot have run.
            try:
                return check_runner.wait(process), True
            except (OSError, subprocess.SubprocessError):
                return None, True

        with ThreadPoolExecutor(max_workers=len(self.tasks) if self.data["parallel_tests"] else 1) as pool:
            outcome = dict(zip(ready, pool.map(execute, ready)))
        # A lane's process had no usable Git, and neither has this one: the file itself is gone. The
        # records cannot be read without Git, so nothing is said about them. The reason is what is known.
        require(not (any(code == check_runner.TOOL for code, _ in outcome.values()) and not programs.path("git")),
                "검사 도중 Git을 쓸 수 없게 됐습니다. 각 작업의 검사가 실행됐는지는 이 요청에서 확인하지 "
                "못했습니다. " + programs.GIT_GONE)
        status = self.status()
        status["check_exit"] = {t: code for t, (code, _) in outcome.items()}
        notes = {}
        for t, (code, created) in outcome.items():
            note = self.unstarted(t, code, created, status["lanes"][t], seen[t])
            if note:
                notes[t] = note
        if notes:
            status["check_notes"] = notes
        return status

    def unstarted(self, t, code, created, row, seen):
        """Why a lane's check did not run, only when the lane's own record agrees that it did not.

        A lane that reports "not started" while its record says otherwise, and a lane whose check process
        gave no exit code, are reported as unclear and left exactly as they are."""
        idle = row.get("phase") == "READY" and row.get("at") == seen
        if not created and idle:
            return dict(stage="child", started=False, reason=(
                "이 작업의 검사 프로세스를 만들지 못해 검사를 시작하지 않았습니다." + check_runner.RETRY))
        if code == check_runner.OUTPUT and idle:  # The lane's own process said which preparation failed.
            why = check_runner.describe(dict(program=self.data["profile"]["test"][0], kind="output"))
            return dict(stage="prepare", started=False, reason=why + check_runner.RETRY)
        if code == check_runner.TOOL and idle:  # The lane's own process could not use the Git handed to it.
            return dict(stage="prepare", started=False, reason=(
                "이 작업의 검사 프로세스가 Git을 쓸 수 없어 검사를 시작하지 않았습니다. " + programs.GIT_GONE))
        if code == check_runner.EXIT["prepare"] and idle:
            with self.lane(t) as s:
                test = s["profile"]["test"]
                try:
                    check_runner.resolve(test, avoid=[self.home])
                    why = f"검사 실행 파일 `{test[0]}`을(를) 실행할 준비를 하지 못해 검사를 시작하지 않았습니다."
                except check_runner.NotStarted as stop:
                    why = check_runner.describe(stop.record())
            return dict(stage="prepare", started=False, reason=why + check_runner.RETRY)
        launch = row.get("launch")
        if (code == check_runner.EXIT["spawn"] and row.get("phase") == "READY" and row.get("at") != seen
                and isinstance(launch, dict) and launch.get("stage") == "spawn"):
            return dict(stage="spawn", started=False, reason=check_runner.describe(launch) + check_runner.RETRY)
        # A check that ran left its result in the lane's record during this request. That record is the
        # answer whatever the process ended with (a failed check ends it with 1), and no note is needed.
        if code is not None and row.get("at") != seen and row.get("phase") in ("TESTED", "LOCAL_FAILED"):
            return None
        # Everything else is a combination this server cannot explain. It is never called "not started".
        return dict(stage="unknown", started=None, reason=(
            "검사 프로세스의 결과를 확인하지 못했습니다. 실행됐는지 알 수 없어 기록을 그대로 두었습니다. "
            "다시 요청하기 전에 이 작업의 상태를 확인하세요."))

    def evidence(self, check_ci):
        self.base_ok()
        # Inside a Feature the tasks are not reviewed one by one. The whole Feature is, at the end.
        local = self.data["profile"]["repo"] == "local" or bool(self.feature)
        candidates, receipts, reports, touched = {}, {}, {}, set()
        for t in self.tasks:
            with self.lane(t) as s:
                require(s["phase"] == ("TESTED" if local else "PASS"),
                        f"{t} 독립 평가 또는 로컬 검사가 완료되지 않았습니다.")
                clean()
                sha = head()
                require(s["work_sha"] != sha and s["local"]["exit_code"] == 0,
                        f"{t}의 검사한 내용을 새 후보에 커밋하세요.")
                git("merge-base", "--is-ancestor", s["work_sha"], sha)
                paths = {dependencies.path_key(p) for p in scope(s, sha)}
                require(paths and not paths.intersection(touched), "후보별 실제 변경 경로가 겹치거나 비어 있습니다.")
                touched.update(paths)
                require(s["tested_hash"] == awr.changes(s), f"{t} 검사 후 변경이 발견됐습니다.")
                candidates[t] = sha
                if not local:
                    awr.check_report(s, sha)
                    ci = s["ci"]
                    require(all(c["pr"] != ci["pr"] for c in receipts.values()), "각각의 PR이 필요합니다.")
                    if check_ci:
                        require(awr.verify(s["profile"], ci["pr"], sha) == ci,
                                f"{t} 평가 후 필수 CI 근거가 바뀌었습니다.")
                    receipts[t] = ci
                    reports[t] = digest(encoded(s["report"]))
                awr.same_head(sha)
        require(len(set(candidates.values())) == len(self.tasks), "두 후보가 같을 수 없습니다.")
        self.base_ok()
        return dict(base_sha=self.base, candidates=candidates, ci=receipts, reports=reports)

    def integrate(self, ask):
        result = self.folder / "integration.json"
        previous = read(result) if result.exists() else {}
        require(previous.get("status") != "RUNNING", "이전 통합 검사의 종료가 불분명합니다. 상태를 확인하세요.")
        frozen = self.evidence(False)
        require(not (previous.get("status") in ("PASS", "LOCAL_PASSED")
                     and previous["candidates"] == frozen["candidates"]), "이미 검증한 후보입니다.")
        profile = self.data["profile"]
        require(ask(form(
            "통합 검증", names(self.tasks),
            f"후보 {self.pair(frozen['candidates'])} · 임시 저장소에서 결합",
            "통합 검사 실행 · " + ("" if profile["repo"] == "local" else "CI 상태 조회 · ") + "원본 브랜치 병합 없음",
            self.rows(frozen["candidates"]) + [("공통 기준", self.base[:7]), ("검사 명령", " ".join(profile["test"]))],
            files="없음 · 원래 저장소와 브랜치에 병합하지 않음",
            sends="없음" if profile["repo"] == "local" else "없음 · CI 상태 조회만",
            detail="두 후보를 별도 임시 저장소에서 합쳐 사용자 권한으로 통합 검사합니다.\n"
                   f"기준 {self.base}\n{encoded(frozen['candidates'])}\n{encoded(profile['test'])}\n"
                   "원래 저장소의 브랜치에는 병합하지 않습니다.")) is True, "통합 검사 취소")
        require(self.evidence(True) == frozen, "통합 승인 중 후보가 바뀌었습니다.")
        attempt = secrets.token_hex(8)
        _replace(result, dict(frozen, status="RUNNING", at=now(), attempt=attempt))
        receipt = integration.integrate(self.base, frozen["candidates"], profile["test"],
                                        test_env(self.id, "INTEGRATION"))
        try:
            require(receipt["candidates"] == frozen["candidates"] and receipt["base_sha"] == self.base
                    and self.evidence(True) == frozen, "후보·검사 근거 불일치")
        except (KeyError, OSError, ValueError, subprocess.SubprocessError):
            receipt.update(status="BLOCKED", reason="통합 중 기준·후보 또는 필수 CI가 바뀌었거나 확인할 수 없습니다.")
        if receipt["status"] == "PASS" and profile["repo"] == "local":
            receipt.update(status="LOCAL_PASSED", reason="로컬 통합 검사만 통과했습니다. 독립 평가와 채택은 제외됩니다.")
        final = dict(receipt, ci=frozen["ci"], reports=frozen["reports"], at=now(), attempt=attempt)
        create(self.folder / ("integration-"+attempt+".json"), final)
        _replace(result, final)
        return final

    def accept(self, ask):
        require(self.data["profile"]["repo"] != "local", "로컬 통합 확인만 가능합니다.")
        result = self.folder / "integration.json"
        record = read(result)
        require(record["status"] == "PASS" and record["exit_code"] == 0 and record["merged_tree"]
                and record == read(self.folder / ("integration-"+record["attempt"]+".json")),
                "두 후보의 유효한 통합 검사 통과 기록이 필요합니다.")
        frozen = self.evidence(False)
        require(all(record[k] == v for k,v in frozen.items()), "통합 후 후보 또는 평가 근거가 달라졌습니다.")
        details = []
        for t in self.tasks:
            with self.lane(t) as state:
                details.append(t+"\n"+state["criteria"]+"\n"+encoded(state["report"]))
        require(ask(form(
            "병렬 채택", names(self.tasks),
            f"후보 {self.pair(frozen['candidates'])} · 평가·통합 결과 확인 · 최신 CI 재확인",
            "로컬 채택 기록 · 원격 병합 없음",
            self.rows(frozen["candidates"]) + [("통합 결과", record["status"])], files="없음",
            sends="없음 · CI 상태 조회만", adopts="있음 · 로컬 기록만, 병합하지 않음",
            detail="두 기능의 독립 평가와 통합 결과를 검토하세요. 최신 CI 확인 후 로컬 채택만 기록합니다.\n"
                   +encoded(record)+"\n"+"\n".join(details))) is True, "일괄 채택 취소")
        require(self.evidence(True) == frozen and read(result) == record, "승인 중 후보 또는 근거가 변경됐습니다.")
        receipt = dict(batch=self.id, at=now(), integration=record, accepted=True, merged=False)
        create(self.folder / "accepted.json", receipt)
        return receipt

    def close(self, ask):
        accepted = (self.folder/"accepted.json").is_file()
        require(ask(form(
            "병렬 종료", self.id,
            f"{names(self.tasks)} · 배정 종료 및 작업 키 폐기 · 로컬 채택 {'있음' if accepted else '없음'}",
            "브랜치·작업 폴더·실행 기록 유지 · 삭제 없음",
            [("작업 ID", ", ".join(self.tasks)), ("배정 ID", self.id),
             ("로컬 채택 기록", "있음" if accepted else "없음"), ("작업 폴더", self.workspace)],
            files="없음 · 브랜치·작업 폴더·기록 유지",
            adopts="없음 · 새로 기록하지 않음",
            detail=f"{self.id} 배정을 종료하고 작업 키를 폐기합니다. 진행 중인 작업을 먼저 확인하세요.\n"
                   f"로컬 채택 기록 {accepted}\n{encoded(self.data['branches'])}\n"
                   f"브랜치·작업 폴더·기록을 유지합니다.\n{self.workspace}")) is True, "종료 취소")
        self.archive()
        return dict(closed=self.id, accepted=accepted, merged=False, branches=self.data["branches"],
                    workspace=str(self.workspace), records=str(self.folder))

    def archive(self, **outcome):
        """End the assignment. Branches, worktrees and records stay. Write keys stop working."""
        require(read(self.pointer) == {"id": self.id}, "진행 중인 배정이 달라졌습니다.")
        _replace(self.folder/"summary.json", dict(self.status(), closed_at=now(), **outcome))
        os.replace(self.pointer, self.folder / "closed.json")

    def single(self, op, args, ask):
        t = args["task"]
        if op == "review":
            for other in self.tasks:
                if other != t:
                    with self.lane(other) as s:
                        require(s.get("ci", {}).get("pr") != args["pr"], "두 기능에 같은 PR을 지정할 수 없습니다.")
        with self.lane(t) as s:
            if op == "commit":
                require(args["kind"] == "candidate", "현재 후보만 커밋할 수 있습니다.")
                return create_commit(t, "candidate", args["files"], ask)
            failed = False
            result = self.folder / "integration.json"
            if op == "fix" and result.exists():
                prior = read(result)
                failed = prior["status"] == "TEST_FAILED" and prior["candidates"].get(t) == head()
            awr.run(SimpleNamespace(op=op, **args), ask=ask, integration_failure=failed, batch=self.id)
            if op == "review":
                return awr.run(SimpleNamespace(op="status", task=t), ask=ask)
        return self.assign(t)


def manage(root, op, args, ask):
    if op == "batch_start":
        return start(root, **args, ask=ask)
    if op == "batch_baseline":
        require(not active(root), "병렬 실행 중 기준을 변경할 수 없습니다.")
        tasks = plan(args["tasks"])["tasks"]
        return create_commit(tasks[0], "baseline", args["files"], ask, group=tasks)
    require(active(root), "진행 중인 병렬 작업이 없습니다.")
    b = Batch(root)
    if op == "batch_status":
        return b.status()
    if op == "batch_close":
        return b.close(ask)
    if op == "status":
        if args["task"] not in b.tasks:
            return awr.run(SimpleNamespace(op=op, **args), ask=ask)
        with b.lane(args["task"]):
            return awr.run(SimpleNamespace(op=op, **args), ask=ask)
    require((b.folder/"ready.json").is_file() and not (b.folder/"accepted.json").exists(),
            "초기화되지 않았거나 채택이 끝난 배정입니다. 상태를 확인하세요.")
    # A Feature wave is committed, integrated and ended by the Feature, under its approved plan.
    require(not b.feature or op in ("batch_reassign", "batch_test", "fix") or op.startswith("lane_"),
            "Feature의 묶음입니다. 커밋·통합·종료는 Feature 도구로 진행하세요.")
    b.base_ok()
    if op.startswith("lane_"):
        result = b.access(op[5:], args)
        if b.feature:  # Times and names only. They show whether the workers' activity overlapped.
            automate(root, "lane", feature=b.feature, batch=b.id, task=args["task"], op=op[5:])
        return result
    if op == "batch_reassign":
        return b.assign(args["task"], ask)
    if op == "batch_test":
        return b.tests()
    if op == "batch_integrate":
        return b.integrate(ask)
    if op == "batch_accept":
        return b.accept(ask)
    require(op in ("commit", "review", "fix"), "병렬 배정 중입니다. 작업별 상태와 통합 절차를 확인하세요.")
    return b.single(op, args, ask)


if __name__ == "__main__":
    # A child process runs in its own worktree. The parent holds the controller
    # lock across the entire group and has checked both submissions.
    require(len(sys.argv) == 3 and re.fullmatch("[0-9a-f]{12}", sys.argv[1])
            and dependencies.TASK.fullmatch(sys.argv[2]), "병렬 검사 인자가 다릅니다.")
    try:  # This folder is a task's own. Git is the one the parent uses, and it is never searched for here.
        programs.adopt(os.environ)
    except ValueError:
        sys.exit(check_runner.TOOL)  # Nothing was recorded. The parent reads this with the lane's record.
    try:
        awr.run(SimpleNamespace(op="test", task=sys.argv[2]), batch=sys.argv[1])
    except check_runner.NotStarted as stop:
        sys.exit(check_runner.exit_code(stop))  # The parent reads this together with the lane's record.
