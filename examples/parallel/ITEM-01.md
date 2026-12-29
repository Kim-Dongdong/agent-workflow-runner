# ITEM-01 · 상품 기본 정보 조회

병렬 계획의 문서 형식을 설명하기 위한 가상 저장소 예시다. 특정 서비스, 언어, 프레임워크를 전제로 하지 않는다. 경로, 시험 ID와 검사 설정은 대상 저장소의 실제 구조와 규칙에 맞게 다시 정한다.

등록된 상품 한 건의 이름과 가격을 조회한다. 상품 등록·수정, 재고 수량, 저장 구조 변경은 제외한다.

## 인수 기준

- [AC-01] 이름 '연필', 가격 500인 상품 7이 있을 때 GET /api/items/7을 요청하면 200과 {"id":7,"name":"연필","price":500}만 반환한다. 공개 시험 item.test › returnsItem
- [AC-02] 존재하지 않는 상품 999를 요청하면 404를 반환하며 응답에 name 및 price 키가 없다. 공개 시험 item.test › rejectsUnknownItem
- [AC-03] 숫자가 아닌 ID abc를 요청하면 기존 오류 형식의 400을 반환하며 저장소를 조회하지 않는다. 공개 시험 item.test › rejectsMalformedId

## 범위와 의존성

- [DEPENDS] NONE
- [EDIT] src/catalog/itemRoute.ts
- [EDIT] src/catalog/itemView.ts
- [READ] src/catalog/itemStore.ts
- [READ] src/http/errors.ts
- [LOCK] tests/catalog/item.test.ts
- [RESOURCE] api:/api/items/:id

## 판단 근거

가상 저장소에서 기존 itemStore.findById로 조회할 수 있다. STOCK-01과는 공통 오류 형식(src/http/errors.ts)을 읽기만 공유한다. 응답 타입, 라우트, 시험 파일은 분리돼 있고 공통 설정이나 저장 구조는 변경하지 않는다.

## 시험 분리

이 예시에서는 프로젝트 검사 명령이 AWR_TEST_PHASE=feature, AWR_TASK_ID=ITEM-01일 때 item.test만 실행한다. 임의 포트와 AWR_TEST_NAMESPACE별 시험 데이터로 직접 HTTP 요청을 보낸다. 다른 작업이 새로 만드는 모듈은 참조하지 않는다. AWR_TEST_PHASE=integration, AWR_TASK_ID=INTEGRATION에서는 두 기능의 시험을 포함해 해당 통합본의 전체 회귀 시험을 실행한다.
