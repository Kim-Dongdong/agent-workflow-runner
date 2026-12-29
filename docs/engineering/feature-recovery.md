# Feature 방식의 중단·재개 결함 기록

이 문서는 Feature 방식(계획 승인 1회, Task별 자동 로컬 커밋, 최종 승인 1회)에서 "승인한 것과 실제로 커밋·집계된 것이 어긋날 수 있었던" 네 가지 결함을 다룬다. 각 결함이 어떤 중단·재개 경로에서 생겼고, 승인을 무엇에 묶어 막았는지 답한다.

다루는 사례는 다음 네 건이다.

1. 계획 승인 뒤 기준 파일의 내용이 바뀐 채 기준 커밋에 들어가는 문제
2. 기준 HEAD가 바뀐 뒤 잘못된 부모 위에 기준 커밋이 만들어지는 문제
3. Git Hook이 실제 커밋 메시지를 규칙 밖으로 바꿔도 성공으로 집계되는 문제
4. 자동 커밋 복구 시 같은 커밋이 두 번 집계되는 문제

관련 설계 문서: [상태 관리](../architecture/state-management.md), [승인 설계](../architecture/approval.md), [ADR 목록](../adr/README.md), [스모크 테스트](../testing/smoke-tests.md).

## 배경

Feature 방식에서 사용자는 계획(Task 목록, 기준 문서와 공개 시험 파일, 커밋 제목 규칙)을 한 번 승인한다. 그 뒤 서버는 승인 양식 없이 다음을 실행한다.

- **기준 커밋**: 계획이 지정한 기준 파일(기준 문서, 공개 시험)을 Feature 브랜치에 커밋한다. `feature.py`의 `Feature.prepare()`가 맡는다.
- **Task 자동 커밋**: 기능 검사를 통과한 Task의 변경을 커밋한다.

자동 커밋 한 건은 **커밋 키**(`baseline-NN`, `<Task ID>-NN`)로 식별하고, `Feature.journal()`이 Feature 기록 폴더의 `commits/` 아래에 증거를 남긴다. 스테이징 전에 의도 기록(`<키>.intent.json`: 부모 HEAD, 브랜치, 파일 목록, 파일별 blob ID, 요청 메시지)을 쓰고, 커밋 뒤 `local_commit.differences()`로 실제 커밋을 의도 기록과 대조한 다음 결과 기록(`<키>.result.json`)을 쓴다. 자동 실행은 `audit/automation.jsonl`에 한 줄씩 남는다. 이 줄은 승인 기록이 아니며 `approvals.jsonl`에 들어가지 않는다.

Feature의 단계는 PLANNED(계획 승인됨, 기준 커밋 전) → ACTIVE → REVIEW → 종료 순이다. 아래 네 사례는 모두 "서버 프로세스가 중간에 끊기거나, Hook이 끼어들거나, 그 사이 사람이 저장소를 바꾼 뒤 같은 요청이 다시 오는" 경로의 문제다.

검증은 모두 **오프라인 시험**이다. 실제 Git을 쓰는 임시 저장소, 실제 Git Hook, 장애 주입, 직접 호출 또는 실제 MCP stdio(서버 프로세스 2개), 모의 승인 응답을 썼다. 실제 Claude Code 모델, 실제 승인 화면, Codex, GitHub, CI는 관여하지 않았다. 환경: Windows 11, Python 3.9.7, Git 2.48.1.windows.1, 2026-12-28.

---

## 사례 1. 계획 승인 뒤 기준 파일의 내용 변경

### Problem

계획을 승인한 뒤 기준 커밋이 만들어지기 전에 실행이 끊기고, 그 사이 공개 시험이나 기준 문서의 내용이 바뀌면, 재개한 서버가 **바뀐 내용을 추가 승인 없이** 기준 커밋에 넣고 Task를 배정했다. 사용자가 승인한 것은 바뀌기 전의 내용이다.

### Reproduction

임시 Git 저장소에서 다음 순서로 따라 한다.

1. 프로젝트 설정을 등록하고(`awr_setup`), Task 하나의 기준 문서와 공개 시험 파일을 작업 폴더에 만든다.
2. 기준 커밋을 거절하는 Git Hook(예: 종료 코드 1을 돌려주는 `pre-commit`)을 둔 상태에서 계획을 승인한다(`awr_feature_start`). 계획은 저장되지만 기준 커밋은 만들어지지 않고 단계는 PLANNED에 머문다.
3. 서버를 종료한다. 공개 시험 파일에 한 줄을 더하고 다시 스테이징한다. Hook을 제거한다.
4. 새 서버에서 `awr_feature_next`를 호출한다.

수정 전에는 4번이 거부되지 않고 바뀐 파일이 기준 커밋에 들어갔다.

회귀 시험:

