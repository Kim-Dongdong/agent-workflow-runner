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

구현의 분기는 다음과 같다(`feature.py`의 `manage`).

- `feature` 인자가 진행 중인 Feature와 다른 ID면 위 경로로 읽는다. 진행 중인 Feature가 있어도 그 Feature의 기록은 건드리지 않는다.
- `feature`를 생략하거나 진행 중인 Feature의 ID를 주면 `active.json`이 가리키는 Feature를 읽는다. 진행 중인 Feature가 없으면 `awr_feature_status`만 끝난 Feature의 ID와 종료 상태 목록을 돌려주고, 나머지 조회는 ID를 지정하라고 안내한다.
- `awr_feature_summary`와 `awr_feature_show`는 두 경우 모두 같은 읽기 코드(`feature_view.View`)가 답한다. `awr_feature_status`는 진행 중이면 `Feature.status`, 끝난 Feature면 `View.status`가 답한다.

과거 데이터의 출처는 다음과 같다. 기능 검사 결과는 종료한 배정의 `summary.json`에서, 통합 시도와 자동 커밋은 `automation.jsonl`과 배정 폴더의 `integration-<시도>.json`에서, 승인 귀속은 `approvals.jsonl`에서, 커밋과 diff는 Git 객체에서 읽는다. 저장돼 있지 않거나 읽지 못한 것은 응답의 `gaps`에 적는다.

도구

- 읽기 전용 도구 `awr_feature_list`, `awr_feature_show`를 추가한다.
- `awr_feature_summary`, `awr_feature_status`에 선택 인자 `feature`를 더한다.
- `awr_feature_accept`는 검토한 대상(`feature`, `review_id`, `origin`, `tip`)을 받아, 현재와 다르면 승인창을 열지 않는다. 네 값은 모두 선택 인자다. 서버는 호출자가 넘긴 값만 대조하며, 넘기지 않은 값은 승인창을 열기 전에 대조하지 않는다. 그 경우에도 승인창을 열기 전의 현재 후보 검사(단계, 작업 폴더, 원격이면 이 후보에 저장된 독립 평가 PASS)와 응답 뒤의 재검사(상태, 검토 식별자, 원격이면 필수 CI 재조회)는 그대로 적용된다. 빠지는 것은 직전에 검토한 자료와의 대조뿐이다. 값을 넘기는 것은 매니저 지침(`agents/manager.md`)의 몫이고 스키마는 강제하지 않는다.

역할 구분

- Python(`feature_view.py`)이 사실을 모으고 대조한다: 커밋 그래프와 번호, 커밋별 실제 부모 대비 변경, 순변경 수치, 기준과 검사 기록의 연결, 승인 귀속, 누락과 불일치.
- 매니저는 그 값을 설명한다. 도구 응답에 없는 이유나 대응 관계를 만들지 않는다.

### 재현성 보완 (2026-12-29)

"저장된 origin과 tip에 고정"만으로는 조회가 재현되지 않았다. 다섯 가지를 더 고정했다. 모두 기존 필드를 유지하고 필드를 더하는 방식이다. 재현 절차와 원인은 [조회 일관성](../engineering/review-consistency.md)에 있다.

1. diff의 속성 기준은 비교 대상 커밋이다(`git --attr-source`, 전체 diff는 후보, 개별 커밋은 그 커밋). 작업 폴더·전역·시스템 속성을 쓰지 않는다. `.git/info/attributes`는 Git이 항상 먼저 읽어 고정할 수 없으므로, 규칙이 있으면 경고한다. `--attr-source`는 Git 2.41.0부터 있는 옵션이다. 그 미만의 Git에서는 옵션을 쓰지 않고, 속성 기준을 커밋에 고정하지 못한다는 경고를 `gaps`에 넣는다(`feature_view.py`의 `_pins`). 이때 diff는 현재 작업 폴더의 `.gitattributes`를 따르며 응답의 `attributes.basis`도 그렇게 설명한다. 처음 구현은 이 경계를 2.40으로 판정했고 2.41로 바로잡았다.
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
- 수정 사유의 원문, 시험과 기준의 일대일 대응, 작업 폴더에만 있던 Task별 상세 이력은 저장돼 있지 않아 보여 주지 못한다. (현재 구현: 수정 허가의 근거와 가설(`evidence`, `hypothesis`)은 해당 Task의 상태 기록에 남는다. Feature 검토 자료는 그 원문을 읽어 보여 주지 않는다. 시험과 기준의 일대일 대응은 저장되지 않는다.)
- 승인 귀속은 "한 번에 Feature 하나만 열린다"는 제약과 기록된 시각에 기댄다.

재검토 조건

- 커밋이 수백 개인 Feature에서 조회가 느려질 때.
- 기준별 시험 대응을 기록할 필요가 실사용에서 확인될 때.
- 승인 기록에 Feature ID를 넣는 감사 스키마 변경이 별도로 결정될 때.

## Verification

구현됨(`feature_view.py`, 도구 등록은 `manager.py`). `manager.py`는 `feature_list`, `feature_show`, `feature_status`, `feature_summary`를 읽기 전용 도구로 분류한다.

임시 Git 저장소와 MCP stdio로 오프라인 검증했다(`tests/test_feature_view.py`, `tests/test_feature_view_wire.py`, `tests/test_feature_view_fix.py`). `--attr-source`의 버전 경계(2.40.x와 2.41.x)는 `git version` 출력을 모의로 바꿔 확인했다. 2.41 미만의 경고와 `attributes.basis` 설명은 판정 결과를 직접 지정하고 설치된 Git으로 실행해 확인했다(`tests/test_baseline_fix.py`). 개발 측에서는 2.41 미만의 실제 Git 실행 파일로 실행하지 않았다. 2026-12-30의 독립 검토에서 Git for Windows 실행 파일로 확인했다는 보고를 받았다. 2.39.2와 2.40.1은 `--attr-source`를 지원하지 않아 옵션을 넘기지 않고 경고가 나왔고, 2.41.0은 옵션을 지원해 적용됐고 경고가 없었다.

매니저가 실제 Claude Code에서 무엇을 보여 주고 언제 멈추는지는 [스모크 테스트](../testing/smoke-tests.md)의 대상이며, 결정 시점의 기록에는 미수행으로 남아 있다. 그 뒤 추가된 개발자 제공 관찰은 [검증 현황](../testing/verification-status.md) 3.5절에 있다. 검토 뒤 후보가 바뀐 상태에서 이전 후보의 승인 요청이 진행되지 않았다는 관찰은 화면에 나타난 매니저의 동작이다. 서버의 검토 대상 대조가 그 세션에서 호출됐는지는 전달되지 않았고, 대조 자체는 오프라인 시험으로 확인한 것이다.
