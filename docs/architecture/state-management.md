# 상태 관리

이 문서는 AWR이 진행 상태를 어디에 어떻게 저장하는지, 상태가 어떤 조건에서 바뀌는지, 프로세스가 중간에 끊겼을 때 무엇을 이어받고 무엇을 사람에게 넘기는지 설명한다. 세 가지 작업 방식의 전체 흐름은 [작업 방식의 흐름](workflow.md)에서, 승인 양식과 감사 기록의 신뢰 범위는 [승인](approval.md)에서 다룬다.

관련 문서: [작업 스케줄링](scheduling.md), [Feature 복구 사례](../engineering/feature-recovery.md), [ADR 목록](../adr/README.md).

## 저장 위치

상태는 대상 저장소의 Git 관리 디렉터리 아래 `awr-claude/`에 둔다. 위치는 `git rev-parse --absolute-git-dir`의 결과로 정한다. 작업 트리 밖이므로 `git status`에 나타나지 않고 커밋이나 푸시에 포함되지 않는다. 데이터베이스나 별도 서버는 없다. 모든 기록은 JSON 또는 JSON Lines 파일이다.

```text
<git-dir>/awr-claude/
├── project.json                  프로젝트 설정
├── control.lock                  저장소 단위 잠금 파일
├── changes/                      설정 변경 기록 (변경이 한 번이라도 시작된 뒤에만 있다)
│   ├── <회차>-<시도 ID>.json        의도 기록: 이전·새 설정, 옮길 작업과 새로 쓸 기록의 지문
│   ├── <회차>-<시도 ID>.done.json   완료 기록
│   └── <회차>-<시도 ID>.void.json   적용 전에 무효로 한 시도라는 기록 (의도 기록은 그대로 남는다)
├── <TASK-ID>/                    단독 작업 기록
│   ├── 00001.json, 00002.json…   상태 기록 (전이마다 한 파일)
│   └── call-<SHA>.lock           이 후보로 독립 평가를 호출했다는 표식
├── criteria/<TASK-ID>-<해시>.lock  이 초안으로 기준 검토를 요청했다는 표식
├── batches/
│   ├── active.json               진행 중인 배정의 ID
│   └── <배정 ID>/
│       ├── plan.json             기준 커밋, Task, 브랜치, 기준 문서 지문, 설정
│       ├── ready.json            작업 폴더와 작업 키 준비가 끝났다는 표식
│       ├── <TASK-ID>.lease       작업 키의 해시, 제출 여부, 제출한 변경의 지문
│       ├── integration.json      마지막 통합 시도 (교체되는 파일)
│       ├── integration-<시도>.json  통합 시도별 결과
│       ├── accepted.json         병렬 채택 기록
│       ├── summary.json          종료 시점의 상태 요약
│       └── closed.json           종료 표식 (active.json을 옮긴 것)
├── features/
│   ├── active.json               진행 중인 Feature의 ID
│   └── <FEATURE-ID>/
│       ├── plan-00001.json…      승인한 계획 (승인마다 한 파일)
│       ├── 00001.json…           상태 기록 (전이마다 한 파일)
│       ├── commits/
│       │   ├── <키>.intent.json    커밋 직전에 남긴 근거
│       │   ├── <키>.result.json    커밋 결과
│       │   ├── <키>.resolved.json  규칙 밖 커밋을 개발자가 고친 뒤의 결과
│       │   └── <키>.void-<난수>.json  커밋에 이르지 못한 시도의 근거
│       ├── call-<SHA>.lock       이 후보로 독립 평가를 호출했다는 표식
│       ├── final.json            최종 승인 기록
│       └── closed.json           종료 표식 (active.json을 옮긴 것)
└── audit/
    ├── approvals.jsonl           승인 양식의 요청과 응답
    ├── automation.jsonl          승인한 계획 아래 양식 없이 실행한 일
    └── errors.jsonl              예상하지 못한 오류가 난 위치
```

병렬 배정과 Feature의 묶음은 Task마다 Git worktree를 만든다. worktree는 자신의 Git 관리 디렉터리(`<git-dir>/worktrees/<이름>/`)를 가지므로, 그 아래 `awr-claude/`에 해당 Task의 `project.json`과 `<TASK-ID>/0000N.json`이 따로 생긴다. 이 `project.json`에는 원래 설정에 검사용 환경 변수(`test_env`)가 더해져 있고, AWR은 이 필드가 있는 폴더를 작업 사본으로 판단해 그 폴더에서 직접 시작하는 요청을 거절한다.

### 파일별 역할

