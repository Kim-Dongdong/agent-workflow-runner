# 작업 스케줄링

이 문서는 AWR이 여러 Task 중 무엇을 함께 실행하고 무엇을 기다리게 할지 어떻게 정하는지 설명한다. 입력은 Task마다 하나씩 있는 기준 문서의 선언이고, 출력은 묶음(wave)의 순서다. 계산은 `dependencies.py`가 맡으며 Git, 파일 시스템, 모델을 호출하지 않는다.

관련 문서: [작업 방식의 흐름](workflow.md), [상태 관리](state-management.md), [승인](approval.md), [ADR 목록](../adr/README.md).

## 입력: 기준 문서의 선언

Task 하나는 대상 저장소의 `docs/awr/<TASK-ID>.md` 한 파일로 정의한다. Task ID는 정규식 `[A-Z][A-Z0-9]{1,15}-[0-9]{1,6}`을 따른다(예: `AUTH-01`). 스케줄링은 이 문서의 다음 줄만 읽는다.

| 선언 | 값 | 의미 |
| --- | --- | --- |
| `- [DEPENDS] <TASK-ID>` 또는 `- [DEPENDS] NONE` | Task ID, 한 줄에 하나 | 먼저 통합돼 있어야 하는 Task |
| `- [EDIT] <경로>` | 파일 또는 `/`로 끝나는 폴더 | 이 Task가 고칠 수 있는 범위 |
| `- [READ] <경로>` | 파일 또는 폴더 | 고치지 않고 참조하는 범위 |
| `- [LOCK] <경로>` | 파일 또는 폴더 | 이 Task가 고치면 안 되는 범위(공개 시험 등) |
| `- [RESOURCE] <토큰>` | `db:users` 같은 공백 없는 이름 | 파일 경로로 표현되지 않는 공유 자원 |

형식 규칙은 다음과 같다.

- 한 줄에 항목 하나만 쓴다. 줄은 정확히 `- [태그] 값` 형태여야 하고 값에 공백이 없어야 한다. 대괄호와 영문자로 시작하는 줄이 이 형태도 아니고 인수 기준(`- [AC-NN] ...`)도 아니면 문서 전체를 거절한다. 태그 오타, 소문자 태그, 들여쓰기, 값 뒤의 공백이 모두 여기에 해당한다.
- `[DEPENDS]`는 반드시 한 줄 이상 있어야 한다. 선행 Task가 없으면 `NONE` 한 줄을 쓴다. `NONE`과 Task ID를 섞거나 같은 ID를 두 번 쓰면 거절한다.
- 경로는 저장소 루트 기준 상대 경로다. 각 구성 요소는 `[\w@.+-]+`에 맞아야 하고 `.`으로 끝날 수 없다. 따라서 절대 경로, `..`, 빈 구성 요소(`a//b`), 와일드카드, 공백은 쓸 수 없다.
- `[RESOURCE]` 토큰은 `[\w][\w.:/@+-]*`에 맞아야 한다.
- 인수 기준 `[AC-NN]`이 서로 다른 ID로 두 건 이상, `[EDIT]`가 한 건 이상 있어야 한다. 이 검사는 `awr.py`의 `contract()`가 한다.

`examples/parallel/`에 이 형식으로 쓴 문서 세 개가 있다.

## 충돌 판단

두 Task가 같은 묶음에 들어갈 수 없는 조건은 네 가지다. 앞의 셋은 모든 Task 쌍에 대해 미리 계산해 배제 쌍으로 저장하고, 넷째는 묶음을 만들 때 적용한다.

1. **편집 범위가 겹친다.** 두 Task의 `[EDIT]` 경로 중 하나가 다른 하나와 같거나 그 하위에 있다.
2. **한쪽의 편집 범위가 다른 쪽의 참조·보호 범위와 겹친다.** 한 Task의 `[EDIT]`가 다른 Task의 `[READ]` 또는 `[LOCK]`과 같거나 포함 관계다. 방향을 바꿔서도 검사한다. `[READ]`와 `[LOCK]`은 이 비교에서 같은 집합으로 취급한다.
3. **같은 공유 자원을 선언했다.** `[RESOURCE]` 토큰이 일치한다.
4. **선행 관계가 있다.** `[DEPENDS]`에 적힌 Task가 아직 통합되지 않았다.

두 Task가 같은 경로를 `[READ]`나 `[LOCK]`으로만 선언한 경우는 충돌이 아니다. 읽기끼리는 비교하지 않는다.

