# 테스트 전략

AWR을 어떤 수준에서 무엇으로 검증하는지, 자동 테스트를 어떻게 실행하는지 설명한다. 항목별 결과는 [검증 현황](verification-status.md), 사람이 수행하는 절차는 [스모크 테스트](smoke-tests.md)에 있다.

## 검증 수준

| 수준 | 대상 | 방법 | 자동화 |
|---|---|---|---|
| 오프라인 회귀 | MCP 서버의 판정과 기록 | `tests/`의 `unittest`. 임시 Git 저장소, 실제 Git 명령, 일부는 실제 MCP stdio 통신 | CI에서 실행 |
| 플러그인 정적 검증 | 플러그인 구성 파일, Agent와 Skill 정의 | `claude plugin validate --strict .` | 로컬에서 실행 |
| 스모크 테스트 | 실제 Claude Code에서의 Manager 동작, 승인 양식, 병렬 작업자 | 사람이 절차에 따라 수행하고 결과를 기록 | 수동 |
| 원격 연동 | GitHub PR, 필수 CI, Codex 독립 평가의 전체 경로 | 별도 승인과 원격 환경이 필요 | 수동, 미수행 |

자동 테스트가 확인하는 것은 서버가 주어진 입력에 올바르게 판정하고 기록하는지다. 모델이 지침대로 요청을 해석하고 설명하는지, 실제 화면에 승인 양식이 어떻게 보이는지는 자동 테스트의 범위가 아니다.

## 오프라인 회귀 테스트

### 무엇이 실제이고 무엇이 모의인가

| 실제 | 모의 |
|---|---|
| Git 저장소, 브랜치, worktree, 커밋, `merge-tree` | 승인 양식에 대한 응답 |
| 파일 시스템의 상태 파일과 감사 기록 | GitHub의 CI 조회 결과 |
| MCP stdio 통신 (`*_wire.py`, `test_conversation.py`, `test_mcp_wire.py`) | Codex 평가 실행과 보고서 |
| 등록한 검사 명령의 실행 (테스트용 작은 스크립트) | Claude Code와 모델 |

테스트는 매번 임시 디렉터리에 Git 저장소를 만들고, 사용자와 시스템의 Git 설정을 읽지 않도록 환경 변수를 고정한다. 네트워크, 모델, 계정을 쓰지 않는다. 외부 패키지가 필요 없다.

### 테스트 파일

| 파일 | 대상 |
|---|---|
| `test_workflow.py` | 단독 작업의 상태 전이, 설정, 수정 허가, 채택 |
| `test_local_commit.py` | 조건부 로컬 커밋 |
| `test_dependencies.py` | 의존성·충돌 계산과 실행 묶음 |
| `test_parallel.py`, `test_parallel_wire.py` | 병렬 배정, worktree, 작업 키, 재배정 |
| `test_lane_files.py` | 병렬 작업자의 파일 접근 제한 |
| `test_integration.py` | 임시 저장소 병합과 통합 검사 |
| `test_ci_gate.py`, `test_provider.py` | CI 결과 대조, 외부 어댑터 |
| `test_assessment.py` | 평가 자료 구성과 보고서 검증 |
| `test_approval.py`, `test_mcp_wire.py`, `test_conversation.py` | 승인 양식, 감사 기록, MCP 프로토콜 |
| `test_feature.py`, `test_feature_wire.py` | Feature의 계획, 배정, 자동 커밋, 통합, 최종 승인 |
| `test_feature_fix.py` | 계획 승인 뒤의 기준·HEAD 변경, 커밋 제목 검증, 복구 시 중복 집계 |
| `test_feature_view.py`, `test_feature_view_wire.py` | 검토 자료와 종료된 Feature 조회, 조회의 읽기 전용 보장 |
| `test_feature_view_fix.py` | 작업 폴더 속성, 감사 기록 누락, 무관한 기록 손상, 파일·폴더 경계 |
| `test_baseline_fix.py` | 원격 Feature 계획 승인 양식의 CI 조회 안내(선조회, 전송 승인, 재확인)와 로컬 계획에 원격 절차와 독립 평가 승인 안내가 없는지, 로컬 독립 평가 요청이 양식·CI·평가 없이 거절되는지, 나중에 승인받을 수 있는 변경과 Feature 안에서 고정인 설정의 구분, 독립 평가의 실제 호출 순서, `git --attr-source` 사용 기준의 2.40·2.41 경계와 그 미만에서의 경고, 진행 중·종료 뒤의 요약과 커밋 조회에서 `attributes.basis`가 고정 여부와 맞는지 |
| `test_short_path.py` | 같은 저장소를 폴더의 다른 표기(Windows 8.3 짧은 이름, 없으면 정션이나 심볼릭 링크)로 열었을 때 단독 검사, 기준·후보 커밋, 병렬 기준 문서, Feature 진행과 재개가 같은 결과를 내는지. 저장소 안쪽의 링크와 다른 표기는 계속 거절하는지 |
| `test_launch.py` | 실행기 |

### 실행

저장소 루트에서 실행한다.

```
python -B tools/ci_regression.py
```

이 스크립트는 다음을 한다.

