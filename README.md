# AWR

**AI 에이전트 기반 소프트웨어 개발 워크플로 오케스트레이션 플랫폼**

AWR은 Claude Code 플러그인이다. 개발자가 한 대화에서 자연어로 기능을 요청하면, 중앙 Manager Agent가 기능을 Task로 나누고 구현 Agent에게 맡긴다. 계획 승인, 격리된 구현, 로컬 검사, 커밋, 통합 검증, 독립 평가, 최종 승인으로 이어지는 절차와 그 기록은 Python으로 작성한 MCP 서버가 관리한다.

## 해결하려는 문제

AI 코딩 에이전트에게 기능 구현을 맡기면 다음 문제가 반복된다.

- 구현한 에이전트가 자신의 결과를 스스로 통과시킨다.
- 여러 작업을 동시에 맡기면 같은 파일과 공유 자원에서 충돌한다.
- 어떤 기준으로, 어떤 커밋을, 누가 승인했는지 나중에 확인하기 어렵다.
- 중간에 대화가 끊기면 어디까지 진행됐는지 대화 내용에 의존한다.

AWR은 판단이 필요한 일(요구사항 분석, 설계, 구현)은 에이전트에게 맡기고, 판정과 기록(상태 전이, 범위 검사, 승인, 커밋 조건, 통합 검증)은 결정론적인 코드가 맡도록 역할을 나눈다.

| 구성 요소 | 역할 |
|---|---|
| Claude Code | 대화, Manager Agent와 하위 Agent의 실행, 승인 양식 표시 |
| AWR MCP 서버 (Python) | 작업 상태, 의존성·범위 계산, 승인 요청, 검사 실행, 커밋, 통합 검증, 감사 기록 |
| Codex CLI | 구현에 참여하지 않은 별도 세션에서 후보 변경을 평가 |
| 개발자 | 계획과 결과의 승인, 원격 푸시, PR 생성, 병합 |

사용 환경은 Git 저장소로 관리되는 프로젝트와 로그인된 Claude Code다. 특정 언어나 프레임워크를 전제로 하지 않는다. 프로젝트의 빌드·검사 명령은 저장소별로 등록한다.

## 주요 기능

- **자연어 기반 개발 요청.** 일상 요청은 한국어 문장으로 한다. 별도 명령 문법이 없다.
- **기능 단위 작업 분해.** 기능 하나를 Task 1~12건으로 나누고 Task마다 인수 기준과 변경 범위를 문서로 만든다.
- **의존성과 공유 자원 기반 스케줄링.** Task가 선언한 선행 관계, 편집·참조·보호 경로, 공유 자원을 대조해 함께 실행할 수 있는 묶음을 계산한다. 동시 구현 상한은 1~3건이다.
- **Git worktree 기반 격리.** 동시에 구현하는 Task는 각자 별도 브랜치와 작업 폴더를 쓴다.
- **Task별 자동 로컬 커밋.** 계획을 승인하면 검사를 통과한 Task를 승인한 커밋 규칙에 따라 커밋한다.
- **통합 검증.** 묶음의 후보를 임시 저장소에서 합쳐 충돌을 확인하고 전체 검사를 실행한다. 통과한 결과만 기능 브랜치에 반영한다.
- **승인과 감사 기록.** 플러그인 대화 경로의 승인은 MCP Elicitation 요청으로만 받는다. 서버는 클라이언트가 돌려준 응답을 검증하고, 요청과 응답, 정책에 따른 자동 실행을 분리해 기록한다.
- **Codex 독립 평가.** 원격 프로젝트에서 서버가 후보의 필수 CI를 먼저 조회한다. CI가 성공한 후보만 평가 자료 전송 승인을 요청하고, 승인되면 CI를 다시 확인한 뒤 평가한다.
- **개발 과정과 완료 이력 조회.** 커밋별 변경, 검사 근거, 승인 횟수를 읽기 전용으로 다시 본다. 종료된 기능도 새 대화에서 조회한다.

## 아키텍처