| 시험 | 확인 내용 |
|---|---|
| `tests/test_feature_fix.py` `ApprovedFiles.test_changed_criteria_or_public_test_stops_before_commit_and_assignment` | 기준 문서·공개 시험 변경 각각 거부, 파일 이름 안내, HEAD·배정 불변, 조회에 표시, 복원 뒤 기존 승인으로 진행 |
| `ApprovedFiles.test_file_added_or_deleted_after_the_approval` | 파일 추가·삭제가 "추가됨"·"없어짐"으로 거부, 복원 뒤 진행 |
| `ApprovedFiles.test_hook_refusal_then_unchanged_files_continue_under_the_same_approval` | Hook 거절 뒤 변경 없이 재개하면 기존 승인 한 건으로 커밋 1개 |
| `ApprovedFiles.test_hook_refusal_then_changed_and_restaged_file_needs_a_new_approval` | Hook 거절 뒤 수정·재스테이징은 거부. 재승인 취소 시 불변. 재승인 뒤 바뀐 내용이 커밋되고 배정 진행 |
| `ApprovedFiles.test_new_approval_is_only_for_changed_files_of_the_same_tasks` | 변경이 없으면 재승인 불필요로 거부, 다른 Task 목록은 거부 |
| `ApprovedFiles.test_added_task_is_bound_to_its_approved_files_too` | 계획 변경으로 추가한 Task에도 같은 검증 |
| `ApprovedFilesWithLineEndingConversion` | 위 시험을 `core.autocrlf=true`에서 반복. `test_line_ending_change_that_git_stores_the_same_is_not_a_change`: 줄바꿈만 바뀌어 Git 저장 내용이 같으면 변경이 아님 |
| `tests/test_feature_wire.py` `ChangedAfterApprovalWire.test_new_server_does_not_commit_a_file_changed_after_the_plan_approval` | 위 재현 절차를 실제 MCP stdio와 서버 프로세스 2개로 수행 |

### Root Cause

계획 승인이 **파일 이름에만** 묶여 있었다. 저장된 계획에는 기준 파일의 경로 목록과 Task 문서의 지문만 있었고, 공개 시험 파일의 내용은 어디에도 기록되지 않았다. Task 문서의 지문도 기준 커밋 이후에만 확인했다.

기준 커밋을 만드는 `prepare()`는 그 시점의 작업 폴더 내용을 그대로 스냅샷으로 잡아 커밋했다. `local_commit._snapshot`은 변경된 파일의 목록과 스테이징 상태만 보았다. 승인 직후에는 양식 대기 전후의 스냅샷 비교로 막았지만, 중단되고 재개되면 비교할 기준이 없었다. Hook이 기준 커밋을 거절한 뒤 스테이징된 상태를 이어받는 경로도 같은 이유로 바뀐 내용을 받아들였다.

### Resolution

승인을 파일별 내용에 묶었다.

1. **승인 계획에 파일별 내용 지문을 넣었다.** `_draft`가 기준 파일마다 `_blobs`로 `git hash-object`의 결과(Git이 그 파일을 저장할 때의 blob ID)를 구해 `baseline.blobs`에 기록한다. 이 값은 계획 ID와 계획 해시에 들어간다.
2. **지문으로 blob ID를 쓴다.** 작업 폴더의 바이트가 아니라 Git이 저장할 내용을 비교해야 `core.autocrlf`와 `.gitattributes`에 따른 정상적인 줄바꿈 변환이 변경으로 잡히지 않는다. 자동 커밋의 사후 대조(`differences`)가 이미 같은 값을 쓰므로 승인 → 스테이징 직전 → 커밋 결과가 한 가지 값으로 이어진다.
3. **대조 시점은 세 곳이다.** `prepare()`가 브랜치 전환·커밋·배정보다 먼저 `_drift()`로 대조해 추가된 파일, 없어진 파일, 내용이 바뀐 파일을 이름으로 알린다. `journal()`이 스테이징 직전 의도 기록을 쓰는 자리에서 한 번 더 대조한다(`expect`). 중단됐던 커밋을 이어받을 때는 의도 기록의 blob이 승인한 것과 같은지 확인한다.
4. **이미 만들어진 커밋의 복구는 유지했다.** 기준 커밋이 이미 있으면(`Feature.made()`: 결과 기록이 있거나, 의도 기록과 HEAD가 일치) 작업 폴더 대조를 건너뛰고 기존 복구 경로로 간다.
5. **재승인 경로.** 새 도구를 만들지 않았다. `awr_feature_amend`가 PLANNED 단계에서 같은 Task 목록으로 호출되면 `Feature.replan()`으로 동작한다. 양식은 `[AWR 승인] 계획 재승인 · <ID>`이고 둘째 줄에 바뀐 파일이 나온다. 승인하면 새 계획 버전(`plan-0000N.json`, `supersedes` 기록)이 생기고 그 승인 ID로 기준 커밋이 진행된다.
6. `awr_feature_status`는 PLANNED 단계에서 같은 대조 결과를 `notes`에 보여 준다.