### 경로 비교 방식

- 모든 경로는 `casefold()` 후 유니코드 NFC로 정규화해 비교한다. `src/Main/`과 `src/main/`은 같은 경로다.
- 끝의 `/`를 떼고 다시 `/`를 붙여 구성 요소 경계를 맞춘 뒤 접두사 관계를 본다. `a/`는 `a/b.py`와 겹치지만 `ab/`와는 겹치지 않는다.
- 파일 선언과 같은 이름의 폴더 선언도 겹치는 것으로 본다. `lib`과 `lib/x.py`는 충돌한다. Git에서 파일과 같은 이름의 폴더는 함께 있을 수 없기 때문이다.
- 공유 자원 토큰은 `casefold()` 후 전체가 같을 때만 충돌한다. 접두사 비교는 하지 않으므로 `api:/me`와 `api:/me2`는 서로 다른 자원이다.

충돌이 발견되면 `"<A> · <B> — 편집 경로 중복 (x ↔ y), 공유 자원 db:users"` 형태의 설명을 만든다. 이 문자열이 계획 결과의 `conflicts`와 대기 사유에 그대로 쓰인다.

### 누락·순환 의존성

- `[DEPENDS]`에 적힌 Task가 이번 목록에도 없고 이미 통합된 Task 목록에도 없으면 계획 전체를 거절한다("선행 작업이 목록에 없습니다").
- 자기 자신을 선행 Task로 적으면 거절한다.
- 순환은 묶음을 만드는 도중, 남은 Task 중 시작할 수 있는 것이 하나도 없을 때 발견된다. 남은 Task ID를 나열하며 계획 전체를 거절한다. 순환과 무관한 Task가 섞여 있어도 일부만 계획하지 않는다.

어느 경우에도 계획을 부분적으로 내놓지 않는다.

## 동시 실행 상한

묶음 하나에 들어가는 Task 수의 상한은 방식에 따라 다르다.

| 방식 | 상한 | 정하는 곳 |
| --- | --- | --- |
| 병렬 배정(`awr_batch_plan`, `awr_batch_start`) | 2건 고정 | `analyze()`의 기본값. 시작은 정확히 두 건이고 한 묶음으로 계획될 때만 가능 |
| Feature(`awr_feature_plan`, `awr_feature_start`) | 1~3건 | 계획의 `limit` 인자 |

Feature의 `limit`은 필수 인자이며 1, 2, 3 중 하나다. 프로젝트 설정(`awr_setup`)의 `feature_limit`은 이 값의 천장이다. 생략하면 3이고, 지정하면 그 프로젝트의 모든 Feature 계획은 `limit`이 그 값 이하여야 한다. 넘으면 계획 단계에서 거절한다. `feature_limit`은 상한을 낮추는 용도로만 쓰이며 3보다 크게 할 수 없다.

한 번에 계획할 수 있는 Task는 최대 12건이다(병렬 배정은 2~12건, Feature는 1~12건).

## 묶음 계산

`dependencies.analyze(contracts, limit=2, done=(), least=2)`가 계산한다. `done`은 이미 통합된 Task의 ID로, 선행 조건을 충족시키는 데만 쓰인다. `analyze`는 `contracts`에 든 Task를 모두 배치하므로, 통합을 마친 Task를 `contracts`에서 빼는 것은 호출자다. Feature는 남은 Task의 문서만 넘긴다(`feature.py`의 `Feature.next`, `_draft`). `least`는 받는 Task 수의 하한이다. 기본값 2는 병렬 배정용이고 Feature는 Task 1건도 계획할 수 있도록 `least=1`을 넘긴다.

1. Task ID를 문자열 순으로 정렬한다.
2. 각 문서를 파싱해 선행 Task 집합, 편집 경로 목록, 참조·보호 경로 목록, 자원 집합을 얻는다. 누락된 선행 Task와 자기 참조를 여기서 거절한다.
3. 모든 Task 쌍에 대해 위의 충돌 조건 1~3을 검사해 배제 쌍을 만든다.
4. 아직 배치되지 않은 Task 중 선행 Task가 모두 끝난(앞 묶음에 배치됐거나 `done`에 있는) 것을 고른다. 이것이 이번 묶음의 후보다. 후보가 없으면 순환으로 보고 거절한다.
5. 후보에서 `min(limit, 후보 수)`건짜리 조합을 모두 만들어, 조합 안의 모든 쌍이 배제 쌍이 아닌 것만 남긴다. 하나도 없으면 크기를 1씩 줄여 반복한다. 조합이 하나라도 남는 가장 큰 크기에서 멈춘다.
6. 남은 조합 각각에 대해 4번부터 재귀로 나머지 계획을 구한다.
7. 그중 `(전체 묶음 수, 묶음 목록)`이 가장 작은 것을 고른다. 묶음 수가 같으면 묶음 목록을 Task ID 순으로 비교해 앞서는 것을 고른다.

