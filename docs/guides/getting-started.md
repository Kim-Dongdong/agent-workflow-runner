# 시작하기

AWR을 설치하고 대상 저장소에서 첫 기능을 끝까지 진행하는 절차다.

## 사전 요구사항

| 도구 | 용도 | 비고 |
|---|---|---|
| Git | 브랜치, worktree, 통합 검증 | `git merge-tree --write-tree`를 지원해야 한다. 진행 중이거나 종료된 Feature의 검토 자료 diff를 비교 대상 커밋의 `.gitattributes`에 고정하는 기능(`git --attr-source`)은 2.41 이상에서만 쓴다. 2.41 미만에서는 고정하지 않고 조회 결과에 경고를 넣는다. 이때 diff와 바이너리 표시는 현재 작업 폴더의 `.gitattributes`를 따른다 |
| Python 3.8 이상 | MCP 서버와 실행기 | `python` 명령이 Python 3을 가리켜야 한다. 추가 패키지 없음 |
| Claude Code | 대화와 Agent 실행 | 로그인돼 있어야 한다 |
| `gh` (선택) | GitHub PR과 Actions 검사 조회 | 로그인과 읽기 권한 |
| Codex CLI (선택) | 독립 평가 | ChatGPT 로그인이 확인돼야 한다 |

개발과 시험은 Windows 11, Python 3.9.7, Git 2.48.1에서 했다. 다른 운영체제에서는 시험하지 않았다. 2.41 미만의 Git 실행 파일로 경고 경로를 실행해 본 기록은 없고, 버전 판정은 버전 문자열을 바꾼 오프라인 시험으로 확인했다.

## 설치

이 저장소를 대상 프로젝트 바깥의 폴더에 받는다. 대상 프로젝트 안에 두지 않는다. 경로에 `% & | ^ < >` 문자가 없어야 한다(Windows).

별도의 설치 명령은 없다. Claude Code의 사용자 설정과 대상 저장소의 설정 파일을 수정하지 않고, 실행할 때마다 `--plugin-dir`로 현재 세션에만 플러그인을 불러온다. AWR을 쓰지 않는 Claude Code 세션에는 AWR이 실리지 않는다.

### `awr` 명령 (Windows)

받은 저장소의 `cli` 폴더를 사용자 PATH에 넣으면 어느 프로젝트 폴더에서든 `awr`로 시작할 수 있다. AWR은 PATH를 바꾸지 않는다. 직접 한 번 넣는다.

- Windows 설정의 "계정의 환경 변수 편집"에서 사용자 변수 `Path`에 `<plugin-root>\cli`를 추가한다.
- 또는 PowerShell에서 다음 한 줄을 실행한다. `<plugin-root>`는 실제 경로로 바꾼다.

  ```powershell
  [Environment]::SetEnvironmentVariable("Path", [Environment]::GetEnvironmentVariable("Path", "User") + ";<plugin-root>\cli", "User")
  ```

터미널을 새로 열어야 반영된다. 플러그인 루트 자체를 PATH에 넣지 않는다. 그 폴더에는 이름이 같은 `AWR.cmd`가 있어 `awr`가 폴더 선택 창을 띄운다.

### 제거

사용자 PATH에서 `<plugin-root>\cli`를 지우고 받은 폴더를 삭제한다. AWR이 그 밖에 설치하는 것은 없다. 대상 저장소에 남는 것은 그 저장소의 `.git/awr-claude/` 아래 기록이다([상태 관리](../architecture/state-management.md)).

## 실행

대상 저장소의 폴더에서 실행한다.

```
awr
```

- 대상은 커밋이 하나 이상 있는 기존 Git 저장소여야 한다. 하위 폴더에서 실행해도 Git 루트에서 시작한다. `awr <폴더>`로 다른 폴더를 지정할 수 있다.
- 실행기는 대상 저장소에서 `claude --plugin-dir <plugin-root> --agent awr:manager`를 실행한다. `claude`, `git`, `python`이 PATH에 있어야 한다. 빠진 것이 있거나 저장소가 아니면 세션을 열지 않고 해당 항목과 할 일을 말한다.
- Claude Code나 Codex 세션, CI 안에서는 세션을 새로 열지 않는다. 별도 터미널에서 실행한다.
- 시작하면 Claude Code가 프로젝트 신뢰와 도구 권한을 묻는다. AWR의 승인 양식과는 별개다.

PATH를 바꾸지 않고 쓰려면 `AWR.cmd`를 실행하고 폴더 선택 창에서 대상을 고른다. Windows가 아닌 환경에는 `awr` 스크립트가 없다. 다음과 같이 실행한다.

```
python -B <plugin-root>/launch.py <target-repo>
```