| 상황 | 수정 전 | 수정 후 |
|---|---|---|
| 승인 뒤 공개 시험 또는 기준 문서 내용 변경 후 재개 | 그대로 커밋, ACTIVE | "계획 승인 뒤 기준 파일이 바뀌었습니다: 내용 변경 <파일>". HEAD·브랜치·배정 불변, PLANNED 유지 |
| 파일 추가 / 삭제 | 사유가 불명확한 거부 | "추가됨 <파일>" / "없어짐 <파일>" |
| Hook 거절 뒤 수정·재스테이징 | 그대로 커밋 | 거부 |
| 원래 내용으로 복원 | — | 추가 양식 없이 기존 승인으로 진행 |
| 바뀐 내용으로 진행 | 승인 없이 진행됨 | 계획 재승인 양식 1회 뒤 진행 |
| 변경 없이 재개 | 진행 | 진행 |
| `core.autocrlf=true`에서 줄바꿈만 바뀜 | 진행 | 진행 (Git 저장 내용이 같으므로 변경이 아님) |

### Verification

오프라인 시험. 결함을 재현하는 시험을 먼저 쓰고 수정 전 코드에서 실패를 확인한 뒤 고쳤다. 위 회귀 시험이 수정 후 통과한다. 실제 Claude Code에서 매니저가 재승인을 요청하는지, 계획 재승인 양식이 화면에 어떻게 보이는지는 미검증이다.

### Remaining Limitations

- 기준 파일이 없는 계획(문서와 시험이 이미 커밋된 경우)은 blob 대조 대상이 없다. 이미 커밋된 공개 시험의 내용은 계획에 묶이지 않고, HEAD가 기준 SHA와 같다는 조건으로 간접 보장한다(사례 2).
- 지문은 Git 설정에 따른다. 승인과 재개 사이에 `core.autocrlf`나 `.gitattributes`를 바꾸면 내용이 같아도 변경으로 판정될 수 있다. 안전한 쪽으로의 오판이며 재승인으로 풀린다.
- 재승인은 같은 Task 목록만 받는다. 기준 커밋 전에 Task 구성 자체를 바꾸려면 Feature를 중단하고 새로 계획해야 한다.
- 같은 사용자 권한으로 계획·상태·기록 파일을 고치는 경우는 막지 못한다.

---

## 사례 2. 기준 HEAD 변경 뒤 잘못된 부모 위의 기준 커밋

### Problem

사례 1의 수정은 승인을 기준 파일의 **내용**에 묶었지만 승인한 **출발 커밋**에는 묶지 않았다. Feature 브랜치로 전환한 뒤 기준 커밋 전에 중단되고, 그 사이 무관한 커밋이 브랜치에 더해진 상태에서 재개하면, 서버가 그 커밋 위에 기준 커밋을 만들고 Task를 배정했다.

### Reproduction

1. 임시 Git 저장소에서 계획을 승인하되, 브랜치 전환 직후 기준 커밋 전에 끊는다. stdio 시험은 첫 전환에서만 종료 코드 1을 돌려주는 `post-checkout` Hook을 쓴다. 끊긴 지점은 Hook이 남긴 표식 파일, 현재 브랜치가 Feature 브랜치인 것, HEAD가 승인한 기준인 것, 기준 파일이 미커밋인 것으로 확인한다.
2. 서버를 닫고 Feature 브랜치에 무관한 파일 하나(예: `notes.md`)를 수동으로 커밋한다.
3. 새 서버에서 `awr_feature_next`를 호출한다.

수정 전에는 3번이 끼어든 커밋 위에 기준 커밋을 만들었다.

회귀 시험:

| 시험 | 확인 내용 |
|---|---|
| `tests/test_feature_fix.py` `ResumeBaseline.test_unexpected_parent_when_already_on_feature_branch` | 거부, 양쪽 SHA와 선택지 안내, HEAD·단계·원래 브랜치·작업 폴더·배정·자동 실행 기록 불변, 재승인도 거부. 개발자가 HEAD를 되돌린 뒤 같은 승인으로 진행하고 부모가 승인한 기준 |
| `ResumeBaseline.test_resume_right_after_the_branch_switch` | 변화 없이 재개하면 부모 = 승인한 기준, 커밋 1개 |
| `ResumeBaseline.test_plan_without_new_criteria_files` | 새 기준 파일이 없는 계획도 HEAD가 달라지면 거부 |
| `ResumeBaseline.test_added_task_starts_from_the_candidate_of_its_own_approval` | Task 추가 계획은 추가 시점의 후보를 기준으로 판정 |
| `ResumeBaseline.test_commit_made_then_cut_is_taken_over_once` | 기준 커밋 직후 기록 전 중단은 같은 커밋을 한 번 이어받음 |
| `ResumeBaseline.test_another_commit_on_top_of_an_unrecorded_or_recorded_criteria_commit` | 기준 커밋 뒤에 다른 커밋이 더해지면 PLANNED에서 거부. 되돌린 뒤 같은 커밋으로 진행, 중복 커밋 없음 |
| `tests/test_feature_wire.py` `MovedBaseWire.test_new_server_refuses_a_criteria_commit_on_another_parent` | 위 재현 절차를 실제 MCP stdio와 서버 프로세스 2개로 수행 |