| 파일 | 만드는 시점 | 담는 것 |
| --- | --- | --- |
| `project.json` | `awr_setup` 승인, 그 뒤에는 `awr_settings` 승인 | `repo`(`owner/repo` 또는 `local`), `required`(필수 CI 이름), `test`(검사 명령 배열), `adapter`, 선택 항목 `feature_limit`, 한 번이라도 바꿨으면 `revision`(설정 회차). `awr_setup`은 덮어쓰지 않고, 승인된 설정 변경만 임시 파일을 거쳐 교체한다 |
| `<TASK-ID>/0000N.json` | 단독 작업·작업 사본의 전이마다 | `phase`, 기준 문서 전문과 지문, 기준 커밋, `work_sha`, 검사 결과, 검사한 파일 지문, 후보, CI 근거, 평가 보고서, 수정 횟수 |
| `batches/<ID>/plan.json` | 배정 시작 | 배정의 불변 정보. Feature의 묶음이면 `feature` 필드에 Feature ID |
| `<TASK-ID>.lease` | 배정·재배정 | 작업 키 원문이 아니라 SHA-256 해시. `done`이 `true`면 쓰기 권한이 회수된 상태 |
| `features/<ID>/plan-0000N.json` | 계획 승인, 재승인, Task 추가 승인 | 묶음 순서, Task별 선언, 기준 문서 지문(`contracts`), 기준 파일과 Git blob 해시(`baseline`), 커밋 규칙, 상한, 승인 요청 ID, 승인 당시의 프로젝트 설정 |
| `features/<ID>/0000N.json` | Feature의 전이마다 | `phase`, `plan_hash`, 통합을 마친 Task(`done`), 현재 묶음(`wave`), Task별 커밋(`commits`), 묶음별 통합 결과(`integrations`), 기준 커밋들(`baselines`), 마지막 검증 결과(`tip`), 평가 결과(`review`) |
| `final.json` | 최종 승인 | `phase`(`ACCEPTED` 또는 `LOCAL_REVIEWED`), 최초 기준, 후보, 검토 식별자, Task별 커밋, 계획 ID 목록, 통합 시도 목록, 최종 CI 근거, 승인 요청 ID. `merged`는 항상 `false` |
| `audit/approvals.jsonl` | 승인 양식을 띄울 때와 응답을 받을 때 | 요청 행(도구, 대상, 양식 본문의 해시, 작업 폴더)과 응답 행(승인 여부, 응답 시간) |
| `audit/automation.jsonl` | 자동 커밋, 묶음 통합, Feature 작업자의 파일 도구 호출 | `auto_commit`, `auto_commit_rejected`, `integrate`, `lane` 이벤트. 대부분 식별자·해시·파일 이름이다. 자동 커밋 줄은 Git에 저장된 커밋 메시지(`message`), 요청한 메시지(`requested_message`), 커밋 규칙 판정(`rule_ok`)도 담는다 |

`audit/errors.jsonl`은 도구가 예상하지 못한 예외로 끝났을 때 한 줄씩 늘어난다. 도구 이름, 시각, 프로세스 번호, 예외 종류, AWR 코드의 파일 이름·줄·함수만 적는다. 인자, 예외 문구, 소스 줄은 적지 않는다(사용자가 입력한 값이나 파일 내용이 들어갈 수 있기 때문이다). 이 파일을 쓰지 못해도 요청의 응답은 같다. 사유가 있는 거절은 오류가 아니므로 적지 않는다. `awr_diagnose` 자신의 오류도 적지 않는다(읽기 전용이다). `awr_diagnose`가 건수와 기록에 남은 마지막 위치를 보여 준다. 쓰지 못한 오류는 남지 않으므로 그 위치가 방금 난 오류의 것이라는 보장은 없다.

`automation.jsonl`의 행은 승인이 아니다. 사람이 양식에 답한 일이 아니므로 `approvals.jsonl`에 섞지 않는다.

## 쓰기 방식

- **배타적 생성.** 상태 파일은 `open(path, "x")`로 만든다. 같은 이름이 이미 있으면 실패하고 "이미 처리됐거나 다른 요청이 먼저 실행됐습니다"로 요청을 끝낸다. 기록 후 `fsync`한다.
- **추가 전용 번호 파일.** 상태를 바꿀 때 기존 파일을 고치지 않고 다음 번호의 파일을 새로 만든다. 마지막 번호가 현재 상태다. 읽을 때 번호가 1부터 빠짐없이 이어지는지 확인하고, 빠진 번호가 있으면 "기록이 누락됐습니다. 자동으로 이어 가지 않습니다"로 멈춘다.
- **교체 파일.** `<TASK-ID>.lease`, `integration.json`, `summary.json`은 임시 파일을 만든 뒤 `os.replace`로 바꾼다. 통합 결과의 원본은 교체되지 않는 `integration-<시도>.json`에 따로 남는다.
- **종료는 이름 바꾸기.** 배정과 Feature의 종료는 `active.json`을 `closed.json`으로 옮기는 한 동작이다.
- **JSON 읽기.** 중복 키가 있는 JSON은 읽기를 거절한다.
- **감사 기록.** JSON Lines에 한 줄씩 덧붙이고 `fsync`한다. 앞 줄이 중단으로 잘려 있으면 새 줄을 별도 줄로 시작하고, 읽을 때 해석할 수 없는 줄은 건너뛴다. 승인과 자동 실행의 감사 기록을 쓰지 못하면 해당 요청을 중단한다. 오류 기록(`errors.jsonl`)은 예외다. 쓰지 못해도 응답이 같다.
- **저장소 단위 잠금.** 읽기 전용이 아닌 도구 호출은 `control.lock`에 대한 비대기 OS 잠금(Windows는 `msvcrt.locking`, 그 외는 `flock`)을 잡고 실행한다. 이미 잡혀 있으면 기다리지 않고 "같은 저장소에서 다른 매니저가 처리 중입니다"로 끝낸다. 잠금은 승인 양식의 응답을 기다리는 동안에도 유지된다. `awr_overview`, `awr_diagnose`, `awr_status`, `awr_batch_plan`, `awr_batch_status`, `awr_feature_plan`, `awr_feature_status`, `awr_feature_summary`, `awr_feature_list`, `awr_feature_show`는 잠금 없이 실행한다. 그 밖의 도구는 `project.json`이 아직 없을 때(최초 `awr_setup` 포함)도 잠금을 잡는다. 터미널에서 `awr.py`를 직접 실행하는 경로도 상태 조회를 뺀 동작에서 같은 잠금을 잡는다. 잠금은 진입점에서 한 번만 잡고, 병렬 검사의 자식 프로세스는 부모가 쥔 잠금 안에서 실행된다([ADR-015](../adr/ADR-015-approved-settings-change.md)).

AWR이 직접 계산하는 지문은 SHA-256이다. 객체의 지문은 키를 정렬한 JSON 문자열에 대해 계산한다. 예외는 Git blob ID다. Feature 계획의 기준 파일(`baseline.blobs`)과 자동 커밋 근거의 `blobs`는 `git hash-object`가 내는 값이며, 해시 알고리즘은 저장소의 객체 형식을 따른다.