```mermaid
flowchart TB
    Dev["Developer"]

    subgraph CC["Claude Code (대화 세션)"]
        Manager["Manager Agent<br/>계획·조율·설명"]
        Criteria["Criteria Agent<br/>기준 문서·공개 시험 작성"]
        Worker["Worker Agent<br/>단독 구현·수정"]
        PWorker["Parallel Worker Agent<br/>격리 사본에서 구현"]
    end

    subgraph MCP["AWR MCP Server (Python, 로컬 stdio)"]
        Control["제어·검증<br/>상태 전이, 범위 검사, 스케줄링"]
        Approval["승인 요청<br/>MCP Elicitation"]
        Test["Local Test<br/>등록된 검사 명령 실행"]
    end

    subgraph Repo["대상 Git 저장소"]
        State["Workflow State · 감사 기록<br/>Git 관리 디렉터리 아래 awr-claude/"]
        Worktree["Git Worktree<br/>Task별 브랜치와 작업 폴더"]
    end

    subgraph Ext["외부"]
        CI["GitHub Actions 또는 외부 CI<br/>필수 검사 결과"]
        Codex["Codex Independent Reviewer<br/>별도 세션"]
    end

    Dev -- "자연어 요청" --> Manager
    Approval -- "Elicitation 요청<br/>(Claude Code가 양식 표시)" --> Dev
    Dev -- "응답<br/>(Claude Code가 서버에 전달)" --> Approval
    Manager -- "위임" --> Criteria
    Manager -- "위임" --> Worker
    Manager -- "위임" --> PWorker
    Manager -- "MCP 도구 호출" --> Control
    PWorker -- "파일 읽기·쓰기 요청" --> Control
    Control --> Approval
    Control --> Test
    Control -- "읽기·쓰기" --> State
    Control -- "브랜치·커밋·통합" --> Worktree
    Worker -- "파일 편집" --> Worktree
    Test -- "검사 실행" --> Worktree
    Control -- "조회 전용 (전송 승인 전에 실행)" --> CI
    Control -- "전송 승인 뒤 평가 자료 전송" --> Codex
```

- **실행 주체**: Agent는 Claude Code 안에서 실행된다. MCP 서버는 대화 세션에 종속된 로컬 프로세스이며 별도 서버, DB, 큐가 없다.
- **상태 관리 주체**: 작업 상태와 감사 기록은 MCP 서버만 쓴다. 대상 저장소의 Git 관리 디렉터리 아래에 파일로 저장하므로 작업 트리와 커밋에 섞이지 않는다.
- **승인 주체**: 승인은 개발자가 Claude Code 화면의 양식에 응답하도록 설계돼 있다. 서버는 MCP Elicitation 요청을 보내고, 클라이언트(Claude Code)가 돌려준 응답의 형식과 값을 검증해 판정하고 기록한다. Agent가 도구 인자로 승인을 전달할 수 없다. 서버가 확인하는 것은 클라이언트의 응답까지다. 양식이 화면에 표시됐는지, 사람이 직접 응답했는지는 서버가 확인할 수 없고 감사 기록도 이를 증명하지 않는다.
- **외부 접근 경계**: 외부 접근은 두 종류이고 승인 여부가 다르다.
  - CI 결과 조회(`gh`를 통한 GitHub API 또는 등록한 외부 CI 어댑터)는 조회 전용이며 별도 승인 양식 없이 실행된다. 독립 평가와 채택 도구를 호출하면 서버가 후보 SHA와 PR을 대조하는 과정에서 조회한다. 저장소 내용을 보내지 않는다.
  - Codex 평가 자료(기준 문서, diff, 검사·CI 결과) 전송은 매번 승인 양식을 거친다.

  원격 Feature의 독립 평가는 후보 SHA와 PR 확인, 필수 CI 조회, 평가 자료 전송 승인, CI 상태와 후보 SHA 재확인, Codex 평가 실행 순서로 진행된다. 원격 푸시, PR 생성, 원래 브랜치나 원격 브랜치로의 병합은 AWR이 하지 않는다.

구성 요소별 설명은 [docs/architecture/overview.md](docs/architecture/overview.md)에 있다.

## 빠른 시작

### 사전 요구사항

- Git (통합 검증에 `git merge-tree --write-tree`가 필요하다. 개발과 시험은 Git 2.48.1에서 했다.)
- Python 3.8 이상. `python` 명령이 Python 3을 가리켜야 한다. 추가 패키지는 필요 없다.
- 로그인된 Claude Code
- 선택: GitHub 연동에는 로그인된 `gh`, 독립 평가에는 ChatGPT 로그인이 확인되는 Codex CLI