### Root Cause

`Feature.prepare()`는 기준 SHA를 한 경우에만 확인했다. 현재 브랜치가 Feature 브랜치가 **아닐 때** 전환 직전에 HEAD가 계획의 최초 기준과 같은지 보았다. 이미 Feature 브랜치에 있으면(전환 뒤 중단된 재개) 이 확인을 건너뛰고 그 시점의 HEAD를 부모로 삼았다.

자동 커밋의 사전·사후 대조(`local_commit.differences`)는 "스냅샷을 찍은 HEAD가 커밋의 부모인가"만 본다. 스냅샷 시점의 HEAD가 이미 어긋나 있으면 일관되게 어긋난 채 통과했다. `local_commit.py`의 대조 자체는 일관됐고, 어긋난 것은 그 HEAD를 승인한 기준과 대조하지 않은 호출 쪽이다.

같은 구멍이 세 경로에 더 있었다.

| 경로 | 수정 전 동작 |
|---|---|
| 새 기준 파일이 없는 계획 | 작업 폴더가 깨끗한지만 확인하고 현재 HEAD를 그대로 기준으로 채택 |
| Task를 추가한 계획(2차 이상) | 추가 시점의 후보가 아닌 HEAD 위에도 기준 커밋 생성 |
| 기준 커밋 결과가 기록된 뒤 상태 저장 전에 중단, 그 위에 다른 커밋 | 상태를 ACTIVE로 저장한 뒤 다음 단계에서야 거부. 단계가 잘못 넘어감 |

### Resolution

`feature.py`만 고쳤다.

1. **계획 버전마다 승인한 기준 SHA를 쓴다.** 저장된 계획의 `base_sha`는 그 버전이 승인될 때의 HEAD다. 최초 계획은 최초 기준, Task를 추가한 계획은 추가 시점의 검증된 후보, 재승인한 계획은 재승인 때 확인한 같은 커밋이다. 이 값은 이미 계획 해시에 들어 있어 새 필드가 필요 없었다.
2. **`Feature.moved()`를 추가했다.** 이 계획 버전이 지금 저장소에서 이어질 수 있는지 판정하고, 아니면 사유 문장을 돌려준다.
   - 기준 커밋이 아직 없으면 HEAD가 승인한 기준 SHA와 같아야 한다. 브랜치는 Feature 브랜치이거나, 아직 전환 전이면 원래 브랜치여야 한다.
   - 기준 커밋이 이미 있으면 기록된 부모가 승인한 기준이고, 기록된 브랜치가 Feature 브랜치이고, 기록된 파일 지문이 승인한 지문이고, 현재 HEAD가 바로 그 커밋이어야 한다. 규칙 위반으로 보류된 커밋을 개발자가 제목만 고친 경우(사례 3의 복구)는 부모·파일·내용이 같은지로 확인하므로 통과한다.
   - 의도 기록만 있고 그 커밋 위에 다른 커밋이 더해진 경우는 `_landed`가 기록된 부모 바로 다음 커밋을 찾아 사유에 밝힌다. 안내용이며 판정에는 쓰지 않는다.
3. **`prepare()`가 `moved()`를 가장 먼저 확인한다.** 브랜치 전환, 기준 파일 대조, 커밋, 상태 저장보다 앞이다.
4. **커밋 직전과 복구 시에도 같은 값을 쓴다.** `journal()`에 `parent`를 넘겨, 의도 기록을 쓰는 자리에서 스냅샷의 HEAD가 승인한 기준인지 확인한다. 이 값이 커밋 뒤 실제 부모와 대조되므로 승인 → 커밋 직전 → 실제 부모가 한 값으로 이어진다.
5. **상태 저장 직전에 한 번 더 본다.** 기준 커밋 결과를 얻은 뒤 HEAD가 그 커밋이고 브랜치가 Feature 브랜치일 때만 ACTIVE로 저장한다.

불일치하면 기준 커밋, Task 배정, 작업 폴더 생성, 검사를 시작하지 않고 PLANNED에 머문다. 응답에 계획 버전, 승인한 기준 SHA, 현재 HEAD와 브랜치, 선택지를 적는다. 선택지는 (1) 개발자가 더해진 커밋을 다른 브랜치로 옮기는 등 HEAD를 예상한 커밋으로 되돌린 뒤 같은 요청을 다시 보내거나, (2) Feature를 중단하고 현재 HEAD에서 새로 계획해 승인받는 것이다. 다른 HEAD를 기준으로 채택하지 않으며 계획 재승인도 이 상태에서는 거부한다. 재승인은 같은 기준 위에서 파일이 바뀐 경우를 위한 것이고, 출발점이 다른 계획은 새 계획이기 때문이다. reset, amend, 강제 체크아웃, 파일 삭제 코드는 없다.

