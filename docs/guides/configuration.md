# 설정

저장소별 설정, 검사 명령, Task의 범위 선언을 설명한다.

## 저장소 설정

설정은 대상 저장소의 Git 관리 디렉터리 아래 `awr-claude/project.json`에 작업 사본별로 저장된다. 일반 저장소라면 `.git/awr-claude/project.json`이다. 작업 트리에 파일이 생기지 않고 커밋되지 않는다.

`awr_setup` 도구가 승인 양식을 거쳐 저장한다. 대화에서는 Manager에게 문장으로 요청한다.

| 항목 | 값 | 설명 |
|---|---|---|
| `repo` | `owner/repo` 또는 `local` | GitHub 저장소 또는 로컬 전용 |
| `checks` | 문자열 배열 | 필수 CI 검사 이름. 로컬 전용이면 빈 배열 |
| `test` | 문자열 배열 | 로컬 검사 명령. 실행 파일과 인수의 배열이다 |
| `feature_limit` | 1~3 (선택) | Feature 방식의 동시 구현 상한. 생략하면 3 |

제약:

- 기존 설정을 자동으로 덮어쓰지 않는다. 진행 중인 작업이 있으면 설정 변경을 거절한다.
- 검사 명령은 셸을 거치지 않고 실행 파일과 인수로 실행한다. 셸 구문, 동적 코드, 비밀값을 넣지 않는다.
- 필수 검사 이름은 개발자가 확인한다. Manager가 GitHub의 단서만 보고 이름을 지어내지 않는다.
- 여러 프로젝트는 각각의 저장소에서 따로 실행하고 따로 등록한다.

### CI 방식

- **로컬 전용** (`repo=local`, `checks=[]`). Git과 로컬 검사만으로 구현, 커밋, 통합 검증까지 진행한다. 필수 CI 확인과 독립 평가를 제공하지 않으며 Feature의 최종 결과는 `LOCAL_REVIEWED`다.
- **GitHub Actions**. 같은 저장소의 열린 PR, 헤드 SHA, 필수 검사 이름과 검사가 실행된 SHA, 최신 성공 상태를 대조한다. 포크 PR, 합성 병합 SHA, 중복된 검사 이름, 누락, 대기 중인 검사는 통과로 보지 않는다.
- **그 밖의 CI**. 개발자가 작성한 조회 전용 어댑터를 등록한다. [외부 CI 연결](ci-provider.md)을 따른다.

## 검사 명령

등록한 명령 하나를 Task별 검사와 통합 검사에 공통으로 쓴다.

| 환경 변수 | Task 검사 | 통합 검사 |
|---|---|---|
| `AWR_TEST_PHASE` | `feature` | `integration` |
| `AWR_TASK_ID` | Task ID | `INTEGRATION` |
| `AWR_TEST_NAMESPACE` | Task마다 다른 값 | 통합본마다 다른 값 |

- 이 변수들은 병렬 배정과 Feature 방식에서 전달된다. 단독 작업의 검사에는 전달되지 않는다.
- 변수는 전달만 된다. 프로젝트의 검사 스크립트가 이 값으로 테스트 선택이나 DB 스키마, 포트 등을 나눠야 실제로 격리된다.
- 각 Task의 변경만 있는 상태에서도 빌드와 검사가 가능해야 한다. 통합 검사에서는 전체 회귀를 실행하도록 구성한다.
- 검사는 기본적으로 순차 실행한다. 테스트 자원이 분리돼 있음을 확인한 경우에만 동시 실행을 요청한다.
- Feature 방식에서는 검사 출력에서 실행 건수를 읽을 수 있는 형식일 때, 0건 실행을 통과로 인정하지 않는다.
- 검사 명령과 Git Hook은 사용자 권한으로 실행된다.

## 기준 문서와 범위 선언

Task마다 `docs/awr/<TASK-ID>.md`가 있다. Task ID는 `AUTH-01`처럼 대문자로 시작하는 영문·숫자 2~16자, 하이픈, 숫자 1~6자리다.

```markdown
# AUTH-01 내 프로필에 표시 이름 추가

## 인수 기준

- [AC-01] … 관찰 가능한 조건과 기대 결과. 공개 시험 이름
- [AC-02] …

## 변경 범위

- [DEPENDS] NONE
- [EDIT] src/main/java/example/profile/MeController.java
- [READ] src/main/java/example/profile/User.java
- [LOCK] src/test/java/example/profile/MeApiTest.java
- [RESOURCE] profile-db
```

| 선언 | 뜻 |
|---|---|
| `[AC-NN]` | 인수 기준. 고유한 기준이 두 건 이상 필요하다 |
| `[DEPENDS]` | 선행 Task ID 또는 `NONE` |
| `[EDIT]` | 이 Task가 편집하는 경로 |
| `[READ]` | 편집하지 않고 참조하는 경로 |
| `[LOCK]` | 이 Task가 바꾸면 안 되는 경로 (예: 공개 테스트) |
| `[RESOURCE]` | 파일 밖에서 경합하는 자원의 이름 (공유 DB, 이벤트 등). 같은 이름을 선언한 Task는 함께 실행하지 않는다 |

선언은 Claude가 코드를 조사해 작성하고 개발자가 검토한다. 서버는 선언된 내용만 검증한다. 선언에서 빠진 의존성이나 업무상의 충돌은 찾아내지 못한다. 충돌 판단 규칙과 묶음 계산은 [스케줄링](../architecture/scheduling.md)에 있다.

완성된 예시는 [examples/AUTH-01.md](../../examples/AUTH-01.md)와 [examples/parallel/](../../examples/parallel/ITEM-01.md)에 있다.

## 커밋 규칙 (Feature 방식)

계획할 때 Manager가 저장소의 커밋 규칙을 다음 순서로 찾는다: 프로젝트가 명시한 규칙과 설정, `CONTRIBUTING.md`, `CLAUDE.md`, 최근 커밋 제목의 일관된 형식. 찾지 못하면 Conventional Commits를 제안한다. 규칙은 계획 승인 양식에 표시되고, 자동 커밋의 요청 메시지와 Git에 실제로 저장된 제목을 모두 이 규칙으로 확인한다.

진행 중인 Feature에서는 상한, 커밋 규칙, 검사 명령을 바꿀 수 없다. 바꾸려면 Feature를 끝내고 새로 계획한다.

## 병렬 작업자의 파일 제한

병렬 배정과 Feature 방식의 작업자는 서버를 통해서만 파일을 다룬다.

- 선언한 범위 안의 UTF-8 일반 파일만 읽고 쓴다. 파일당 최대 95,000바이트다.
- 기존 파일은 직전에 읽은 내용의 SHA-256이 일치해야 저장된다.
- 삭제, 이동, 숨김 파일, 링크, 바이너리, 보호 경로, 민감 정보로 감지되는 내용은 지원하지 않는다.

작업 폴더는 원본 저장소 옆 `.awr-<실행 ID>/<TASK-ID>`에 생긴다. 원본 저장소의 상위 폴더에 쓰기 권한이 필요하다.