## 상태와 전이

### 단독 작업

`awr.py`가 관리한다. 상태 이름은 `phase` 필드의 값이다.

```mermaid
stateDiagram-v2
    [*] --> READY: start 승인
    READY --> TESTING: test
    TESTING --> TESTED: 검사 통과
    TESTING --> LOCAL_FAILED: 검사 실패
    TESTING --> READY: 검사 프로세스 생성 실패
    TESTED --> REVIEWING: review 승인
    TESTED --> LOCAL_FAILED: 후보 재검사 실패
    REVIEWING --> PASS
    REVIEWING --> FAIL
    REVIEWING --> INCONCLUSIVE
    PASS --> ACCEPTED: accept 승인
    TESTED --> READY: fix 승인
    LOCAL_FAILED --> READY: fix 승인
    FAIL --> READY: fix 승인
```

| 전이 | 조건 |
| --- | --- |
| 시작 → `READY` | 작업 폴더가 깨끗하다. 기준 문서가 현재 HEAD에 커밋돼 있다. 같은 Task ID의 기록이 없다. 문서에 `[DEPENDS]`가 있으면 값이 `NONE`이다. 승인 뒤 HEAD가 그대로다 |
| `READY` → `TESTING` | HEAD가 `work_sha`와 같다. 변경 파일이 있고 모두 `[EDIT]` 범위 안, 보호 경로 밖이다. 검사 실행 파일을 찾았고 검사 출력을 받을 준비가 됐다. 이 준비가 실패하면 기록을 남기지 않고 사유와 함께 거절하며 상태는 `READY` 그대로다 |
| `TESTING` → `TESTED` / `LOCAL_FAILED` | 검사 명령의 종료 코드. 종료 코드가 0이어도 출력에서 읽은 실행 건수가 0이면 `LOCAL_FAILED`다(사람이 터미널에서 직접 실행한 검사만 출력을 읽지 않는다). 검사 전후로 변경 파일의 지문과 HEAD가 같아야 결과를 기록한다 |
| `TESTING` → `READY` (미기동) | 운영체제가 검사 프로세스의 생성을 거부한 경우에만. 사유를 `launch` 필드에 적은 기록을 한 건 덧붙인다. 설정, 작업 모드, 수정 허가 내용, 수정 횟수는 그대로다. 자동으로 다시 실행하지 않는다. 프로세스가 만들어진 뒤의 실패에는 적용하지 않는다([ADR-014](../adr/ADR-014-check-not-started.md)) |
| `TESTED` → `REVIEWING` | `repo`가 `local`이 아니다. 작업 폴더가 깨끗하다. HEAD가 `work_sha`의 후손인 새 커밋이다. 이 SHA의 `call-<SHA>.lock`이 없다. diff에 바이너리·심볼릭 링크·하위 모듈이 없다. 후보에서 검사를 다시 실행해 통과한다. 필수 CI가 이 SHA에서 통과했다. 승인 전후의 CI 근거가 같다 |
| `REVIEWING` → `PASS` / `FAIL` / `INCONCLUSIVE` | 평가 보고서가 형식에 맞고 후보 SHA·기준 지문·입력 지문이 일치하면 보고서의 판정을 따른다. 해석할 수 없거나 근거가 맞지 않으면 `INCONCLUSIVE`다 |
| `PASS` → `ACCEPTED` | HEAD가 후보와 같다. 저장된 보고서를 다시 검증한다. 승인 뒤 CI를 다시 조회한 결과가 평가 때의 근거와 같다 |
| → `READY` (수정) | `TESTED`, `LOCAL_FAILED`, `FAIL`에서만. 수정 횟수가 3회 미만이다. 대상 기준 ID가 문서에 있고, `FAIL`이면 보고서에서 위반으로 판정된 기준이다. 근거와 가설이 있다. 누적 활동 시간이 1,200초 미만이다 |

`repo`가 `local`인 프로젝트는 평가와 채택을 하지 않으므로 `TESTED`가 마지막 상태다. `ACCEPTED`는 로컬 기록일 뿐이고 AWR은 병합하지 않는다.

### 병렬 배정

`parallel.py`가 관리한다. 두 Task 각각은 자신의 worktree에서 단독 작업과 같은 `phase`를 가진다. 배정 시작과 함께 두 Task가 모두 `READY`가 된다. 그 위에 배정 단위의 기록이 더해진다.

| 단계 | 기록 | 조건 |
| --- | --- | --- |
| 작업 키 발급 | `<TASK-ID>.lease` (`done: false`) | Task가 `READY`이고 HEAD가 `work_sha`와 같다 |
| 제출 | `<TASK-ID>.lease` (`done: true`, `fingerprint`) | 작업 키가 맞다. 배정 때와 다른 새 변경이 있다. 제출하면 그 키로는 더 쓸 수 없다 |
| 기능 검사 | 각 Task의 `TESTING` → `TESTED` / `LOCAL_FAILED` | 제출돼 있고 현재 파일이 제출 지문과 같다 |
| 통합 | `integration.json`: `RUNNING` → `PASS` / `LOCAL_PASSED` / `CONFLICT` / `TEST_FAILED` / `BLOCKED` | 두 Task가 `PASS`(로컬 프로젝트는 `TESTED`)이고 후보 커밋이 있다. 실제 변경 경로가 서로 겹치지 않는다. 승인 전후의 근거가 같다 |
| 채택 | `accepted.json` | 원격 프로젝트만. 통합이 `PASS`이고 그 뒤 후보·CI·보고서가 그대로다 |
| 종료 | `summary.json`, `closed.json` | 승인 양식. 언제든 가능하다 |

