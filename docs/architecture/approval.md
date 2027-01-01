# 승인과 감사 기록

이 문서는 AWR에서 어떤 작업이 개발자의 승인을 거치는지, 승인이 어떤 경로로 오가고 무엇이 기록되는지, 그 기록을 어디까지 믿을 수 있는지를 설명한다. 근거는 `mcp_wire.py`, `approval.py`, `manager.py`와 각 작업 모듈의 코드, 그리고 `tests/test_approval.py`, `tests/test_mcp_wire.py`, `tests/test_workflow.py`다.

작업 방식 전체의 흐름은 [workflow.md](workflow.md), 상태 파일과 자동 커밋의 복구는 [state-management.md](state-management.md), 승인 방식을 정한 결정은 [ADR 목록](../adr/README.md)에 있다.

## 원칙

승인은 MCP 서버가 클라이언트(Claude Code)에 보내는 확인 양식에 대한 응답으로만 성립한다. 도구 인자, 채팅 문장, Agent의 판단은 승인을 대신하지 못한다. 이 원칙은 세 곳에서 강제된다.

- 39개 도구의 입력 스키마는 모두 `additionalProperties: false`이고 승인을 뜻하는 속성이 없다. `manager.dispatch`는 스키마에 없는 인자가 하나라도 있으면 "승인이나 임의 경로를 인자로 넘길 수 없습니다"라며 거절한다. `tests/test_workflow.py`는 `approved: true`를 덧붙인 `awr_fix` 호출이 거절되는 것을 확인한다.
- 승인 여부를 돌려주는 `ask` 함수는 전송 계층(`mcp_wire.serve`)이 만들어 `dispatch(name, arguments, ask)`의 셋째 인자로 넘긴다. 도구 인자에서 만들어지는 값이 아니다.
- 각 작업 모듈은 `ask(...)`가 정확히 `True`를 돌려준 경우에만 다음 줄로 넘어간다(`require(ask(prompt) is True, ...)`).

## 승인 대상

아래 표는 실제로 `ask`를 호출하는 곳을 도구별로 정리한 것이다. 한 번의 도구 호출은 양식을 최대 한 번 보낸다.

| 도구 | 양식 첫 줄의 작업 종류 | 승인하는 내용 | `ask` 호출 위치 |
|---|---|---|---|
| `awr_setup` | 프로젝트 초기 설정 | 로컬 검사 명령, 필수 CI 이름, 저장소 유형 등록 | `awr.py` `run` (setup) |
| `awr_settings` | 프로젝트 설정 변경 / 이어서 적용 / 무효 처리 | 등록한 설정의 변경과 `READY` 작업의 이전, 또는 끊긴 변경의 나머지 적용이나 무효 기록 | `awr.py` `approved` (`change`, `recover`) |
| `awr_criteria` | 기준 검토 | 구현 전 공개 초안 전문을 Codex로 전송 | `manager.py` `public_review` |
| `awr_start` | 구현 시작 | 기준 커밋에서 구현 한 건과 로컬 검사 1회 | `awr.py` `run` (start) |
| `awr_fix` | 수정 허가 | 재현한 결함 한 건의 수정과 로컬 재검사 1회 (작업당 최대 3회) | `awr.py` `run` (fix) |
| `awr_commit` | 기준 커밋 / 후보 커밋 | 지정한 파일만 담는 로컬 커밋 한 건 | `local_commit.py` `create_commit` |
| `awr_review` | 독립 평가 | 기준, diff, 검사·CI 결과를 Codex로 전송 | `awr.py` `run` (review) |
| `awr_accept` | 최종 채택 | 최신 CI 재확인 후 로컬 채택 기록 | `awr.py` `run` (accept) |
| `awr_batch_baseline` | 기준 커밋 | 여러 Task의 기준 문서와 공개 시험의 로컬 커밋 | `local_commit.py` `create_commit` |
| `awr_batch_start` | 병렬 시작 | 독립 기능 두 건의 브랜치와 작업 폴더 생성, 구현 시작 | `parallel.py` `start` |
| `awr_batch_reassign` | 작업 재배정 | 이전 작업 키 폐기, 새 작업자에게 쓰기 권한 부여 | `parallel.py` `Batch.assign` |
| `awr_batch_integrate` | 통합 검증 | 임시 저장소에서 두 후보를 합친 통합 검사 | `parallel.py` `Batch.integrate` |
| `awr_batch_accept` | 병렬 채택 | 두 후보의 로컬 채택 기록 | `parallel.py` `Batch.accept` |
| `awr_batch_close` | 병렬 종료 | 배정 종료와 작업 키 폐기 | `parallel.py` `Batch.close` |
| `awr_feature_start` | 기능 계획 | Feature 계획 전체와 그 범위 안의 자동 실행 | `feature.py` `start` |
| `awr_feature_amend` | 계획 변경 / 계획 재승인 | Task 추가, 또는 기준 커밋 전에 바뀐 기준 파일로 계획 재승인 | `feature.py` `Feature.amend`, `Feature.replan` |
| `awr_feature_review` | 독립 평가 | Feature 전체 diff와 기준을 Codex로 전송 | `feature.py` `Feature.review` |
| `awr_feature_accept` | 기능 최종 승인 | Feature 전체의 최종 승인 기록 | `feature.py` `Feature.accept` |
| `awr_feature_close` | 기능 중단 | Feature 중단과 작업 키 폐기 | `feature.py` `Feature.close` |