### 실행

1. 이 저장소를 대상 프로젝트 **바깥**의 폴더에 둔다.
2. Windows에서는 이 저장소의 `cli` 폴더를 사용자 PATH에 한 번 넣는다. 그 뒤로는 개발할 Git 저장소의 폴더에서 `awr`를 실행한다. 커밋이 하나 이상 있어야 한다. 하위 폴더에서 실행해도 Git 루트에서 시작한다.

   ```
   awr            현재 폴더의 저장소에서 Manager 세션을 연다
   awr doctor     세션을 열지 않고 환경을 점검해 보여 준다
   ```

3. PATH를 바꾸지 않으려면 `AWR.cmd`를 실행하고 폴더 선택 창에서 대상을 고른다.
4. 다른 환경에서는 대상 저장소 경로를 넘겨 실행한다.

   ```
   python -B <plugin-root>/launch.py <target-repo>
   ```

`launch.py`는 대상 저장소에서 `claude --plugin-dir <plugin-root> --agent awr:manager`를 실행한다. 사용자 설정이나 대상 저장소의 설정 파일을 바꾸지 않고, 플러그인을 대상 저장소에 복사하지 않는다. PATH도 AWR이 바꾸지 않는다. 제거는 PATH에서 그 한 줄을 빼고 폴더를 지우는 것이다. Windows 이외의 환경에서는 시험하지 않았다. 자세한 절차는 [시작하기](docs/guides/getting-started.md)에 있다.

### 최초 설정

첫 대화에서 저장소의 검사 명령과 CI 사용 여부를 등록한다.

> 이 저장소의 빌드 방식이랑 테스트 방법을 확인하고 AWR로 개발할 준비를 해줘. 확실하지 않은 설정만 물어봐.

Manager가 저장소에서 단서를 찾고, 확인되지 않은 값만 묻는다. 등록 내용은 승인 양식으로 확인한다. 원격 CI 없이 쓰려면 로컬 전용으로 설정한다.

### 기능 요청

> 장바구니 합계 기능을 만들어줘. Task로 나눠서 계획을 보여주고, 내가 승인하면 Task별 커밋까지 알아서 진행해. 끝나면 전체 변경을 한 번에 검토할게. 푸시는 하지 마.

### 검토와 최종 승인

모든 Task의 구현과 통합이 끝나면 Manager가 검토 자료를 보여 주고 멈춘다. 더 보고 싶은 부분을 물어본 뒤 승인을 요청한다.

> 세 번째 커밋에서 뭐가 바뀌었어? 실제 코드랑 관련 테스트도 보여줘.

> 최종 승인해 줘.

자세한 절차는 [시작하기](docs/guides/getting-started.md)와 [사용 방법](docs/guides/usage.md)에 있다.

## 개발 워크플로

기능 하나를 맡기는 Feature 방식의 흐름이다.

1. **기능 요청.** 개발자가 자연어로 요청한다.
2. **Task 분해와 기준 작성.** Manager Agent가 요청을 Task로 나누고, Criteria Agent가 Task마다 인수 기준과 변경 범위를 담은 기준 문서, 필요한 공개 테스트를 작성한다.
3. **실행 계획 계산.** MCP 서버가 기준 문서에 선언된 의존성과 범위로 실행 묶음과 대기 사유를 계산한다.
4. **계획 승인.** 개발자가 실행 순서, 검사 명령, 커밋 규칙, 자동 실행 범위를 확인하고 한 번 승인한다.
5. **격리된 구현과 검사.** 묶음마다 최대 3건을 별도 worktree에서 구현하고 등록된 검사를 실행한다.
6. **Task별 자동 커밋.** 검사한 파일 지문, 선언 범위, 직전 HEAD가 모두 맞을 때만 로컬 커밋을 만든다.
7. **통합 검증.** 묶음의 후보를 임시 저장소에서 합쳐 전체 검사를 실행하고, 통과한 결과만 기능 브랜치에 반영한다.
8. **전체 변경과 커밋별 검토.** 기준과 후보 사이의 순변경, 커밋별 변경, 인수 기준과 검사 근거, 승인 기록을 보여 준다.
9. **독립 평가 (원격 프로젝트).** 개발자가 PR을 만든 뒤 요청한다. 서버가 필수 CI를 조회하고, 성공한 후보에 한해 평가 자료 전송 승인을 받은 다음 CI를 다시 확인하고 Codex 평가를 실행한다.
10. **최종 승인.** Manager가 검토 자료의 식별자(Feature ID, `review_id`, 기준과 후보 커밋)를 넘기면 서버가 현재 대상과 대조하고, 다르면 승인 양식을 열지 않는다. 네 값은 도구의 선택 인자이며 전달은 Manager 지침에 따른다. 승인을 기다리는 동안 대상이 바뀌었는지는 인자와 관계없이 서버가 다시 확인한 뒤 승인을 기록한다.

