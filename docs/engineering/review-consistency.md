# Feature 조회 일관성 기록

이 문서는 끝난 Feature를 다시 조회할 때 "그때의 사실"이 그대로 나오는가를 다룬다. 조회 결과가 현재 작업 폴더, 빠진 기록, 무관한 기록의 손상, 집계 방식에 따라 달라지던 사례와 각각의 해결을 적는다.

다루는 사례는 다음 일곱 건이다.

1. 종료된 Feature를 다시 조회할 수 없던 문제와 읽기 전용 조회 설계
2. 완료 Feature의 재조회가 현재 작업 폴더의 `.gitattributes`에 영향받던 문제
3. 승인 요청·응답 가운데 한쪽이 없는 기록을 거절 또는 0건으로 표시하던 문제
4. 자동 실행 기록의 누락과 실제 0회를 구분하지 못하던 문제
5. 무관한 배정 기록의 손상이 조회 결과로 전파되던 문제
6. 파일과 같은 이름의 폴더가 범위별 diff에 딸려 오던 문제
7. 병합 커밋의 행 수와 순변경 집계의 차이

관련 설계 문서: [상태 관리](../architecture/state-management.md), [승인 설계](../architecture/approval.md), [ADR 목록](../adr/README.md), [스모크 테스트](../testing/smoke-tests.md).

## 배경

Feature 방식은 여러 Task를 묶음 단위로 구현·통합하고 마지막에 한 번 최종 승인을 받는다. 승인 전의 검토 자료와 끝난 뒤의 재조회는 `feature_view.py`의 `View`가 만든다. 관련 MCP 도구는 `awr_feature_summary`(검토 자료와 전체·범위별 diff), `awr_feature_show`(커밋 하나), `awr_feature_list`(이 저장소의 모든 Feature), `awr_feature_status`다.

조회가 읽는 기록은 Git 관리 폴더 아래 `awr-claude/`에 있다. Feature별 계획·상태·최종 승인 기록(`features/<ID>/`), 묶음별 배정 보관 기록(`batches/<배정 ID>/`), 승인 감사 기록(`audit/approvals.jsonl`), 자동 실행 기록(`audit/automation.jsonl`)이다.

검증은 별도 표시가 없으면 **오프라인 시험**이다. 실제 Git을 쓰는 임시 저장소, 직접 호출 또는 실제 MCP stdio, 모의 승인 응답·CI·평가를 썼다. 기록 누락은 임시 저장소의 로그를 바꿔 만들었다. 환경: Windows 11, Python 3.9.7, Git 2.48.1.windows.1, 2026-12-29.

사례 2~6의 수정 전후 값은 같은 표본으로 얻었다. 임시 Git 저장소에서 Task 하나(구현 파일 한 줄 변경)짜리 Feature를 모의 로컬 최종 승인까지 진행한 뒤, 조건을 하나씩 바꿔 `awr_feature_summary(feature=<ID>, offset=0)`을 다시 불렀다. 조건을 바꾸지 않은 정상 상태의 값은 수정 전후가 같다: 구현 +1/−1, 바이너리 없음, 계획 승인 1/1, 최종 승인 1/1, 자동 커밋 기준 1·Task 1, 통과한 통합 1, 기능 검사 PASS, `gaps` 없음.

---

## 사례 1. 종료된 Feature를 다시 조회할 수 없던 문제

### Problem

Feature가 최종 승인되거나 중단되면 그 내용을 AWR로 다시 볼 방법이 없었다. `awr_feature_status`는 `{ID: 종료 상태}` 한 줄만 돌려줬고, 요약과 diff 조회는 "진행 중인 Feature가 없습니다"로 거부됐다. 승인 횟수 집계는 계획 시각 이후의 모든 요청을 세어, 과거 Feature에 쓰면 뒤 Feature의 승인이 섞였다.

진행 중일 때도 검토 자료가 얕았다. REVIEW 단계에서 Task별 커밋 SHA와 전체 diff까지만 받았고, 커밋별 과정, 병합, 기준별 검증 근거는 사용자가 Git에서 직접 찾아야 했다. 최종 승인은 승인창이 열린 뒤 대상이 바뀐 경우만 막았다.

### Reproduction

1. 임시 Git 저장소에서 Feature 하나를 최종 승인까지 진행한다.
2. 서버를 다시 띄우고 같은 ID로 요약을 조회한다.
3. 두 번째 Feature를 시작해 승인 기록을 더 남긴 뒤 첫 Feature를 다시 조회한다.

수정 전에는 2번이 도구 없음·인자 없음 오류 또는 "진행 중인 Feature가 없습니다"로 끝났다.

회귀 시험:

| 시험 | 확인 내용 |
|---|---|
| `tests/test_feature_view.py` `ReviewMaterial.test_every_commit_its_parents_files_and_checks_match_git_and_the_records` | 검토 자료의 모든 커밋(부모, 번호, 제목, 파일, 행 수, 커밋별 diff)을 Git 출력과 대조. 다른 후보·식별자·Feature로는 승인창이 열리지 않음 |
| `EndedFeatures.test_an_ended_feature_reads_the_same_whatever_happens_after_it` | 최종 승인 뒤 다른 Feature가 계획·수정 허가·거절된 승인을 남겨도 첫 Feature의 자료 전체가 같음. 브랜치와 작업 폴더를 지우고 다른 커밋으로 옮겨도 같음 |
| `EndedFeatures.test_official_acceptance_is_told_apart_and_names_each_criterion` | 모의 CI·평가로 공식 채택한 경우의 구분 |
| `LongAndBroken.test_pages_join_to_the_git_diff_and_a_changed_candidate_is_not_read_on` | 여러 쪽의 diff를 합치면 Git 출력과 같음. 조회 중 후보가 바뀌면 이어 읽기와 이전 자료로의 승인이 거절됨 |
| `LongAndBroken.test_missing_objects_checks_and_audit_lines_are_named_not_filled_in` | 기록을 하나씩 치우면 각각 사유가 `gaps`에 나오고 남은 정보는 그대로 |
| `tests/test_feature_view_wire.py` `ReviewWire.test_review_at_the_end_and_again_after_a_restart_and_another_feature` | 실제 MCP stdio. 서버 프로세스를 바꿔 가며 조회 |

### Root Cause

조회가 "진행 중인 Feature"를 가리키는 표식(`features/active.json`)을 거쳐서만 Feature를 열었다. Feature가 끝나면 표식이 사라지므로 기록이 남아 있어도 읽을 경로가 없었다. 승인 집계는 Feature의 종료 경계를 몰랐다.

### Resolution

새 모듈 `feature_view.py` 하나가 진행 중인 Feature와 끝난 Feature를 같은 코드로 읽는다. Python이 사실을 모으고 매니저(모델)가 설명한다. 엔진, DB, 서버, 색인 파일을 추가하지 않았고 조회를 위해 저장하는 것이 없다. 그래서 이 기능이 생기기 전에 끝난 Feature도 마이그레이션 없이 조회된다.

| 원칙 | 구현 |
|---|---|
| 진행 중 표식과 분리 | `View(root, ID)`가 `features/<ID>/`의 계획, 상태 이력, `final.json`, `closed.json`, 커밋 기록을 직접 읽는다. 표식은 "이 ID가 지금 열려 있는가"를 아는 데만 쓴다 |
| 저장된 기준·후보에 고정 | 모든 Git 명령에 저장된 최초 기준(`origin`)과 후보(`tip`)의 SHA를 넘긴다. `HEAD`, 브랜치 이름, 작업 폴더를 읽지 않는다 |
| 읽기 전용 | 파일 쓰기, 상태 저장, 감사 기록, 승인 요청, 검사 실행이 없다. Git은 `--no-optional-locks`로 불러 인덱스를 건드리지 않고 `git status`를 쓰지 않는다. 쓰기 잠금을 잡지 않는다 |
| 누락은 누락으로 | 기록끼리, 기록과 Git 객체를 대조해 어긋나는 점을 `gaps`에 적는다. 값을 채워 넣지 않는다 |
| 같은 식별자 | `review_id`는 최종 승인이 묶이는 값과 같은 식으로 계산한다. 종료 후 다시 계산한 값이 `final.json`의 값과 다르면 불일치로 적는다 |

도구는 두 개를 더했고(`awr_feature_list`, `awr_feature_show`, 둘 다 읽기 전용) 기존 도구에는 선택 인자만 더했다. 기존 필수 인자와 반환 필드는 그대로다.

**승인 귀속.** 승인 감사 기록에는 Feature ID가 없다. 한 저장소에서 Feature는 한 번에 하나만 열린다는 제약과 기록된 식별자로 귀속을 정한다(`View.ledger()`).

1. 계획의 승인 요청 ID와 같은 요청은 계획 승인(1차) 또는 계획 변경(2차 이후)이다.
2. `final.json`의 승인 요청 ID와 같은 요청은 최종 승인이다.
3. 그 밖에는 계획 기록 시각부터 종료 경계까지의 요청만 본다. 경계는 최종 승인의 응답 시각, 없으면 `final.json`의 시각, 중단이면 마지막 상태 기록의 시각이다.
4. 구간 안의 Feature 도구 요청은 이 Feature의 것이다. 수정 허가와 재배정은 Task ID가 이 Feature의 Task일 때만 센다.
5. 구간 안인데 귀속할 수 없는 요청, 시각을 읽을 수 없는 요청은 `unverified`로만 센다.
6. 초기 설정은 이 Feature 이전의 요청으로 따로 적는다.

**승인 대상 확인.** `awr_feature_accept`에 검토한 대상의 식별자(`feature`, `review_id`, `origin`, `tip`)를 넘기면 `Feature.accept()`가 현재 값과 대조하고, 다르면 승인창을 열지 않고 차이를 알린다.

