# 백엔드 연동 메모

## 목적
차트 검색 기능 설계 과정에서 FastAPI 분석 서버가 알아야 할 최소 백엔드 맥락을 정리한다.

## 서비스 경계
FastAPI 서버는 분석과 검색 계산에 집중한다. 사용자 세션, 결제, 크레딧 차감, 채팅 이력, 첨부 이미지 권한 검증을 소유하지 않는다.

Spring API 책임:

- OAuth 세션 인증
- 사용자와 크레딧 도메인
- 채팅 thread/message/attachment 저장
- 업로드 이미지 저장 메타데이터 관리
- 요청 소유권 검증
- 프론트엔드에 반환하는 최종 API 응답

FastAPI 책임:

- 이미지 전처리와 차트 영역 분석
- 차트/패턴 feature 추출
- 필요한 경우 해석된 의도를 검색 파라미터로 변환
- 후보 구간 점수화와 랭킹
- Spring이 저장할 수 있는 구조화된 분석 결과 생성

## 예상 요청 형태
Spring API는 사용자 입력을 접수한 뒤 backend-internal 요청으로 FastAPI를 호출한다.

요청에는 아래 값이 포함되는 것이 좋다.

```text
request_id
thread_id
user_message_id
image reference 또는 내부에서 읽을 수 있는 URL
prompt text
확정된 symbol, 있으면
확정된 timeframe, 있으면
확정된 market_scope, 있으면
해석된 intent JSON, 있으면
검색 제한/옵션
```

필수 메타데이터가 누락되었거나 불확실하면 FastAPI는 일반 실패가 아니라 구조화된 오류 또는 추가 확인 필요 상태로 반환해야 한다.

## 예상 응답 형태
FastAPI는 단순 설명문만 반환하지 말고 구조화된 데이터를 반환해야 한다.

유용한 응답 필드:

```text
status
detected_metadata
interpreted_intent
query_features
candidate_results
ranking_explanation
warnings
```

후보 결과는 과거 window를 식별할 수 있도록 market symbol/listing, timeframe, window start/end time, similarity score, 가능하면 이후 움직임 지표를 포함해야 한다.

## 데이터 접근 방향
MVP에서는 가능한 한 Spring이 orchestrator 역할을 하는 호출 방식을 우선한다. 이후 대규모 유사도 검색 성능 때문에 FastAPI가 DB에 직접 접근해야 한다면 market/search feature 데이터에 대한 read-only 접근으로 제한하고, 사용자-facing 상태는 직접 쓰지 않는다.

사용자-facing 상태는 Spring을 통해 저장해야 채팅 이력, 크레딧 원장, 검색 요청/결과 상태가 일관된다.

