# ADR-013. 최종 검토 자료와 끝난 Feature 조회는 기록과 Git 객체를 읽는 것으로만 제공

최종 승인 전에 사용자가 보는 검토 자료와, 이미 끝난 Feature의 재조회를 무엇을 근거로 만드는지 기록한다.

## Status

확정 (2026-12-29). 매니저의 실제 설명 품질은 미검증이다.

- [ADR-011](ADR-011-feature-plan-approval-and-auto-commit.md)의 Feature 방식에 검토·조회 수단을 더한다. `awr_feature_accept`가 검토한 대상을 인자로 받게 한 것 외에 승인 횟수와 조건은 바꾸지 않았다.
- 승인 귀속은 [ADR-010](ADR-010-approval-audit-log-and-form-identity.md)의 감사 기록을 읽어 판정한다. 감사 기록의 스키마는 바꾸지 않았다.
- 2026-12-29에 조회의 재현성을 위해 다섯 가지를 보완했다(아래 "재현성 보완").

## Context

종료 뒤에는 `awr_feature_status`가 종료 상태 한 줄만 돌려주고 요약과 diff를 볼 방법이 없었다. 진행 중에도 요약은 Task별 커밋과 전체 diff까지만 주어, 커밋별 과정과 인수 기준의 검증 근거는 사용자가 Git에서 직접 찾아야 했다.

기존 승인 집계는 계획 시각 이후의 모든 요청을 세므로, 과거 기능에 쓰면 뒤 기능의 승인이 섞인다.

## Decision

Feature가 REVIEW가 되면 매니저가 요청 없이 검토 자료를 보여 주고 멈춘다.

끝난 Feature는 `active.json`을 거치지 않고 다음을 대조해 조회한다.

- 그 Feature의 폴더: 계획, 상태 이력, `final.json`, `closed.json`, 커밋 기록
- 보관된 배정
- 감사 로그
- Git 객체

도구

- 읽기 전용 도구 `awr_feature_list`, `awr_feature_show`를 추가한다.
- `awr_feature_summary`, `awr_feature_status`에 선택 인자 `feature`를 더한다.
- `awr_feature_accept`는 검토한 대상(`feature`, `review_id`, `origin`, `tip`)을 받아, 현재와 다르면 승인창을 열지 않는다.

역할 구분

- Python(`feature_view.py`)이 사실을 모으고 대조한다: 커밋 그래프와 번호, 커밋별 실제 부모 대비 변경, 순변경 수치, 기준과 검사 기록의 연결, 승인 귀속, 누락과 불일치.
- 매니저는 그 값을 설명한다. 도구 응답에 없는 이유나 대응 관계를 만들지 않는다.

### 재현성 보완 (2026-12-29)

"저장된 origin과 tip에 고정"만으로는 조회가 재현되지 않았다. 다섯 가지를 더 고정했다. 모두 기존 필드를 유지하고 필드를 더하는 방식이다. 재현 절차와 원인은 [조회 일관성](../engineering/review-consistency.md)에 있다.

1. diff의 속성 기준은 비교 대상 커밋이다(`git --attr-source`, 전체 diff는 후보, 개별 커밋은 그 커밋). 작업 폴더·전역·시스템 속성을 쓰지 않는다. `.git/info/attributes`는 Git이 항상 먼저 읽어 고정할 수 없으므로, 규칙이 있으면 경고한다.
2. 승인은 같은 ID의 요청·응답 쌍으로 판정한다. 한쪽이 없으면 거절이 아니라 미확인이다.
3. 자동 실행 기록은 Feature의 상태 기록과 대조해 완전, 부분 누락, 전체 누락, 해당 없음으로 구분한다. 기존 숫자 필드는 "로그에서 확인된 횟수"로 둔다.
4. 기능 검사 근거는 그 Feature의 묶음이 가리키는 배정만 읽는다. 실행 경로의 `awr.closed_tasks` 전수 검사는 그대로다.
5. 범위별 diff는 경로를 글자 그대로 지정하고, 같은 이름의 폴더 아래 파일을 제외한다.

## Alternatives

원본 기록에 검토한 대안이 적혀 있지 않다.

## Consequences

장점

- 별도 엔진, DB, 서버, 색인 파일이 없다.
- 조회를 위해 저장하는 것이 없으므로 이전에 끝난 Feature도 마이그레이션 없이 조회된다.
- 진행 중과 종료 후가 같은 코드로 같은 번호와 같은 `review_id`를 낸다.

단점과 트레이드오프

- 조회마다 Git을 커밋 수만큼 호출한다.
- 파일 분류는 경로 규칙이라 저장소 관례에 따라 어긋날 수 있다.
- 수정 사유의 원문, 시험과 기준의 일대일 대응, 작업 폴더에만 있던 Task별 상세 이력은 저장돼 있지 않아 보여 주지 못한다.
- 승인 귀속은 "한 번에 Feature 하나만 열린다"는 제약과 기록된 시각에 기댄다.

재검토 조건

- 커밋이 수백 개인 Feature에서 조회가 느려질 때.
- 기준별 시험 대응을 기록할 필요가 실사용에서 확인될 때.
- 승인 기록에 Feature ID를 넣는 감사 스키마 변경이 별도로 결정될 때.

## Verification

구현됨(`feature_view.py`, 도구 등록은 `manager.py`). `manager.py`는 `feature_list`, `feature_show`, `feature_status`, `feature_summary`를 읽기 전용 도구로 분류한다.

임시 Git 저장소와 MCP stdio로 오프라인 검증했다(`tests/test_feature_view.py`, `tests/test_feature_view_wire.py`, `tests/test_feature_view_fix.py`).

매니저가 실제 Claude Code에서 무엇을 보여 주고 언제 멈추는지는 [스모크 테스트](../testing/smoke-tests.md)의 대상이며, 결정 시점의 기록에는 미수행으로 남아 있다.