### Verification

- **오프라인 시험**: 위 회귀 시험. 조회마다 전후의 HEAD, 브랜치, 모든 ref, 작업 파일 상태, 인덱스 파일 지문, `awr-claude` 아래 모든 파일의 지문, 작업 폴더 목록, 승인 요청 수가 같은지 확인한다(`Looking.look()`). 조회가 쓰기 잠금을 잡거나 승인을 요청하면 시험이 실패한다. 수정 전 코드에서는 새 시험 8건 가운데 7건이 실패했다(통과 1건은 새 모듈의 함수만 부르는 단위 시험).
- **개발자 보고**: 실제 Claude Code에서 끝난 표본 Feature(Task 4개, 커밋 7개)를 대상으로 "세 번째 커밋의 변경과 관련 시험", "한 Task의 커밋과 수정 이력", "구현 코드의 전체 diff만" 세 가지 조회가 통과했다고 전달받았다. 문서 작성 과정에서 화면을 직접 보지 못했다.
- **미검증(문서 작성 당시)**: 그 밖의 실제 화면 항목(끝난 기능 목록, 승인 횟수 응답, REVIEW 직후 매니저가 요청 없이 검토 자료를 보여 주고 멈추는지 등). 원본 기록에 결과 없음.
- **이후 추가된 개발자 제공 관찰(2026-12-29)**: 실제 Feature의 구현과 통합이 끝난 뒤 최종 검토 자료가 제공됐고, 자동 보고·커밋 재조회·전체 검토 재요청 동안 최종 승인창은 0회였다. 명시적으로 최종 승인을 요청한 뒤에는 승인창이 1회 표시됐고 직접 승인했다. 검토 뒤 Task를 추가해 후보가 `33ba108`에서 `971c4a1`로 바뀐 상태에서 이전 후보의 최종 승인을 요청하자, 매니저는 후보 변경을 설명하고 승인 요청을 진행하지 않았으며 승인창은 표시되지 않았다. 이것은 화면에서 관찰한 매니저의 동작이다. 서버의 검토 대상 대조 검사가 그 세션에서 호출됐는지는 전달되지 않았고, 그 검사 자체는 오프라인 시험으로 확인된 것이다. 끝난 기능 목록과 승인 횟수 응답은 여전히 결과가 없다. 확인된 범위는 [검증 현황](../testing/verification-status.md) 3.5절에 있다.

### Remaining Limitations

- 매니저의 설명은 지침일 뿐 강제 수단이 아니다. 서버가 강제하는 것은 조회가 읽기 전용이라는 것과 다른 대상으로는 승인창이 열리지 않는다는 것이다.
- 승인 대상 확인은 식별자를 넘길 때만 작동한다. `awr_feature_accept`를 인자 없이 부르면 이전과 같은 보호(승인창이 열린 뒤 바뀐 경우만 차단)만 남는다.
- 승인 귀속은 시각과 "한 번에 Feature 하나" 제약에 기댄다. 시계가 뒤로 간 기록이나 손으로 고친 기록은 미확인으로 빠지거나 잘못 귀속될 수 있다.
- 조회가 보여 주지 못하는 것은 두 종류다. 어디에도 저장하지 않은 것과, 저장은 돼 있지만 조회가 읽지 않는 것이다.
  - 저장하지 않은 것: 기준과 시험의 일대일 대응.
  - 저장돼 있지만 조회에 나오지 않는 것: 수정 허가의 근거와 가설 원문은 감사 기록에는 없고, 작업 폴더별 Task 상태 기록(`<TASK-ID>/0000N.json`)의 `ticket`에 남는다. 통과하지 못한 기능 검사 결과도 그 번호별 상태 기록에 남는다. 조회는 종료한 배정의 `summary.json`만 읽는데 여기에는 Task마다 마지막 상태만 있다. 그래서 수정 이력에는 기준 ID와 승인 결과만 나온다.
  - 독립 평가도 같다. 조회는 Feature의 최신 상태 기록에 있는 평가만 읽는다. Task를 추가하면 최신 상태에서 `review`가 빠지고, 앞선 평가의 판정과 보고서는 번호가 붙은 이전 상태 파일에 그대로 남는다. 이전 평가를 전후로 비교하는 조회는 제공하지 않는다.
