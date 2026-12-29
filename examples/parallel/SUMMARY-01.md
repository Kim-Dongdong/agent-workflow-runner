# SUMMARY-01 · 상품 정보와 재고 한눈에 보기

앞의 두 작업에 의존하는 가상 저장소 예시다. 특정 서비스, 언어, 프레임워크를 전제로 하지 않는다. 경로, 시험 ID와 검사 설정은 대상 저장소의 실제 구조와 규칙에 맞게 다시 정한다.

상품 한 건의 기본 정보와 재고를 한 응답으로 보여 준다. 두 원본 API와 저장 구조를 유지한다.

## 인수 기준

- [AC-01] 이름 '연필', 가격 500, 재고 12개인 상품 7에 대해 GET /api/items/7/summary를 요청하면 200과 {"item":{"id":7,"name":"연필","price":500},"stock":{"quantity":12,"soldOut":false}}를 반환한다. 공개 시험 summary.test › combinesViews
- [AC-02] 재고가 0개인 상품 8을 요청하면 200 응답의 stock이 {"quantity":0,"soldOut":true}이고 item은 원본 조회와 같다. 공개 시험 summary.test › keepsSoldOut
- [AC-03] 존재하지 않는 상품 999를 요청하면 404를 반환하며 응답에 item 및 stock 키가 없다. 공개 시험 summary.test › rejectsUnknownItem

## 범위와 의존성

- [DEPENDS] ITEM-01
- [DEPENDS] STOCK-01
- [EDIT] src/summary/summaryRoute.ts
- [READ] src/catalog/itemView.ts
- [READ] src/stock/stockView.ts
- [READ] src/catalog/itemStore.ts
- [READ] src/stock/stockStore.ts
- [READ] src/http/errors.ts
- [LOCK] tests/summary/summary.test.ts
- [RESOURCE] api:/api/items/:id/summary

## 판단 근거

가상 저장소에서는 새 응답이 itemView와 stockView를 그대로 사용한다. ITEM-01과 STOCK-01에서 각 타입을 정의하므로 두 작업의 통합 결과를 확인하고 실제 기준 커밋에 반영한 후에만 이 작업을 시작한다.

## 시험 분리

이 예시의 summary.test는 선행 두 작업의 통합이 끝난 뒤 후속 기준에 추가한다. AWR_TEST_PHASE=feature, AWR_TASK_ID=SUMMARY-01일 때 이 시험을 독립 실행한다. 임의 포트와 AWR_TEST_NAMESPACE별 시험 데이터로 직접 HTTP 요청을 보낸다. AWR_TEST_PHASE=integration, AWR_TASK_ID=INTEGRATION에서는 세 API 시험을 포함한 전체 회귀 시험을 실행한다.