### 환경 점검

```
awr doctor
```

세션을 열지 않고, AWR에 필요한 것(Python, Git, Claude Code CLI, 저장소, 등록한 설정, 검사 실행 파일, `gh`, Codex CLI, 임시 폴더)을 조회해 항목마다 상태와 할 일 하나를 보여 준다. 아무것도 바꾸지 않고 검사 명령을 실행하지 않으며 GitHub와 Codex를 호출하지 않는다. AWR을 쓸 수 없는 상태면 종료 코드가 1이다. 세션 안에서는 매니저에게 "환경 확인해 줘"라고 하면 같은 점검을 한다. `awr doctor`는 지금 터미널의 PATH로 보고, 세션 안의 점검은 그 세션이 시작할 때의 PATH로 본다. `awr doctor <폴더>`와 `python -B <plugin-root>/launch.py doctor`도 같다.

`cmd.exe`는 PATH보다 현재 폴더를 먼저 찾는다. 현재 폴더에 `awr.cmd`나 `awr.exe` 같은 파일이 있으면 그것이 대신 실행된다(PowerShell은 그렇지 않다). `awr` 스크립트가 Python을 시작할 때는 현재 폴더의 `python`을 쓰지 않도록 막아 두었다.

실행기는 Windows에서 Claude Code를 환경 변수 `NoDefaultCurrentDirectoryInExePath=1`과 함께 시작한다. Claude Code가 명령 파일(`claude.cmd`)로 설치돼 있으면 그 파일이 `node`를 이름만으로 시작하는데, 대상 저장소에 같은 이름의 파일이 있으면 그것이 실행되기 때문이다. 이 변수는 세션 안의 프로세스에도 전해진다. 그 안에서 `cmd.exe`는 경로 없이 적은 명령을 현재 폴더에서 찾지 않는다. PowerShell과 Git Bash의 동작은 달라지지 않는다.

## 최초 설정

저장소마다 한 번, 검사 명령과 CI 사용 여부를 등록한다.

> 이 저장소의 빌드 방식이랑 테스트 방법을 확인하고 AWR로 개발할 준비를 해줘. 확실하지 않은 설정만 물어봐.

Manager가 저장소에서 빌드 도구와 검사 명령을 찾아 제안하고, 확인되지 않은 값만 묻는다. 모르는 값은 문장으로 알려 주면 된다.

제안에는 서버가 찾은 검사 명령 후보가 들어간다. 후보는 저장소 루트의 표식 파일에서만 나온다.

| 표식 파일 | 후보 |
|---|---|
| `pytest.ini`, 또는 pytest 설정이 있는 `pyproject.toml`·`setup.cfg`·`tox.ini` | `python -m pytest` |
| `pyproject.toml`·`setup.cfg`·`setup.py` 가운데 하나와 `tests` 폴더의 `test*.py` | `python -m unittest discover -s tests` |
| `package.json`의 `scripts.test` (npm이 처음 넣는 자리 표시 문구는 제외) | `npm test`. `yarn.lock`이 있으면 `yarn test`, `pnpm-lock.yaml`이 있으면 `pnpm test` |
| `pom.xml` | `mvn test`. 저장소에 래퍼가 있으면 `./mvnw test` |
| `build.gradle`, `build.gradle.kts` | `gradle test`. 저장소에 래퍼가 있으면 `./gradlew test` |
| `Cargo.toml` | `cargo test` |
| `go.mod` | `go test ./...` |

Windows에서는 명령 파일인 도구를 확장자까지 적은 이름으로 제안한다(`npm.cmd`, `mvnw.cmd`, `gradlew.bat`). 후보마다 근거 파일, 등록 규칙을 통과하는지, 실행 파일을 찾았는지가 함께 나온다. 표식 파일이 여럿이면 후보가 전부 나오고 그 가운데 고른다. 표식 파일이 없으면 후보 없이 검사 명령을 묻는다.

후보는 파일을 보고 찾은 것이다. 실행해 보지 않으며 의존성이 설치돼 있는지도 보지 않는다. 실행 파일을 찾은 후보도 실행하면 실패할 수 있다. 필수 CI 검사의 이름은 제안하지 않는다. 터미널의 `awr doctor`에서도 같은 후보를 볼 수 있다.

> 윈도우 Gradle 프로젝트고 필수 Actions 검사 이름은 build랑 unit-tests야.

원격 CI 없이 쓰려면 로컬 전용으로 등록한다.

> CI 없이 로컬 전용으로 설정해 줘. 테스트는 python -m unittest discover -s tests야.