병렬 배정 중에는 `awr_commit`(후보만), `awr_review`, `awr_fix`가 해당 작업 폴더를 대상으로 같은 양식을 보낸다. Feature가 진행 중일 때 호출할 수 있는 승인 도구는 Feature 도구와 `awr_fix`, `awr_batch_reassign`뿐이다. `manager.route`가 그 밖의 단독·병렬 도구를 거절한다. Feature 도중의 수정 허가와 재배정은 계획 승인에 포함되지 않는 개입이며, `feature.py`의 `tally`는 이를 `intervention`으로 따로 센다.

`awr_feature_accept`는 호출자가 방금 검토한 `feature`, `review_id`, `origin`, `tip`을 넘겼는데 현재 대상과 다르면 양식을 열지 않고 거절한다. 이 값들은 승인이 아니라 "무엇을 검토했는가"의 대조용이다. 네 값은 선택 인자이며 서버는 넘겨받은 값만 대조한다. 하나도 넘기지 않으면 빠지는 것은 이 사전 대조뿐이다. 양식을 열기 전의 현재 후보 검사(단계, 작업 폴더와 후보의 일치, 원격이면 이 후보에 저장된 독립 평가 PASS)와 응답 뒤의 재검사(상태, 검토 식별자, 원격이면 필수 CI 재조회)는 그대로 적용된다. 필수 CI를 실제로 다시 조회하는 것은 승인 응답 뒤다.

### 승인한 검사 1회와 시작하지 못한 검사

`awr_start`와 `awr_fix`가 승인하는 "로컬 검사 1회"는 실제로 실행된 검사를 센다. 검사 실행 파일을 찾지 못했거나 운영체제가 검사 프로세스의 생성을 거부해 검사가 한 번도 실행되지 않았으면 그 1회는 쓰이지 않은 것으로 본다.

- 작업은 `READY`에 있고, 사용자가 환경을 고친 뒤 검사를 다시 요청하면 새 승인 양식 없이 같은 작업에서 실행된다. 같은 승인 아래의 첫 실행이기 때문이다.
- 수정 횟수(작업당 최대 3회)와 누적 활동 시간은 줄지 않는다. 시작하지 못한 검사는 코드 결함이 아니므로 `awr_fix`의 대상이 아니다.
- 서버는 스스로 다시 실행하지 않는다. 다시 실행하는 것은 사용자의 새 요청이 있을 때뿐이다.
- 프로세스가 만들어진 뒤에는 결과를 얻지 못했더라도 1회를 쓴 것으로 본다. 그 작업은 `TESTING`에 남고 다시 실행할 수 없다.

