# STOCK-01 · 상품 재고 수량 조회

병렬 계획의 문서 형식을 설명하기 위한 가상 저장소 예시다. 특정 서비스, 언어, 프레임워크를 전제로 하지 않는다. 경로, 시험 ID와 검사 설정은 대상 저장소의 실제 구조와 규칙에 맞게 다시 정한다.

등록된 상품 한 건의 현재 재고 수량과 품절 여부를 조회한다. 입출고 처리, 상품 이름·가격, 저장 구조 변경은 제외한다.

## 인수 기준

- [AC-01] 상품 7의 재고가 12개일 때 GET /api/items/7/stock을 요청하면 200과 {"quantity":12,"soldOut":false}만 반환한다. 공개 시험 stock.test › returnsQuantity
- [AC-02] 재고가 0개인 상품 8을 요청하면 200과 {"quantity":0,"soldOut":true}를 반환한다. 공개 시험 stock.test › marksSoldOut
- [AC-03] 존재하지 않는 상품 999를 요청하면 404를 반환하며 응답에 quantity 및 soldOut 키가 없다. 공개 시험 stock.test › rejectsUnknownItem

## 범위와 의존성

- [DEPENDS] NONE
- [EDIT] src/stock/stockRoute.ts
- [EDIT] src/stock/stockView.ts
- [READ] src/stock/stockStore.ts
- [READ] src/http/errors.ts
- [LOCK] tests/stock/stock.test.ts
- [RESOURCE] api:/api/items/:id/stock

## 판단 근거

가상 저장소에서 기존 stockStore.countByItem으로 조회할 수 있다. ITEM-01의 응답 타입이나 라우트를 호출하지 않는다. 공통 오류 형식은 읽기만 하고 저장 구조를 유지하므로 두 변경의 편집 경로와 자원이 겹치지 않는다.

## 시험 분리

이 예시에서는 프로젝트 검사 명령이 AWR_TEST_PHASE=feature, AWR_TASK_ID=STOCK-01일 때 stock.test만 실행한다. 임의 포트와 AWR_TEST_NAMESPACE별 시험 데이터로 직접 HTTP 요청을 보낸다. 다른 작업이 새로 만드는 모듈은 참조하지 않는다. AWR_TEST_PHASE=integration, AWR_TASK_ID=INTEGRATION에서는 두 기능의 시험을 포함해 해당 통합본의 전체 회귀 시험을 실행한다.