- 기준별 판정은 독립 평가가 `met`으로 개별 판정한 경우만 `CONFIRMED`다. 평가자가 `violated`나 `unknown`으로 판정한 기준은 둘 다 `NOT_CONFIRMED`로 나오며, 이 항목에는 평가자의 근거만 실리고 재현 절차는 실리지 않는다. 위반인지 근거 부족인지는 저장된 보고서 원본에서 확인한다. 이 후보의 평가가 없으면 그 Task의 시험 묶음 통과(`SUITE_PASSED`)까지다.
- 파일 분류(구현·시험·문서·기타)는 경로 규칙이다(`feature_view.kind`). 저장소 관례와 다를 수 있으며 규칙이 자료에 함께 실린다.
- Git 객체가 정리되면 내용을 볼 수 없다. 브랜치를 지운 뒤 `git gc`로 후보 커밋이 없어지면 기록으로 남은 정보만 나온다. AWR은 객체를 보존하는 ref를 따로 만들지 않는다.
- 첫 쪽은 커밋마다 Git을 한 번씩 부른다. 커밋이 많은 Feature에서의 조회 시간은 측정하지 않았다.
- 조회 diff에는 민감값 검사를 하지 않는다(외부로 보내지 않는 사용자 자신의 저장소 내용). 커밋 메시지 본문만 검사해 의심되면 표시하지 않는다.

---

## 사례 2. 현재 작업 폴더의 `.gitattributes`가 과거 diff를 바꿈

### Problem

끝난 Feature의 조회는 저장된 기준과 후보 SHA에 고정돼 있는데도, 현재 작업 폴더의 미커밋 `.gitattributes`에 따라 결과가 달라졌다. 구현 파일이 바이너리로 표시되고 행 수가 0이 됐다. 기준·후보 SHA와 `review_id`는 그대로여서 겉으로는 같은 대상을 본 것처럼 보였다.

### Reproduction

1. 임시 Git 저장소에서 Feature를 최종 승인까지 진행하고 요약을 조회해 값을 적는다.
2. 작업 폴더에 `.gitattributes`를 만들고 커밋하지 않는다.

   ```
   *.py -diff
   ```

3. 같은 조회를 다시 한다.

회귀 시험: `tests/test_feature_view_fix.py`의 `WorkingFolder.test_attributes_of_the_working_folder_do_not_change_a_stored_diff`. 2,600행 파일(여러 쪽)의 전체 diff, 구현 전용 diff, 커밋 상세, 수치, 쪽 경계가 미커밋 `.gitattributes` 전후로 같은지 확인한다.

### Root Cause

Git은 diff의 바이너리 판정에 작업 폴더의 `.gitattributes`를 쓴다. 행 수를 세는 `_changes`(numstat)와 본문을 만드는 `_patch`가 같은 영향을 받았다. 사용자 전역 속성(`core.attributesFile`)과 시스템 속성도 같다. SHA를 고정해도 "어떻게 비교하는가"는 현재 환경을 따랐다.

### Resolution

`_git(..., attrs=<커밋>)`이 `git --attr-source=<커밋>`으로 속성 기준을 커밋에 고정한다. 전체·범위별 조회는 저장된 후보, 개별 커밋 조회는 그 커밋이 기준이다. 전역 속성은 `-c core.attributesFile=<null device>`로, 시스템 속성은 환경 변수 `GIT_ATTR_NOSYSTEM=1`로 끈다. 체크아웃이나 인덱스 변경은 없다. 응답에 `attributes{pinned, source, basis}`를 더해 어느 커밋의 속성을 썼는지 밝힌다(`View.attributes`).

커밋에 들어 있는 `.gitattributes`와 실제 바이너리 내용에 따른 바이너리 표시는 그대로다.

| 조건: 작업 폴더에 미커밋 `.gitattributes` (`*.py -diff`) | 수정 전 | 수정 후 |
|---|---|---|
| 구현 행 수 | **+0/−0** | +1/−1 (정상 상태와 같음) |
| 구현 파일 표시 | **바이너리** | 텍스트 |
| diff 길이 | 375자 | 377자 (정상 상태와 같음) |
| origin, tip, `review_id` | 그대로 | 그대로 |

### Verification

오프라인 시험. `--attr-source`는 Git 2.41.0부터 있는 옵션이며 Git 2.48.1.windows.1에서 동작을 확인했다.

처음 작성한 기록과 구현은 지원 경계를 2.40으로 적었다. 독립 대조 검토(2026-12-29)에서 이 옵션이 2.41.0 릴리스 노트와 명령 문서에 처음 나오고 2.40.0 문서에는 없다는 점이 확인됐다. 당시 `_pins()`는 2.40.x에서도 옵션을 넘겼으므로, 표준 2.40.x에서는 경고로 넘어가야 할 조회가 미지원 옵션 때문에 실패할 수 있었다. 판정을 2.41 이상으로 고쳤고 경고 문구도 "2.41 미만"으로 바꿨다.