`LOCAL_PASSED`는 로컬 프로젝트의 통합 검사 통과다. 채택으로 이어지지 않는다. 종료된 배정의 Task는 이후 `awr_status`에서 `ACCEPTED`(채택 기록 있음), `INTEGRATED`(Feature 묶음으로 통합됨), `CLOSED`(그 밖) 중 하나로 보인다.

통합 뒤에만 드러난 결함은 통합 결과가 `TEST_FAILED`이고 해당 Task의 HEAD가 그때의 후보와 같을 때 `PASS` 상태에서도 수정 허가를 받을 수 있다.

### Feature

`feature.py`가 관리한다. Feature 자체의 `phase`와, 묶음 안 각 Task의 `phase`가 따로 있다.

```mermaid
stateDiagram-v2
    [*] --> PLANNED: 계획 승인
    PLANNED --> PLANNED: 계획 재승인
    PLANNED --> ACTIVE: 기준 커밋
    ACTIVE --> ACTIVE: 묶음 통합
    ACTIVE --> REVIEW: 마지막 묶음 통합
    ACTIVE --> PLANNED: Task 추가 승인
    REVIEW --> PLANNED: Task 추가 승인
    REVIEW --> LOCAL_REVIEWED: 최종 승인
    REVIEW --> ACCEPTED: 최종 승인
    PLANNED --> CLOSED: 중단 승인
    ACTIVE --> CLOSED: 중단 승인
    REVIEW --> CLOSED: 중단 승인
```

| 전이 | 조건 |
| --- | --- |
| 시작 → `PLANNED` | 진행 중인 배정·Feature·단독 작업이 없다. Feature ID와 Task ID를 쓴 적이 없다. 작업 폴더의 변경이 계획에 적은 기준 파일 목록과 정확히 같다. Feature 브랜치가 아직 없다. 미리보기의 `plan_id`가 지금 계산한 값과 같다. 승인 전후로 계획·기준 파일·저장소 상태가 같다 |
| `PLANNED` → `ACTIVE` | 아래 "승인한 계획과 실제 상태의 일치 확인"의 검사를 통과하고, Feature 브랜치(`awr/feature/<ID>`)로 전환해 기준 커밋을 만든다. 기준 파일이 없는 계획은 깨끗한 HEAD를 그대로 쓴다 |
| `ACTIVE` → `ACTIVE` | 현재 묶음의 모든 Task가 `TESTED`이고 미커밋 변경이 없으며 자동 커밋 기록과 후보가 일치한다. 통합 검사가 `PASS`이고 실제 저장소에서 다시 만든 트리가 검사한 트리와 같다 |
| `ACTIVE` → `REVIEW` | 통합을 마친 Task가 계획의 모든 Task를 포함한다 |
| → `PLANNED` (Task 추가) | 진행 중인 묶음이 없다. 현재 폴더가 Feature 브랜치의 마지막 검증 결과에 있다. 변경된 파일이 추가할 Task의 기준 파일뿐이다. 이전 평가 결과(`review`)는 지운다 |
| `PLANNED` → `PLANNED` (재승인) | 기준 커밋이 아직 없다. Task 목록이 같다. 기준 파일이나 기준 커밋 메시지가 승인 때와 다르다 |
| `REVIEW` → `LOCAL_REVIEWED` | 로컬 프로젝트. 규칙 밖 커밋과 커밋 키 충돌이 없다. 요청에 담긴 검토 대상(Feature, 최초 기준, 후보, 검토 식별자)이 현재와 같다. 승인을 기다리는 동안 상태와 검토 식별자가 바뀌지 않았다 |
| `REVIEW` → `ACCEPTED` | 원격 프로젝트. 위 조건에 더해, 이 후보에 대한 평가가 `PASS`이고 승인 뒤 다시 조회한 CI 근거가 평가 때와 같다 |
| → `CLOSED` | 승인 양식. 진행 중인 묶음이 있으면 함께 종료한다 |

`REVIEW` 단계의 독립 평가 결과는 Feature의 `phase`를 바꾸지 않고 상태 기록의 `review.verdict`에 `REVIEWING`, `PASS`, `FAIL`, `INCONCLUSIVE` 중 하나로 남는다.

`LOCAL_REVIEWED`는 공식 채택이 아니다. `final.json`의 `official`이 `false`다. 두 경우 모두 AWR은 병합하지 않는다.

묶음 안의 Task는 병렬 배정과 같은 구조(worktree, 작업 키, `READY` → `TESTING` → `TESTED` / `LOCAL_FAILED`)를 쓴다. 다른 점은 두 가지다. Task별 독립 평가가 없어 `TESTED`가 통합의 조건이다. 후보 커밋을 양식 없이 자동으로 만든다. 병렬 배정과 같이 검사 출력에서 실행 건수를 읽어 0건이면 `LOCAL_FAILED`로 기록한다(건수를 읽을 수 없으면 종료 코드만 본다).

## 검사 결과와 후보의 결합

검사한 내용과 커밋·평가·채택한 내용이 같은지는 다음 값들로 확인한다.

