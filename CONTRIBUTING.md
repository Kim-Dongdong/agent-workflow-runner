# 기여 가이드

AWR 저장소의 개발 절차, 브랜치와 커밋 규칙, 변경을 올리기 전에 확인할 것을 정리했다.

## 개발 환경

- Python 3.8 이상 (표준 라이브러리만 사용한다. 외부 패키지를 추가하지 않는다)
- Git 2.41 이상. 회귀 테스트에 `git --attr-source`(2.41부터 제공)를 실제 Git으로 실행하는 항목이 있다. 로컬 개발과 시험은 2.48.1, CI는 2.56.1에서 했고 그보다 낮은 버전에서는 전체 회귀를 실행해 보지 않았다.
- 플러그인 정적 검증에는 Claude Code CLI

별도의 설치 단계는 없다. 저장소를 받은 뒤 루트에서 테스트를 실행한다.

```
python -B tools/ci_regression.py
claude plugin validate --strict .
```

실행 방법과 범위는 [테스트 전략](docs/testing/strategy.md)에 있다.

위 Git 버전은 이 저장소를 개발하고 테스트할 때의 기준이다. AWR을 사용하는 대상 저장소의 요구사항은 다르다. 통합 검증에는 `git merge-tree --write-tree`가 필요하고, 진행 중이거나 종료된 Feature의 검토 자료 diff를 비교 대상 커밋의 `.gitattributes`에 고정하는 기능만 2.41 이상을 요구한다. 2.41 미만에서는 이 고정을 하지 않고 조회 결과의 `gaps`에 경고를 넣는다. 사용 환경의 요구사항은 [시작하기](docs/guides/getting-started.md)에 있다.

## 개발 절차

1. **Issue 생성.** 버그는 재현 절차와 환경을, 기능은 문제와 인수 기준을 적는다.
2. **요구사항과 인수 기준 확정.** 구현 전에 무엇이 되면 끝인지 Issue에서 정한다.
3. **작업 브랜치 생성.** `main`에서 분기한다.
4. **구현과 테스트.** 결함 수정은 수정 전 코드에서 실패하는 테스트를 먼저 작성한다.
5. **PR 작성.** 템플릿의 항목을 채운다.
6. **CI 확인.** `offline-regression` 검사가 성공해야 한다. CI는 테스트 파일을 네 job(`regression (1)`~`regression (4)`)으로 나눠 실행하고, `offline-regression`이 네 결과를 모아 전체 테스트가 한 번씩 실행됐는지 대조한다. 조각 하나만 실패해도 이 검사가 실패한다.
7. **리뷰.**
8. **승인과 병합.**
9. **변경 기록 갱신.** 사용자가 알아야 할 변경은 `CHANGELOG.md`의 Unreleased에 적는다.

## 브랜치

기본 브랜치는 `main` 하나다. `develop`이나 `release` 브랜치를 두지 않는다.

| 형식 | 용도 |
|---|---|
| `feat/<issue-number>-<name>` | 기능 추가 |
| `fix/<issue-number>-<name>` | 결함 수정 |
| `docs/<issue-number>-<name>` | 문서 |
| `refactor/<issue-number>-<name>` | 동작 변경 없는 구조 개선 |

`<name>`은 영문 소문자와 하이픈으로 짧게 쓴다. 예: `fix/12-plan-hash-crlf`.

`main`에 직접 force push 하지 않는다.

## 커밋