- 경계 판정: `git version` 출력을 모의로 바꿔 2.39.9, 2.40.0, 2.40.1은 미사용, 2.41.0, 2.41.1, 2.48.1은 사용으로 판정되는지 확인한다(`tests/test_baseline_fix.py`의 `AttributeSourceVersion`).
- 구버전 경로: 판정 값을 미지원으로 고정한 상태에서 조회가 `--attr-source`를 넘기지 않고, `attributes.pinned`가 `false`이며, `gaps`에 경고가 한 번 들어가는지 확인한다(같은 파일의 `OlderGit`). 이 시험은 설치된 Git으로 실행한다.
- 속성 기준 설명: 같은 방식으로 판정 값을 지정하고, 진행 중과 종료 뒤의 `awr_feature_summary`와 `awr_feature_show`에서 `attributes.basis`가 고정 여부와 맞는지 확인한다(같은 파일의 `AttributeBasis`). 커밋하지 않은 `*.py -diff` 규칙을 작업 폴더에 두면 고정한 조회의 diff는 그대로이고 고정하지 못한 조회의 diff는 바이너리 표시로 바뀐다. 고정하지 못한 경우 `basis`는 현재 작업 폴더의 `.gitattributes`를 따른다고 설명한다. 처음에는 이 경우에도 `basis`가 비교 대상 커밋의 속성만 적용한다고 적혀 있었고, 독립 검토(2026-12-30)의 지적으로 고쳤다.
- 개발 측에서는 2.41 미만의 실제 Git 실행 파일로 실행하지 않았다. 독립 검토(2026-12-30)에서 Git for Windows 실행 파일로 확인했다는 보고를 받았다. 2.39.2와 2.40.1은 `--attr-source`를 거절하며 조회는 옵션 없이 실행되고 경고가 나왔다. 2.41.0은 옵션을 받아들여 적용됐고 경고가 없었다. 개발 측 시험만으로는 구버전에서 옵션이 실제로 거절되는지와 경고 경로의 실제 동작이 미검증이다. 문서 작성 당시의 "구버전 Git이 없어 실행해 보지 못했다"는 이 범위에서 그대로다.

### Remaining Limitations

- `.git/info/attributes`는 고정하지 못한다. Git이 `--attr-source`보다 먼저 적용한다(2.48.1에서 확인). 이 파일에 규칙이 있으면 `gaps`에 경고한다.
- diff 관련 Git 설정(`diff.algorithm` 등)은 고정하지 않으며 경고도 하지 않는다.
- Git 2.41 미만에서는 속성 기준을 고정하지 못하고 경고만 한다. 이 경계는 `--attr-source`에만 해당한다. 묶음 통합이 쓰는 `git merge-tree --write-tree`의 Git 요구와는 별개다.

---

## 사례 3. 승인 요청·응답 한쪽 누락을 거절 또는 0건으로 표시

### Problem

승인 감사 기록은 승인 한 건을 요청 줄과 응답 줄 두 줄로 남긴다. 둘 중 하나가 없는 기록을 조회가 틀리게 읽었다.

- 응답 줄만 없으면 **거절 1건**으로 셌다. 응답이 기록되지 않은 것과 사용자가 거절한 것은 다른 사실이다.
- 요청 줄만 없으면 요청 0·승인 0으로 표시하면서 **아무 경고도 하지 않았다.**

### Reproduction

1. 임시 Git 저장소에서 Feature를 최종 승인까지 진행한다.
2. `audit/approvals.jsonl`에서 최종 승인의 요청 줄만 지우고 요약을 조회한다. 되돌린다.
3. 같은 파일에서 최종 승인의 응답 줄만 지우고 조회한다.

회귀 시험(`tests/test_feature_view_fix.py`의 `HalfAnAuditTrail`): `test_a_missing_request_or_response_is_not_a_refusal_and_not_silence`(계획·최종 승인 각각의 요청 누락과 응답 누락), `test_declined_cancelled_and_unanswered_forms_are_told_apart`(거절·취소·응답 미확인의 구분).

### Root Cause

`View.ledger()`가 요청 줄만 세고, 응답이 없으면 "승인이 아님"으로 보아 거절에 더했다. 요청 줄이 없는 경우는 세지 않으면서 누락을 알리지도 않았다.

### Resolution

같은 요청 ID의 요청·응답 쌍으로 판정한다.

- 응답의 실제 `action`·`reason`으로 승인, 거절(`decline`), 취소(`cancel` 또는 `request_cancelled`), 그 밖, 응답 미확인(`unanswered`)을 나눠 `approvals.outcomes`에 둔다.
- 기존 `asked/approved/declined` 필드는 유지하되 `declined`에 응답 미확인을 넣지 않는다.
- 계획과 최종 승인이 가리키는 요청 ID마다 `approvals.evidence`에 근거 상태를 적는다: `CONFIRMED`, `REQUEST_MISSING`, `RESPONSE_MISSING`, `BOTH_MISSING`, `NOT_APPROVED`, `OTHER_TOOL`, `NO_ID`. 누락은 `gaps`에 알린다.
- `approvals.completion`이 기록된 완료 상태(예: LOCAL_REVIEWED)와 최종 승인의 근거 상태를 따로 보여 준다.
- 로그를 보충하지 않는다. 요청 줄이 없는 승인은 횟수에 넣지 않는다.

