"""One approved Feature. Its Tasks run in waves, commit themselves locally and are reviewed once, as a whole.

The plan is approved once, through the usual form. After that the server, not the model, decides
whether an automatic step is still inside that stored plan. Nothing here pushes, merges or deletes."""
import os
import re
import secrets
import subprocess
from datetime import datetime
from pathlib import Path

import approval
import awr
import dependencies
import feature_view
import integration
import parallel
import programs
from approval import form, listing, names, tail
from assessment import reject_sensitive
from awr import clean, create, digest, encoded, git, head, read, require
from local_commit import _snapshot, auto_commit, differences, receipt

CONVENTIONAL = r"(?:feat|fix|docs|style|refactor|perf|test|build|ci|chore|revert)(?:\([\w./-]+\))?!?: \S.*"
PAGE, DIFF = feature_view.PAGE, feature_view.DIFF
UNCLEAR = ("이전 자동 커밋 시도의 결과를 확정할 수 없어 멈췄습니다. 파일과 커밋은 그대로 두었습니다. "
           "선택지: 작업 폴더에서 git status와 git log -1로 실제 상태를 확인한 뒤 다시 요청하거나, "
           "작업자를 재배정하거나, Feature를 중단하세요. 되돌리기와 덮어쓰기는 하지 않습니다.")
DRIFT = ("계획 승인 뒤 기준 파일이 바뀌었습니다: {}. 기준 커밋, Task 배정, 구현을 시작하지 않았습니다. "
         "승인한 내용으로 되돌린 뒤 다시 요청하거나, 지금 내용으로 계획을 다시 승인받으세요"
         "(같은 Task와 현재 기준 파일 목록으로 계획 변경 요청).")
RECOVERY = {
    "CONFLICT": "Feature 브랜치는 마지막으로 검증한 결과 그대로입니다. 충돌한 Task의 결함 한 건을 수정 허가로 "
                "고친 뒤 다시 통합하거나, Feature를 중단하고 계획을 다시 세우세요.",
    "TEST_FAILED": "Feature 브랜치는 마지막으로 검증한 결과 그대로입니다. 재현한 결함 한 건을 수정 허가로 "
                   "고치고 검사와 자동 커밋을 거쳐 다시 통합하세요.",
    "BLOCKED": "코드 결함으로 단정하지 마세요. 상태를 조회해 원인을 확인한 뒤 다시 요청하거나 Feature를 중단하세요.",
}


def active(root):
    return (root / "features" / "active.json").exists()


def _quiet(*args):
    return subprocess.run(["git", *args], executable=programs.git(), stdin=subprocess.DEVNULL,
                          capture_output=True)


def _branch():
    return _quiet("symbolic-ref", "-q", "--short", "HEAD").stdout.decode("utf-8").strip() or None


def _changed():
    out = git("status", "--porcelain=v1", "--no-renames", "-z", "--untracked-files=all",
              "--ignore-submodules=none")
    return sorted(line[3:] for line in out.split("\0")[:-1])


def rule(pattern, source):
    """The commit subject format that the plan approval covers. The server checks every message against it."""
    pattern = CONVENTIONAL if pattern == "conventional" else pattern
    try:
        empty = re.fullmatch(pattern, "")
    except re.error:
        raise ValueError("커밋 제목 규칙이 올바른 정규식이 아닙니다.") from None
    require(len(pattern) <= 300 and not empty, "커밋 제목 규칙은 300자 이하이고 빈 제목을 허용하지 않아야 합니다.")
    return dict(pattern=pattern, source=source)


def message_ok(agreed, message):
    lines = message.split("\n")
    require(len(lines[0]) <= 120 and re.fullmatch(agreed["pattern"], lines[0])
            and (len(lines) == 1 or not lines[1]) and "\n\n\n" not in message
            and all(line == line.rstrip() for line in lines) and message == message.strip()
            and not re.search(r"[\x00-\x09\x0b-\x1f\x7f]", message),
            "커밋 메시지가 승인한 규칙과 다릅니다. 첫 줄은 120자 이하로 승인한 형식을 따르고, "
            "본문은 빈 줄 하나 뒤에 씁니다. 규칙: " + agreed["pattern"])
    reject_sensitive(message)


def stored_ok(agreed, message):
    """The message as Git kept it. A hook may reword it or add a body, inside the approved rule."""
    lines = message.split("\n")
    return bool(len(lines[0]) <= 120 and re.fullmatch(agreed["pattern"], lines[0])
                and (len(lines) == 1 or not lines[1]))


def _safe(text):
    """Text for the audit file, or None when it looks like it holds a secret."""
    try:
        reject_sensitive(text)
    except ValueError:
        return None
    return text if len(text) <= 2000 else text[:2000]


def _blobs(files):
    """What Git would store for each file now, so line-ending conversion and attributes count as Git counts them."""
    found = {}
    for name in files:
        plain = all(re.fullmatch(r"[\w@][\w@.+-]*", part) for part in name.split("/"))
        done = _quiet("hash-object", "--", name) if plain and Path(name).is_file() else None
        found[name] = done.stdout.decode("ascii").strip() if done and not done.returncode else None
    return found


def _drift(approved):
    """Differences between the working files and the files an approval covered, by name."""
    now = _changed()
    found = [f"추가됨 {f}" for f in now if f not in approved]
    current = _blobs(sorted(approved))
    for name in sorted(approved):
        if current[name] is None or name not in now:
            found.append(f"없어짐 {name}")
        elif current[name] != approved[name]:
            found.append(f"내용 변경 {name}")
    return found


def _landed(evidence, now):
    """The commit below HEAD that a cut attempt left: first after its recorded parent, with exactly its files."""
    chain = _quiet("rev-list", "--ancestry-path", f"{evidence['head']}..{now}").stdout.decode("ascii").split()
    if len(chain) < 2:
        return None
    sha, files = chain[-1], sorted(evidence["files"])
    names = _quiet("diff", "--name-only", "--no-renames", "-z", evidence["head"], sha, "--").stdout.decode("utf-8")
    stored = dict(line.split("\t")[::-1] for line in _quiet(
        "ls-tree", "-r", "-z", sha, "--", *files).stdout.decode("utf-8").split("\0")[:-1])
    same = all(stored.get(f, "").split()[-1:] == [evidence["blobs"][f]] for f in files)
    return sha if sorted(names.split("\0")[:-1]) == files and same else None


def _frozen(draft):
    """The exact files a baseline commit will take. A hook may have refused an earlier try after staging."""
    task, files, group = draft["new"][0], draft["baseline"]["files"], draft["new"]
    try:
        return _snapshot(task, "baseline", files, group=group)
    except ValueError as first:
        try:
            return _snapshot(task, "baseline", files, staged=True, group=group)
        except ValueError:
            raise first from None


def _mark(body):
    """A contract is the same whether the working file has CRLF or the commit has LF."""
    return digest(body.replace("\r\n", "\n"))


def _declared(body):
    found = {}
    for tag, value in re.findall(r"(?m)^" + dependencies.FIELD.pattern + r"\r?$", body):
        found.setdefault(tag, []).append(value)
    return found


