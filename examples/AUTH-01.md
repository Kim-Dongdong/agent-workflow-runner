# AUTH-01 내 프로필에 표시 이름 추가

가상 Spring 프로젝트의 공개 계약 예시다. 아래 경로와 시험 ID는 설명용이다. 단독 작업 형식이라 의존성 선언이 없다. Feature의 Task 문서로 쓰려면 변경 범위에 `- [DEPENDS] NONE`처럼 선행 작업 선언을 추가해야 한다. 선언 형식은 `parallel/` 아래 예제를 참고한다.

## 기능과 범위

로그인한 사용자가 `GET /api/me`를 요청하면 기존 응답에 자신의 표시 이름을 추가한다. 저장된 이름이 없으면 JSON 키를 유지하고 값은 null로 둔다. 로그인 방식, 데이터베이스 구조, 다른 사용자의 프로필 조회는 변경하지 않는다.

## 인수 기준

- [AC-01] ID 7, 표시 이름 '봄'인 사용자가 로그인하고 GET /api/me를 요청하면 200 응답 본문에 id 7과 displayName '봄'이 함께 있다. 공개 시험 MeApiTest.returnsDisplayName
- [AC-02] 표시 이름이 없는 사용자가 로그인하고 같은 요청을 보내면 200 응답에 displayName 키가 존재하고 값은 null이다. 공개 시험 MeApiTest.includesNullName
- [AC-03] 로그인하지 않고 같은 요청을 보내면 기존과 같이 401을 반환하며 응답 본문에 id와 displayName 키가 없다. 공개 시험 MeApiTest.rejectsAnonymous

## 변경 범위

- [EDIT] src/main/java/example/profile/MeController.java
- [EDIT] src/main/java/example/profile/MeResponse.java
- [LOCK] src/test/java/example/profile/MeApiTest.java