판정 기준과 대안은 [ADR-014](../adr/ADR-014-check-not-started.md)에 있다.

### 양식 없이 실행되는 도구

다음 열 개는 읽기 전용이며 상태를 바꾸지 않는다.

`awr_overview`, `awr_diagnose`, `awr_status`, `awr_batch_plan`, `awr_batch_status`, `awr_feature_plan`, `awr_feature_list`, `awr_feature_status`, `awr_feature_summary`, `awr_feature_show`

다음 열 개도 양식을 보내지 않는다. `awr_brief`, `awr_lane_list`, `awr_lane_read`는 읽기만 하고 나머지는 상태를 바꾸거나 파일을 쓴다. 다만 Feature 묶음에서는 `awr_lane_*` 호출이 목록과 읽기를 포함해 모두 `automation.jsonl`에 `lane` 줄로 남는다. 기존 병렬 배정에서는 남지 않는다. 열 개 모두 앞선 승인이 만든 상태가 있어야만 동작한다.

| 도구 | 전제가 되는 승인 |
|---|---|
| `awr_brief`, `awr_test` | 구현 시작 또는 수정 허가로 만들어진 `READY` 상태 |
| `awr_lane_list`, `awr_lane_read`, `awr_lane_write`, `awr_lane_done` | 병렬 시작·재배정·Feature 묶음 배정이 발급한 작업 키 |
| `awr_batch_test` | 병렬 시작과 작업자의 제출 |
| `awr_feature_next`, `awr_feature_commit`, `awr_feature_integrate` | 저장된 Feature 계획과 그 승인 기록 |

## MCP Elicitation 흐름

AWR의 MCP 서버는 stdio로 한 클라이언트를 동기 처리한다. 승인이 필요한 도구가 호출되면 서버가 `tools/call` 응답을 보내기 전에 클라이언트에게 `elicitation/create` 요청을 보내고 그 응답을 기다린다.

```mermaid
sequenceDiagram
    participant D as Developer
    participant C as Claude Code
    participant S as MCP Server
    participant L as Audit Log

    C->>S: tools/call (awr_commit 등)
    S->>S: 인자 검증, 대상 상태 확인, 양식 본문 작성
    S->>L: request 줄 추가 (request_id, message_hash)
    Note over S,L: 저장에 실패하면 양식을 보내지 않고 중단
    S->>C: elicitation/create (message, requestedSchema)
    C->>D: 확인 양식 표시
    D->>C: 체크 후 제출, 또는 거절·취소
    C->>S: 응답 (action, content)
    S->>S: 응답 판정
    S->>L: response 줄 추가 (approved, reason)
    Note over S,L: 저장에 실패하면 승인됐더라도 실행하지 않음
    alt approved
        S->>S: 대상 상태 재확인 후 작업 실행
        S->>C: tools/call 결과
    else 그 밖의 모든 경우
        S->>C: tools/call 결과 (isError: true)
    end
```

### 양식을 쓸 수 있는 조건

`initialize`에서 다음이 모두 성립해야 양식을 보낸다.

- 협상된 프로토콜 버전이 `2025-11-25` 또는 `2025-06-18`이다. 클라이언트가 서버가 모르는 버전을 요청하면 서버는 `2025-11-25`로 응답한다.
- 클라이언트 capabilities의 `elicitation`이 객체이고, 비어 있거나 `form` 객체를 포함한다.

조건이 맞지 않으면(`2025-03-26` 이하, `elicitation` 없음, `{"url": {}}`만 있는 경우 등) `ask`는 요청을 보내지 않고 "이 클라이언트에서 확인 양식을 사용할 수 없어 실행을 보류했습니다."로 끝난다. 이 경우 감사 기록에도 줄이 생기지 않는다.