| 조건 | 수정 전 | 수정 후 |
|---|---|---|
| 최종 승인의 요청 줄만 없음 | 최종 요청 0·승인 0, **`gaps` 없음** | 최종 요청 0·승인 0, `gaps`에 "요청 기록이 감사 로그에 없습니다…", 근거 상태 `REQUEST_MISSING`, 완료 상태는 따로 표시 |
| 최종 승인의 응답 줄만 없음 | 최종 요청 1·승인 0·**거절 1** | 요청 1·승인 0·거절 0, `outcomes.final.unanswered=1`, 근거 상태 `RESPONSE_MISSING` |

### Verification

오프라인 시험. 실제 MCP stdio로도 같은 조건을 조회한다(`EndedWire.test_stored_review_over_the_real_channel_whatever_the_folder_and_the_logs_hold`).

### Remaining Limitations

- 요청 줄이 없는 승인은 응답 줄과 완료 기록이 있어도 횟수에 넣지 않는다. 근거 상태와 완료 상태로 따로 보여 준다.
- 근거 상태 `CONFIRMED`는 감사 기록에 요청과 승인 응답이 둘 다 있다는 뜻이다. 감사 기록은 클라이언트의 응답과 서버 판정의 기록이며, 사람이 직접 승인했다는 증명이 아니다.
- 매니저가 누락을 0회나 거절로 말하지 않도록 지침에 적었지만 서버가 강제하지 못한다. 실제 화면 확인은 미수행이다.

---

## 사례 4. 자동 실행 기록의 누락과 실제 0회의 구분

### Problem

자동 커밋과 통합 횟수는 `audit/automation.jsonl`에서 센다. 이 파일의 줄이 없어진 경우와 자동 실행이 실제로 없었던 경우가 똑같이 0으로 나왔고 경고가 없었다. Feature의 상태 기록에는 커밋과 통합이 남아 있는데 조회는 "자동 커밋 0회"라고 답했다.

### Reproduction

1. 임시 Git 저장소에서 Feature를 최종 승인까지 진행한다.
2. `audit/automation.jsonl`의 내용을 비우고 요약을 조회한다.
3. 비교 대상으로, 계획만 승인하고 후보가 생기기 전에 중단한 Feature를 조회한다(실제 0회).

회귀 시험(`tests/test_feature_view_fix.py`의 `AutomaticRuns`): `test_a_missing_automation_log_is_not_zero_runs`(전체 누락, 커밋만 누락, 통합만 누락, 복구 중복), `test_no_automatic_run_at_all_is_a_plain_zero`(실제 0회).

### Root Cause

횟수를 자동 실행 기록에서만 세면서, 줄이 없을 때 그것이 "실행이 없었다"인지 "기록이 없다"인지 확인할 다른 근거와 대조하지 않았다.

### Resolution

Feature의 상태 기록(커밋 기록 파일, Task별 커밋 목록, 묶음의 통합 시도)이 가리키는 커밋 키·통합 시도와 로그를 대조한다. 결과는 `approvals.automation`에 둔다.

| `status` | 뜻 |
|---|---|
| `COMPLETE` | 상태 기록이 가리키는 커밋 키와 통합 시도가 모두 로그에 있다 |
| `PARTIAL` | 일부가 로그에 없다. `missing_keys`, `missing_attempts`에 적는다 |
| `MISSING` | 상태 기록에는 있는데 로그에는 하나도 없다 |
| `NONE` | 상태 기록에도 자동 실행이 없다. 실제 0회 |

기존 `auto_commits`, `integration_runs` 필드는 "로그에서 확인된 횟수"로 뜻이 그대로다. 복구로 같은 키가 두 번 적힌 경우는 한 번으로 세며 `COMPLETE`다. `recorded_elsewhere`는 상태 기록에 남은 수일 뿐, 그것이 자동 실행이었는지나 누가 승인했는지를 뜻하지 않는다. 이 해석을 응답의 `reading` 필드에 함께 싣는다.

| 조건: `automation.jsonl` 내용을 비움 | 수정 전 | 수정 후 |
|---|---|---|
| 자동 커밋(기준·Task), 통합 | 0·0, 0 | 0·0, 0 (로그에서 확인된 횟수) |
| 누락 표시 | **`gaps` 없음** | `automation.status=MISSING`, 상태 기록에 남은 수 기준 1·Task 1·통합 1, `gaps`에 "…0회로 볼 수 없습니다" |

### Verification

오프라인 시험.

### Remaining Limitations

- 대조 기준은 Feature의 상태 기록이다. 상태 기록과 로그가 함께 없으면 누락을 알 수 없다.
- 거절된 자동 커밋과 실패한 통합의 누락은 알 수 없다. 상태 기록에 대응하는 항목이 없다.

---

## 사례 5. 무관한 배정 기록의 손상이 전파

### Problem

조회 대상 Feature와 무관한 배정 폴더 하나가 손상돼 있으면(예: 보관 기록 없이 `closed.json`만 있음), 그 Feature의 기능 검사와 기준 결과가 모두 `NO_EVIDENCE`로 나왔다. 대상 Feature 자신의 기록은 온전했다.