같은 시나리오(전환 뒤 중단 → 무관한 커밋 → `awr_feature_next`)의 수정 전후 값이다. 임시 저장소에서 직접 호출로 얻었다.

| 항목 | 수정 전 | 수정 후 |
|---|---|---|
| 요청 뒤 HEAD | 새 기준 커밋 | 끼어든 커밋 그대로 |
| 새 기준 커밋의 부모 | **끼어든 커밋** | (기준 커밋을 만들지 않음) |
| 승인한 기준 위의 커밋 수 | 2 (끼어든 커밋 + 기준 커밋) | 1 (끼어든 커밋뿐) |
| 자동 기준 커밋 | 1 | 0 |
| 단계 | ACTIVE | PLANNED |
| 배정 | 1건, 작업 폴더 1개 추가 | 0건, 작업 폴더 추가 없음 |
| 승인 요청 | 초기 설정, 계획 승인 | 같음. 새 양식 없음 |
| 응답 | 배정 1건 반환 | "저장소의 출발점이 계획 1차를 승인한 때와 다릅니다. 예상: 승인한 기준 … 현재 HEAD …" |

두 경우 모두 원래 브랜치는 바뀌지 않았다.

| 상황 | 수정 전 | 수정 후 |
|---|---|---|
| 전환 직후 중단, 변화 없이 재개 | 진행 | 진행. 기준 커밋의 부모 = 승인한 기준 |
| 다른 커밋이 끼어든 채 재개 | 그 위에 기준 커밋, ACTIVE, 배정 | 거부, PLANNED |
| 개발자가 HEAD를 되돌림 | — | 기존 승인 한 건으로 진행 |
| 새 기준 파일이 없는 계획, HEAD가 달라짐 | 새 HEAD를 기준으로 채택 | 거부 |
| Task 추가 계획, 추가 시점 후보가 아닌 HEAD | 그 위에 기준 커밋 | 거부. 사유에 추가 시점의 후보 SHA 표시 |
| 기준 커밋 뒤 다른 커밋이 더해진 채 재개 | 틀린 사유로 거부, 또는 ACTIVE로 넘어간 뒤 거부 | PLANNED에서 거부. 사유에 기준 커밋과 현재 HEAD |

### Verification

오프라인 시험. 새 회귀 시험 7건 가운데 6건이 수정 전 코드에서 실패했고(통과 1건은 원래 정상인 "기준 커밋 직후 중단의 정상 복구"), 수정 후 모두 통과한다. 사례 1·3·4의 시험은 그대로 통과한다. 실제 Claude Code에서 매니저가 이 안내를 어떻게 전하는지, HEAD를 대신 되돌리려 하지 않는지는 미검증이다.

### Remaining Limitations

- 기준 커밋 이후 단계는 이 수정의 범위가 아니다. ACTIVE 이후의 HEAD 확인은 기존 `Feature.at_tip()`(다음 묶음, 평가, 최종 승인 전)과 통합 단계의 대조가 맡는다.
- 끼어든 커밋을 받아들이는 경로는 없다. 개발자가 그 커밋을 Feature에 포함하길 원해도 되돌리거나 Feature를 중단하고 새로 계획해야 한다. 의도한 제한이다.
- HEAD를 되돌리는 일은 개발자 몫이다. 방법은 안내 문장으로만 제시한다.
- `_landed`가 커밋을 찾지 못하면 사유에 "승인한 기준"만 표시된다.

---

## 사례 3. Git Hook이 실제 커밋 메시지를 바꾸는 경우

### Problem

계획 승인은 커밋 제목 규칙을 포함한다. 그런데 `commit-msg` Hook이 제목을 규칙 밖의 문자열로 바꿔도 그 커밋이 성공으로 집계됐고 Feature가 REVIEW까지 도달했다. 승인한 규칙을 따르지 않는 커밋이 승인된 자동 커밋으로 남았다.

### Reproduction

1. 임시 Git 저장소에서 Task 하나짜리 Feature를 기능 검사 통과까지 진행한다.
2. 작업 폴더가 공유하는 `.git/hooks`에 제목을 규칙 밖 문자열로 덮어쓰는 `commit-msg` Hook을 둔다.

   ```sh
   #!/bin/sh
   printf 'update text\n' > "$1"
   ```

3. `awr_feature_commit`으로 Task 자동 커밋을 요청한다(요청 메시지는 규칙에 맞는 제목).