[Conventional Commits](https://www.conventionalcommits.org/)를 따른다.

제목과 본문은 한국어로 쓴다. `type`과 `scope`만 영어로 둔다. 2027-01-02 이전의 커밋은 영어이며 이력을 고치지 않는다.

```
<type>(<scope>): <subject>

<body>

<footer>
```

| type | 용도 |
|---|---|
| `feat` | 기능 추가 |
| `fix` | 결함 수정 |
| `refactor` | 동작 변경 없는 구조 개선 |
| `test` | 테스트 추가·수정 |
| `docs` | 문서 |
| `ci` | CI 구성 |
| `chore` | 그 밖의 유지보수 |
| `build` | 빌드, 패키징, 의존성 |
| `perf` | 성능 개선 |
| `revert` | 되돌림 |

제목:

- 72자 이내, 명령형 현재 시제, 마침표 없이 쓴다.
- `scope`는 선택이다. 모듈 이름(`feature`, `approval`, `scheduling`, `review` 등)을 쓴다.
- 호환되지 않는 변경은 type 뒤에 `!`를 붙이고 footer에 `BREAKING CHANGE:`를 적는다.

본문:

- 무엇을 왜 바꿨는지 쓴다. 어떻게는 코드에서 읽을 수 있다.
- 결함 수정은 재현 조건과 원인을 적는다.
- 관련 Issue는 footer에 `Refs #12` 또는 `Fixes #12`로 적는다.

한 커밋에는 하나의 논리적 변경만 담는다. 커밋 날짜를 조작하거나 실제로 없던 이력을 만들지 않는다.

## 변경할 때 지킬 것

### 운영 코드

- MCP 도구의 이름, 필수 인자, 반환 필드의 의미를 바꾸는 변경은 호환성에 영향을 준다. Issue에서 먼저 합의한다.
- 승인 조건과 상태 전이를 바꾸는 변경은 관련 ADR과 [승인](docs/architecture/approval.md), [상태 관리](docs/architecture/state-management.md) 문서를 함께 고친다.
- 읽기 전용 도구는 저장소, 상태 파일, 감사 기록을 바꾸지 않아야 한다. 테스트로 확인한다.
- 감사 기록에 승인 본문, 소스, diff, 비밀값, 작업 키를 저장하지 않는다.
- AWR은 대상 저장소에서 reset, amend, force push, 자동 충돌 해결을 하지 않는다. 이 원칙을 바꾸는 변경은 ADR이 필요하다.

### Agent와 Skill

`agents/`와 `skills/`의 Markdown은 문서가 아니라 실행 지침이다. 문구를 바꾸면 동작이 달라진다. 바꾼 뒤에는 [스모크 테스트](docs/testing/smoke-tests.md)의 관련 항목을 다시 수행하고 결과를 [검증 현황](docs/testing/verification-status.md)에 기록한다.

### 테스트

- 기존 테스트의 검증 조건을 완화하거나 삭제해 통과시키지 않는다. 건너뛰기를 추가하지 않는다.
- 테스트용 커밋은 임시 저장소에서만 만든다.
- 실제 모델, 실제 계정, 네트워크를 쓰는 테스트를 자동 테스트에 넣지 않는다.

### 문서

- 구현된 것, 오프라인 테스트로 확인한 것, 실제 환경에서 확인한 것, 미검증, 계획을 구분해 쓴다.
- 측정하지 않은 성능이나 신뢰도를 쓰지 않는다.
- 개인 경로, 계정 정보, 실험 저장소의 일회성 식별자를 넣지 않는다.
- 설계 결정을 바꾸면 [ADR](docs/adr/README.md)을 추가하고 이전 ADR과 서로 링크한다. 기존 ADR의 결정 내용을 고쳐 쓰지 않는다.

## 버전과 릴리스

- 플러그인 버전은 `.claude-plugin/plugin.json`의 `version`과 `mcp_wire.py`의 `serverInfo`에 있다. 두 값을 함께 바꾼다.
- 버전 변경은 릴리스 커밋에서만 한다. `CHANGELOG.md`의 Unreleased를 해당 버전으로 옮긴다.
- 릴리스 태그는 `v<major>.<minor>.<patch>` 형식이며 버전을 바꾼 릴리스 커밋에만 붙인다.
- 검증용 기준선 태그는 `baseline-YYYYMMDD` 형식이다. 문서와 구현의 대조, 전체 회귀를 마친 시점의 커밋을 가리키는 표시이며 릴리스가 아니다. 플러그인 버전을 바꾸지 않는다.

## 보안

비밀값, 토큰, 인증 정보를 커밋하지 않는다. CI에는 비밀값을 등록하지 않는다. 보안 문제는 공개 Issue 대신 저장소 관리자에게 직접 알린다.

## 라이선스

라이선스는 아직 정해지지 않았다. 정해지기 전에는 외부 기여를 받지 않는다.