결과는 `waves`(묶음 목록), `dependencies`(Task별 선행 Task), `conflicts`(충돌 설명), `can_parallel`(묶음이 하나뿐인지)이다.

### 결과가 입력 순서에 의존하지 않는 이유

같은 문서 집합, 같은 `limit`, 같은 `done`이면 항상 같은 계획이 나온다. 코드상의 근거는 다음과 같다.

- 시작할 때 Task ID를 정렬하고, 이후의 후보 목록과 조합은 모두 이 정렬 순서에서 만든다.
- 편집·참조 경로는 정규화 후 정렬한 목록이다.
- 최종 선택의 정렬 키가 `(len(waves), waves)`여서 동률일 때도 한 가지로 정해진다.
- 난수, 시각, 사전 순회 순서에 의존하는 분기가 없다.

`tests/test_dependencies.py`는 같은 Task 집합을 모든 순열로 넣어 계획이 같은지 확인한다.

Feature는 이 성질에 기대어 승인한 계획을 다시 검증한다. 다음 묶음을 시작할 때 남은 Task만으로 첫 묶음을 다시 계산하고, 승인받은 계획에 저장된 다음 묶음과 다르면 시작하지 않는다.

## 대기 사유

첫 묶음에 들지 못한 Task마다 이유를 계산한다(`dependencies.waiting()`). 종류는 세 가지이고, Feature 진행 중 조회에서 하나가 더 붙는다.

| `kind` | 뜻 | 붙는 조건 |
| --- | --- | --- |
| `dependency` | 선행 Task가 아직 통합되지 않음 | `[DEPENDS]` 중 끝나지 않은 것이 있음 |
| `conflict` | 첫 묶음의 Task와 충돌 | 첫 묶음의 어떤 Task와 배제 쌍임. 충돌 설명 문자열을 그대로 담는다 |
| `capacity` | 충돌은 없지만 상한이 참 | 위 둘에 해당하지 않을 때만 |
| `wave` | 현재 묶음의 통합을 기다림 | `awr_feature_status`에서, 묶음이 진행 중일 때 뒤에 남은 Task에 추가 |

`dependency`와 `conflict`는 함께 붙을 수 있다. `conflict`는 첫 묶음의 Task와의 충돌만 보여 주며, 뒤 묶음끼리의 충돌은 계획 결과의 `conflicts`에서 확인한다.

표시되는 곳은 세 군데다. `awr_feature_plan`과 `awr_feature_next`, `awr_feature_status`의 결과에 `waiting` 필드로 들어가고, 계획 승인 양식의 "함께 시작하지 않는 이유" 항목에 Task별로 나열된다. 병렬 배정의 `awr_batch_plan`은 대기 사유를 따로 계산하지 않고 `waves`와 `conflicts`만 돌려준다.

## 예시

Task 네 개로 Feature 하나를 계획한다. 셋은 서로 독립이고 하나는 그중 둘에 의존한다. 아래는 각 기준 문서의 "범위와 의존성" 부분이다. 인수 기준 등 나머지는 `examples/parallel/`의 문서와 같은 형식으로 쓴다.

`docs/awr/ITEM-01.md`

```markdown
- [DEPENDS] NONE
- [EDIT] src/catalog/itemRoute.ts
- [EDIT] src/catalog/itemView.ts
- [READ] src/http/errors.ts
- [LOCK] tests/catalog/item.test.ts
- [RESOURCE] api:/api/items/:id
```

`docs/awr/STOCK-01.md`

```markdown
- [DEPENDS] NONE
- [EDIT] src/stock/stockRoute.ts
- [EDIT] src/stock/stockView.ts
- [READ] src/http/errors.ts
- [LOCK] tests/stock/stock.test.ts
- [RESOURCE] api:/api/items/:id/stock
```

`docs/awr/PRICE-01.md`