로컬 전용 저장소의 정상 경로에서 개발자가 응답하는 승인은 계획 승인 1회와 최종 승인 1회다. 저장소 최초 등록의 승인은 여기에 넣지 않았다. 원격 프로젝트는 독립 평가를 요청할 때마다 평가 자료 전송 승인이 더해진다. 다음 경우에는 각각 별도의 승인 양식이 뜬다.

- 평가 자료의 외부 전송 (독립 평가, 기준 초안 사전 검토)
- 재현된 결함의 수정 허가
- 종료된 작업자의 재배정
- 계획 변경 (Task 추가), 승인한 기준 문서가 바뀐 경우의 재승인
- 기능 중단

Feature 방식 외에 단계마다 확인하는 단독 작업과 두 기능 병렬 배정도 지원한다. 세 방식의 차이는 [워크플로](docs/architecture/workflow.md)에, 승인 구조는 [승인](docs/architecture/approval.md)에 있다.

## 로컬 모드와 원격 모드

저장소를 등록할 때 CI 사용 여부를 정한다. 등록 도구는 이미 등록된 작업 사본의 설정을 덮어쓰지 않으므로, 같은 작업 사본에서 다시 등록해 바꿀 수 없다. 등록한 값(저장소, 필수 CI, 검사 명령, Feature 동시 구현 상한)은 설정 변경(`awr_settings`, 터미널은 `awr.py settings`)을 승인받아 바꾼다([ADR-015](docs/adr/ADR-015-approved-settings-change.md)).

| | 로컬 전용 | 원격 (GitHub Actions 또는 등록한 외부 CI) |
|---|---|---|
| 필요한 것 | Git, 로컬 검사 명령 | 추가로 PR(기본은 GitHub PR, 외부 CI 어댑터를 등록했으면 그 공급자의 PR/MR), 필수 CI 검사 이름 |
| 구현, 검사, 자동 커밋, 통합 검증 | 지원 | 지원 |
| 필수 CI 확인 | 없음 | 후보 SHA의 필수 검사가 모두 성공했는지 조회 |
| 독립 평가 | 제공하지 않음 | CI 조회(성공 확인) → 전송 승인 → CI 재확인 → Codex 평가 |
| Feature 최종 승인의 결과 | `LOCAL_REVIEWED` | `ACCEPTED` |
| 결과의 의미 | 개발자가 로컬에서 검토를 마쳤다는 기록 | 독립 평가 PASS와 최신 필수 CI를 확인한 공식 채택 기록 |
| 원격 푸시, PR 생성, 원래 브랜치·원격 브랜치로의 병합 | 하지 않음 | 하지 않음 (개발자가 직접 한다) |

Feature 방식의 통합 검증은 묶음의 Task 후보를 합친 결과로 Feature 브랜치(`awr/feature/<ID>`)를 옮긴다. 후보가 둘 이상인 묶음에서는 병합 커밋이 생긴다. 이 내부 통합은 로컬 저장소 안에서만 일어나며 위 표의 병합과 다르다.

`LOCAL_REVIEWED`는 공식 채택이 아니다. `ACCEPTED`도 채택했다는 기록일 뿐 실제 병합이나 배포를 뜻하지 않는다. 중단한 기능은 `CLOSED`로 남는다.

## 검증 현황과 한계

구현된 것과 확인된 범위를 구분한다. 항목별 현황은 [검증 현황](docs/testing/verification-status.md)에 있다.