def _draft(root, spec, done=(), carried=()):
    """Everything an approval will cover, derived from the files as they are now. Read-only."""
    require((root / "project.json").is_file(), "저장소의 로컬 검사와 CI 설정을 먼저 등록하세요.")
    profile = read(root / "project.json")
    cap = profile.get("feature_limit", 3)
    require(spec["limit"] <= cap, f"이 프로젝트의 동시 구현 상한은 {cap}건입니다.")
    new, files = sorted(spec["tasks"]), sorted(spec["files"])
    require(spec["feature"] not in new and not set(new) & (set(done) | set(carried))
            and len(set(files)) == len(files), "Feature ID와 Task ID, 기준 파일 목록이 서로 겹치지 않아야 합니다.")
    docs = parallel._contracts(new, least=1)
    if carried:
        docs.update(parallel._contracts(sorted(carried), head(), least=1))
    result = dependencies.analyze(docs, spec["limit"], done, least=1)
    message_ok(spec["commit"], spec["baseline_message"])
    draft = dict(feature=spec["feature"], goal=spec["goal"], base_sha=head(), tasks=sorted(docs), new=new,
                 waves=result["waves"], dependencies=result["dependencies"], conflicts=result["conflicts"],
                 waiting=dependencies.waiting(docs, spec["limit"], done), limit=spec["limit"],
                 parallel_tests=spec["parallel_tests"], commit=spec["commit"],
                 baseline=dict(files=files, message=spec["baseline_message"], blobs=_blobs(files)),
                 scopes={t: _declared(docs[t]) for t in sorted(docs)}, test=profile["test"], repo=profile["repo"])
    draft["plan_id"] = digest(encoded([draft, docs, profile]))
    return draft, docs, profile


def preview(root, args):
    spec = dict(args, commit=rule(args["commit_pattern"], args["commit_source"]))
    draft, docs, profile = _draft(root, spec)
    branch, blockers = "awr/feature/" + draft["feature"], []
    if parallel.active(root):
        blockers.append("진행 중인 병렬 배정이 있습니다.")
    if active(root):
        blockers.append("진행 중인 Feature가 있습니다.")
    if (root / "features" / draft["feature"]).exists():
        blockers.append("이미 사용한 Feature ID입니다.")
    try:
        parallel.unused(root, draft["tasks"])
    except ValueError as exc:
        blockers.append(str(exc))
    changed = _changed()
    if changed != draft["baseline"]["files"]:
        blockers.append("작업 폴더의 변경이 기준 파일 목록과 다릅니다. 현재 변경: " + (listing(changed, 8) or "없음"))
    if not _quiet("show-ref", "--verify", "--quiet", "refs/heads/" + branch).returncode:
        blockers.append(f"{branch} 브랜치가 이미 있습니다.")
    return dict(draft, branch=branch, origin_ref=_branch(), blockers=blockers), docs, profile


def _order(draft):
    lines = []
    for number, wave in enumerate(draft["waves"], 1):
        after = sorted({d for t in wave for d in draft["dependencies"][t]})
        lines.append(f" {number}) {' + '.join(wave)}" + (f"   (선행: {', '.join(after)})" if after else ""))
    return lines


def _terms(kind, draft, docs, what, impact, covered):
    """The plan approval names its whole content and exactly what will then run without further forms."""
    base, files = draft["base_sha"][:7], draft["baseline"]["files"]
    remote = draft["repo"] != "local"
    detail = ["이 승인 한 번에 포함되는 자동 실행", *covered,
              f" · 기준 문서와 공개 시험 {len(files)}개를 Feature 브랜치에 로컬 커밋: {draft['baseline']['message']}"
              if files else " · 기준 문서는 이미 커밋돼 있어 새 기준 커밋 없음",
              f" · 묶음마다 Task별 브랜치와 작업 폴더 생성 (동시에 최대 {draft['limit']}건)",
              " · Task 구현, 기능 검사, 통과한 변경의 자동 로컬 커밋 (아래 커밋 규칙)",
              " · 묶음의 모든 후보를 합친 통합 검사, 통과한 결과의 Feature 브랜치 반영, 다음 묶음 시작",
              "", "포함되지 않아 그때마다 따로 승인받는 것",
              *([" · 외부 전송(Codex 독립 평가)"] if remote else []),
              " · 실패한 검사의 수정 허가, 작업자 재배정, Feature 중단",
              " · Task 추가",
              " · 기준 커밋 전에 기준 파일이 바뀐 경우의 재승인 (같은 Task 목록. 기준 문서의 편집 범위 포함)",
              " · 기능 전체의 최종 승인",
              *(["", "독립 평가를 요청하면 먼저 필수 CI를 조회합니다. 조회 전용이며 승인 없이 실행됩니다.",
                 "Codex로 평가 자료를 보내기 전에 별도 승인을 받고, 승인 뒤 CI와 후보를 다시 확인합니다."] if remote
                else ["", "로컬 전용 프로젝트는 독립 평가를 제공하지 않습니다."]),
              "", "이 Feature에서 바꿀 수 없는 것", " · 검사 명령, 커밋 규칙, 동시 구현 상한",
              "   커밋 규칙과 상한은 이 Feature를 끝내고 새로 계획할 때 정합니다. 검사 명령은 저장소에 등록한 값이라 "
              "Feature를 끝낸 뒤 설정 변경을 승인받아야 바뀝니다.",
              "", "하지 않는 것", " · 원격 푸시, PR 생성, 병합, 배포, 브랜치·작업 폴더 삭제",
              "   여기서 병합은 원래 브랜치·원격 브랜치로의 병합입니다. 묶음 통합은 Feature 브랜치 안에서만 합니다.",
              "", "실행 순서", *_order(draft)]
    if draft["waiting"]:
        detail += ["", "함께 시작하지 않는 이유"] + [
            f" · {t}: " + " / ".join(r["detail"] for r in why) for t, why in draft["waiting"].items()]
    detail += ["", f"요구사항  {draft['goal']}", f"검사 명령  {' '.join(draft['test'])}",
               f"커밋 규칙  {draft['commit']['pattern']}  (근거: {draft['commit']['source']})",
               "기준 파일  " + (", ".join(files) or "없음")]
    for t in draft["tasks"]:
        detail += ["", f"== {t} ==" + ("" if t in draft["new"] else "  (이전 승인 그대로)")] + [
            f"{tag}  {', '.join(values)}" for tag, values in draft["scopes"][t].items()] + [docs[t].rstrip()]
    return form(
        kind, draft["feature"], what, impact,
        [("Feature ID", draft["feature"]), ("요구사항", draft["goal"]), ("기준", base),
         ("Task", ", ".join(draft["tasks"])), ("실행 순서", "  ".join(line.strip() for line in _order(draft))),
         ("동시 구현 상한", f"{draft['limit']}건"),
         ("기능 검사", "동시 실행" if draft["parallel_tests"] else "순차 실행"),
         ("검사 명령", " ".join(draft["test"])), ("커밋 규칙", draft["commit"]["pattern"]),
         ("예상 외부 작업", "없음 · 독립 평가 요청 시 CI 조회 후 전송은 별도 승인" if remote else "없음 · 로컬 전용")],
        files="있음 · Feature 브랜치와 Task별 작업 폴더에서만. 원래 브랜치는 그대로",
        sends="없음 · 독립 평가는 별도 승인" if remote else "없음 · 로컬 전용은 독립 평가 미제공", adopts="없음 · 기능 최종 승인은 별도", detail="\n".join(detail))