등록 전에 `[AWR 승인] …`으로 시작하는 양식이 뜬다. 저장소, 필수 검사, 검사 명령을 확인하고 승인한다. 설정 항목과 제약은 [설정](configuration.md)에 있다.

검사 명령은 실패할 때 0이 아닌 종료 코드를 내야 한다. 테스트가 0건이어도 성공으로 끝나는 명령을 등록하면 검사가 의미를 잃는다. AWR은 검사 출력에서 실행 건수를 읽을 수 있으면 0건 실행을 실패로 처리하지만, 읽지 못하는 형식에서는 종료 코드만 본다.

## 첫 기능

로컬 전용으로 등록한 저장소의 예시다. 원격 프로젝트에서 달라지는 부분은 아래에 따로 적었다.

```text
장바구니 합계 기능을 만들어줘. Task로 나눠서 계획을 보여주고, 내가 승인하면
Task별 커밋까지 알아서 진행해. 끝나면 전체 변경을 한 번에 검토할게. 푸시는 하지 마.
```

1. Manager가 기능을 Task로 나누고 Criteria Agent에게 맡겨 Task별 기준 문서(`docs/awr/<TASK-ID>.md`)와 공개 테스트를 만든다.
2. 실행 순서와 함께 실행할 수 없는 이유를 설명한다. 내용을 검토하고 진행 의사를 밝힌다.
3. `[AWR 승인] 기능 계획 · <ID>` 양식이 한 번 뜬다. 포함되는 자동 실행, 포함되지 않는 것, 실행 순서, 검사 명령, 커밋 규칙을 읽고 승인한다.
4. 구현, 검사, Task별 커밋, 묶음 통합이 진행된다. 이 동안에는 묻지 않는다. 진행 상황은 물어보면 조회로 답한다.
5. 모든 Task가 끝나면 Manager가 검토 자료를 보여 주고 멈춘다.
6. 필요한 부분을 더 확인한다.

   > 두 번째 커밋 코드 보여줘.

   > 문서랑 테스트는 빼고 구현 코드의 전체 diff만 보여줘.

7. 최종 승인을 요청한다.

   > 최종 승인해 줘.

   `[AWR 승인] 기능 최종 승인 · <ID>` 양식이 한 번 뜬다. 승인하면 `LOCAL_REVIEWED`로 기록된다. 공식 채택이 아니다.

이 경로에서 응답하는 승인 양식은 최초 설정을 빼면 계획 1회와 최종 1회다. 결함 수정, 작업자 재배정, Task 추가, 기준 문서 변경에 따른 재승인, 중단이 생기면 각각 양식이 더 뜬다.

끝나면 결과는 `awr/feature/<ID>` 브랜치에 있다. 원래 브랜치는 바뀌지 않는다. 원래 브랜치로의 병합, 푸시, PR 생성은 직접 한다.

### 원격 프로젝트에서 달라지는 점

GitHub 저장소와 필수 검사를 등록한 프로젝트는 5단계까지 같고, 최종 승인 전에 독립 평가가 필요하다.

1. 검토 자료를 확인한 뒤 `awr/feature/<ID>` 브랜치를 직접 푸시하고 PR을 만든다.
2. PR 번호를 알려 주고 독립 평가를 요청한다.

   > PR 42 올렸어. 독립 평가해 줘.

3. 서버가 후보 SHA와 PR을 확인하고 필수 CI를 조회한다. 조회 전용이며 승인 양식 없이 실행된다. 필수 검사가 모두 성공한 후보가 아니면 여기서 멈춘다.
4. `[AWR 승인] 독립 평가 · <ID>` 양식이 뜬다. 셋째 줄이 `Codex 외부 전송`으로 시작한다. 전송할 기준 문서, diff, 검사·CI 결과가 상세에 들어 있다.
5. 승인하면 서버가 CI 상태와 후보 SHA를 다시 확인한 뒤 Codex 평가를 실행한다.
6. 판정이 PASS이면 최종 승인을 요청한다. 서버가 필수 CI를 한 번 더 조회해 평가 때와 같은지 확인하고 `ACCEPTED`로 기록한다. PASS가 없으면 채택을 기록하지 않는다.

원격 프로젝트의 정상 경로에서 응답하는 승인 양식은 계획, 평가 자료 전송, 최종 승인이다. 이 전체 경로(GitHub PR, 필수 CI, 독립 평가, 채택)는 실제 환경에서 검증하지 않았다. 현황은 [검증 현황](../testing/verification-status.md)에 있다.

## 다음에 읽을 문서

- [사용 방법](usage.md): 요청 예시, 조회, 중단과 재개
- [문제 해결](troubleshooting.md): 상태별 대응
- [워크플로](../architecture/workflow.md): 세 가지 작업 방식
