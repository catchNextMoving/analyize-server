# 검색 의도 어댑터

[조건과 병합 정책](../POLICY_ko.md)

서버 구현:

```text
HeuristicSearchIntentResolver
  - 기본값
  - 자연어 전체 이해기가 아니라 명시적인 symbol/interval/market/exclude/weight hint만 보조 추출

OpenAISearchIntentResolver
  - SEARCH_INTENT_RESOLVER_BACKEND=openai일 때 사용
  - prompt_text와 현재 metadata/search_options를 OpenAI Responses API로 전송
  - strict JSON schema output을 검증한 뒤 허용된 SearchOption 값만 병합
```

기능 모듈이 외부 어댑터를 소유하고 공유 OpenAI 연결은 `app/adapters/openai_client.py`에 둔다. 운영 구현 선택은 `app/application/bootstrap.py`에서 조립한다. 자동 테스트에서는 가짜 구현을 주입한다.

[영문 문서](../../../../eng/search-engine/search_intent/code/ADAPTERS.md)