수정 전에는 3번이 성공으로 반환됐고 통합까지 진행할 수 있었다. 기준 커밋에서도 같았다.

회귀 시험(`tests/test_feature_fix.py`의 `StoredMessage`):

| 메서드 | 확인 내용 |
|---|---|
| `test_hook_may_change_the_message_within_the_rule` | 규칙 안의 다른 제목은 인정. 요청·실제 메시지와 `message_changed` 기록 |
| `test_hook_may_add_a_body` | 본문 추가는 인정 |
| `test_unchanged_message_and_failing_hook` | Hook 실패 시 커밋 없음, Hook 제거 뒤 커밋 1개 |
| `test_stored_message_outside_the_rule_is_kept_but_never_counts` | 커밋 보존, 미집계, 반복 요청에도 같은 판정, 통합·다음 묶음 차단, `auto_commit_rejected` 기록. 개발자 amend 뒤 한 번 인정되고 최종 승인까지 진행 |
| `test_rule_breaking_baseline_message_and_final_approval` | 기준 커밋이 위반이면 PLANNED 유지·배정 없음. 인정되지 않은 커밋 기록이 있으면 최종 승인 거부 |

### Root Cause

커밋 규칙 검증(`message_ok`)이 **요청한 메시지**에만 적용됐다. 자동 커밋은 일반 `git commit`이라 `prepare-commit-msg`·`commit-msg` Hook이 메시지를 바꿀 수 있는데, 커밋 뒤의 대조(`differences`)는 부모·브랜치·파일·blob만 본다. 처음 구현할 때 Hook의 정당한 메시지 변경을 실패로 만들지 않으려고 메시지 비교를 뺐고, 실제 메시지를 읽어서 기록만 했다. 기록한 값을 규칙으로 판정하는 단계가 없었다.

### Resolution

1. **저장된 메시지를 판정한다.** `journal()`이 커밋 결과(새 커밋이든 이어받은 커밋이든)의 실제 메시지를 `stored_ok()`로 확인한다. 조건은 첫 줄이 승인한 규칙에 맞고 120자 이하이며, 본문이 있으면 둘째 줄이 비어 있는 것이다. 요청 메시지용 `message_ok`보다 느슨하다. Hook이 붙이는 서명·트레일러 같은 정상적인 본문을 허용하기 위해서다.
2. **위반 커밋은 보존하고 인정하지 않는다.** 결과 기록에 `rule_ok=false`로 저장하고, 자동 실행 기록에는 `auto_commit`이 아닌 `auto_commit_rejected` 이벤트로 남긴다(`Feature.note()`). Feature 상태의 Task 커밋 목록에 넣지 않는다. 요청은 SHA, 실제 제목, 복구 방법을 담은 오류로 끝난다(`Feature.broken()`). `awr_feature_status`의 `rejected_commits`와 `notes`에 나온다.
3. **통합과 최종 승인을 막는다.** `awr_feature_integrate`와 `awr_feature_accept`가 시작할 때 `Feature.sound()`로 확인한다(`Feature.rejected()`가 인정되지 않은 커밋을 찾는다). 기준 커밋이 위반이면 PLANNED에 머물러 배정이 시작되지 않는다.
4. **판정은 파일에 있다.** 서버 메모리에 상태가 없고 매 요청이 결과 기록을 다시 읽으므로, 같은 요청을 반복하거나 서버를 다시 띄워도 판정이 같다.
5. **이력을 고쳐 쓰지 않는다.** reset, amend, 재커밋, force push 코드는 없다. 복구는 개발자가 한다. Hook을 확인하고 작업 폴더에서 직접 `git commit --amend`로 제목만 고친 뒤 같은 요청을 다시 보낸다. 서버는 HEAD가 같은 부모, 같은 브랜치, 같은 파일 목록, 같은 blob이고 제목이 규칙에 맞는지 확인한 뒤에만 그 커밋을 받아들인다(`<키>.resolved.json`, 자동 실행 기록에 `replaces=<이전 SHA>`). 내용까지 바꿨다면 받아들이지 않는다. 다른 선택지는 Feature 중단이다.
6. **기록 항목.** 자동 커밋 줄마다 `requested_message`, `message`(실제 메시지. 민감값으로 보이면 `null`), `message_hash`(실제 메시지의 해시), `message_changed`, `rule_ok`를 남긴다. 실제 메시지가 가려져도 해시로 Git의 값과 대조할 수 있다.