### 요청

```json
{
  "jsonrpc": "2.0",
  "id": "awr-<24자리 16진수>",
  "method": "elicitation/create",
  "params": {
    "mode": "form",
    "message": "<양식 본문>",
    "requestedSchema": {
      "type": "object",
      "properties": {
        "confirm": {"type": "boolean", "title": "AWR · 이 작업을 승인합니다"}
      },
      "required": ["confirm"]
    }
  }
}
```

`mode: "form"`은 `2025-11-25`에서만 넣는다. `2025-06-18`에서는 생략한다. `confirm`에는 기본값을 두지 않는다. 요청의 `id`가 곧 요청 ID이며 `secrets.token_hex(12)`로 요청마다 새로 만든다.

### 승인으로 인정되는 응답

다음을 모두 만족하는 응답 하나만 승인이다.

1. JSON-RPC `id`가 방금 보낸 요청 ID와 같다.
2. `error`가 없고 `result`가 객체다.
3. `result.action`이 `"accept"`다.
4. `result.content`가 객체이고 키가 정확히 `confirm` 하나다.
5. `content.confirm`이 JSON `true`다(`is True` 비교. 문자열 `"true"`나 숫자 `1`은 해당하지 않는다).

그 밖의 모든 경우는 승인이 아니며 도구 호출은 `isError: true`와 "승인되지 않아 이번 요청을 중단했습니다."로 끝난다. 서버는 승인이 아닌 응답에 감사 기록용 사유를 붙인다.

| 상황 | `reason` |
|---|---|
| `action: "decline"` | `declined` |
| `action: "cancel"` | `cancelled` |
| `action: "accept"`이고 `content`가 `{"confirm": false}` | `not_confirmed` |
| `accept`인데 `content`가 없거나, 키가 더 있거나, `confirm`이 불리언이 아님. 알 수 없는 `action`. `result`가 객체가 아님 | `invalid_response` |
| 응답에 `error`가 있음 | `client_error` |
| 대기 중 `notifications/cancelled`가 도구 호출 ID 또는 요청 ID를 가리킴 | `request_cancelled` |
| 응답 없이 입력 스트림이 끝남. 다른 ID의 응답만 오고 끝난 경우 포함 | `connection_closed` |

대기 중에 도착한 다른 요청은 `-32001 Waiting for a user decision`으로 거절하고, `ping`에는 응답한다. ID가 다른 응답은 무시한다. 따라서 이전 양식의 승인 응답을 다음 양식에 다시 보내도 승인되지 않는다(`tests/test_approval.py`의 `test_consecutive_requests_are_independent`).

### 승인 뒤의 재확인

양식이 떠 있는 동안 저장소가 바뀔 수 있으므로, 승인 뒤 각 작업은 양식을 만들 때 본 상태를 다시 확인하고 달라졌으면 실행하지 않는다. 예를 들어 로컬 커밋은 승인 전후의 브랜치·HEAD·파일 해시 스냅샷을 비교하고, Feature 계획은 계획·기준 파일·저장소 상태를 다시 계산해 비교하며, 최종 채택과 독립 평가는 HEAD와 CI 조회 결과를 다시 대조한다.

## 승인 양식의 구조

양식 본문은 `approval.form`이 만든다. 클라이언트 화면이 앞부분만 보여 주더라도 처음 세 줄로 무엇을, 어디에, 어떤 영향으로 실행하는지 알 수 있게 구성한다.

```text
[AWR 승인] 후보 커밋 · SLUG-01
src/slug.py · 변경 파일 1개
로컬 커밋 생성 · 원격 푸시 없음

── 상세 ──
요청 ID    awr-<24자리 16진수>
작업 ID    SLUG-01
파일 변경  없음
외부 전송  없음
채택 기록  없음

<작업별 상세 본문>
```