### Reproduction

1. 임시 Git 저장소에서 Feature를 최종 승인까지 진행한다.
2. `batches/` 아래에 다른 배정 ID의 폴더를 만들고 `closed.json`만 둔다.
3. Feature의 요약을 조회한다.

회귀 시험(`tests/test_feature_view_fix.py`의 `OtherAssignments`): `test_a_broken_assignment_of_something_else_changes_nothing_here`(무관한 배정이 손상돼도 자료 전체가 같고, 실행 경로의 `awr.closed_tasks`는 여전히 거부), `test_one_broken_wave_keeps_the_evidence_of_the_other`(두 묶음 중 하나가 손상되면 다른 묶음의 PASS는 남음).

### Root Cause

`View.archived()`가 `awr.closed_tasks()`를 불렀다. 이 함수는 실행 경로에서 Task ID의 중복 사용을 막으려고 모든 종료 배정을 읽고, 하나라도 읽지 못하면 전체를 거부한다. 실행 경로에는 맞는 엄격함이지만 조회에는 필요 이상이었다.

### Resolution

조회는 그 Feature의 묶음(`integrations[].batch`)이 가리키는 배정의 `summary.json`만 하나씩 읽고, 배정 ID와 Feature ID가 맞는지 확인한다. 읽지 못한 묶음만 근거 부족이 되고 그 배정 ID를 `gaps`에 적는다. `awr.closed_tasks()`와 실행 경로의 규칙은 바꾸지 않았다.

| 조건: 무관한 배정 폴더에 `closed.json`만 있음 | 수정 전 | 수정 후 |
|---|---|---|
| 기능 검사 | **NO_EVIDENCE** | PASS |
| 기준 2건 | **NO_EVIDENCE** | SUITE_PASSED |
| `gaps` | — | 없음 |

### Verification

오프라인 시험.

### Remaining Limitations

- 그 Feature 자신의 묶음 기록이 손상되면 해당 묶음의 기능 검사 결과는 확인할 수 없다. 누락으로 표시될 뿐 복구하지 않는다.

---

## 사례 6. 파일과 같은 이름의 폴더 경계

### Problem

한 커밋에서 파일 `foo.py`가 지워지고 같은 이름의 폴더 아래 `foo.py/manual.md`가 생긴 경우, 구현 경로 `foo.py`만 골라 diff를 요청해도 `foo.py/manual.md`의 diff가 함께 나왔다. 범위별 조회(구현만, 문서만)가 Git 전체 diff를 정확히 나누지 못했다.

### Reproduction

1. 임시 Git 저장소에서 `foo.py` 파일을 커밋한다.
2. 다음 커밋에서 `foo.py`를 지우고 `foo.py/manual.md`를 만든다.
3. 두 커밋 사이의 변경에서 경로 `foo.py`만 선택해 diff를 만든다.

회귀 시험: `tests/test_feature_view_fix.py`의 `FileAndFolder.test_a_file_and_a_folder_of_the_same_name_stay_in_their_own_scope`. 파일→폴더, 폴더→파일 양방향의 범위별 diff와 집계가 Git 전체 diff를 정확히 나누는지 확인한다.

### Root Cause

Git의 경로 지정(pathspec)은 `foo.py`를 파일이자 폴더 접두사로 본다. `--literal-pathspecs`도 이것을 막지 않는다.

### Resolution

`_patch`가 선택한 경로를 `:(literal)`로 주고, 선택한 경로 아래에 있으면서 선택되지 않은 변경 파일을 `:(exclude,literal)`로 뺀다. 전체 조회, 범위별 조회, 커밋 상세가 같은 함수를 쓴다. 파일·행 집계(`_changes`)는 원래 경로별이라 영향이 없었다.

| 조건: `foo.py` 삭제 + `foo.py/manual.md` 추가, 경로 `foo.py`만 선택 | 수정 전 | 수정 후 |
|---|---|---|
| 나온 diff | `foo.py`와 **`foo.py/manual.md`** | `foo.py`만 |

### Verification

오프라인 시험.

### Remaining Limitations

기록 없음.

---

## 사례 7. 병합 커밋과 순변경 집계의 차이

### Problem

검토 자료는 커밋별 과정과 Feature 전체의 변경량을 함께 보여 준다. 커밋별 행 수를 모두 더하면 전체 변경량보다 커진다. 원인은 두 가지다. 묶음 통합에서 생기는 병합 커밋의 행 수는 결합된 Task 커밋의 변경과 같은 내용이고, 같은 파일을 여러 커밋에서 고쳤다가 되돌린 경우 중간 과정이 모두 더해진다. 이 값을 그대로 "코드량"으로 쓰면 실제보다 부풀려진다.

### Reproduction