```markdown
- [DEPENDS] NONE
- [EDIT] src/pricing/
- [READ] src/http/errors.ts
- [LOCK] tests/pricing/price.test.ts
- [RESOURCE] api:/api/items/:id/price
```

`docs/awr/SUMMARY-01.md`

```markdown
- [DEPENDS] ITEM-01
- [DEPENDS] STOCK-01
- [EDIT] src/summary/summaryRoute.ts
- [READ] src/catalog/itemView.ts
- [READ] src/stock/stockView.ts
- [LOCK] tests/summary/summary.test.ts
- [RESOURCE] api:/api/items/:id/summary
```

`limit`이 3일 때의 결과는 다음과 같다.

```text
묶음 1  ITEM-01 + PRICE-01 + STOCK-01
묶음 2  SUMMARY-01   (선행: ITEM-01, STOCK-01)
```

- 앞의 세 Task는 `src/http/errors.ts`를 함께 읽지만 읽기끼리는 충돌이 아니다. 자원 토큰도 전체가 같지 않으므로 충돌하지 않는다.
- `SUMMARY-01`의 대기 사유는 `dependency`(선행 작업 미완료 — ITEM-01, STOCK-01) 하나와 `conflict` 둘이다. `ITEM-01`이 편집하는 `itemView.ts`와 `STOCK-01`이 편집하는 `stockView.ts`를 `SUMMARY-01`이 `[READ]`로 선언했기 때문이다.

같은 문서로 `limit`을 2로 하면 `[ITEM-01, STOCK-01]`, `[PRICE-01, SUMMARY-01]`이 된다. `PRICE-01`의 대기 사유는 `capacity`다. 첫 묶음 후보 세 건 중 두 건짜리 조합은 셋이지만, `ITEM-01`과 `STOCK-01`을 먼저 끝내야 `SUMMARY-01`이 둘째 묶음에 들어가 전체가 두 묶음으로 끝난다.

## 묶음의 실행과 통합

Feature에서 묶음은 순서대로 하나씩 실행된다. 현재 묶음의 통합이 끝나기 전에는 다음 묶음을 시작하지 않는다. 묶음 안에서 먼저 끝난 Task가 있어도 뒤 묶음의 Task를 앞당겨 시작하지 않는다.

묶음을 시작하면 Task마다 브랜치 `awr/<배정 ID>/<TASK-ID>`와 Git worktree `<저장소의 상위 폴더>/.awr-<배정 ID>/<TASK-ID>`를 같은 기준 커밋에서 만든다. 각 Task가 검사를 통과하고 후보 커밋을 만든 뒤 묶음 전체를 통합한다(`integration.py`).

1. 통합 전에 후보들의 실제 변경을 확인한다. 각 후보의 변경 파일이 자신의 `[EDIT]` 범위 안이고 보호 경로 밖인지, 검사한 내용과 커밋한 내용이 같은지, 후보끼리 실제로 바꾼 파일이 겹치지 않는지 본다. 선언이 아니라 실제 diff를 보는 검사다.
2. 시스템 임시 디렉터리에 빈 Git 저장소를 만들고 후보 커밋에 필요한 객체만 복사한다. 원격, 대체 객체 저장소, 사용자·시스템 Git 설정, Hook은 쓰지 않는다.
3. 후보를 Task ID 순으로 하나씩 합친다. 합칠 때마다 `git merge-base --all`의 결과가 묶음의 기준 커밋 하나인지 확인하고, `git merge-tree --write-tree`로 작업 트리 없이 병합 결과 트리를 만든다.
4. 충돌이 나면 `CONFLICT`로 끝낸다. 충돌 파일 목록과 어느 Task를 합칠 때 났는지를 보고하고, 일부만 합친 결과는 남기지 않으며 검사도 실행하지 않는다.
5. 모든 후보를 합친 트리를 임시 저장소에 체크아웃해 프로젝트의 검사 명령을 실행한다. 환경 변수 `AWR_TEST_PHASE=integration`, `AWR_TASK_ID=INTEGRATION`, `AWR_TEST_NAMESPACE`를 넘긴다. 심볼릭 링크나 하위 모듈이 든 트리는 검사하지 않고 `BLOCKED`로 끝낸다.
6. 종료 코드가 0이 아니면 `TEST_FAILED`다. 검사 출력에서 실행 건수를 읽어, 0건으로 확인되면 종료 코드가 0이어도 `TEST_FAILED`로 처리한다(병렬 배정과 Feature 모두). 건수를 읽지 못하면 `tests`는 `null`이고 종료 코드로 판정한다. 검사가 임시 사본의 파일이나 HEAD를 바꾸면 `BLOCKED`다.
7. `PASS`일 때만 실제 저장소에서 같은 순서로 병합 커밋을 다시 만들고, 그 트리가 검사한 트리와 같은지 확인한 뒤 Feature 브랜치를 fast-forward로 옮긴다. 트리가 다르면 반영하지 않는다.

