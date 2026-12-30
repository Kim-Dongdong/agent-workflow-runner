# 워크플로

AWR이 지원하는 세 가지 작업 방식의 흐름과, 각 단계에서 누가 무엇을 하는지 설명한다. 상태 이름과 전이 조건은 [상태 관리](state-management.md), 묶음 계산은 [스케줄링](scheduling.md), 승인 양식은 [승인](approval.md)에 있다.

## 세 가지 방식

| | 단독 작업 | 병렬 배정 | Feature |
|---|---|---|---|
| 단위 | Task 하나 | 독립적인 Task 두 건 | 기능 하나를 이루는 Task 1~12건 |
| 동시 구현 | 1 | 2 | 1~3 (기본 3) |
| 승인 | 시작, 커밋, 평가 전송, 수정, 채택마다 | 배정, 후보 커밋, 평가 전송, 통합 채택마다 | 로컬 전용은 계획 1회와 최종 1회. 원격은 독립 평가마다 전송 승인 추가. 예외 상황은 별도 |
| 로컬 커밋 | 요청과 승인이 있을 때 | 요청과 승인이 있을 때 | 계획 승인에 따라 Task별 자동 |
| 구현 모듈 | `awr.py` | `parallel.py` | `feature.py` |

한 저장소에서 Feature는 한 번에 하나만 진행한다. Feature가 진행 중이면 단독 작업과 병렬 배정을 새로 시작할 수 없다.

