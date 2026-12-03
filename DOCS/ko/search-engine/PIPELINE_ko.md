# 검색엔진 처리 파이프라인

입력부터 결과까지 처리 순서를 설명한다. 상세 정책·코드 구조·연동 payload는 연결된 소유 문서에서 관리한다.

[문서 안내](INDEX_ko.md)

```text
입력 -> 검증 -> 메타데이터/의도 -> 원본 선택 -> 특징 -> 후보 -> 재정렬 -> 응답
```

## 1. 입력 검증

요청 형식과 이미지 한도를 검사한다. 첨부 이미지는 OCR·의도 해석·시장 조회 전에 로컬 캔들 근거 검증을 통과해야 한다. 거절은 명시적 확인 요청·실패 상태로 반환한다. [상세 규칙](chart_interpretation/POLICY_ko.md)

## 2. 메타데이터와 의도 해석

차트 종목·시간 정보와 지원하는 프롬프트 조건을 해석한다. 수락된 계정 등급을 따르고 적용할 수 없는 조건 때문에 명시적 옵션을 바꾸지 않는다. [상세 규칙](search_intent/POLICY_ko.md)

## 3. 원본 선택과 입력 패턴 준비

메타데이터와 coverage가 충분하면 DB 원본 캔들을 우선한다. 사용 가능한 DB의 누락 꼬리는 이미지로 보완하고, 허용 조건에서는 이미지 단독 경로를 사용한다. 이미지 품질 부족은 확인 요청으로, 꼬리 보완 실패는 not_found로 중단한다. [상세 규칙](query_preparation/POLICY_ko.md)

## 4. 고정 구간 인코딩

지원 구간 길이를 선택하고 4개 특징 채널을 정규화·재표본화한다. 표시 포인트와 전체 검색 특징은 원본을 공유하지만 용도가 다르다. [상세 규칙](candle_features/POLICY_ko.md)

## 5. 후보 검색과 재정렬

요청별 최상위 `search_pipeline_version`으로 경로를 선택하며 누락은 `v1`이다. V1은 기존 4채널 fixed feature embedding을 조회한다. V2는 가격 전용 sidecar ANN 조회 후 동일 fixed feature row를 조인하고, 가격 개형 우선 재정렬과 겹침이 큰 결과 억제를 적용한다. 두 경로 모두 최대 `top_k`개를 반환한다. [상세 규칙](similarity_search/POLICY_ko.md)

## 6. 응답과 단계별 실행

통합 검색은 전체 흐름을 실행한다. 단계별 input-pattern은 선택된 파이프라인 버전을 `search_context`에 저장하고, results는 최상위 버전이 체크포인트와 같은지 검증한 뒤 검색을 이어간다. 빈 후보와 의존성 실패는 구별한다. 사용자에게 보이는 저장과 표시는 Spring이 담당한다. [상세 규칙](application/POLICY_ko.md)

## 관측

단계별 시간과 처리 결과를 구분해 기록하며 중첩 단계 시간은 합산하지 않는다. 관측은 응답·체크포인트 payload를 바꾸지 않는다. [모니터링 설정](monitoring/CONFIGURATION_ko.md)

[영문 문서](../../eng/search-engine/PIPELINE.md)