- **검사한 파일 지문(`tested_hash`).** 기준 커밋 이후 바뀐 모든 파일(추적되지 않는 새 파일 포함)의 경로, 파일 모드, 내용의 SHA-256을 묶은 지문이다. 검사 직전에 계산하고, 검사가 끝난 뒤 다시 계산해 다르면 결과를 채택하지 않는다. 검사 중 HEAD가 바뀌어도 채택하지 않는다.
- **후보 커밋.** 승인형 후보 커밋(`awr_commit`)과 자동 커밋은 마지막 상태가 `TESTED`이고 HEAD가 `work_sha`와 같으며 현재 파일의 지문이 `tested_hash`와 같을 때만 만든다. 커밋 뒤에는 커밋의 부모가 직전 HEAD인지, 커밋에 든 파일 목록이 요청한 목록과 같은지 확인한다.
- **기준 문서 지문(`criteria_hash`).** 기준 문서 전문을 상태 기록에 함께 저장하고, 읽을 때마다 전문의 지문이 저장된 값과 같은지 확인한다. 배정에서는 `plan.json`의 지문과도 대조한다.
- **평가 입력의 고정값.** 평가를 보낼 때 `candidate_sha`, `criteria_hash`, `input_hash`(전송 자료 전체의 지문)를 함께 보내고, 돌아온 보고서가 세 값을 그대로 담고 있는지 확인한다.
- **CI 근거.** 평가 전에 조회한 CI 결과를 상태에 저장한다. 승인 직후와 채택 직전에 다시 조회해 저장한 값과 다르면 중단한다.
- **통합 근거.** 통합 전에 기준 커밋, 후보 SHA, CI 근거, 보고서 지문을 묶어 두고 통합 검사 뒤 다시 계산해 같을 때만 결과를 인정한다. Feature는 임시 저장소에서 검사한 트리의 해시와 실제 저장소에서 다시 합친 트리의 해시가 같을 때만 반영한다.
- **평가는 후보당 한 번.** 평가를 호출하기 직전에 `call-<SHA>.lock`을 배타적으로 만든다. 같은 후보에 대한 두 번째 호출은 거절한다.

## 승인한 계획과 실제 상태의 일치 확인

Feature는 계획 승인 한 번으로 여러 단계를 양식 없이 실행한다. 그래서 자동 단계마다 지금 하려는 일이 승인한 계획 안에 있는지 서버가 확인한다.

자동 단계(기준 커밋, 묶음 시작, 자동 커밋, 통합)는 실행 전에 아래 공통 검사(`Feature.authorize`)를 거친다. 독립 평가, 최종 승인, 계획 변경과 재승인은 자동 단계가 아니다. 각각 별도의 승인 양식을 받는 단계이며, 양식을 만들기 전에 같은 공통 검사를 거친다. 평가와 최종 승인은 서로 다른 단계다. 평가는 전송 승인을 받아 `review`를 기록하고, 최종 승인은 따로 요청해 따로 승인받는다.

1. 현재 `phase`가 그 단계를 허용한다.
2. 지금의 `project.json`이 계획에 저장된 승인 당시 설정과 같다.
3. 상태 기록의 `plan_hash`가 마지막 계획 파일의 지문과 같다.
4. 계획에 승인 요청 ID가 있으면, `approvals.jsonl`에 그 ID의 요청 행(같은 도구)과 승인된 응답 행이 있다.

4번은 기록이 있는지 확인하는 것이다. 누가 응답했는지를 증명하지는 않는다. 이 한계는 [승인](approval.md)에서 다룬다.

단계별 추가 검사는 다음과 같다.

- **계획 ID(`plan_id`).** 미리보기가 계획 내용, 기준 문서 전문, 프로젝트 설정을 묶은 지문을 돌려준다. 시작 요청은 이 값을 다시 계산해 같을 때만 양식을 띄운다. 양식에 답하는 동안 내용이 바뀌었는지도 응답 뒤 한 번 더 확인한다.
- **출발점.** 계획의 각 차수는 한 커밋 위에서 승인된다. 기준 커밋을 만들기 전에는 HEAD가 정확히 그 커밋이어야 하고, 만든 뒤에는 HEAD가 그 기준 커밋이어야 한다. 다른 커밋이 끼어 있거나 브랜치가 다르면 기준 커밋, Task 배정, 검사를 시작하지 않고 예상한 커밋과 현재 HEAD를 알려 준다.
- **기준 파일 내용.** 승인 시점에 기준 파일마다 Git이 저장할 blob 해시(`git hash-object`)를 계획에 기록한다. 기준 커밋 전에 파일이 추가·삭제·변경돼 있으면 멈추고 무엇이 달라졌는지 나열한다. blob 해시로 비교하므로 줄 끝 변환 설정 때문에 작업 파일의 바이트만 달라진 경우는 변경으로 보지 않는다. 이어 가려면 승인한 내용으로 되돌리거나 `awr_feature_amend`로 지금 내용을 다시 승인받는다. 재승인은 새 계획 파일을 만들고 이전 차수를 대체한다(`supersedes`).
- **기준 문서.** 묶음을 시작할 때 HEAD에 커밋된 기준 문서의 지문(줄 끝을 LF로 맞춰 계산)이 계획의 `contracts`와 같은지 확인한다.
- **다음 묶음.** 남은 Task로 다시 계산한 첫 묶음이 계획에 저장된 다음 묶음과 같아야 한다.
- **Feature 브랜치의 위치.** 묶음 시작, 평가, 최종 승인 전에 현재 브랜치가 Feature 브랜치이고 HEAD가 마지막 검증 결과(`tip`)이며 작업 폴더가 깨끗한지 확인한다.
- **검토 대상.** 최종 승인 요청에 방금 검토한 Feature ID, 최초 기준, 후보, 검토 식별자를 넘기면, 현재 값과 다를 때 양식을 띄우지 않는다.

## 자동 커밋

Feature에서 기준 커밋과 Task별 후보 커밋은 계획 승인의 범위 안에서 양식 없이 만든다(`feature.py`의 `journal()`, `local_commit.py`의 `auto_commit()`).

### 조건

- 요청한 메시지가 승인한 커밋 규칙에 맞는다. 첫 줄이 120자 이하이고 규칙의 정규식 전체에 맞아야 하며, 본문은 빈 줄 하나 뒤에 온다. 줄 끝 공백, 연속된 빈 줄, 제어 문자, 비밀값으로 보이는 문자열이 있으면 거절한다. 규칙을 `conventional`로 지정하면 Conventional Commits 형식의 정규식을 쓴다.
- 후보 커밋은 Task가 현재 묶음에 있고, `TESTED`이며 종료 코드가 0이고, 위의 후보 커밋 조건을 모두 만족해야 한다.
- 기준 커밋은 대상이 새 Task의 기준 문서와 `[LOCK]`에 적힌 공개 시험 파일뿐이어야 한다.
- 진행 중인 병합·리베이스·체리픽 등이 없고, `git status`의 변경 목록이 커밋할 파일 목록과 정확히 같다.