- 첫 줄은 `[AWR 승인] 작업 종류 · 대상`이다. 대상은 Task ID, Feature ID, 배정 ID 또는 프로젝트 폴더 이름이다.
- 둘째 줄은 구체적인 실행 대상, 셋째 줄은 영향이다. 외부 AI로 자료를 보내는 승인(기준 검토, 독립 평가)은 셋째 줄이 `Codex 외부 전송`으로 시작한다.
- 처음 세 줄은 각각 한 줄로 합쳐지고(줄바꿈과 연속 공백 제거) 표시 폭 78칸으로 제한된다. 한글 등 전각 문자는 2칸으로 센다. 넘치면 잘라 내고 끝에 ` …(이하 상세)`를 붙인다. 잘린 내용의 전체는 상세에 남는다.
- 넷째 줄은 비어 있고 다섯째 줄이 `── 상세 ──`다.
- 상세의 첫 행이 `요청 ID`다. 이어서 작업별 식별 행이 오고, 마지막 세 행은 항상 `파일 변경`, `외부 전송`, `채택 기록`이다.
- 그 뒤에 빈 줄을 두고 작업별 상세 본문이 온다. 외부 전송 승인에서는 전송할 자료 전문이 여기에 들어간다.
- 체크 항목의 이름은 `AWR · 이 작업을 승인합니다`다.

요청 ID는 본문에서 문자열을 찾아 바꾸는 방식으로 넣지 않는다. `approval.form`이 `요청 ID` 행의 끝 위치를 `request_id_at`으로 알려 주고 전송 계층이 그 위치에 삽입한다. 프로젝트나 검사 이름에 자리표시자처럼 보이는 문자열이 있어도 그대로 표시된다(`test_request_id_goes_only_to_its_own_line_over_real_stdio`). `approval.form`을 거치지 않은 일반 문자열에는 끝에 `요청 ID  <id>` 줄을 덧붙인다.

이 머리말이 없는 창은 AWR 승인 양식이 아니다. Claude Code의 일반 도구 권한 창일 수도 있고, 선택 질문 같은 다른 창일 수도 있다. 처음 세 줄은 작업 종류와 대상, 실행 대상, 영향이며 요청 ID는 여기에 없다. 요청 ID 전체는 상세의 첫 행에 있으므로 상세가 접힌 화면에서는 보이지 않을 수 있다.

## 사용자 승인과 자동 실행의 분리

감사 기록은 두 파일로 나뉜다. 둘 다 대상 저장소의 Git 관리 폴더 아래 `awr-claude/audit/`에 있다(일반 저장소라면 `.git/awr-claude/audit/`). 병렬 작업 폴더에서 일어난 요청도 서버를 시작할 때 지정한 저장소의 파일에 모인다.

| 파일 | 내용 | 쓰는 곳 |
|---|---|---|
| `approvals.jsonl` | 양식 요청과 그 응답 | `mcp_wire.ask` → `approval.record` |
| `automation.jsonl` | 승인된 Feature 계획 아래에서 양식 없이 실행된 일 | `approval.automate` |

Feature 방식에서는 계획 승인 한 번이 이후의 기준 커밋, Task별 자동 로컬 커밋, 묶음 통합을 포함한다. 이 자동 실행에는 응답한 사람이 없으므로 `approvals.jsonl`에 쓰지 않는다. `automation.jsonl`의 줄은 승인이 아니라 "어떤 승인된 계획 아래에서 무엇이 실행됐는가"의 기록이다.

`automation.jsonl`의 이벤트는 네 가지다.