표의 승인 횟수는 정상 경로의 값이며 저장소 최초 등록의 승인은 넣지 않았다. Feature의 예외 상황은 아래 [Feature 방식](#feature-방식)의 끝에 있다.

## 공통 준비

1. **저장소 등록.** `awr_setup`으로 로컬 검사 명령과 CI 사용 여부(로컬 전용, 또는 GitHub 저장소와 필수 검사 이름)를 등록한다. 승인 양식을 거친다. 외부 CI 어댑터는 이 도구로 등록할 수 없고 터미널의 `setup` 명령으로 등록한다([외부 CI 연결](../guides/ci-provider.md)). 등록은 작업 사본마다 한 번이며 기존 설정을 덮어쓰지 않는다.
2. **기준 문서.** Task마다 `docs/awr/<TASK-ID>.md`를 만든다. 인수 기준(`[AC-01]` …)과 범위 선언이 들어간다. 단독 작업 문서는 `[EDIT]`가 필수이고 `[LOCK]`은 선택이며, 형식은 [examples/AUTH-01.md](../../examples/AUTH-01.md)를 따른다. 병렬 배정과 Feature의 Task 문서는 여기에 `[DEPENDS]`가 필수로 더해지고 `[READ]`, `[RESOURCE]`를 선언할 수 있다. Task가 한 건뿐인 Feature도 선행 작업이 없으면 `- [DEPENDS] NONE`을 적어야 계획이 통과한다. 형식은 [examples/parallel/](../../examples/parallel/ITEM-01.md)을 따른다.
3. **기준 커밋.** 검사, 평가, 통합은 기준 문서와 공개 테스트가 들어 있는 커밋을 기준으로 한다. 이 커밋을 만드는 시점은 방식마다 다르다.
   - 단독 작업과 병렬 배정: 시작 전에 개발자의 요청으로 커밋한다(`awr_commit`의 `kind=baseline`, `awr_batch_baseline`). 시작할 때 커밋되지 않은 변경과 추적되지 않은 파일이 없어야 한다.
   - Feature: 시작 전에 커밋하지 않아도 된다. 커밋되지 않은 변경의 목록이 계획에 넣은 기준 파일 목록과 정확히 같아야 하고, 그 파일들은 스테이징하지 않은 새 파일이나 수정이어야 한다. `git add`한 파일이 있으면 시작 요청이 거절된다. 목록에는 새 Task마다 기준 문서가 있어야 하고, 그 밖의 파일은 기준 문서의 `[LOCK]`에 적은 공개 시험만 허용된다. `awr_feature_plan`의 미리보기는 목록만 비교하므로 스테이징 상태는 시작 요청에서 걸러진다. 조건이 맞으면 계획 승인 뒤 서버가 Feature 브랜치에 기준 커밋을 만든다. 기준 파일이 이미 커밋돼 있으면 목록을 비우고 새 기준 커밋 없이 시작한다. 그 밖의 변경이 있으면 시작하지 않는다.

## Feature 방식

```mermaid
sequenceDiagram
    actor Dev as Developer
    participant M as Manager Agent
    participant S as MCP Server
    participant W as Parallel Workers
    participant G as Git

    Dev->>M: 기능 요청
    M->>M: Criteria Agent로 Task별 기준 문서와 공개 테스트 작성
    M->>S: awr_feature_plan
    S-->>M: 실행 묶음, 대기 사유, plan_id
    M->>S: awr_feature_start
    S->>Dev: 계획 승인 양식
    Dev-->>S: 승인
    S->>G: 기능 브랜치 생성, 기준 커밋
    loop 묶음마다
        M->>S: awr_feature_next
        S->>G: Task별 브랜치와 worktree
        S-->>M: 배정 (Task, 작업 키)
        M->>W: 배정 전달 (최대 3건 동시)
        W->>S: 파일 읽기·쓰기, 제출
        M->>S: awr_batch_test
        S->>G: 등록된 검사 실행
        M->>S: awr_feature_commit (Task마다)
        S->>G: 조건 확인 후 자동 로컬 커밋
        M->>S: awr_feature_integrate
        S->>G: 임시 저장소에서 병합과 전체 검사, 통과 시 기능 브랜치 이동
    end
    M->>S: awr_feature_summary
    M-->>Dev: 검토 자료 (요약, 커밋별 과정, 검증, 승인 기록)
    Dev->>M: 최종 승인 요청
    M->>S: awr_feature_accept (검토한 대상 식별자 전달)
    S->>Dev: 최종 승인 양식
    Dev-->>S: 승인
```

단계별 설명이다.

1. **계획.** `awr_feature_plan`은 읽기 전용이다. Task의 선언을 읽어 실행 묶음과 "함께 실행할 수 없는 이유"를 계산하고 `plan_id`를 돌려준다. 저장소의 커밋 규칙을 찾지 못하면 Manager가 Conventional Commits를 제안한다.
2. **계획 승인.** `awr_feature_start`가 승인 양식을 띄운다. 양식에는 포함되는 자동 실행과 포함되지 않는 것, 실행 순서, 검사 명령, 커밋 규칙이 들어간다. 승인은 그 시점의 기준 문서·공개 테스트 내용과 기준 커밋에 묶인다.
3. **구현.** 저장소를 `awr/feature/<ID>` 브랜치로 전환하고, 커밋되지 않은 기준 문서와 공개 테스트가 있으면 기준 커밋으로 만든다. 묶음마다 Task별 브랜치와 작업 폴더를 만들고 작업자에게 배정한다.
4. **검사와 자동 커밋.** 제출된 Task에 등록된 검사를 실행하고, 통과한 Task를 승인한 규칙의 메시지로 커밋한다. Task 시작, 커밋, 묶음 전환마다 묻지 않는다.
5. **묶음 통합.** 묶음의 후보를 임시 저장소에서 순서대로 합치고 전체 검사를 실행한다. 통과하면 기능 브랜치를 통합 결과로 옮긴다. 충돌이나 검사 실패 시 기능 브랜치는 마지막으로 검증한 결과에 머문다.
6. **최종 검토.** 모든 묶음이 끝나면 상태가 REVIEW가 된다. Manager는 요청이 없어도 검토 자료를 보여 주고 멈춘다. 자료를 보여 주는 것만으로는 승인되지 않는다.
7. **독립 평가.** 원격 프로젝트에서는 개발자가 PR을 만든 뒤 `awr_feature_review`로 평가한다. 서버는 후보 SHA와 PR을 확인하고 필수 CI를 조회한 뒤 평가 자료의 외부 전송 승인을 요청한다. 승인 응답이 오면 CI 상태와 후보 SHA를 다시 확인하고 Codex 평가를 실행한다. CI 조회는 전송 승인보다 먼저 실행되는 조회 전용 접근이다. 절차는 [독립 평가](independent-review.md)에 있다.
8. **최종 승인.** `awr_feature_accept`는 Manager가 넘긴 검토 대상(Feature ID, `review_id`, 기준과 후보 커밋)이 현재 대상과 같은지 확인한다. 다르면 승인 양식을 열지 않는다. 네 값은 선택 인자다. Manager 지침은 검토 자료의 값을 그대로 넘기게 하지만, 생략된 값은 대조하지 않는다. 승인을 기다리는 동안 상태나 검토 식별자가 바뀌었는지는 인자와 관계없이 다시 확인한다. 로컬 전용 저장소의 결과는 `LOCAL_REVIEWED`, 원격 프로젝트는 독립 평가 PASS와 최신 필수 CI가 확인될 때 `ACCEPTED`다.

예외 경로는 각각 승인 양식을 거친다: 재현된 결함의 수정, 종료된 작업자의 재배정, Task 추가(`awr_feature_amend`), 기준 문서가 바뀐 경우의 계획 재승인, 중단(`awr_feature_close`). 진행 중인 Feature의 계획 변경은 Task 추가만 지원한다.

원래 브랜치는 바뀌지 않는다. 묶음 통합이 옮기는 것은 Feature 브랜치뿐이다. 기능 브랜치를 원래 브랜치나 원격에 병합하는 일은 개발자가 한다.

## 병렬 배정

서로 독립적인 Task 두 건을 동시에 구현하고, 각각 독립 평가를 거친 뒤 두 후보의 조합을 검증하는 방식이다.

1. `awr_batch_plan`이 기준 문서 2~12건의 의존성과 충돌을 계산해 두 건씩의 순서를 제안한다.
2. `awr_batch_baseline`으로 기준 문서와 공개 테스트를 커밋하고, `awr_batch_start`로 같은 기준 커밋에서 브랜치와 worktree 두 개를 만든다. 승인 양식을 거친다.
3. 두 `parallel-worker`가 동시에 구현하고 제출한다. `awr_batch_test`가 각 사본의 변경 범위를 검사하고 등록된 검사를 실행한다.
4. 통과한 후보를 `awr_commit`으로 각각 커밋한다. 개발자가 두 브랜치를 푸시하고 PR을 만든다.
5. PR마다 `awr_review`로 필수 CI를 확인하고 독립 평가를 요청한다. 서로 다른 Codex 세션을 쓰며 한 후보의 판정을 다른 평가에 전달하지 않는다.
6. 두 평가가 PASS이면 `awr_batch_integrate`가 임시 저장소에서 두 후보를 합쳐 충돌을 확인하고 전체 검사를 실행한다.
7. `awr_batch_accept`가 채택한 커밋 조합과 통합 트리 ID를 기록한다. `awr_batch_close`는 배정만 끝내며 브랜치, 작업 폴더, 검증 기록은 남는다.

로컬 전용 저장소에서는 두 후보가 로컬 검사를 통과하고 커밋돼 있으면 통합 미리보기까지 실행한다. 이 경우 독립 평가와 채택은 제공하지 않는다.

통합 검증은 승인된 공통 기준과 두 후보의 조합에 한정된다. 원격 브랜치가 이동하거나 병합 과정에서 코드가 달라지면 그 조합을 다시 검증해야 한다.

## 단독 작업

Task 하나를 단계마다 확인하며 진행한다.

1. `awr_start`로 구현과 한 번의 로컬 검사를 허가받는다.
2. `awr_brief`의 결과를 새 `worker` Agent에 전달해 구현한다.
3. `awr_test`가 변경 범위를 확인하고 등록된 검사를 한 번 실행한다.
4. 통과한 후보를 `awr_commit`으로 커밋한다. 개발자가 푸시하고 PR을 만든다.
5. `awr_review`가 후보 SHA, 로컬 검사 결과, 필수 CI를 대조하고 전송 승인을 받아 독립 평가를 실행한다.
6. FAIL이면 재현한 결함 하나에 대해 `awr_fix`로 수정을 허가받고 2단계부터 반복한다. 수정 허가는 작업당 최대 3회다.
7. PASS이면 `awr_accept`가 최신 CI와 증거가 같은 후보에 속하는지 다시 확인하고 채택을 기록한다.

## 검사 실행 환경

- 등록한 검사 명령은 Task별 검사와 통합 검사에 공통으로 쓴다. 병렬·Feature 방식의 Task 검사에는 `AWR_TEST_PHASE=feature`와 `AWR_TASK_ID=<TASK-ID>`, 통합 검사에는 `AWR_TEST_PHASE=integration`과 `AWR_TASK_ID=INTEGRATION`이 전달된다. `AWR_TEST_NAMESPACE`는 Task와 통합본마다 다르다.
- 이 변수들은 전달만 된다. 프로젝트의 검사 스크립트가 실제로 사용해야 테스트 선택과 자원 격리가 이루어진다.
- 구현은 병렬이지만 로컬 검사는 기본적으로 순차 실행한다. worktree를 나눠도 DB, 포트, 컨테이너, 캐시는 공유될 수 있기 때문이다. 개발자가 테스트 자원 분리를 확인한 경우에만 동시 실행을 켠다.

## 읽기 전용 조회

진행 상황과 결과 조회는 상태를 바꾸지 않는다. 브랜치 전환, 파일 변경, 검사 재실행, 승인 요청, 원격 조회가 없다.

- `awr_overview`, `awr_status`, `awr_batch_status`: 설정, 작업 목록, 마지막 기록.
- `awr_feature_status`, `awr_feature_summary`, `awr_feature_show`, `awr_feature_list`: Feature의 검토 자료와 커밋별 변경. 종료된 Feature는 저장된 기준과 후보 커밋에 고정해 조회하므로 현재 HEAD나 작업 폴더의 영향을 받지 않는다. 설계와 제약은 [재조회 일관성](../engineering/review-consistency.md)에 있다.