### 커밋 키와 기록 순서

커밋마다 키가 하나 있다. 기준 커밋은 `baseline-<계획 차수>`, 후보 커밋은 `<TASK-ID>-<그 Task의 몇 번째 커밋>`이다. 한 번의 커밋은 다음 순서로 진행한다.

1. 커밋할 파일의 모드·SHA-256·Git blob 해시, 현재 HEAD와 브랜치, 상태 기록의 번호와 지문, 요청 메시지를 모아 `<키>.intent.json`으로 저장한다. 이 파일을 만들지 못하면 아무것도 스테이징하지 않는다.
2. `git add`, 스테이징 상태 재확인, `git commit --only`를 실행한다. Hook은 평소대로 실행된다.
3. HEAD의 부모가 기록한 HEAD인지, 브랜치, 커밋에 든 파일 목록, Git이 저장한 blob 해시, 커밋 뒤 작업 폴더가 깨끗한지를 확인한다.
4. Git이 실제로 저장한 메시지를 읽어 승인한 규칙과 대조한다.
5. `automation.jsonl`에 한 줄을 쓴다(계획 ID와 차수, 승인 요청 ID, 직전 HEAD, 커밋 SHA, 파일, 저장된 메시지와 그 지문, 요청한 메시지, 규칙 판정, `tested_hash`, 실행 건수 등).
6. `<키>.result.json`을 저장한다.
7. Feature 상태 기록의 `commits`에 SHA를 추가한다.

### 중단 뒤 이어받기

같은 요청을 다시 보내면 남아 있는 파일과 Git 이력을 대조해 어디까지 진행됐는지 판단한다.

| 남은 기록 | Git의 상태 | 처리 |
| --- | --- | --- |
| `result.json` 있음, 규칙에 맞음 | — | 저장된 결과를 그대로 돌려준다. 커밋하지 않는다 |
| `intent.json`만 있음 | HEAD가 기록한 커밋 그대로다(위 3번 검사를 모두 통과) | 커밋은 됐고 기록만 끊긴 것으로 본다. `recovered: true`로 표시해 5번부터 이어 간다 |
| `intent.json`만 있음 | HEAD가 기록한 직전 HEAD 그대로다 | 커밋되지 않은 것으로 본다. 근거 파일을 `void-<난수>.json`으로 옮기고 새로 시도한다 |
| `intent.json`만 있음 | 그 밖(HEAD가 다른 곳에 있음, 승인한 내용이나 부모와 다름) | 결과를 확정할 수 없다고 알리고 멈춘다 |

Hook이 스테이징 뒤 커밋을 거절한 경우에는 스테이징된 상태가 남는다. 다음 시도는 변경 목록이 같고 모두 스테이징된 상태일 때에 한해 그 상태에서 이어 간다. 기준 파일이면 내용이 승인한 blob 해시와 같아야 한다.

### 중복 방지

- 같은 키의 `result.json`이 있으면 다시 커밋하지 않는다. 파일을 배타적으로 만들기 때문에 같은 키로 두 결과가 저장될 수 없다.
- `automation.jsonl`에 같은 키, 같은 SHA의 줄이 여러 번 있으면 한 커밋으로 센다(복구 과정에서 다시 쓴 줄이다).
- 같은 키에 다른 SHA를 쓰려 하면 거절한다. 예외는 그 줄이 어느 커밋을 대체하는지(`replaces`) 밝힌 경우뿐이다.
- 기록에 같은 키로 서로 다른 커밋이 이미 있으면 통합과 최종 승인을 막고 `awr_feature_status`의 `notes`와 `commit_conflicts`에 표시한다. 어느 쪽이 맞는지 자동으로 고르지 않는다.

### 저장된 커밋 제목과 Hook

Hook은 메시지를 바꾸거나 본문을 덧붙일 수 있다. 그래서 요청한 메시지가 아니라 Git에 저장된 메시지를 다시 읽어 검사한다. 저장된 메시지는 첫 줄이 120자 이하이고 규칙에 맞으며 둘째 줄이 비어 있으면 통과한다. 요청과 달라졌는지는 `message_changed`로 기록한다.

저장된 제목이 규칙 밖이면 다음과 같이 처리한다.

- 커밋과 기록은 그대로 둔다. `result.json`에 `rule_ok: false`로 남기고 `automation.jsonl`에는 `auto_commit_rejected` 이벤트로 쓴다.
- 이 커밋은 Task의 커밋으로 세지 않는다. 통합과 최종 승인을 막는다.
- 개발자가 해당 작업 폴더에서 직접 `git commit --amend`로 제목만 고친 뒤 같은 요청을 다시 보내면, HEAD가 새 커밋이고 부모·브랜치·파일·내용이 기록과 같으며 새 제목이 규칙에 맞을 때 그 커밋을 받아들인다. 결과는 `<키>.resolved.json`에 `replaces`와 함께 저장한다.

## 수동 복구가 필요한 상황

AWR은 `git reset`, `git commit --amend`, 다른 브랜치로의 체크아웃, 브랜치·worktree·파일 삭제, 푸시, 대상 브랜치로의 병합을 하지 않는다. Feature가 하는 Git 쓰기는 Feature 브랜치 생성과 전환, 지정한 파일의 커밋, worktree와 Task 브랜치 생성, 검증한 결과로의 fast-forward뿐이다. 아래 상황에서는 멈추고 사람의 조치를 기다린다.

