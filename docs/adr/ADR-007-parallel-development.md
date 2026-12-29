# ADR-007. 병렬 개발 기능 유지

두 기능을 동시에 구현하는 병렬 배정을 유지할지, 병렬 작업자의 파일 접근 구조를 언제 다시 설계할지 정한다.

## Status

확정 (2026-12-27). 파일 접근 구조는 실제 실행 검증 뒤에 재설계 여부를 결정한다.

- 이 ADR의 "동시 구현 상한은 두 기능"은 기존 병렬 배정(`awr_batch_*` 도구)에 그대로 적용된다. Feature 방식의 상한은 [ADR-012](ADR-012-feature-concurrency-limit.md)가 따로 정했다(2026-12-28).
- ADR-012와 [ADR-011](ADR-011-feature-plan-approval-and-auto-commit.md)은 파일 대리 계층과 작업 키 구조를 바꾸지 않았다.
- Native 기능 활용 여부는 [ADR-001](ADR-001-native-first.md)과 함께 본다.

## Context

병렬 개발은 프로젝트의 핵심 목표다. 독립 검토(2026-12-27, 저장소에는 포함하지 않음)는 병렬 작업자용 파일 대리 계층(`lane_files.py`)을 Hook이나 사후 탐지로 바꾸자고 제안했다.

해결하려는 문제는 두 기능을 동시에 구현할 때의 충돌과 간섭이다.

## Decision

병렬 개발은 핵심 기능으로 유지한다. 현재 구조로 실제 실행을 먼저 검증한 뒤 재설계 여부를 결정한다.

- 동시 구현 상한은 두 기능이다.
- 기능별로 독립된 Git Worktree와 브랜치를 쓴다.
- 공통 영역을 수정하거나 명시적인 의존성이 있는 작업은 순차 처리한다.
- 구현은 병렬로 할 수 있지만, 테스트 환경의 격리가 확인되지 않았다면 테스트는 순차 실행한다.
- 현 단계에서는 기존 파일 대리 계층을 임의로 제거하지 않는다.

다음 항목은 실제 실행 검증 뒤에 재설계 여부를 정한다.

- `lane_files.py`
- 작업자 접근 키 관리
- MCP 기반 파일 읽기와 쓰기
- Native Read/Edit/Write 활용
- PreToolUse Hook을 이용한 작업 범위 검증
- Native Worktree 격리 기능 활용

실제 Claude Code에서 백그라운드 Subagent, MCP, Hook이 어떻게 동작하는지 확인하지 않은 채 구조를 바꾸면 추측 위에 다시 짓게 된다고 판단했다.

## Alternatives

- 병렬 기능을 제거한다.
- 현재 구조를 유지한다.
- 파일 대리 계층을 즉시 Native 파일 도구와 PreToolUse Hook으로 교체한다.
- 현재 구조로 실제 실행을 먼저 검증한 뒤 재설계 여부를 결정한다. (채택)

## Consequences

장점

- 현재 보장(작업자를 자기 사본에 가두기)을 유지한 채 근거를 모을 수 있다.

단점과 트레이드오프

- 검증 전까지 병렬 작업자의 편집 제약이 그대로 남는다. 전체 파일 쓰기만 가능하고, 시험 파일을 작성할 수 없고, 삭제와 이동을 할 수 없다.

재검토 조건

- 병렬 작업자의 실제 동시 실행을 다루는 스모크 항목([스모크 테스트](../testing/smoke-tests.md))의 결과가 나왔을 때.
- 실전 적용에서 파일 대리 계층의 제약이 작업을 막은 사례가 기록될 때.

## Verification

구현됨(`parallel.py`, `lane_files.py`, `dependencies.py`). 기존 병렬 배정 도구 `awr_batch_start`의 스키마는 Task를 최대 두 건으로 제한하고, 기능 검사는 `parallel_tests`를 명시한 경우에만 동시에 실행한다. 임시 Git 저장소와 MCP stdio를 쓴 오프라인 시험으로 확인했다(`tests/test_parallel.py`, `tests/test_parallel_wire.py`, `tests/test_lane_files.py`, `tests/test_dependencies.py`).

결정 시점(2026-12-27)에는 실제 두 작업자의 동시 실행을 확인하지 않았다. 그 뒤의 확인 범위는 [스모크 테스트](../testing/smoke-tests.md)와 [검증 현황](../testing/verification-status.md)을 따른다.