| `event` | 시점 | 주요 필드 |
|---|---|---|
| `auto_commit` | 자동 커밋이 만들어지고 저장된 제목이 승인한 커밋 규칙에 맞음 | `feature`, `key`, `task`, `kind`, `plan_id`, `plan_revision`, `plan_approval`, `previous_head`, `sha`, `files`, `message`, `message_hash`, `requested_message`, `message_changed`, `rule_ok`, `recovered`, `converted` |
| `auto_commit_rejected` | 커밋은 만들어졌으나 저장된 제목이 규칙과 다름 | 위와 같음 (`rule_ok: false`) |
| `integrate` | 묶음 통합 검사 한 번이 끝남 | `feature`, `batch`, `attempt`, `status`, `candidates`, `tree`, `tip`, `exit_code`, `tests` |
| `lane` | Feature 묶음의 작업자가 `awr_lane_*` 도구를 호출함 | `feature`, `batch`, `task`, `op` |

모든 줄에 `at`(UTC 시각)과 `pid`가 붙는다. `plan_approval`은 그 계획을 승인한 요청 ID이므로 두 파일을 이 값으로 이을 수 있다. 커밋 메시지(`message`, `requested_message`)는 본문이 저장된다. 다만 `message`는 민감값 필터에 걸리면 `null`로, 2,000자를 넘으면 잘려서 저장된다.

Feature의 자동 단계(기준 커밋, 묶음 배정, 자동 커밋, 통합)는 매번 `Feature.authorize`를 거친다. 이 함수는 현재 단계, 프로젝트 설정이 계획에 저장된 것과 같은지, 상태 기록의 `plan_hash`가 저장된 계획과 같은지를 확인하고, 계획에 승인 요청 ID가 있으면 `approvals.jsonl`에 그 ID의 `request` 줄(도구 이름 일치)과 `approved: true`인 `response` 줄이 모두 있는지 확인한다. 없으면 "이 계획의 승인 기록을 감사 로그에서 확인할 수 없습니다."로 멈춘다.

## 감사 로그의 형식

`approvals.jsonl`은 한 줄이 JSON 객체 하나다. 양식을 보내기 직전에 `request` 줄을, 응답을 판정한 직후이자 작업 실행 직전에 `response` 줄을 같은 `request_id`로 덧붙인다. 아래 값은 형식 예시다.

```json
{"event": "request", "request_id": "awr-0123456789abcdef01234567", "requested_at": "2026-12-28T05:10:11.123+00:00", "tool": "awr_commit", "operation": "commit_candidate", "task_id": "SLUG-01", "batch_id": null, "target": {"kind": "candidate", "files": ["src/slug.py"]}, "workdir": "<target-repo>", "message_hash": "<SHA-256 16진수 64자리>", "pid": 4242}
{"event": "response", "request_id": "awr-0123456789abcdef01234567", "responded_at": "2026-12-28T05:10:15.730+00:00", "duration_ms": 4607, "action": "accept", "confirmed": true, "approved": true, "reason": null, "pid": 4242}
```

`request` 줄의 필드는 다음과 같다.

| 필드 | 값 |
|---|---|
| `request_id` | `elicitation/create` 요청의 JSON-RPC ID. 양식의 `요청 ID` 행에 표시되는 값과 같다 |
| `requested_at` | UTC ISO 8601, 밀리초 |
| `tool` | 호출된 도구 이름 |
| `operation` | 도구 이름에서 `awr_`를 뗀 값. `awr_commit`은 `commit_baseline` 또는 `commit_candidate` |
| `task_id` | 인자의 `task`. 없으면 `null` |
| `batch_id` | 그 시점에 진행 중인 배정(또는 Feature 묶음)의 ID. 없으면 `null` |
| `target` | 인자 가운데 `tasks`, `kind`, `pr`, `ac`, `files`, `repo`만 |
| `workdir` | 요청 시점의 서버 작업 디렉터리(절대 경로) |
| `message_hash` | 요청 ID가 삽입된, 실제로 보낸 양식 본문 전체의 UTF-8 SHA-256 |
| `pid` | 서버 프로세스 ID |