1. 모든 Python 소스를 메모리에서 컴파일해 구문을 확인한다. 바이트코드 파일을 만들지 않는다.
2. `tests/`에서 수집되는 테스트 ID 전체를 모은다.
3. `tests/test_*.py` 파일마다 별도의 Python 프로세스로 실행하고, 실제로 시작된 테스트 ID를 기록한다.
4. 수집된 ID와 실행된 ID를 비교한다.

다음 가운데 하나라도 있으면 실패한다: 구문 오류, 가져오기 실패, 실패 또는 오류, 건너뛴 테스트, 수집됐지만 실행되지 않은 테스트, 두 번 이상 실행된 테스트, 수집되지 않았는데 실행된 테스트, 끝나지 않은 파일, 실행 0건.

파일을 나눠 실행하는 이유는 전체를 한 프로세스로 실행했을 때 개발 환경에서 메모리 부족으로 프로세스가 중단된 적이 있기 때문이다. 나눠 실행하면 일부가 빠져도 합계만으로는 알기 어려우므로 ID를 대조한다. 기대하는 테스트 건수를 코드에 고정하지 않고 그때 수집되는 테스트를 기준으로 삼는다.

일부만 실행하려면 파일을 지정한다.

```
python -B tools/ci_regression.py --only test_feature.py --only test_dependencies.py
python -B -m unittest discover -s tests -p "test_feature.py" -v
python -B -m unittest tests.test_dependencies
```

전체 실행은 개발 환경에서 20분가량 걸린다. 실제 Git 명령과 프로세스 기동이 많은 Feature 관련 파일이 대부분을 차지한다.

실제 stdio 통신을 쓰는 테스트에는 응답 대기 제한이 있다. 무거운 테스트를 여러 개 동시에 돌리면 이 제한에 걸려 실패할 수 있으므로 순차로 실행한다.

### CI

`.github/workflows/ci.yml`이 `main` 푸시, pull request, 수동 실행에서 위 스크립트를 Windows runner의 Python 3.12에서 실행한다. 필수 검사 이름은 `offline-regression`이다. 로컬 개발과 시험에 쓴 Python은 3.9.7이며, 로컬 결과와 CI 결과는 서로 다른 환경의 결과로 구분해 적는다. CI의 Python 버전은 검증 환경이고 플러그인의 지원 범위를 바꾸는 선언이 아니다.

CI는 임시 폴더를 따로 지정하지 않는다. Windows runner의 기본 임시 폴더 경로에는 8.3 짧은 이름이 들어 있는 것으로 보이며(`C:\Users\RUNNER~1\...` 형태), 그렇다면 테스트가 만드는 저장소는 그 표기로 열린다. runner의 실제 경로는 CI 로그에 출력되지 않아 확인하지 못했고, 첫 CI 실행의 실패가 로컬의 짧은 이름 조건에서 그대로 재현된 데서 추론했다. 원인은 운영 코드의 경로 비교였다. 경위와 수정은 [검증 현황](verification-status.md)의 "CI 실행 이력"에 있다. 한때 임시 폴더를 다른 위치로 지정하는 설정을 커밋했으나(`5b81994`) 그 상태로 CI를 실행한 적은 없고, 운영 코드를 고친 뒤 제거했다(`3011718`). 임시 폴더를 따로 지정해야 할 독립적인 이유는 찾지 못했다.

로컬에서 같은 조건을 만들려면 `TEMP`와 `TMP`를 어떤 폴더의 8.3 짧은 이름으로 지정하고 회귀를 실행한다. 볼륨에 8.3 이름이 꺼져 있으면 이 조건은 만들 수 없고, `test_short_path.py`는 정션으로 대신한다. 워크플로에는 비밀값이 없고 저장소 읽기 권한만 쓴다.

플러그인 정적 검증은 CI에 포함하지 않는다. Claude Code CLI의 설치가 필요하고, 로그인 없는 runner에서의 동작을 확인하지 않았기 때문이다. 변경을 올리기 전에 로컬에서 실행한다.

```
claude plugin validate --strict .
```

## 테스트를 추가할 때

- 결함을 고칠 때는 먼저 수정 전 코드에서 실패하는 테스트를 작성해 재현을 확인한다.
- 기존 테스트의 기대값을 느슨하게 바꾸거나 건너뛰기를 추가해 통과시키지 않는다. CI는 건너뛴 테스트를 실패로 처리한다.
- 읽기 전용이어야 하는 도구는 호출 전후의 HEAD, 브랜치, ref, 작업 파일, 인덱스, 상태 파일, 감사 기록, 승인 요청 수가 같은지 확인한다. `test_feature_view.py`의 `Looking` 클래스가 이 확인을 제공한다.
- 테스트용 커밋은 임시 저장소에서만 만든다.
- Python 3.8에서 동작하는 문법만 쓴다.

## 자동 테스트가 다루지 않는 것

- 모델의 자연어 해석과 설명의 정확성
- 실제 승인 양식의 표시와 사용자의 응답
- 병렬 작업자의 실제 동시 실행과 MCP 동시 요청
- 실제 GitHub API, 실제 CI, 실제 Codex 평가
- 독립 평가의 정확도와 병렬 실행의 생산성

이 항목들은 [스모크 테스트](smoke-tests.md)와 [로드맵](../roadmap.md)의 이후 단계에서 다룬다.
