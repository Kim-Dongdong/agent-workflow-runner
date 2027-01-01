# 아키텍처 개요

AWR을 이루는 구성 요소와 그 사이의 책임 경계를 설명한다. 개별 주제는 같은 폴더의 [워크플로](workflow.md), [스케줄링](scheduling.md), [상태 관리](state-management.md), [승인](approval.md), [독립 평가](independent-review.md)에서 다룬다. 결정의 배경은 [ADR](../adr/README.md)에 있다.

## 설계 원칙

판단과 판정을 나눈다.

- **Agent가 하는 일**: 요구사항 분석, 코드 조사, 기준 문서와 공개 테스트 작성, 구현, 결과 설명. 결과가 매번 같다고 보장할 수 없는 일이다.
- **MCP 서버가 하는 일**: 상태 전이, 의존성과 범위 계산, 승인 요청, 검사 실행, 커밋 조건 확인, 통합 검증, 기록. 같은 입력에 같은 결과를 내야 하는 일이다.

Agent는 MCP 도구를 호출해 절차를 진행하고, 도구는 조건이 맞지 않으면 거절한다. Agent가 지침을 따르지 않더라도 서버가 확인하는 조건(승인 여부, 범위, 검사 결과와 커밋의 일치)은 우회되지 않도록 한다. 반대로 서버가 확인하지 않는 것(설명의 정확성, 선언되지 않은 의존성)은 Agent의 지침에 의존한다.

별도 실행 엔진, 오케스트레이션 서버, 작업 큐, 데이터베이스를 두지 않는다. Claude Code가 제공하는 Agent, Plugin, MCP, Elicitation을 그대로 쓴다([ADR-001](../adr/README.md), [ADR-002](../adr/README.md)).

## 구성 요소

### Claude Code 쪽

플러그인 정의는 `.claude-plugin/plugin.json`이다. 이름은 `awr`, MCP 서버 하나(`control`)를 등록한다.

| Agent | 정의 | 도구 | 역할 |
|---|---|---|---|
| `manager` | `agents/manager.md` | 하위 Agent 호출, 읽기·검색, 편집, AWR MCP 도구 전체 | 메인 대화. 요청 해석, 계획, 위임, 도구 호출, 결과 설명 |
| `criteria` | `agents/criteria.md` | 읽기·검색, 편집 | 기준 문서 초안 또는 공개 인수 테스트 한 단계 작성 |
| `worker` | `agents/worker.md` | 읽기·검색, 편집 | 단독 작업의 구현 또는 수정 한 건 |
| `parallel-worker` | `agents/parallel-worker.md` | `awr_lane_list`, `awr_lane_read`, `awr_lane_write`, `awr_lane_done` | 격리된 작업 사본에서 Task 하나를 구현. 백그라운드 실행 |

`parallel-worker`는 일반 파일 도구가 없다. 파일 읽기와 쓰기를 MCP 서버에 요청하고, 서버가 확인한 뒤 대신 수행한다. 확인 범위는 읽기와 쓰기가 다르다. 기존 파일 읽기에는 경로·형식·크기 제한만 적용하고, 쓰기와 아직 없는 파일의 확인에는 그 Task의 편집·보호 범위를 추가로 적용한다([설정](../guides/configuration.md)). `worker`는 Claude Code의 파일 도구를 직접 쓰므로 범위 위반은 사후의 변경 목록 검사로 잡는다. `manager`에도 편집 도구가 있다. 하위 Agent가 물려받도록 열어 둔 것이며 지침은 Manager의 직접 편집을 금지한다. 이 금지는 지침이고 서버가 강제하지 않는다.

Skill 두 개(`skills/plan`, `skills/work`)는 초기 버전의 수동 실행 경로다. 현재의 주 경로는 `manager` Agent다.

### MCP 서버

`manager.py`가 진입점이다. Python 표준 라이브러리만 쓰고, Claude Code가 대화마다 로컬 프로세스로 띄운다. 통신은 stdio 위의 JSON-RPC이며 `mcp_wire.py`가 처리한다.

| 모듈 | 책임 |
|---|---|
| `manager.py` | 도구 39개의 스키마와 입력 검증, 요청 분배, 저장소 단위 잠금 |
| `mcp_wire.py` | MCP 프로토콜, Elicitation 요청과 응답 판정 |
| `approval.py` | 승인 양식의 머리말 구성, 승인·자동 실행 감사 기록, 예상 밖 오류의 위치 기록 |
| `awr.py` | 저장소 설정, 단독 작업의 상태 기계, 기준 문서 해석, 범위 검사 |
| `dependencies.py` | 선언 기반 의존성·충돌 계산, 실행 묶음 계산 |
| `parallel.py` | 두 기능 병렬 배정, Feature 묶음(Task 1~3건)의 배정, worktree와 작업 키 관리 |
| `diagnosis.py` | 읽기 전용 진단: 필요한 도구와 저장소·설정의 상태를 보고 항목마다 할 일을 말한다 |
| `locks.py` | 저장소 단위 잠금. 대화 경로와 터미널 경로가 진입점에서 한 번 잡는다 |
| `settings.py` | 등록한 설정의 변경 절차: 회차, 의도·완료 기록, 중단 뒤의 판별과 이어서 적용, 등록과 변경이 함께 쓰는 값의 규칙, `READY` 작업이 있을 때 검증을 줄이는 변경의 거절. `awr_settings`와 `awr.py settings`가 부른다 |
| `lane_files.py` | 병렬 작업자의 파일 읽기·쓰기 대리와 경로·내용 제한 |
| `feature.py` | Feature 방식: 계획, 배정, 자동 커밋, 통합, 최종 승인 |
| `feature_view.py` | 진행 중이거나 종료된 Feature의 읽기 전용 조회 |
| `local_commit.py` | 조건이 맞을 때만 만드는 로컬 커밋 |
| `integration.py` | 임시 저장소에서의 병합 시뮬레이션과 통합 검사 |
| `ci_gate.py`, `provider.py` | GitHub Actions 검사 결과 대조, 외부 CI 어댑터 호출 |
| `assessment.py` | Codex 평가 자료 구성, 실행, 보고서 검증 |
| `launch.py`, `AWR.cmd`, `cli/awr.cmd` | 대상 저장소에서 Claude Code를 플러그인과 함께 시작. 세션 없이 환경 점검(`awr doctor`) |