`response` 줄에는 `responded_at`, `duration_ms`(요청 전송부터 판정까지), 응답의 `action`, `confirmed`, 서버의 판정 `approved`, 승인이 아닐 때의 `reason`, `pid`가 있다.

### 저장하지 않는 것

양식 본문, 소스 코드, diff, 기준 문서 내용, 수정 허가의 근거·가설 문장, `awr_lane_write`의 본문, 병렬 작업 키(lease), 비밀값은 `approvals.jsonl`에 저장하지 않는다. 본문은 `message_hash`로만 남는다. 저장되는 것은 식별자(Task ID, 배정 ID, PR 번호, 기준 ID), 저장소 이름, 파일 이름 목록, 작업 디렉터리 경로다. `tests/test_approval.py`의 `test_only_identifiers_are_stored`가 두 줄의 필드 집합과 본문·비밀값·작업 키가 파일에 없음을 확인한다.

본문을 저장하지 않으므로 나중에 "그때 양식에 무엇이 적혀 있었는가"를 이 파일만으로 복원할 수는 없다. 같은 본문을 다시 만들 수 있을 때 해시를 대조하는 용도다.

### 읽는 법

- `response` 줄이 없는 `request`에서 확인되는 것은 응답 기록이 없다는 사실뿐이다(응답 기록 미확인). 양식이 아직 대기 중일 수도, 응답을 기다리던 중 프로세스가 끝났을 수도, 응답 줄의 저장이 실패했거나 줄이 누락됐을 수도 있다. 어느 경우에도 승인으로 보지 않는다. 대기 중 프로세스가 끝난 경우는 시험이 있다(`test_killed_process_leaves_a_request_without_an_outcome`). Feature 조회는 이런 요청을 거절이 아니라 응답 미확인(`unanswered`, `RESPONSE_MISSING`)으로 구분한다.
- 이 파일만으로는 양식이 화면에 표시됐는지, 사람이 몇 번 눌렀는지를 확정할 수 없다. 화면에서 본 것과 서버의 요청·응답 기록은 따로 확인한다.
- `approved: true`는 서버가 응답을 승인으로 판정했다는 뜻이다. 승인된 작업이 성공했다는 뜻이 아니다. 작업의 결과는 상태 기록과 Git 이력으로 확인한다.
- 파일은 덧붙이기 전용으로 열고 줄마다 `fsync`한다. 이전 실행이 줄 중간에서 끊겼다면 새 줄 앞에 줄바꿈을 넣어 끊긴 줄을 따로 둔다. 읽을 때 JSON으로 해석되지 않는 줄은 건너뛴다.
- 조회용 MCP 도구는 없다. 파일을 직접 읽는다. Feature의 승인 횟수 집계는 `awr_feature_status` 등 Feature 조회 도구의 결과에 포함된다.

## 감사 기록 저장에 실패했을 때

기록할 수 없으면 실행하지 않는다.

- `request` 줄은 `elicitation/create`를 보내기 전에 쓴다. `approval.record`가 실패하면 `ValueError`("승인 감사 기록을 저장하지 못해 이번 요청을 중단했습니다…")가 `ask` 밖으로 전파되고 양식은 전송되지 않는다.
- `response` 줄은 `ask`가 `True`를 돌려주기 전에 쓴다. 여기서 실패하면 클라이언트가 승인 응답을 보냈더라도 예외가 전파되어 호출한 작업 코드의 다음 줄이 실행되지 않는다. 이때 로그에는 응답 없는 `request` 줄만 남는다.
- `automation.jsonl` 저장 실패도 `ValueError`로 요청을 멈춘다. 다만 자동 커밋의 기록은 커밋을 만든 뒤에 쓰므로, 이 시점의 실패는 커밋을 되돌리지 않는다. 그 Task는 커밋 완료로 기록되지 않으며, 같은 요청을 다시 보내면 커밋 전에 저장해 둔 근거 파일과 실제 HEAD를 대조해 같은 커밋을 이어서 기록한다. 자세한 복구 절차는 [state-management.md](state-management.md)에 있다.

