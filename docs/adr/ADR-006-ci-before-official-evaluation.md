# ADR-006. 공식 평가의 CI 선확인 정책 유지

독립 평가를 요청하기 전에 필수 CI 성공을 왜 먼저 요구하는지, 그리고 CI가 없는 경우를 어떻게 다룰 계획인지 기록한다.

## Status

확정 (2026-12-27). Local Review는 검토 대상이며 구현하지 않았다.

- 평가 주체와 격리는 [ADR-005](ADR-005-separate-implementation-and-evaluation.md)가 정한다.
- Feature 방식의 공식 채택도 이 결정을 따른다([ADR-011](ADR-011-feature-plan-approval-and-auto-commit.md)).

## Context

독립 검토(2026-12-27, 저장소에는 포함하지 않음)의 H-05는 평가를 CI에서 완전히 분리하고 CI 영수증을 채택 조건으로만 남기자고 제안했다.

해결하려는 문제는 CI를 통과하지 못한 코드에 평가 비용을 쓰는 것이다. 반대편에는 CI가 없으면 독립 평가를 아예 쓸 수 없고 수정 한 번의 비용이 크다는 문제가 있다.

## Decision

현재 정책을 유지한다. 공식 독립 평가 전의 필수 CI 확인은 그대로다. 평가를 공식 평가와 로컬 사전 리뷰로 나누는 방안은 향후 구현 검토 대상으로 둔다.

| | Local Review (검토 예정, 미구현) | Official Evaluation (현재 정책) |
|---|---|---|
| 로컬 테스트 통과 | 필요 | 필요 |
| 후보 SHA 확정 | — | 필요 |
| 원격 PR 또는 이에 준하는 검증 대상 | 불필요 | 필요 |
| 필수 CI 성공 | 불필요 | 필요 |
| Codex 사용 | 사전 코드 검토 | 독립 평가 |
| 결과의 지위 | 공식 평가로 쓸 수 없다. 최종 채택 근거로 쓸 수 없다 | 평가 결과와 근거 검증, 최신 검증 결과 재확인, 개발자 최종 승인을 거쳐 채택 근거가 된다 |

공식 평가는 채택의 근거이므로 CI가 확인한 후보에 대해서만 내려야 한다고 보았다. 빠른 피드백이라는 요구는 공식 평가의 조건을 낮추지 않고 별도 모드로 다룬다.

## Alternatives

- 평가를 CI에서 완전히 분리한다(독립 검토의 제안).
- 현재 정책을 유지한다. (채택)
- 평가를 공식 평가와 로컬 사전 리뷰 두 가지로 나눈다. (향후 검토 대상)

## Consequences

장점

- 공식 평가의 의미가 흐려지지 않는다.
- CI 실패 후보에 평가 비용을 쓰지 않는다.

단점과 트레이드오프

- Local Review가 구현되기 전까지 로컬 전용 프로젝트에서는 독립 평가가 없다.
- 평가 한 번에 푸시, PR, CI 대기가 필요하다.

재검토 조건

- 실전 적용에서 CI 대기가 평가 흐름의 주된 병목으로 측정될 때.
- Local Review를 도입했는데도 로컬 전용 프로젝트의 평가 요구가 충족되지 않을 때.

## Verification

Official Evaluation은 구현됨(`ci_gate.py`, `provider.py`, `assessment.py`). 흐름은 [독립 평가](../architecture/independent-review.md)에, CI 제공자 설정은 [CI 제공자 안내](../guides/ci-provider.md)에 있다. 시험은 모의 CI와 모의 평가자를 쓴 오프라인 시험이다(`tests/test_ci_gate.py`, `tests/test_provider.py`, `tests/test_assessment.py`). 실제 GitHub PR과 CI를 거친 평가는 [검증 현황](../testing/verification-status.md)을 따른다.

Local Review는 미구현이다. 계획 여부는 [로드맵](../roadmap.md)을 따른다.

Feature 방식의 `LOCAL_REVIEWED`([ADR-011](ADR-011-feature-plan-approval-and-auto-commit.md))는 위 표의 Local Review가 아니다. 로컬 전용 프로젝트에서 개발자가 Feature를 검토하고 최종 승인했다는 기록이며, Codex 평가와 CI 확인을 거치지 않는다.