def start(root, args, ask):
    args = dict(args)
    plan_id = args.pop("plan_id")

    def draw():
        draft, docs, profile = preview(root, args)
        files = draft["baseline"]["files"]
        frozen = _snapshot(draft["tasks"][0], "baseline", files, group=draft["tasks"]) if files and not draft[
            "blockers"] else None
        return draft, docs, profile, frozen

    seen = draw()
    draft, docs, profile, _ = seen
    require(not draft["blockers"], "시작할 수 없습니다. " + " ".join(draft["blockers"]))
    require(draft["plan_id"] == plan_id, "계획이 바뀌었습니다. 계획을 다시 확인하세요.")
    prompt = _terms(
        "기능 계획", draft, docs,
        f"Task {len(draft['tasks'])}건 · 묶음 {len(draft['waves'])}개 · 동시 구현 최대 {draft['limit']}건"
        f" · 기준 {draft['base_sha'][:7]}",
        "브랜치 전환 · Task별 자동 커밋·통합 허용 · 외부 전송·푸시 없음",
        [f" · 현재 폴더를 새 브랜치 {draft['branch']}(으)로 전환. 원래 브랜치 "
         f"{draft['origin_ref'] or '(분리된 HEAD)'}와 커밋 {draft['base_sha'][:7]}은 그대로"])
    require(ask(prompt) is True, "기능 계획 승인을 취소했습니다. 아무것도 바뀌지 않았습니다.")
    require(draw() == seen, "승인 중 계획·기준 파일·저장소 상태가 바뀌었습니다. 다시 확인하세요.")
    folder = root / "features" / draft["feature"]
    record = dict(draft, revision=1, created=parallel.now(), home=str(Path.cwd().resolve()),
                  origin=draft["base_sha"], contracts={t: _mark(docs[t]) for t in docs}, profile=profile,
                  tool="awr_feature_start", approval=getattr(ask, "request_id", None))
    del record["blockers"]
    create(folder / "plan-00001.json", record)
    create(folder / "00001.json", dict(
        feature=draft["feature"], phase="PLANNED", at=parallel.now(), plan_hash=digest(encoded(record)),
        done=[], wave=None, commits={}, integrations=[], baselines=[], tip=None))
    create(root / "features" / "active.json", {"id": draft["feature"]})
    feature = Feature(root)
    feature.prepare()
    return feature.status()


def activity(root, batch, tasks):
    """When each worker's lane calls began and ended, as this server saw them, and what all share."""
    spans = {}
    for row in approval.rows(root, "automation.jsonl"):
        if row.get("event") == "lane" and row.get("batch") == batch and row.get("task") in tasks:
            at = datetime.fromisoformat(row["at"])
            first, last, calls = spans.get(row["task"], (at, at, 0))
            spans[row["task"]] = (min(first, at), max(last, at), calls + 1)
    common = None
    if len(spans) == len(tasks) > 1:
        common = round((min(s[1] for s in spans.values()) - max(s[0] for s in spans.values())).total_seconds(), 3)
    return dict(batch=batch, common_seconds=common, overlapped=bool(common and common > 0),
                lanes={t: dict(first=s[0].isoformat(), last=s[1].isoformat(), calls=s[2])
                       for t, s in sorted(spans.items())})