| 상황 | AWR의 동작 | 필요한 조치 |
| --- | --- | --- |
| 계획 승인 뒤 HEAD나 브랜치가 승인한 출발점과 다름 | 기준 커밋·배정·검사를 시작하지 않음 | 더해진 커밋을 다른 브랜치로 옮기는 등 HEAD를 예상한 커밋으로 되돌린 뒤 재요청하거나, Feature를 중단하고 새로 계획 |
| 기준 커밋 전 기준 파일이 바뀜 | 커밋하지 않고 차이를 나열 | 승인한 내용으로 되돌리거나 재승인 |
| 자동 커밋 시도의 결과를 확정할 수 없음 | 파일과 커밋을 그대로 두고 멈춤 | 작업 폴더에서 `git status`, `git log -1`로 확인한 뒤 재요청, 작업자 재배정, 또는 Feature 중단 |
| Hook이 커밋을 거절 | 변경과 스테이징을 그대로 둠. 자동 재시도 없음 | 원인을 고친 뒤 같은 요청을 다시 보냄 |
| 저장된 커밋 제목이 규칙 밖 | 커밋을 두고 통합·최종 승인을 막음 | 직접 `git commit --amend`로 제목을 고친 뒤 재요청하거나 Feature 중단 |
| 같은 커밋 키에 서로 다른 커밋이 기록됨 | 통합·최종 승인을 막음 | `automation.jsonl`과 Git 이력을 대조. 이 상태를 풀어 주는 도구는 없다 |
| 묶음 통합이 `CONFLICT` 또는 `TEST_FAILED` | Feature 브랜치를 마지막 검증 결과에 둠 | 결함 한 건을 수정 허가로 고치고 검사·자동 커밋 뒤 다시 통합하거나 Feature 중단 |
| 묶음 통합이 `BLOCKED` | 코드 결함으로 단정하지 않음 | 상태를 조회해 원인 확인 뒤 재요청 또는 중단 |
| Feature 브랜치가 마지막 검증 결과에서 벗어남 | 반영·시작·승인을 하지 않음 | 브랜치와 HEAD를 직접 맞춤 |
| 묶음을 만든 직후 Feature 기록이 끊김 | 다음 요청에서 그 묶음을 이어받아 기록함. 작업 키는 다시 줄 수 없음 | Task마다 재배정 승인 |
| 번호 붙은 기록에 빠진 번호가 있음 | 이어 가지 않음 | 기록을 직접 확인 |
| 승인 뒤 `project.json`이 바뀜 | 자동 단계를 실행하지 않음 | 설정을 되돌리거나 Feature를 중단하고 새로 계획 |
| 승인형 커밋(`awr_commit`, `awr_batch_baseline`)의 결과 확인 실패 | 스테이징이나 커밋이 남을 수 있음. 복구·재시도 없음 | `git status`, `git log -1`로 확인 |
| 병렬 배정의 통합 기록이 `RUNNING`으로 남음 | 다시 통합하지 않음 | 상태 확인 뒤 배정 종료 |
| 검사나 평가 도중 프로세스가 끊겨 Task가 `TESTING` 또는 `REVIEWING`으로 남음. 검사하는 동안 작업 파일이나 HEAD가 바뀐 경우도 `TESTING`으로 남는다 | 그 상태에서 나가는 전이가 없음 | 배정·Feature는 종료(중단)할 수 있다. 단독 작업은 종료 도구가 없다 |
| 검사 실행 파일을 찾지 못했거나 검사 프로세스를 만들지 못함 | 수동 복구가 필요하지 않다. 상태는 `READY`이고 사유가 응답에 나온다 | 실행 파일을 쓸 수 있게 한 뒤 같은 작업의 검사를 다시 요청한다. 등록한 명령 자체가 틀렸다면 바꿀 방법이 없다 |
| 평가가 `INCONCLUSIVE`이거나 호출 뒤 끊김 | 같은 후보로 다시 평가하지 않음 | 수동 검토. Feature는 Task 추가로 후보가 바뀌면 다시 평가할 수 있다 |
| 배정 준비 도중 실패 | 일부 브랜치·worktree가 남을 수 있음 | 상태 확인 뒤 종료. 남은 브랜치와 폴더는 직접 정리 |

끝난 배정과 Feature의 브랜치, worktree, 기록은 지우지 않는다. 정리와, Feature 브랜치를 원래 브랜치에 병합하는 일은 개발자가 한다. Feature 방식에서 실제로 겪은 중단 사례와 대응은 [Feature 복구 사례](../engineering/feature-recovery.md)에 있다.

## 동시 실행과 중복 요청의 제약