| 항목 | 현황 |
|---|---|
| 오프라인 회귀 테스트 | 임시 Git 저장소와 실제 MCP stdio 통신으로 실행한다. 실행 방법은 [테스트 전략](docs/testing/strategy.md)에 있다. |
| 승인, CI, 독립 평가 | 자동 테스트에서는 모의 응답을 쓴다. |
| 실제 Claude Code 스모크 테스트 | 일부 항목만 수행됐고, 그 결과의 대부분은 개발자가 수행하고 전달한 관찰이다. 수행하지 않은 항목과 실패한 항목(원인 미확정 포함)이 있다. 절차는 [스모크 테스트](docs/testing/smoke-tests.md)에 있다. |
| 실제 Codex 평가 | 평가 모듈 단독 실험 결과가 개발자 제공 자료로 있다. 표본이 두 건이어서 정확도를 일반화할 수 없다. |
| GitHub PR, 필수 CI, 독립 평가, 채택으로 이어지는 전체 경로 | 미검증 |
| 병렬 실행에 따른 생산성 | 측정하지 않았다 |
| 독립 평가의 신뢰도 | 측정하지 않았다 |

알려진 한계는 다음과 같다.

- 의존성과 충돌은 Task가 선언한 내용으로만 판단한다. 선언되지 않은 의존성과 테스트가 다루지 않는 의미상 충돌은 찾지 못한다.
- 승인 감사 기록은 MCP 클라이언트가 보낸 응답과 서버의 판정이다. 사람이 화면을 보고 직접 응답했다는 증명이 아니다. 평문 파일이며 서명이나 변조 방지가 없다.
- Agent의 역할 분리 가운데 일부는 지침에 의존한다. Manager Agent에는 파일 편집 도구가 있다.
- 등록한 검사 명령과 Git Hook은 사용자 권한으로 실행된다. 신뢰하는 저장소에서만 사용한다.
- 중단된 검사, 평가, 통합은 자동으로 재실행하지 않는다. 일부 상황은 개발자가 직접 복구해야 한다.
- Windows 11에서 개발하고 시험했다.

## 문서

| 문서 | 내용 |
|---|---|
| [docs/guides/getting-started.md](docs/guides/getting-started.md) | 설치, 실행, 최초 설정, 첫 기능 |
| [docs/guides/usage.md](docs/guides/usage.md) | 요청 예시, 조회, 검토, 중단과 재개 |
| [docs/guides/configuration.md](docs/guides/configuration.md) | 저장소 설정, 검사 명령, 범위 선언 |
| [docs/guides/troubleshooting.md](docs/guides/troubleshooting.md) | 상태별 대응, 자주 만나는 거절 사유 |
| [docs/guides/ci-provider.md](docs/guides/ci-provider.md) | GitHub Actions 이외의 CI 연결 |
| [docs/architecture/](docs/architecture/overview.md) | 구성 요소, 워크플로, 스케줄링, 상태 관리, 승인, 독립 평가 |
| [docs/adr/](docs/adr/README.md) | 아키텍처 의사결정 기록 |
| [docs/testing/](docs/testing/strategy.md) | 테스트 전략, 스모크 테스트 절차, 검증 현황 |
| [docs/engineering/](docs/engineering/approval-investigation.md) | 결함 조사와 해결 사례 |
| [docs/roadmap.md](docs/roadmap.md) | 개발 계획과 미해결 항목 |
| [CONTRIBUTING.md](CONTRIBUTING.md) | 개발 절차, 브랜치와 커밋 규칙 |
| [CHANGELOG.md](CHANGELOG.md) | 변경 기록 |

## 개발

```
python -B tools/ci_regression.py
claude plugin validate --strict .
```

첫 명령은 Python 소스의 구문을 확인하고, 테스트 파일마다 별도 프로세스로 전체 회귀를 실행한 뒤, 수집된 테스트와 실제 실행된 테스트를 대조한다. 외부 서비스와 모델을 호출하지 않는다. 둘째 명령은 Claude Code CLI가 설치된 환경에서 플러그인 구성을 정적으로 검사한다.

## 라이선스

라이선스는 아직 정하지 않았다. 별도 표시가 추가되기 전까지 이 저장소의 내용에 대한 사용 허가는 부여되지 않는다.

## 참고

- [Claude Code Subagents](https://code.claude.com/docs/en/sub-agents) · [Plugins](https://code.claude.com/docs/en/plugins/components) · [MCP](https://code.claude.com/docs/en/mcp)
- [Codex 비대화형 실행](https://developers.openai.com/codex/noninteractive/)