class Feature:
    def __init__(self, root):
        self.root = root
        self.pointer = root / "features" / "active.json"
        self.id = read(self.pointer)["id"]
        require(dependencies.TASK.fullmatch(self.id), "Feature ID를 확인하세요.")
        self.folder = self.pointer.parent / self.id
        plans = sorted(self.folder.glob("plan-*.json"))
        self.history = sorted(self.folder.glob("[0-9]*.json"))
        require(plans and self.history
                and all(p.name == f"plan-{i:05d}.json" for i, p in enumerate(plans, 1))
                and all(p.name == f"{i:05d}.json" for i, p in enumerate(self.history, 1)),
                "Feature 기록이 누락됐습니다. 자동으로 이어 가지 않습니다.")
        self.plans = [read(p) for p in plans]
        self.plan, self.state = self.plans[-1], read(self.history[-1])
        self.origin = self.plans[0]["origin"]
        require(self.plan["feature"] == self.state["feature"] == self.id
                and self.plan["home"] == str(Path.cwd().resolve()), "Feature 소유 정보가 다릅니다.")

    def save(self, phase=None, **changes):
        self.state.update(changes, phase=phase or self.state["phase"], at=parallel.now())
        create(self.folder / f"{len(self.history) + 1:05d}.json", self.state)
        self.history.append(None)

    def authorize(self, *phases):
        """Automatic steps run only under the stored plan, the settings it named and its recorded approval."""
        require(self.state["phase"] in phases, f"지금 단계({self.state['phase']})에서는 실행할 수 없습니다.")
        require(read(self.root / "project.json") == self.plan["profile"],
                "승인한 뒤 프로젝트 설정이 바뀌었습니다. 계획을 다시 승인받아야 합니다.")
        require(self.state["plan_hash"] == digest(encoded(self.plan)), "승인한 계획 기록이 바뀌었습니다.")
        if self.plan["approval"]:
            require(approval.approved(self.root, self.plan["approval"], self.plan["tool"]),
                    "이 계획의 승인 기록을 감사 로그에서 확인할 수 없습니다.")

    def batch(self):
        b = parallel.Batch(self.root)
        wave = self.state["wave"]
        require(b.feature == self.id and (not wave or wave["batch"] == b.id), "현재 묶음이 이 Feature의 것이 아닙니다.")
        return b

    def at_tip(self):
        require(_branch() == self.plan["branch"] and head() == self.state["tip"],
                "현재 폴더가 Feature 브랜치의 마지막 검증 결과와 다릅니다. 브랜치와 HEAD를 확인하세요.")
        clean()

    def made(self, key):
        """Whether the commit of this key already exists in Git, recorded in full or cut short after it."""
        base = self.folder / "commits"
        pending = base / f"{key}.intent.json"
        return (base / f"{key}.result.json").exists() or (pending.exists() and not differences(read(pending)))

    def baseline(self):
        """The key, files and approved content of the criteria commit of the current plan revision."""
        held = self.plan["baseline"]
        return f"baseline-{self.plan['revision']:02d}", held["files"], held.get("blobs")

    def moved(self):
        """Why this plan revision cannot go on from where the repository is now, or None.

        Each revision was approved on one commit: the first on the original base, a later one on the
        candidate it was added to. Until its criteria commit exists, HEAD must be exactly that commit.
        Once it exists, HEAD must be exactly that criteria commit, made on that base."""
        plan = self.plan
        key, files, approved = self.baseline()
        base, now, branch = plan["base_sha"], head(), _branch()
        folder = self.folder / "commits"
        made = files and self.made(key)
        if made:
            stored = next(read(p) for p in (folder / f"{key}.{part}.json" for part in ("resolved", "result", "intent"))
                          if p.exists())
            sha = stored.get("sha")  # Not in an intent: there HEAD was just compared with it.
            if (stored["head"] == base and stored["branch"] == "refs/heads/" + plan["branch"]
                    and stored["blobs"] == approved and branch == plan["branch"]
                    and (sha in (None, now) or (not stored.get("rule_ok", True) and not differences(stored)))):
                return None
            expected = f"승인한 기준 {base[:7]} 위에 만든 기준 커밋" + (f" {sha[:7]}" if sha else "")
        else:
            first = self.state["tip"] is None and branch == plan["origin_ref"]  # Not switched yet.
            if now == base and (branch == plan["branch"] or first):
                return None
            expected = f"승인한 기준 {base[:7]}"
            pending = folder / f"{key}.intent.json"
            landed = _landed(read(pending), now) if files and pending.exists() else None
            if landed:  # The criteria commit was made before the cut, and something was committed on top of it.
                made, expected = True, f"승인한 기준 {base[:7]} 위에 만든 기준 커밋 {landed[:7]}"
        return (f"저장소의 출발점이 계획 {plan['revision']}차를 승인한 때와 다릅니다. 예상: {expected} "
                f"(브랜치 {plan['branch']}). 현재 HEAD {now[:7]} (브랜치 {branch or '분리된 HEAD'}). "
                + ("기준 커밋 뒤에 다른 커밋이 더해졌거나 브랜치가 바뀌었습니다. " if made else
                   "기준 커밋 전에 다른 커밋이 더해졌거나 브랜치가 바뀌었습니다. ")
                + "기준 커밋, Task 배정, 검사를 시작하지 않았습니다. 선택지: (1) 더해진 커밋을 직접 다른 브랜치로 "
                "옮기는 등 이 브랜치의 HEAD를 예상한 커밋으로 되돌린 뒤 같은 요청을 다시 보내거나, (2) Feature를 "
                "중단하고 현재 HEAD에서 새로 계획해 승인받으세요. AWR은 reset·체크아웃·삭제를 하지 않으며, "
                "이전 승인을 다른 HEAD에 다시 쓰지 않습니다.")

    def prepare(self):
        """Switch to the Feature branch and commit the approved criteria. A restart continues here."""
        self.authorize("PLANNED")
        plan = self.plan
        key, files, approved = self.baseline()
        if files:
            require(approved and all(approved.get(f) for f in files),
                    "이 계획에는 승인한 기준 파일의 내용 기록이 없습니다. 지금 내용으로 계획을 다시 승인받으세요.")
        # Before the branch, the commit and any assignment: the approved starting commit, then the approved files.
        moved = self.moved()
        require(not moved, moved)
        if files and not self.made(key):
            drift = _drift(approved)
            require(not drift, DRIFT.format(", ".join(drift)))
        if _branch() != plan["branch"]:
            git("switch", "-q", "-c", plan["branch"])
        if files:
            sha = self.journal(key, plan["new"][0], "baseline", files, plan["baseline"]["message"],
                               group=plan["new"], expect=approved, parent=plan["base_sha"])["sha"]
        else:
            clean()
            sha = head()
        require(head() == sha and _branch() == plan["branch"],
                "기준 커밋 뒤 HEAD나 브랜치가 바뀌었습니다. Task를 배정하지 않았습니다. 상태를 확인하세요.")
        self.save("ACTIVE", tip=sha, baselines=self.state["baselines"] + [sha])

    def audit(self):
        """Automatic commits by key, as the audit file has them, and the keys that name two different commits.

        The same key with the same SHA is one commit, however often a recovery wrote it down.
        Another SHA under the same key is accepted only when its line says which commit it replaces."""
        return feature_view.commit_rows(self.root, self.id)

    def rejected(self):
        """Commits that exist in Git with a stored subject outside the approved rule, and were not put right."""
        found = []
        for path in sorted((self.folder / "commits").glob("*.result.json")):
            key, result = path.name[:-len(".result.json")], read(path)
            if not result.get("rule_ok", True) and not (path.parent / f"{key}.resolved.json").exists():
                found.append(dict(key=key, task=result["task"], sha=result["sha"]))
        return found

    def sound(self):
        """Integration and the final approval stand only on commits that were accepted, each recorded once."""
        bad = self.rejected()
        require(not bad, "승인한 규칙과 다른 커밋이 남아 있습니다: "
                + ", ".join(f"{r['key']}({r['sha'][:7]})" for r in bad)
                + ". 통합과 최종 승인을 진행하지 않습니다. 해당 Task의 자동 커밋 요청에서 복구 방법을 확인하세요.")
        conflicts = self.audit()[1]
        require(not conflicts, "같은 커밋 키에 서로 다른 커밋이 기록돼 있습니다: " + ", ".join(conflicts)
                + ". 자동 실행 기록(automation.jsonl)과 실제 Git 이력을 대조하세요. 자동으로 고르지 않습니다.")

    def broken(self, key, result):
        shown = _safe(result["message"].split("\n")[0])
        return (f"커밋 {result['sha'][:7]}({key})은 만들어졌지만 실제 커밋 제목"
                + (f" '{shown}'" if shown else "") + "이(가) 승인한 규칙과 다릅니다. Git Hook이 메시지를 바꿨을 수 "
                "있습니다. 커밋과 기록은 그대로 두었고, 이 커밋은 완료로 세지 않으며 통합과 최종 승인을 막습니다. "
                f"복구: Hook을 확인한 뒤 {result.get('repo') or '해당 작업 폴더'}에서 직접 git commit --amend로 "
                "제목만 규칙에 맞게 고치고 같은 요청을 다시 보내거나, Feature를 중단하세요. "
                "AWR은 이력을 고쳐 쓰지 않습니다. 규칙: " + self.plan["commit"]["pattern"])

    def note(self, key, result, facts, **more):
        """One audit line for a commit. A second line for the same commit is recovery history, not a second commit."""
        old = self.audit()[0].get(key)
        require(not old or old.get("sha") in (result["sha"], more.get("replaces")),
                f"커밋 키 {key}에 다른 커밋 {str(old and old.get('sha'))[:7]}이(가) 이미 기록돼 있습니다. "
                "자동 실행 기록과 실제 Git 이력을 대조하세요. 덮어쓰지 않았습니다.")
        actual, asked = result["message"], result["requested_message"]
        approval.automate(self.root, "auto_commit" if result["rule_ok"] else "auto_commit_rejected",
                          feature=self.id, key=key, task=result["task"], kind=result["kind"],
                          plan_id=self.plan["plan_id"], plan_revision=self.plan["revision"],
                          plan_approval=self.plan["approval"], previous_head=result["head"], sha=result["sha"],
                          files=result["files"], message=_safe(actual), message_hash=digest(actual),
                          requested_message=asked, message_changed=actual != asked, rule_ok=result["rule_ok"],
                          recovered=result["recovered"], converted=result["converted"], **facts, **more)

    def journal(self, key, task, kind, files, message, group=None, expect=None, parent=None, **facts):
        """One automatic commit with its evidence stored first. A repeated request never commits twice.

        expect holds the approved content of the files, when an approval named it. The message Git
        stored is checked against the approved rule: a commit outside it is kept, and never accepted."""
        base = self.folder / "commits"
        final, pending, fixed = (base / f"{key}.{part}.json" for part in ("result", "intent", "resolved"))
        if fixed.exists():
            return read(fixed)
        if final.exists():
            result = read(final)
            if result.get("rule_ok", True):
                return result
            # Only the developer rewrites history. If they did, and nothing else differs, take that commit.
            actual = git("log", "-1", "--format=%B").strip()
            require(head() != result["sha"] and not differences(result) and stored_ok(self.plan["commit"], actual),
                    self.broken(key, result))
            result = dict(result, sha=head(), message=actual, rule_ok=True, recovered=False, replaces=result["sha"])
            self.note(key, result, facts, replaces=result["replaces"])
            create(fixed, result)
            return result
        result = None
        if pending.exists():
            old = read(pending)
            if not differences(old):
                require((expect is None or old["blobs"] == expect) and parent in (None, old["head"]), UNCLEAR)
                result = dict(receipt(old), recovered=True)  # Committed, then the record was cut short.
            else:
                require(head() == old["head"], UNCLEAR)
                # Nothing was committed for that attempt. It stays on file, and a new one starts.
                os.replace(pending, base / f"{key}.void-{secrets.token_hex(4)}.json")
        if result is None:
            def intent(evidence):
                # The last look before staging: exactly these blobs are then compared with the commit.
                require(expect is None or evidence["blobs"] == expect, DRIFT.format("기준 파일 내용"))
                # The parent this commit will get. The commit is compared with the same value afterwards.
                require(parent in (None, evidence["head"]), "커밋 직전 HEAD가 승인한 기준과 다릅니다. 커밋하지 않았습니다.")
                create(pending, evidence)

            result = dict(auto_commit(task, kind, files, message, intent, group), recovered=False)
        result["rule_ok"] = stored_ok(self.plan["commit"], result["message"])
        self.note(key, result, facts)
        create(final, result)
        require(result["rule_ok"], self.broken(key, result))
        return result

    def next(self):
        if self.state["phase"] == "PLANNED":
            self.prepare()
        self.authorize("ACTIVE", "REVIEW")
        done, wave = self.state["done"], self.state["wave"]
        if parallel.active(self.root) and not wave:
            # The assignment was created but its record was cut short. The write keys are lost with it.
            b = self.batch()
            self.save(wave=dict(batch=b.id, tasks=b.tasks, base=b.base))
            raise ValueError(f"이전에 만들다 중단된 묶음 {b.id}을(를) 이어 받았습니다. 작업 키는 다시 받을 수 없어 "
                             "각 Task를 재배정해야 합니다. 상태를 확인하세요.")
        require(not wave, f"현재 묶음({', '.join(wave['tasks'])})이 끝나지 않았습니다. "
                "검사·자동 커밋·통합을 마친 뒤 다음 묶음을 시작합니다." if wave else "")
        self.at_tip()
        pending = [t for t in self.plan["tasks"] if t not in done]
        if not pending:
            if self.state["phase"] != "REVIEW":
                self.save("REVIEW")
            return self.status()
        docs = parallel._contracts(pending, head(), least=1)
        require(all(_mark(docs[t]) == self.plan["contracts"][t] for t in pending),
                "승인한 기준 문서가 바뀌었습니다. 계획 변경을 승인받아야 합니다.")
        limit = self.plan["limit"]
        group = dependencies.analyze(docs, limit, done, least=1)["waves"][0]
        require(group == next(w for w in self.plan["waves"] if not set(w) <= set(done)),
                "지금 조건으로 계산한 다음 묶음이 승인한 계획과 다릅니다. 시작하지 않았습니다.")
        parallel.unused(self.root, group)
        result = parallel.open_batch(self.root, secrets.token_hex(6), group, head(), docs, self.plan["profile"],
                                     self.plan["parallel_tests"], self.plan["plan_id"], feature=self.id)
        self.save(wave=dict(batch=result["batch"], tasks=group, base=result["base_sha"]))
        return dict(result, feature=self.id, limit=limit, waiting=dependencies.waiting(docs, limit, done))

    def commit(self, task, message):
        self.authorize("ACTIVE")
        wave = self.state["wave"]
        require(wave and task in wave["tasks"], "현재 묶음의 Task가 아닙니다.")
        message_ok(self.plan["commit"], message)
        b = self.batch()
        b.base_ok()
        with b.lane(task) as lane:
            made = self.state["commits"].get(task, [])
            require(lane["phase"] == "TESTED" and lane["local"]["exit_code"] == 0,
                    "기능 검사를 통과한(TESTED) Task만 자동 커밋합니다.")
            files = awr.scope(dict(lane, base_sha=head()))
            key = f"{task}-{len(made) + 1:02d}"
            require(files or (self.folder / "commits" / f"{key}.intent.json").exists(),
                    "커밋할 새 변경이 없습니다." + (f" 마지막 자동 커밋은 {made[-1][:7]}입니다." if made else ""))
            result = self.journal(key, task, "candidate", files, message, batch=b.id,
                                  tested_hash=lane.get("tested_hash"), tests=lane["local"].get("tests"))
        self.save(commits=dict(self.state["commits"], **{task: made + [result["sha"]]}))
        return {k: result[k] for k in ("task", "sha", "files", "message", "requested_message",
                                       "recovered", "converted")}

    def integrate(self):
        self.authorize("ACTIVE")
        wave = self.state["wave"]
        require(wave, "진행 중인 묶음이 없습니다.")
        self.sound()
        if "tip" in wave:  # Tested and rebuilt earlier. Only the move of the Feature branch was left.
            return self.advance()
        b = self.batch()
        lanes = b.status()["lanes"]
        open_ = [t for t in b.tasks if lanes[t].get("phase") != "TESTED" or lanes[t].get("uncommitted")
                 or not self.state["commits"].get(t)]
        require(not open_, "기능 검사 통과와 자동 커밋을 마치지 않은 Task가 있습니다: " + ", ".join(open_))
        frozen = b.evidence(False)
        for t in b.tasks:
            require(self.state["commits"].get(t, [None])[-1] == frozen["candidates"][t],
                    f"{t}의 후보가 자동 커밋 기록과 다릅니다. 자동 커밋을 먼저 마치세요.")
        candidates = {t: frozen["candidates"][t] for t in b.tasks}
        attempt = secrets.token_hex(8)
        parallel._replace(b.folder / "integration.json", dict(frozen, status="RUNNING", at=parallel.now(),
                                                              attempt=attempt))
        report = integration.integrate(b.base, candidates, self.plan["profile"]["test"],
                                       parallel.test_env(b.id, "INTEGRATION"), feature=True)
        tip = None
        try:
            require(b.evidence(False) == frozen, "통합 중 기준이나 후보가 바뀌었습니다.")
            if report["status"] == "PASS":
                tip = integration.publish(candidates, b.data["branches"], report["merged_tree"], git)
        except (KeyError, OSError, ValueError, subprocess.SubprocessError) as exc:
            report.update(status="BLOCKED", reason=str(exc) or "통합 근거를 다시 확인할 수 없습니다.")
        final = dict(report, ci={}, reports={}, at=parallel.now(), attempt=attempt, tip=tip)
        create(b.folder / f"integration-{attempt}.json", final)
        parallel._replace(b.folder / "integration.json", final)
        approval.automate(self.root, "integrate", feature=self.id, batch=b.id, attempt=attempt,
                          status=final["status"], candidates=candidates, tree=final["merged_tree"], tip=tip,
                          exit_code=final["exit_code"], tests=final.get("tests"))
        if tip is None:
            return dict(final, feature=self.id, recovery=RECOVERY.get(final["status"], RECOVERY["BLOCKED"]))
        self.save(wave=dict(wave, tip=tip, tree=final["merged_tree"], attempt=attempt, candidates=candidates,
                            exit_code=final["exit_code"], tests=final.get("tests")))
        return self.advance()

    def advance(self):
        """Move the Feature branch to the tested result, end the wave and record it. Safe to repeat."""
        wave = self.state["wave"]
        tip = wave["tip"]
        require(_branch() == self.plan["branch"], "현재 폴더가 Feature 브랜치가 아닙니다.")
        if head() != tip:
            require(head() == wave["base"], "Feature 브랜치가 마지막 검증 결과에서 벗어났습니다. 반영하지 않았습니다.")
            clean()
            git("merge", "--ff-only", "-q", tip)
        require(head() == tip, "Feature 브랜치를 검증한 결과로 옮기지 못했습니다.")
        clean()
        if parallel.active(self.root):
            self.batch().archive(integrated=True, tip=tip)
        done = self.state["done"] + wave["tasks"]
        self.save("REVIEW" if set(self.plan["tasks"]) <= set(done) else "ACTIVE", done=done, tip=tip, wave=None,
                  integrations=self.state["integrations"] + [wave])
        return self.status()

    def tasks(self):
        return sorted({t for plan in self.plans for t in plan["tasks"]} | set(self.state["done"]))

    def summary(self, offset=0, scope="all", seen=None, brief=False):
        """Read-only material for the final review: everything from the first base to the candidate.

        The same reader serves an ended Feature, from its own records. See feature_view."""
        return feature_view.View(self.root, self.id).summary(offset, scope, seen, brief)

    def review(self, pr, ask):
        """Opt-in external review of the whole Feature candidate. Required CI is checked first, as always."""
        self.authorize("REVIEW")
        profile = self.plan["profile"]
        require(profile["repo"] != "local", "로컬 전용입니다. CI 근거 없이 독립 평가는 진행하지 않습니다.")
        self.at_tip()
        tip = self.state["tip"]
        lock = self.folder / f"call-{tip}.lock"
        require(not lock.exists(), "이 후보의 평가 호출 기록이 있습니다. 자동 재호출하지 않습니다.")
        patch = git(*DIFF, self.origin, tip, "--")
        require(not re.search(r"(?m)^(?:Binary files |GIT binary patch|.*mode (?:120000|160000)$)", patch),
                "바이너리, 심볼릭 링크와 하위 모듈은 수동 검토하세요.")
        criteria = {t: git("show", f"{tip}:docs/awr/{t}.md") for t in sorted(self.state["done"])}
        ids = [f"{t}/{ac}" for t in criteria for ac in awr.contract(criteria[t])[0]]
        last = self.state["integrations"][-1]
        proposed = awr.verify(profile, pr, tip)
        payload = dict(criteria=criteria, ids=ids, base_sha=self.origin, diff=patch, ci=proposed,
                       local={"argv": profile["test"], "exit_code": last["exit_code"], "tests": last["tests"],
                              "phase": "integration"})
        reject_sensitive(encoded(payload))
        anchors = dict(candidate_sha=tip, criteria_hash=digest(encoded(criteria)),
                       input_hash=digest(encoded(payload)))
        require(ask(form(
            "독립 평가", self.id, f"후보 {tip[:7]} · PR #{pr} · 기준 {len(criteria)}건, 전체 diff, 검사·CI 결과",
            "Codex 외부 전송 · 채택은 별도 승인",
            [("Feature ID", self.id), ("후보 SHA", tip[:7]), ("기준", self.origin[:7]), ("PR", pr),
             ("Task", ", ".join(criteria))], files="없음",
            sends="있음 · 아래 기준, 전체 diff, 검사·CI 결과를 Codex로 전송", adopts="없음 · 채택은 별도 승인",
            detail="다음 자료를 별도 Codex 세션에 전송합니다. 비밀값이 있거나 내용을 확인하기 어려우면 거절하세요.\n"
                   + encoded(anchors) + "\n" + encoded(payload))) is True, "확인이 취소됐습니다.")
        exe = awr.command()
        require(awr.verify(profile, pr, tip) == proposed, "확인 중 CI가 바뀌었습니다. 다시 점검하세요.")
        self.at_tip()
        create(lock, anchors)
        base = dict(tip=tip, ci=proposed, input_hash=anchors["input_hash"])
        self.save(review=dict(base, verdict="REVIEWING"))
        raw, usage = awr.evaluate(exe, payload, anchors)
        try:
            report = awr.parse(raw)
            verdict = awr.validate(report, anchors, ids)
        except (ValueError, TypeError):
            verdict, report = "INCONCLUSIVE", None
        self.save(review=dict(base, verdict=verdict, report=report, usage=usage))
        return dict(feature=self.id, tip=tip, verdict=verdict, report=report)

    def accept(self, ask, seen=None):
        """The one final review. It is bound to the exact base, candidate, task commits and plans shown.

        seen is what the reviewer was shown. If the Feature is no longer that, no form is opened."""
        self.authorize("REVIEW")
        self.sound()
        view, profile = self.summary(brief=True), self.plan["profile"]
        other = [f"{label} 검토한 값 {str(seen[k])[:12]} → 현재 {str(view[k])[:12]}"
                 for k, label in (("feature", "Feature"), ("origin", "최초 기준"), ("tip", "후보"),
                                  ("review_id", "검토 식별자")) if seen and seen.get(k) not in (None, view[k])]
        require(not other, "방금 검토한 대상과 현재 대상이 다릅니다: " + ", ".join(other)
                + ". 승인창을 열지 않았습니다. 검토 자료를 다시 조회해 달라진 부분을 확인하세요.")
        self.at_tip()
        tip, local, review = view["tip"], profile["repo"] == "local", self.state.get("review")
        require(local or (review and review["tip"] == tip and review["verdict"] == "PASS"),
                "원격 저장소 프로젝트는 이 후보의 필수 CI 확인과 독립 평가 PASS가 있어야 채택을 기록합니다.")
        shown = ["기능 전체를 검토한 뒤 승인하세요. 이 창에는 전체 diff를 넣지 않았습니다.",
                 f"승인 전 확인: 매니저에게 전체 변경을 보여 달라고 하거나 터미널에서 {view['commands'][0]}",
                 "", f"요구사항  {view['goal']}", f"기준 {self.origin}", f"후보 {tip}", "", "Task별 커밋"]
        shown += [f" · {t}: " + (", ".join(sha[:7] for sha in row["commits"]) or "없음")
                  for t, row in view["tasks"].items()]
        shown += ["", "전체 커밋"] + [f" · {c['sha'][:7]} {c['subject']}" for c in view["commits"]]
        shown += ["", "통합 검사"] + [
            f" · {' + '.join(w['tasks'])}: 종료 코드 {w['exit_code']}, 실행 "
            + ("확인 불가" if w["tests"] is None else f"{w['tests']}건") for w in view["integrations"]]
        shown += ["", "변경 파일", *(" · " + line.replace("\t", " ") for line in view["files"])]
        shown += ["", "남은 확인 사항", *(" · " + item for item in view["unresolved"] or ["없음"])]
        prompt = form(
            "기능 최종 승인", self.id,
            f"기준 {self.origin[:7]} → 후보 {tip[:7]} · Task {len(view['tasks'])}건 · 커밋 {len(view['commits'])}개"
            f" · 변경 파일 {len(view['files'])}개",
            "로컬 검토 기록 · 공식 채택 아님 · 원격 병합 없음" if local else "최신 CI 재확인 후 채택 기록 · 원격 병합 없음",
            [("Feature ID", self.id), ("기준", self.origin[:7]), ("후보", tip[:7]),
             ("Task", ", ".join(view["tasks"])), ("브랜치", view["branch"]),
             ("남은 확인 사항", f"{len(view['unresolved'])}건")], files="없음 · 승인만을 위한 커밋도 만들지 않음",
            sends="없음" if local else "없음 · CI 상태 조회만",
            adopts="있음 · 로컬 검토 기록만, 공식 채택 아님" if local else "있음 · 로컬 기록만, 병합하지 않음",
            detail="\n".join(shown))
        require(ask(prompt) is True, "기능 최종 승인을 취소했습니다. 후보와 이력은 그대로입니다.")
        fresh = Feature(self.root)
        require(fresh.state == self.state and fresh.summary(brief=True)["review_id"] == view["review_id"],
                "승인을 기다리는 동안 후보가 바뀌었습니다. 다시 검토하세요.")
        self.at_tip()
        ci = None
        if not local:
            ci = awr.verify(profile, review["ci"]["pr"], tip)
            require(ci == review["ci"], "평가 후 CI 실행 근거가 바뀌었습니다. 수동 검토하세요.")
            self.at_tip()
        final = dict(feature=self.id, phase="LOCAL_REVIEWED" if local else "ACCEPTED", official=not local,
                     merged=False, origin=self.origin, tip=tip, review_id=view["review_id"],
                     commits=self.state["commits"], plans=[p["plan_id"] for p in self.plans],
                     integrations=[w["attempt"] for w in self.state["integrations"]], final_ci=ci,
                     approval=getattr(ask, "request_id", None), at=parallel.now())
        create(self.folder / "final.json", final)
        self.save(final["phase"])
        os.replace(self.pointer, self.folder / "closed.json")
        return final

    def amend(self, args, ask):
        """Add Tasks. The change in scope is shown and approved before anything runs under it."""
        if self.state["phase"] == "PLANNED":
            return self.replan(args, ask)
        self.authorize("ACTIVE", "REVIEW")
        require(not self.state["wave"] and not parallel.active(self.root), "진행 중인 묶음을 먼저 끝내세요.")
        done = self.state["done"]
        spec = dict(feature=self.id, goal=self.plan["goal"], tasks=args["tasks"], files=args["files"],
                    commit=self.plan["commit"], baseline_message=args["baseline_message"],
                    limit=self.plan["limit"], parallel_tests=self.plan["parallel_tests"])

        def draw():
            require(_branch() == self.plan["branch"] and head() == self.state["tip"],
                    "현재 폴더가 Feature 브랜치의 마지막 검증 결과와 다릅니다.")
            draft, docs, profile = _draft(self.root, spec, done, [t for t in self.plan["tasks"] if t not in done])
            files = draft["baseline"]["files"]
            require(files and _changed() == files and profile == self.plan["profile"],
                    "추가할 Task의 기준 문서와 공개 시험만 변경돼 있어야 합니다. 현재 변경: "
                    + (listing(_changed(), 8) or "없음"))
            parallel.unused(self.root, draft["new"])
            return draft, docs, _snapshot(draft["new"][0], "baseline", files, group=draft["new"])

        seen = draw()
        draft, docs, _ = seen
        prompt = _terms(
            "계획 변경", draft, docs,
            f"Task {len(draft['new'])}건 추가 ({names(draft['new'])}) · 남은 묶음 {len(draft['waves'])}개"
            f" · 후보 {draft['base_sha'][:7]}",
            "추가 Task의 자동 커밋·통합 허용 · 이전 평가 무효 · 외부 전송 없음",
            [f" · 통합을 마친 {len(done)}건은 그대로 두고, 추가·대기 중인 Task만 아래 순서로 실행"])
        require(ask(prompt) is True, "계획 변경을 취소했습니다. 아무것도 바뀌지 않았습니다.")
        require(draw() == seen and Feature(self.root).state == self.state,
                "승인 중 계획·기준 파일·저장소 상태가 바뀌었습니다. 다시 확인하세요.")
        record = dict(draft, revision=len(self.plans) + 1, created=parallel.now(), home=self.plan["home"],
                      origin=self.origin, origin_ref=self.plan["origin_ref"], branch=self.plan["branch"],
                      contracts={t: _mark(docs[t]) for t in docs}, profile=self.plan["profile"],
                      tool="awr_feature_amend", approval=getattr(ask, "request_id", None))
        create(self.folder / f"plan-{record['revision']:05d}.json", record)
        self.plans.append(record)
        self.plan = record
        self.state.pop("review", None)  # The candidate is about to change. An earlier verdict no longer applies.
        self.save("PLANNED", plan_hash=digest(encoded(record)))
        self.prepare()
        return self.status()

    def replan(self, args, ask):
        """Approved criteria files changed before their commit. Approve the plan again, with the files as they are."""
        self.authorize("PLANNED")
        plan, done = self.plan, self.state["done"]
        key, _, approved = self.baseline()
        require(plan["baseline"]["files"] and not self.made(key),
                "기준 커밋이 이미 있습니다. 재승인 없이 그대로 이어서 진행하세요.")
        require(sorted(args["tasks"]) == plan["new"],
                "기준 커밋 전의 재승인은 같은 Task 목록으로만 합니다. Task 추가는 기준 커밋 뒤에 계획 변경으로 요청하세요.")
        spec = dict(feature=self.id, goal=plan["goal"], tasks=args["tasks"], files=args["files"],
                    commit=plan["commit"], baseline_message=args["baseline_message"], limit=plan["limit"],
                    parallel_tests=plan["parallel_tests"])
        carried = [t for t in plan["tasks"] if t not in done and t not in plan["new"]]
        base = self.state["tip"] or plan["origin"]

        def draw():
            require(head() == base and (_branch() == plan["branch"] or (
                self.state["tip"] is None and _branch() == plan["origin_ref"])),
                "승인한 기준 커밋과 브랜치에서 벗어났습니다. Feature를 이어 갈 수 없습니다.")
            draft, docs, profile = _draft(self.root, spec, done, carried)
            files = draft["baseline"]["files"]
            require(files and _changed() == files and profile == plan["profile"],
                    "기준 문서와 공개 시험만 변경돼 있어야 합니다. 현재 변경: " + (listing(_changed(), 8) or "없음"))
            return draft, docs, _frozen(draft)

        seen = draw()
        draft, docs, _ = seen
        old, new = approved or {}, draft["baseline"]["blobs"]
        changed = sorted(f for f in set(old) | set(new) if old.get(f) != new.get(f))
        require(changed or draft["baseline"]["message"] != plan["baseline"]["message"],
                "바뀐 기준 파일이 없습니다. 재승인 없이 그대로 이어서 진행하세요.")
        how = [("추가" if f not in old else "제외" if f not in new else "내용 변경") + " " + f for f in changed]
        revision = len(self.plans) + 1
        prompt = _terms(
            "계획 재승인", draft, docs,
            f"바뀐 기준 파일 {len(changed)}개 ({tail(changed[0], 30) if changed else '커밋 메시지'}"
            + (f" 외 {len(changed) - 1}개" if len(changed) > 1 else "") + f") · 계획 {revision}차 · 기준 {base[:7]}",
            "바뀐 내용으로 기준 커밋·자동 구현 허용 · 외부 전송·푸시 없음",
            [f" · 계획 {plan['revision']}차 승인 뒤 바뀐 기준 파일: " + (", ".join(how) or "없음 (커밋 메시지만 변경)"),
             f" · 계획 {plan['revision']}차 승인은 이 재승인으로 대체. 아래 기준 파일의 지금 내용만 커밋"])
        require(ask(prompt) is True, "계획 재승인을 취소했습니다. 아무것도 바뀌지 않았습니다.")
        require(draw() == seen and Feature(self.root).state == self.state,
                "승인 중 계획·기준 파일·저장소 상태가 바뀌었습니다. 다시 확인하세요.")
        record = dict(draft, revision=revision, created=parallel.now(), home=plan["home"], origin=self.origin,
                      origin_ref=plan["origin_ref"], branch=plan["branch"],
                      contracts={t: _mark(docs[t]) for t in docs}, profile=plan["profile"],
                      tool="awr_feature_amend", approval=getattr(ask, "request_id", None),
                      supersedes=plan["revision"])
        create(self.folder / f"plan-{revision:05d}.json", record)
        self.plans.append(record)
        self.plan = record
        self.save("PLANNED", plan_hash=digest(encoded(record)))
        self.prepare()
        return self.status()

    def close(self, ask):
        done, tip = self.state["done"], self.state["tip"]
        left = [t for t in self.tasks() if t not in done]
        require(ask(form(
            "기능 중단", self.id,
            f"통합 완료 {len(done)}건 · 미완료 {len(left)}건 · 후보 {(tip or self.origin)[:7]}",
            "Feature 종료 및 작업 키 폐기 · 브랜치·작업 폴더·기록 유지 · 삭제 없음",
            [("Feature ID", self.id), ("통합 완료", ", ".join(done) or "없음"), ("미완료", ", ".join(left) or "없음"),
             ("Feature 브랜치", self.plan["branch"]), ("원래 브랜치", self.plan["origin_ref"] or "(분리된 HEAD)")],
            files="없음 · 브랜치·작업 폴더·기록 유지", adopts="없음 · 최종 승인 기록 없음",
            detail=f"{self.id} Feature를 여기서 끝냅니다. 진행 중인 작업자가 있는지 먼저 확인하세요.\n"
                   "미완료 Task의 번호는 다시 쓸 수 없습니다. 만든 커밋과 브랜치는 그대로 남습니다.\n"
                   f"원래 브랜치로 돌아가려면 직접 git switch {self.plan['origin_ref'] or self.origin}")) is True,
                "중단을 취소했습니다.")
        require(Feature(self.root).state == self.state, "승인 중 Feature 상태가 바뀌었습니다.")
        if parallel.active(self.root):
            self.batch().archive()
        self.save("CLOSED")
        os.replace(self.pointer, self.folder / "closed.json")
        return dict(closed=self.id, phase="CLOSED", merged=False, branch=self.plan["branch"], tip=tip,
                    origin=self.origin, origin_ref=self.plan["origin_ref"], records=str(self.folder))

    def tally(self):
        """Forms asked since the plan, by kind, from the approval log. Automatic commits are counted apart."""
        groups = dict(plan=("feature_start", "feature_amend"), external=("feature_review", "review", "criteria"),
                      final=("feature_accept",), task_commit=("commit_candidate",))
        count = {kind: dict(asked=0, approved=0) for kind in (*groups, "intervention")}
        log = approval.rows(self.root, "approvals.jsonl")
        answers = {r.get("request_id"): r for r in log if r.get("event") == "response"}
        own, since = {p["approval"] for p in self.plans}, datetime.fromisoformat(self.plans[0]["created"])
        for r in log:
            try:
                mine = r["event"] == "request" and (r["request_id"] in own
                                                    or datetime.fromisoformat(r["requested_at"]) >= since)
            except (KeyError, TypeError, ValueError):
                continue
            if mine:
                kind = next((k for k, ops in groups.items() if r.get("operation") in ops), "intervention")
                count[kind]["asked"] += 1
                count[kind]["approved"] += answers.get(r["request_id"], {}).get("approved") is True
        commits, conflicts = self.audit()
        return dict(count, auto_commits=sum(r["event"] == "auto_commit" and r.get("kind") == "candidate"
                                            for r in commits.values()),
                    commit_conflicts=conflicts, recorded=bool(log))

    def status(self):
        """Read-only. Plan, progress and the reasons anything is waiting."""
        state, plan = self.state, self.plan
        done, wave = state["done"], state["wave"]
        result = dict(feature=self.id, phase=state["phase"], goal=plan["goal"], branch=plan["branch"],
                      origin=self.origin, origin_ref=plan["origin_ref"], tip=state["tip"], limit=plan["limit"],
                      parallel_tests=plan["parallel_tests"], tasks=self.tasks(), done=done, wave=wave,
                      commits=state["commits"], next=None, waiting={}, notes=[],
                      integrations=[{k: w[k] for k in ("batch", "tasks", "tip", "exit_code", "tests")}
                                    for w in state["integrations"]],
                      review={k: state["review"][k] for k in ("tip", "verdict")} if state.get("review") else None,
                      approvals=self.tally(),
                      on_branch=_branch() == plan["branch"] and (state["tip"] is None or head() == state["tip"]))
        running = wave["tasks"] if wave else []
        later = [t for t in plan["tasks"] if t not in done and t not in running]
        result["rejected_commits"] = self.rejected()
        result["notes"] += [f"커밋 {r['key']}({r['sha'][:7]})의 실제 제목이 승인한 규칙과 달라 완료로 세지 않았습니다. "
                            "통합과 최종 승인이 막혀 있습니다." for r in result["rejected_commits"]]
        result["notes"] += [f"커밋 키 {key}에 서로 다른 커밋이 기록돼 있습니다. 자동 실행 기록과 Git 이력을 대조하세요."
                            for key in result["approvals"]["commit_conflicts"]]
        try:
            key, files, approved = self.baseline()
            moved = self.moved() if state["phase"] == "PLANNED" else None
            if moved:
                result["notes"].append(moved)
            elif state["phase"] == "PLANNED" and files and approved and not self.made(key):
                drift = _drift(approved)
                if drift:
                    result["notes"].append(DRIFT.format(", ".join(drift)))
            if wave and parallel.active(self.root):
                result["lanes"] = self.batch().status()["lanes"]
            if later and state["tip"]:
                docs = parallel._contracts(later, state["tip"], least=1)
                # What follows once the running wave is integrated. Nothing starts before that.
                settled = done + running
                ahead = dependencies.analyze(docs, plan["limit"], settled, least=1)
                result["next"] = ahead["waves"][0]
                result["waiting"] = dependencies.waiting(docs, plan["limit"], settled)
                for t in later if running else ():
                    held = sorted(set(ahead["dependencies"][t]) & set(running))
                    result["waiting"].setdefault(t, []).insert(0, dict(
                        kind="dependency", detail=f"선행 작업 미완료 — {', '.join(held)} (현재 묶음에서 진행 중)"
                    ) if held else dict(kind="wave", detail="충돌 없음 — 현재 묶음의 통합이 끝난 뒤 시작"))
                if running:
                    result["notes"].append(f"현재 묶음({', '.join(running)})의 통합이 끝나야 다음 묶음을 시작합니다.")
        except (KeyError, OSError, ValueError) as exc:
            result["notes"].append("상태 일부를 읽지 못했습니다. " + str(exc))
        last = wave or (state["integrations"][-1] if state["integrations"] else None)
        if last:
            result["activity"] = activity(self.root, last["batch"], last["tasks"])
        return result