### MCP 도구

| 구분 | 도구 |
|---|---|
| 조회 | `awr_overview`, `awr_diagnose`, `awr_status`, `awr_batch_status`, `awr_feature_status`, `awr_feature_summary`, `awr_feature_list`, `awr_feature_show` |
| 설정과 기준 | `awr_setup`, `awr_settings`, `awr_criteria`, `awr_commit` |
| 단독 작업 | `awr_start`, `awr_brief`, `awr_test`, `awr_review`, `awr_fix`, `awr_accept` |
| 병렬 배정 | `awr_batch_plan`, `awr_batch_baseline`, `awr_batch_start`, `awr_batch_reassign`, `awr_batch_test`, `awr_batch_integrate`, `awr_batch_accept`, `awr_batch_close` |
| 병렬 작업자 전용 | `awr_lane_list`, `awr_lane_read`, `awr_lane_write`, `awr_lane_done` |
| Feature | `awr_feature_plan`, `awr_feature_start`, `awr_feature_next`, `awr_feature_commit`, `awr_feature_integrate`, `awr_feature_amend`, `awr_feature_review`, `awr_feature_accept`, `awr_feature_close` |

### 대상 저장소

AWR은 대상 저장소에 플러그인 파일을 두지 않는다. 대상 저장소에 생기는 것은 다음과 같다.

- 작업 트리의 `docs/awr/<TASK-ID>.md`: Task별 기준 문서. 개발자가 검토하고 커밋하는 공개 계약이다.
- Git 관리 디렉터리 아래 `awr-claude/`: 설정, 작업 상태, 감사 기록. 커밋되지 않는다.
- 병렬 실행 시 원본 저장소 옆의 `.awr-<실행 ID>/<TASK-ID>` 작업 폴더와 Task별 브랜치.

### 외부 서비스

| 대상 | 접근 | 시점 |
|---|---|---|
| GitHub API (`gh` 사용) 또는 등록한 외부 CI 어댑터 | 조회 전용. 저장소 내용을 보내지 않는다 | 독립 평가 도구가 전송 승인을 요청하기 전과 승인 직후, 채택 전. 별도 승인 양식 없이 실행된다 |
| Codex CLI | 기준 문서, 후보 diff, 검사·CI 결과 전송 | 전송 승인 양식에 승인 응답이 온 뒤 |

원격 Feature의 독립 평가(`awr_feature_review`)는 다음 순서로 진행된다.

1. 후보 SHA와 PR 확인
2. 필수 CI 조회
3. 평가 자료 외부 전송 승인
4. CI 상태와 후보 SHA 재확인
5. Codex 평가 실행

AWR은 원격 푸시, PR 생성, 원래 브랜치나 원격 브랜치로의 병합, 원격 리뷰 게시를 하지 않는다. Feature 방식의 묶음 통합은 이와 다르다. 검증한 후보를 합친 결과로 로컬의 Feature 브랜치를 옮기며, 후보가 둘 이상인 묶음에서는 병합 커밋이 생긴다.

## 신뢰 경계

- **Agent와 서버 사이.** 승인은 도구 인자로 전달할 수 없다. 서버가 Claude Code에 Elicitation 요청을 보내고, 클라이언트가 돌려준 응답을 검증해 판정하고 기록한다. 서버가 확인하는 범위는 클라이언트의 응답까지다.
- **작업자와 파일 사이.** 병렬 작업자의 파일 접근은 서버가 대리하며 Task별 작업 키(lease)가 있어야 한다. 키는 제출 시 만료된다.
- **구현과 평가 사이.** 평가자는 새 임시 폴더의 새 세션에서 실행된다. 구현 대화, 이전 판정, Git 이력을 입력으로 받지 않는다.
- **저장소 안과 밖 사이.** 평가 자료 전송은 매번 승인을 거친다. CI 결과 조회는 승인 양식 없이 실행되는 조회 전용 접근이다.

AWR이 보장하지 않는 것도 있다. 서버, Agent, 검사 명령, Git Hook은 모두 같은 사용자 권한으로 실행된다. 같은 사용자가 상태 파일이나 감사 기록을 직접 고치는 것은 막지 못하고, 승인 양식에 자동으로 응답하는 Hook이 설정돼 있으면 사람이 확인했다는 보장이 없다. 자세한 내용은 [승인](approval.md)에 있다.
