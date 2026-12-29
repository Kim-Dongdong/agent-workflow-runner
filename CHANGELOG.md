# 변경 기록

이 프로젝트의 주요 변경을 기록한다. 형식은 [Keep a Changelog](https://keepachangelog.com/ko/1.1.0/)를 따른다.

Git 이력은 2026-12-29의 기준선 커밋에서 시작한다. 그 이전의 개발은 버전 관리 없이 진행됐으므로 커밋 단위의 이력이 없다. 아래 "기준선에 포함된 것"은 기준선 시점의 코드에 들어 있는 기능을 정리한 것이며, 기능별 릴리스 날짜를 뜻하지 않는다.

## [Unreleased]

### Added

- Git 저장소와 문서 체계: `docs/` 아래 아키텍처, ADR, 가이드, 테스트, 엔지니어링 사례, 로드맵.
- 오프라인 회귀 스크립트 `tools/ci_regression.py`와 GitHub Actions 워크플로 `offline-regression`.
- 기여 가이드, Issue와 PR 템플릿.

### Changed

- 루트에 있던 구현·조사 보고서를 `docs/` 아래의 기술 문서로 다시 작성했다. 이 재작성에서 운영 코드, 테스트, Agent와 Skill 정의는 바뀌지 않았다.
- CI의 검증 환경을 Python 3.12로 정했다. 플러그인의 Python 요구사항은 바꾸지 않았다.

### Fixed

- 저장소를 Windows 8.3 짧은 이름으로 열었을 때 정상 파일을 거절하던 문제(FIX-14-WINDOWS-PATH, 로드맵 D-14). 파일 검사가 `resolve()`한 경로를 작업 폴더 표기 그대로의 절대 경로와 비교하고 있었다. 비교 기준을 정규화한 작업 폴더로 바꿨고(`awr.regular`), 저장소 안쪽 경로의 링크·정션·다른 표기는 계속 거절한다. 영향받던 곳은 단독 작업의 검사, 기준·후보 커밋, 병렬과 Feature의 기준 문서 확인, 기준 초안 검토다. 첫 CI 실행(Windows runner, 임시 폴더가 짧은 이름)에서 실패·오류 74건으로 드러났다. 회귀 시험 `tests/test_short_path.py`(30건)를 추가했다.

## 기준선 (플러그인 버전 0.3.0, 2026-12-29)

플러그인과 MCP 서버의 버전 표기는 0.3.0이다. 이 표기는 2026-12-27의 상태에 처음 붙었고, 그 뒤 추가된 기능에서도 올리지 않았다. 따라서 기준선의 코드는 처음 0.3.0이라고 부른 시점보다 기능이 많다.

### 0.3.0 표기 시점(2026-12-27)에 있던 것

- 단독 작업: 설정, 시작 허가, 로컬 검사, 수정 허가, 독립 평가, 채택.
- 두 기능 병렬 배정: 선언 기반 의존성 계산, 공통 기준에서의 worktree 두 개, 작업 키, 작업자 파일 접근 대리, 재배정.
- 임시 저장소에서의 병합 시뮬레이션과 통합 검사.
- GitHub Actions 필수 검사 대조와 외부 CI 어댑터 규격.
- Codex 독립 평가 호출과 보고서 검증.
- MCP Elicitation 기반 승인.
- MCP 도구 24개, Agent 4개, Skill 2개.

### 그 뒤 기준선까지 추가된 것 (버전 표기는 0.3.0 그대로)

- 승인 요청·응답 감사 기록(`approvals.jsonl`)과 `[AWR 승인]` 머리말, 승인 양식의 첫 세 줄 구조 ([ADR-010](docs/adr/README.md)).
- Feature 방식: 계획 승인 한 번, 동시 구현 상한 3, Task별 자동 로컬 커밋, 묶음별 통합, 기능 단위 최종 승인, 자동 실행 기록(`automation.jsonl`) ([ADR-011](docs/adr/README.md), [ADR-012](docs/adr/README.md)).
- 계획 승인을 기준 문서 내용과 기준 커밋에 묶는 확인, Git에 저장된 커밋 제목의 검증, 복구 시 자동 커밋 중복 집계 수정 ([Feature 복구](docs/engineering/feature-recovery.md)).
- 최종 검토 자료와 종료된 Feature의 읽기 전용 조회 ([ADR-013](docs/adr/README.md)).
- 종료된 Feature 조회의 재현성 수정: diff 속성 기준 고정, 감사 기록 누락의 구분, 관련 없는 기록 손상의 격리, 파일과 폴더 경계 ([재조회 일관성](docs/engineering/review-consistency.md)).
- MCP 도구 37개.

검증 범위는 [검증 현황](docs/testing/verification-status.md)에 있다.