| 상황 | 수정 전 | 수정 후 |
|---|---|---|
| Hook이 메시지를 바꾸지 않음 | 성공 | 성공 (`message_changed=false`) |
| Hook이 규칙에 맞는 다른 제목으로 변경 | 성공 | 성공. 요청·실제 메시지 둘 다 기록 (`message_changed=true`) |
| Hook이 본문 추가 | 성공 | 성공 |
| Hook이 규칙 밖 제목으로 변경 | **성공으로 집계, REVIEW 도달** | 커밋 보존, 완료 아님, 자동 커밋 수에 미포함, 통합·최종 승인 차단, 복구 방법 안내 |
| Hook 자체가 실패 | 커밋 없음, 거부 | 같음 |
| 위반 뒤 같은 요청 반복 | — | 같은 판정 |
| 개발자가 제목만 amend 후 재요청 | — | 그 커밋을 한 번 인정, 통합 진행 |

### Verification

오프라인 시험. 실제 Git Hook을 임시 저장소에 두고 수행했다. 두 가지는 정상 흐름이 아닌 방식으로 확인했다. 최종 승인 차단은 REVIEW 단계에 인정되지 않은 커밋 기록 파일을 직접 놓아 확인했다. 정상 흐름에서는 위반 커밋이 통합 전에 막혀 REVIEW에 도달하지 않기 때문이다. 위반 뒤의 "서버 재시작"은 요청마다 Feature를 파일에서 다시 읽는 구조를 이용해 반복 요청으로 확인했고, 실제 프로세스 재시작을 거친 위반 판정 유지는 미검증이다.

### Remaining Limitations

- 실제 메시지 판정은 제목 형식과 본문 구분만 본다. Hook이 붙인 본문의 내용은 규칙으로 검사하지 않는다.
- 규칙 위반 커밋의 복구는 수동이다. Hook이 계속 제목을 바꾸면 amend도 같은 결과가 되므로 Hook을 먼저 고쳐야 한다. 매니저가 이를 대신하지 않는다.
- 통합 병합 커밋은 규칙 검증 대상이 아니다. `git commit-tree`로 만들어 Hook도 거치지 않는다.
- 인정된 뒤 개발자가 그 커밋을 다시 고치면 통합 단계의 기존 대조(후보 SHA와 자동 커밋 기록의 일치)에서 막히지만, 그 이전 단계에서 알리지는 않는다.

---

## 사례 4. 자동 커밋 복구 시 중복 집계

### Problem

자동 커밋 도중 특정 지점에서 끊긴 뒤 같은 요청을 다시 보내면, Git 커밋은 하나인데 `awr_feature_status`의 자동 커밋 수(`approvals.auto_commits`)가 2로 표시됐다. 커밋 자체는 중복되지 않았고 집계만 틀렸다.

### Reproduction

1. 임시 Git 저장소에서 Task 세 건짜리 Feature를 기능 검사 통과까지 진행한다.
2. Task마다 장애 지점을 하나씩 주입해 `awr_feature_commit`을 끊는다: (가) Git 커밋 직후 자동 실행 기록 저장 전, (나) 자동 실행 기록 저장 직후 결과 파일 저장 전, (다) 결과 파일 저장 직후 상태 저장 전.
3. 각 Task에 같은 요청을 다시 보낸 뒤 `awr_feature_status`를 조회한다.

수정 전에는 실제 Git 커밋 3개, 상태 기록 3개인데 자동 커밋 수가 4였다. (나)에서 끊은 Task의 줄이 `recovered=false`, `recovered=true`로 두 개였다.

회귀 시험(`tests/test_feature_fix.py`의 `CountedOnce`):

| 메서드 | 확인 내용 |
|---|---|
| `test_cut_at_every_step_of_one_commit_and_the_count_over_three_tasks` | 장애 지점 3곳, 완료 뒤 반복 요청, 3건 누적 집계 |
| `test_same_commit_key_with_another_sha_is_reported_not_merged` | 같은 키의 다른 SHA는 불일치로 표시되고 통합이 거부됨 |

### Root Cause

`journal()`의 순서는 ① Git 커밋 ② 자동 실행 기록 추가 ③ 결과 파일 저장이다. ②와 ③ 사이에서 끊기면 재요청이 의도 기록으로 커밋을 이어받고(정상) ②를 다시 수행해 같은 커밋의 줄이 하나 더 생긴다. 집계는 **기록의 줄 수**를 셌다. 줄은 "기록한 사건"이고 커밋은 "키로 식별되는 대상"인데 둘을 같은 것으로 다뤘다.

### Resolution

1. **집계 단위를 커밋 키로 바꿨다.** 자동 실행 기록을 읽어 키별 마지막 줄을 모으고, 자동 커밋 수는 그중 인정된 Task 커밋의 키 수다. 같은 키·같은 SHA의 줄이 몇 개든 한 건이다. 이 계산은 현재 `feature_view.commit_rows`에 있고 `Feature.audit()`와 `Feature.tally()`가 그것을 쓴다.
2. **복구 이력은 지우지 않는다.** 두 번째 줄(`recovered=true`)은 그대로 남는다. 기록 파일의 형식과 저장 방식(추가 전용 JSONL)은 바꾸지 않았고 새 저장소나 색인도 두지 않았다.
3. **같은 키의 다른 SHA는 불일치로 다룬다.** 나중 줄이 `replaces=<이전 SHA>`로 교체 관계를 밝힌 경우(사례 3의 개발자 수정)만 정상이다. 그 밖에는 `approvals.commit_conflicts`와 `notes`에 나오고 `Feature.sound()`가 통합과 최종 승인을 막는다. `Feature.note()`가 새 줄을 쓰기 전에도 같은 확인을 해서 덮어쓰지 않는다. 어느 쪽이 옳은지 자동으로 고르지 않는다.

