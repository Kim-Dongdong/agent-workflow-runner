# ADR-005. 구현과 독립 평가의 분리 유지

구현한 Agent와 평가하는 Agent를 왜 다른 모델, 다른 세션으로 나누는지 기록한다.

## Status

확정 (2026-12-27).

- 공식 평가 전의 CI 확인 조건은 [ADR-006](ADR-006-ci-before-official-evaluation.md)이 정한다.
- Feature 방식의 공식 채택도 이 결정과 ADR-006을 따른다([ADR-011](ADR-011-feature-plan-approval-and-auto-commit.md)).

## Context

구현자가 스스로 평가하면 자기 설명에 끌려 결함을 놓칠 수 있다. 해결하려는 문제는 구현자의 자체 평가만으로 작업이 채택되는 것이다.

## Decision

Claude Code가 구현하고 Codex가 독립 평가한다.

- 평가자에게 불필요한 구현 컨텍스트와 기존 평가 결과를 전달하지 않는다.
- 평가자는 사전에 정의된 인수 기준과 실제 구현 결과를 근거로 판단한다.

독립성을 평가 신뢰성의 전제로 보았기 때문이다.

## Alternatives

- 구현자가 자체 평가한다.
- 같은 모델의 다른 세션으로 평가한다.
- 다른 모델(Codex)의 격리된 세션으로 평가한다. (채택)

## Consequences

장점

- 구현자의 설명과 이전 판정이 평가에 섞이지 않는다.

단점과 트레이드오프

- 외부 서비스로의 전송과 비용이 생긴다.
- 컨텍스트를 줄일수록 평가자가 판단할 근거도 줄어든다(H-05, [README](README.md)의 독립 검토 대조 참고).
- 같은 모델의 자기 검증보다 독립 평가가 실제로 더 효과적인지는 검증되지 않았다.

재검토 조건

- 독립 평가 신뢰성 실험([로드맵](../roadmap.md))의 결과가 나왔을 때.

## Verification

구현됨(`assessment.py`). 평가 입력 구성과 Codex 호출 흐름은 [독립 평가](../architecture/independent-review.md)에 있다.

결정 시점(2026-12-27)까지 실제 Codex 평가는 한 번도 실행하지 않았다. 시험은 모의 평가자를 쓴 오프라인 시험이다(`tests/test_assessment.py`). 그 뒤의 실제 실행 여부는 [검증 현황](../testing/verification-status.md)을 따른다. 독립 평가의 효과는 측정하지 않았다.