- **한 저장소에 진행 중인 배정 하나, Feature 하나.** `batches/active.json`과 `features/active.json`이 각각 하나뿐이다. Feature의 묶음이 배정 자리를 쓰므로 Feature가 진행 중이면 별도의 병렬 배정을 시작할 수 없고, 반대도 같다. 진행 중인 단독 작업(`READY`, `TESTING`, `REVIEWING`)이 있어도 배정과 Feature를 시작할 수 없다.
- **진행 중에는 다른 방식의 도구를 거절한다.** 배정이나 Feature가 열려 있으면 단독 작업의 시작·검사·평가·채택은 거절된다. Feature가 열려 있는 동안 허용되는 것은 Feature 도구, 작업자의 파일 도구, 상태 조회, 기능 검사, 재배정, 수정 허가다. 묶음의 커밋·통합·종료는 Feature 도구로만 한다.
- **ID는 다시 쓰지 않는다.** 한 번 쓴 Task ID와 Feature ID는 중단된 것이라도 같은 저장소에서 다시 쓸 수 없다.
- **요청은 한 번에 하나.** 저장소 단위 잠금은 기다리지 않고 실패한다. 한 요청이 승인 응답이나 평가를 기다리는 동안 같은 저장소에 대한 다른 변경 요청은 거절된다. 동시 구현은 worktree가 분리돼 있다는 뜻이며, 서버가 변경 요청을 동시에 처리한다는 뜻이 아니다.
- **저장소 위치에 묶인다.** 계획과 배정은 저장소의 절대 경로를 기록한다. 폴더를 옮기면 "소유 정보가 다릅니다"로 멈춘다. worktree를 옮기거나 그 브랜치를 바꿔도 해당 Task는 `BLOCKED`로 보인다.
- **중복 요청.** 같은 전이를 두 번 요청하면 둘째는 번호 파일의 배타적 생성에서 실패한다. 평가는 후보당 한 번, 커밋은 키당 한 번, 기준 검토는 초안의 지문당 한 번이다.
- **수정 한도.** Task당 수정 허가는 3회, 누적 활동 시간은 1,200초 미만이다.
- **같은 사용자 권한의 파일 조작은 막지 못한다.** 상태 파일은 서명이나 암호화가 없는 평문 JSON이다. `plan_hash`, 기준 문서 지문, 번호 연속성 검사는 일부만 바뀐 기록을 찾아내지만, 같은 권한으로 관련 파일을 함께 고치는 것을 막는 장치는 코드에 없다. 작업자의 편집 범위 제한도 AWR의 파일 도구를 거친 쓰기에만 적용된다. worktree에 직접 쓴 변경은 그 시점에 막지 못하고, 이후의 범위 검사와 지문 대조에서 걸러진다.
- **설정은 등록하고, 바꿀 때는 승인을 거친다.** `awr_setup`은 `project.json`을 덮어쓰지 않는다. 등록한 값은 `awr_settings`(대화)나 `awr.py settings`(터미널)로 바꾼다. 바꿀 때마다 설정의 회차(`revision`)가 1씩 오르고 `changes/`에 의도 기록과 완료 기록이 남는다([ADR-015](../adr/ADR-015-approved-settings-change.md)). 끝나지 않은 설정 변경이 있으면 조회가 아닌 요청은 모두 거절된다.
- **설정 변경이 끝나지 않았을 때.** 개요의 `settings_change.stage`로 가른다.
  - `replaced`: 설정은 새 값이고 작업 기록 일부가 남았다. 같은 도구에 시도 ID와 `resume`을 지정해 다시 승인받으면 남은 기록만 쓴다.
  - `intent`: 적용된 것이 없다. 시도 ID와 `void`로 무효로 한 뒤 변경을 다시 요청한다. 회차는 쓰이지 않는다.
  - `conflict`: 설정 파일이 이전 값도 새 값도 아니거나, 옮길 작업에 예정과 다른 기록이 있다. `reason`에 어느 쪽인지 적힌다. `conflict`에 적힌 작업의 기록 폴더(`<키>/`)와 `changes/`의 의도 기록을 비교해 무엇이 끼어들었는지 확인한다. AWR은 이 상태를 자동으로 풀지 않는다. 이어서 적용과 무효 처리 모두 거절된다.
  - `unclear`: 변경 기록끼리, 또는 변경 기록과 설정 파일·작업 기록이 맞지 않는다. 사유에 어느 파일인지 적힌다.
  - 뒤의 두 경우에 기록을 지우거나 고쳐 쓰면 무엇이 승인됐는지의 근거가 사라진다. 원인(직접 고친 파일, 이전 판과 함께 쓴 흔적, 복원한 백업)을 먼저 확인한다. 이 상태에서 나가는 도구는 없다. 차단은 기록이 다시 서로 맞을 때 풀린다.

## 검증 근거

이 문서의 내용은 `awr.py`, `parallel.py`, `feature.py`, `local_commit.py`, `integration.py`, `approval.py`, `manager.py`의 코드에서 확인했다. 대응하는 오프라인 시험은 다음 파일에 있다. 모두 임시 Git 저장소에서 모의 승인·모의 CI·모의 평가로 실행하며 모델을 호출하지 않는다.

- `tests/test_feature.py`: Feature의 전이, 통합 실패 뒤 브랜치 유지, 승인 전후 변경 감지, 잠금, 중단, 검사한 파일에 묶인 자동 커밋, Hook 거절.
- `tests/test_feature_fix.py`: 승인 뒤 기준 파일 변경과 재승인, 줄 끝 변환, Hook이 바꾼 메시지, 규칙 밖 제목과 복구, 커밋 각 단계에서의 중단과 이어받기, 같은 키의 다른 SHA, 출발점이 달라진 경우.
- `tests/test_parallel.py`: 두 Task의 전이, 재배정과 작업 키, 통합 뒤 수정, 기준 변경.
- `tests/test_integration.py`: 임시 저장소 통합과 실제 저장소에서의 재구성.

"수동 복구가 필요한 상황" 가운데 단독 작업이 `REVIEWING`으로 남는 경우는 시험이 있다. `tests/test_workflow.py`의 `test_interruption_no_duplicate_even_after_missing_last_record`가 평가 호출 중 중단된 뒤 상태가 `REVIEWING`으로 남고 같은 후보를 다시 호출하지 않는 것을 확인한다. `TESTING`으로 남는 경우 가운데 두 가지는 `tests/test_check_launch.py`가 확인한다: 시작된 검사의 종료를 기다리다 실패한 경우와 검사하는 동안 작업 파일이 바뀐 경우다. 같은 파일이 검사를 시작하지 못한 경우의 전이와 사유 전달도 확인한다. 실행 도중 서버가 끝나 `TESTING`으로 남는 경우, 통합 기록이 `RUNNING`으로 남는 경우, 묶음을 만든 직후 기록이 끊기는 경우는 코드의 조건문에서 확인한 것이며 `tests/`에서 대응하는 시험을 찾지 못했다(미검증).