수정 후 장애 지점별 대조:

| 장애 지점 | 재요청 결과 | Git 커밋 | 상태 기록 | 자동 실행 기록 줄 | 표시되는 자동 커밋 수 |
|---|---|---|---|---|---|
| Git 커밋 직후, 자동 실행 기록 저장 전 | 같은 SHA 이어받음 | 1 | 1 | 1 | 1 |
| 자동 실행 기록 저장 직후, 결과 파일 저장 전 | 같은 SHA 이어받음 | 1 | 1 | 2 (같은 SHA, 두 번째는 `recovered=true`) | 1 |
| 결과 파일 저장 직후, 상태 저장 전 | 결과 파일에서 읽음 | 1 | 1 | 1 | 1 |
| 완료 뒤 같은 요청 반복 | "커밋할 새 변경이 없습니다" | 1 | 1 | 변화 없음 | 변화 없음 |
| Task 세 건 누적 | — | 3 | 3 | 4 | 3 (수정 전 4) |
| 같은 키에 다른 SHA 줄이 있음 | 통합 거부 | — | — | — | `commit_conflicts`에 키 표시 |

### Verification

오프라인 시험. 장애는 `unittest.mock`으로 저장 함수에 예외를 주입해 만들었다. 수정 전 코드에서 집계가 4로 나오는 것을 확인한 뒤 고쳤다.

### Remaining Limitations

- 자동 실행 기록 파일 자체의 무결성은 보장하지 않는다. 평문이며 같은 사용자 권한으로 고칠 수 있다. 같은 키의 다른 SHA는 감지하지만, 줄을 지우거나 일관되게 고친 경우는 감지하지 못한다. 줄이 없어진 경우를 조회 쪽에서 어떻게 표시하는지는 [조회 일관성 기록](review-consistency.md)에 있다.
- 서로 다른 프로세스의 동시 요청은 기존 저장소 잠금에 의존한다.
- 전원 장애로 파일이 반쯤 쓰인 경우, 자동 실행 기록의 잘린 줄은 건너뛰고 상태·결과 파일이 깨지면 읽기 오류로 멈춘다.

---

## 네 사례에 공통인 보장 범위

오프라인 시험으로 확인한 것:

- 한 커밋 키에 대해 Git 커밋은 한 번만 만든다. 이 보장은 시험에서 중단을 주입한 지점에 한한다. Task 커밋은 Git 커밋 직후, 자동 실행 기록 저장 직후, 결과 파일 저장 직후의 세 곳이고(사례 4), 기준 커밋은 브랜치 전환 직후와 커밋 직후다(사례 2). 이 지점에서 끊겼고 남은 기록이 정상이면 재요청은 기존 커밋을 이어받거나 결과 기록을 읽는다. 시험하지 않은 지점의 중단과 기록 파일이 손상되거나 지워진 경우까지 보장하지는 않는다. 남은 기록과 Git 상태가 맞지 않으면 이어받지 않고 멈춘다.
- 표시되는 자동 커밋 수는 인정된 커밋 키의 수이며 실제 Git 커밋 수, 상태 기록과 일치한다.
- 승인한 내용과 다른 기준 파일, 승인한 출발점과 다른 HEAD는 최초 실행과 재개 어디서도 기준 커밋으로 이어지지 않는다.
- 로컬 전용 프로젝트의 정상 경로에서 승인 횟수(계획 1회, Task 커밋 0회, 최종 1회)는 그대로다. 재승인 양식은 기준 커밋 전에 승인한 내용과 달라진 것이 있고 사용자가 달라진 내용으로 진행하길 원할 때만 뜬다. 달라진 것은 기준 파일의 추가·제외·내용 변경일 수도 있고, 파일은 그대로 두고 기준 커밋 메시지만 바꾼 경우일 수도 있다(`feature.py`의 `Feature.replan`). 파일과 메시지가 모두 같으면 양식을 열지 않고 거절한다. 메시지만 바꾼 재승인은 코드의 조건에서 확인한 것이며 대응하는 시험은 찾지 못했다.

확인하지 않은 것: 실제 Claude Code 모델이 매니저 지침대로 대응하는지(재승인 요청, 위반 커밋에서 멈춤, 출발점 불일치를 재승인으로 풀지 않음), 실제 승인 화면에서의 표시. 원본 기록에 실행 결과 없음.
