# ADR-001. Claude Code Native 기능 우선 활용

AWR이 어떤 기능을 직접 구현하고 어떤 기능을 Claude Code에 맡기는지, 그 기준을 정한다.

## Status

확정 (2026-12-27).

Hook과 Native worktree 격리를 쓸지는 정하지 않았다. [ADR-007](ADR-007-parallel-development.md)의 실행 검증 뒤에 정한다.

## Context

0.3은 Subagent, 플러그인, MCP, 확인창을 쓰면서도 파일 접근 대리 계층처럼 Native 기능과 겹치는 부분을 직접 만들었다. 독립 검토(2026-12-27, 저장소에는 포함하지 않음)는 그 일부가 Hook과 Native 파일 도구로 대체될 수 있다고 지적했다.

해결하려는 문제는 두 가지다. 같은 기능을 두 번 만드는 비용, 그리고 Claude Code의 변경을 직접 따라가야 하는 유지보수 부담이다.

## Decision

Native 기능을 기본으로 쓰고, Native가 보장하지 못하는 부분만 직접 구현한다.

우선 검토 대상은 Subagents, Background Subagents, Git Worktree, Skills, Hooks, MCP, Permissions, Session Management, Plugins다. 기존 기능으로 요구사항이 충족되면 같은 것을 직접 구현하지 않는다.

기능이 존재한다는 사실만으로 요구사항이 충족된다고 판단하지 않는다. 보장 범위, 권한 제한, 실패 처리, 상태 보존, 운영 가능성을 실제로 확인한 뒤 판단한다.

이렇게 하면 유지할 코드가 줄고, 남는 코드는 전부 Native가 주지 못하는 보장에 해당하게 된다.

## Alternatives

- 전부 자체 구현한다.
- Native 기능만 쓰고 제어 계층을 없앤다.
- Native를 기본으로 쓰고 Native가 보장하지 못하는 부분만 자체 구현한다. (채택)

## Consequences

장점

- 구현량과 유지보수 비용이 줄어든다.
- Claude Code의 개선을 그대로 받는다.

단점과 트레이드오프

- Native 기능의 실제 보장 범위에 종속된다.
- 문서에 있는 기능과 실제 동작이 다를 수 있다. 그래서 위의 "실제로 확인한 뒤 판단한다"는 조건을 붙였다.

재검토 조건

- 스모크 테스트에서 Native 기능의 동작이 문서와 다르게 확인될 때.
- Claude Code의 관련 기능이 바뀌거나 제거될 때.

## Verification

부분 반영이다. Subagent, 플러그인, MCP, Skill은 쓰고 있고, 병렬 작업자의 파일 접근은 자체 대리 계층(`lane_files.py`)으로 처리한다. Hook과 Native worktree 격리의 활용 여부는 결정 전이다.

이 결정은 방침이라 별도의 시험 대상이 없다. Native 기능의 실제 동작을 확인하는 절차는 [스모크 테스트](../testing/smoke-tests.md)에, 확인된 범위와 결과는 [검증 현황](../testing/verification-status.md)에 있다.