`PASS`가 아닌 결과는 Feature 브랜치를 바꾸지 않는다. 브랜치는 마지막으로 검증한 결과에 머문다. 병렬 배정 방식은 1~6까지만 하고 실제 브랜치에는 병합하지 않는다.

## 현재 알고리즘의 제약

- **선언에 없는 의존성은 찾지 못한다.** 계산은 기준 문서의 선언만 본다. 소스 코드의 import, 호출 관계, 런타임 의존성은 분석하지 않는다. 선언하지 않은 범위를 실제로 고친 경우는 범위 검사가 막고, 두 후보가 같은 파일을 바꾼 경우는 통합 전 확인이 막는다. 그러나 선언하지 않고 읽기만 한 파일을 다른 Task가 바꾼 경우는 통합 검사가 실패해야만 드러난다.
- **묶음 크기를 먼저 채운다.** 각 단계에서 만들 수 있는 가장 큰 묶음만 후보로 삼고, 전체 묶음 수는 그 안에서만 비교한다. 더 작은 묶음으로 시작하면 전체 묶음 수가 줄어드는 입력에서도 그 선택지는 보지 않는다. 예: `limit` 3, Task A·B·C는 선행 없음, D는 B에 의존, A–B와 B–C가 충돌. 계산 결과는 `[A, C]`, `[B]`, `[D]` 세 묶음이지만 `[B]`, `[A, C, D]` 두 묶음도 조건을 만족한다.
- **소요 시간을 고려하지 않는다.** Task의 크기나 예상 시간은 입력에 없다. 묶음 안에서 가장 늦게 끝나는 Task가 다음 묶음의 시작 시점을 정한다.
- **묶음 경계가 고정이다.** 계획은 승인 시점에 확정되고, 실행 중에 Task를 다른 묶음으로 옮기지 않는다. 다시 계산한 다음 묶음이 승인한 계획과 다르면 실행을 멈춘다.
- **충돌은 같은 묶음에서만 의미가 있다.** 충돌하는 두 Task 사이의 순서는 강제하지 않는다. 순서가 필요하면 `[DEPENDS]`로 선언해야 한다.
- **규모 상한.** 한 계획은 Task 12건, 묶음당 3건까지다. 조합을 전수 탐색하므로 이 범위를 전제로 한 구현이다.
- **경로는 단순 접두사 비교다.** 와일드카드와 제외 패턴이 없다. 넓은 폴더를 `[EDIT]`로 선언하면 그 아래를 읽는 모든 Task와 충돌한다.
- **병렬 배정 방식은 두 건, 한 묶음만 시작한다.** `awr_batch_plan`은 12건까지 순서를 제안하지만 `awr_batch_start`는 지금 기준에서 서로 독립인 두 건만 받는다. 뒤 묶음은 선행 작업을 기준 브랜치에 반영한 뒤 다시 계획해야 한다.

## 검증 근거

이 문서의 규칙은 `dependencies.py`, `integration.py`, `feature.py`, `parallel.py`의 코드에서 확인했다. 대응하는 오프라인 시험은 `tests/test_dependencies.py`(충돌 방향, 대소문자, 자원 토큰, 누락·순환 의존성, 상한별 묶음, 입력 순서 무관성, 대기 사유), `tests/test_integration.py`(임시 저장소 통합, 충돌, 0건 실행, 후보 세 건의 재구성), `tests/test_feature.py`(묶음 순서, 프로젝트·계획 상한)에 있다. `tests/test_dependencies.py`는 문서 문자열을 메모리에서 넘겨 계산하며 Git과 파일을 쓰지 않는다. 나머지 두 파일은 임시 Git 저장소에서 실행된다. 어느 시험도 모델을 호출하지 않는다.

"묶음 크기를 먼저 채운다" 항목의 예시는 `dependencies._waves()`에 직접 입력해 확인한 결과다. 이 경우를 다루는 시험은 저장소에 없다.