`tests/test_approval.py`의 `test_no_work_when_the_record_cannot_be_stored`가 세 경우(요청 기록 실패, 응답 기록 실패, 기록 폴더를 만들 수 없음)에서 양식 미전송 또는 작업 미실행을 확인한다.

## 신뢰 경계와 한계

- **기록은 사람의 직접 승인을 증명하지 않는다.** 서버가 볼 수 있는 것은 MCP 클라이언트가 보낸 응답뿐이다. `approvals.jsonl`은 그 응답과 서버의 판정을 적은 것이며, 사람이 화면을 보고 직접 답했는지는 알 수 없다.
- **자동 응답 Hook이 있으면 보장할 수 없다.** 클라이언트 쪽에서 확인 양식에 자동으로 응답하는 Hook이나 설정이 있으면 그 응답도 사람의 응답과 같은 모양으로 도착하고 같은 모양으로 기록된다. 서버는 둘을 구분하지 못한다.
- **평문 파일이며 서명이나 변조 방지가 없다.** 두 감사 파일과 상태 기록은 Git 관리 폴더 안의 일반 파일이다. 같은 사용자 권한으로 실행되는 프로세스(Agent의 셸 도구 포함)가 줄을 추가·수정·삭제하는 것을 막지 못한다. `Feature.authorize`의 승인 기록 확인도 이 파일을 읽을 뿐이므로 같은 한계를 갖는다.
- **승인 ID가 없는 계획은 감사 로그와 대조하지 않는다.** `Feature.authorize`는 계획 기록의 `approval`이 비어 있으면 로그 확인을 건너뛴다. 실제 MCP 서버를 거치면 요청 ID가 항상 기록되지만, 계획 파일 자체가 평문이므로 이 대조는 실수 방지 장치이지 위조 방지 장치가 아니다.
- **화면 표시는 클라이언트에 달려 있다.** 서버는 본문을 보낼 뿐, 클라이언트가 몇 줄을 보여 주는지, 상세를 펼칠 수 있는지 통제하지 못한다. 외부 전송 승인의 상세(전송 자료 전문)를 화면에서 확인할 수 없으면 승인 전에 기준 문서와 `git diff`를 직접 확인하거나 거절해야 한다.
- **CLI 직접 실행 경로는 설정 변경 말고는 감사 로그를 남기지 않는다.** 설정 변경(`awr.py settings`)만 요청과 응답을 `channel: terminal`로 남긴다([ADR-015](../adr/ADR-015-approved-settings-change.md)). 나머지는 다음과 같다. `awr.py`를 터미널에서 직접 실행하면 양식 대신 확인 문구를 입력받는다. 이 경로는 대화형 터미널이 아니거나 `CLAUDECODE`, `CODEX_THREAD_ID`, `CI` 환경 변수가 있으면 거절하며, `approvals.jsonl`에는 아무것도 쓰지 않는다.

이 문서의 동작은 모의 MCP 클라이언트와 임시 Git 저장소를 쓰는 오프라인 시험으로 확인한 것이다. 실제 Claude Code 화면에서 후보 커밋이 만들어졌는데 개발자가 승인창을 보지 못했다고 보고한 사례가 있고, 그 원인은 확정되지 않았다. 그 뒤 같은 종류의 요청에서 승인창 두 개가 각각 표시됐다는 개발자 제공 관찰이 한 번 있었다([검증 현황](../testing/verification-status.md) 3.5절). 이 관찰은 앞선 사례의 원인을 밝히지 않으며 당시의 실패 판정은 그대로다. 감사 기록은 이 조사에서 드러난 "승인 요청과 응답이 어디에도 남지 않는다"는 결함을 보완하려고 추가됐다. 조사 내용과 현재 판정은 [approval-investigation.md](../engineering/approval-investigation.md)에 있다.