def manage(root, op, args, ask):
    if op == "feature_plan":
        return preview(root, args)[0]
    if op == "feature_start":
        return start(root, args, ask)
    if op == "feature_list":
        return feature_view.listing(root)
    name = args.get("feature")
    current = read(root / "features" / "active.json")["id"] if active(root) else None
    look = (args.get("offset", 0), args.get("scope", "all"))
    if op in ("feature_summary", "feature_show", "feature_status") and name and name != current:
        # An ended Feature, read from its own records. The open one, if any, is not touched.
        view = feature_view.View(root, name)
        if op == "feature_summary":
            return view.summary(*look, args.get("review_id"))
        return view.show(args["commit"], *look, args.get("path"), args.get("review_id")) if op == "feature_show" \
            else view.status()
    if not current:
        require(op == "feature_status", "진행 중인 Feature가 없습니다. 끝난 기능은 기능 목록에서 ID를 찾아 지정해 조회하세요.")
        ended = {}
        for marker in sorted((root / "features").glob("*/closed.json")):
            final = marker.parent / "final.json"
            ended[marker.parent.name] = read(final)["phase"] if final.exists() else "CLOSED"
        return dict(feature=None, ended=ended)
    feature = Feature(root)
    if op == "feature_status":
        return feature.status()
    if op == "feature_summary":
        return feature.summary(*look, args.get("review_id"))
    if op == "feature_show":
        return feature_view.View(root, feature.id).show(args["commit"], *look, args.get("path"), args.get("review_id"))
    if op == "feature_next":
        return feature.next()
    if op == "feature_commit":
        return feature.commit(args["task"], args["message"])
    if op == "feature_integrate":
        return feature.integrate()
    if op == "feature_review":
        return feature.review(args["pr"], ask)
    if op == "feature_accept":
        require(name in (None, feature.id),
                f"지금 진행 중인 Feature는 {feature.id}입니다. {name}의 승인창을 열지 않았습니다.")
        return feature.accept(ask, {k: args[k] for k in ("feature", "review_id", "origin", "tip") if k in args})
    if op == "feature_amend":
        return feature.amend(args, ask)
    require(op == "feature_close", "알 수 없는 Feature 작업입니다.")
    return feature.close(ask)