1. 임시 Git 저장소에서 독립 Task 3개와 그 셋에 의존하는 Task 1개로 Feature를 진행한다. 첫 묶음의 통합에서 병합 커밋이 2개 생긴다.
2. `git rev-list --parents <origin>..<tip>`으로 커밋을 나열하고 커밋마다 첫 부모 대비 numstat을 더한다.
3. `git diff --numstat <origin> <tip>`의 합과 비교한다.

회귀 시험(`tests/test_feature_view.py`의 `ReviewMaterial`):

- `test_every_commit_its_parents_files_and_checks_match_git_and_the_records`: 순변경이 Git 수치와 같고, 병합 행까지 더하면 그보다 크며, 병합을 뺀 커밋의 합은 순변경과 같다. 표본 Feature에서 관찰한 값은 커밋 7개(병합 2개), 파일 8개(신규 4개)다.
- `test_a_file_changed_again_and_changed_back_is_shown_step_by_step_and_counted_once`: 한 Task가 같은 파일의 값을 세 번 바꾼 경우(7 → 5 → 7), 커밋마다의 차이는 단계별로 그대로 나오고 순변경에는 한 번만 들어간다.

### Root Cause

결함이라기보다 두 값이 답하는 질문이 다르다. 커밋별 변경은 "이 커밋이 부모에 무엇을 더했는가"이고 순변경은 "기준과 후보 사이에 무엇이 달라졌는가"다. 병합 커밋을 첫 부모와 비교하면 둘째 부모(결합된 Task)의 변경이 그대로 나타난다. 그 변경은 이미 그 Task의 커밋 행에 있다.

### Resolution

- **순변경은 diff 한 번이다.** `View.net()`이 `git diff <origin> <tip>` 한 번의 결과를 구현·시험·문서·기타로 나눠 `totals`를 만든다. 커밋별 값을 더해서 만들지 않는다.
- **커밋별 변경은 실제 첫 부모와의 차이다.** `View.history()`가 `git rev-list --parents origin..tip`의 모든 커밋을 행으로 만든다. 전체 diff를 커밋별로 나누지 않는다.
- **병합 행에는 표시를 붙인다.** 묶음의 통합 기록으로 어느 Task를 결합한 병합인지 찾아 부모와 결합된 Task를 적고, 행 수에 "첫 부모 대비 변경. 결합된 Task 커밋의 변경과 같은 내용이므로 코드량에 다시 더하지 않는다"는 문장(`lines_are`)을 붙인다. `totals`에 커밋 수와 병합 수를 따로 둔다.
- **통합 검사 결과는 묶음의 마지막 결과에만 붙인다.** 마지막 병합(후보가 하나면 그 Task 커밋)이 대상이고, 중간 병합의 검증 근거는 `NOT_APPLICABLE`이다. 중간 병합 상태로는 검사를 돌리지 않았기 때문이다.
- **번호는 의존 관계가 아니다.** 커밋 번호는 부모가 먼저 오는 순서이며, 다음에 올 수 있는 커밋이 여럿이면 앞선 묶음, Task ID, SHA 순으로 정한다. 같은 후보는 언제 조회해도 같은 번호다. 번호가 앞선다고 선행 작업이 아니라는 문장(`history_reading`)을 자료에 함께 싣는다.
- **검사 건수도 더하지 않는다.** 기능 검사, 묶음 통합, 최종 통합의 건수는 실행마다 센 값이다. 같은 시험이 여러 실행에 다시 포함되므로 더해서 고유 시험 수로 쓰지 않는다는 문장을 함께 싣는다.
- 이름 변경은 삭제와 추가로 세고 별도 목록(`renames`)을 준다. 바이너리는 표시와 목록으로, 심볼릭 링크와 하위 모듈은 `special`로 표시한다.

### Verification

오프라인 시험. 조회 결과를 저장소 밖에서 실행한 Git 출력과 대조한다. 실제 MCP stdio에서는 `tests/test_feature_view_wire.py`의 `ReviewWire`가 같은 대조를 한다.

### Remaining Limitations

- 매니저가 커밋별 행 수를 합쳐 말하지 않는지는 지침에 기댄다. 서버는 자료에 해석 문장을 함께 실을 뿐이다. 실제 화면 확인은 미수행이다.
- 파일 분류가 경로 규칙이므로 "구현 N행" 같은 범위별 수치는 저장소 관례에 따라 기대와 다를 수 있다.

---

## 회귀 실행에 관한 주의

조회 시험은 서버 프로세스를 여러 번 띄운다. 수정 당시 한 번의 `python -B -m unittest discover -s tests` 명령으로 전체 회귀를 끝까지 돌리는 것은 실행 환경의 메모리 부족으로 프로세스가 중단돼(시험 실패가 아님) 확인하지 못했다. 대신 `unittest` 수집기로 전체 시험 ID를 먼저 모으고, 시험 파일 20개를 파일마다 별도 프로세스로 실행하면서 시작된 시험 ID를 기록해 둘을 비교했다. 수집된 166건과 실행된 166건이 일치했고 실패·오류·건너뜀은 없었다.
