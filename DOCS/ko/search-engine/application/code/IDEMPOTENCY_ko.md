# 멱등 실행 구현

[문서 안내](../../INDEX_ko.md) · [전체 처리 흐름](../../PIPELINE_ko.md)

두 progressive endpoint는 같은 `request_id`의 기술적 재호출에 대해 `Idempotency-Key`를 사용한다. 물리 Redis key는 key prefix, stage, 현재 feature/context version, 검색 실행 version(`account-policy-v1`), `Idempotency-Key`의 SHA-256으로 구성한다. 이전 분석 pipeline의 완료 응답을 재사용하면 안 되는 변경에서는 검색 실행 version을 올린다. 또한 canonical payload hash와 `/input-pattern` 이미지 bytes hash는 Redis value에 저장해 비교한다. payload hash를 물리 key에 넣지 않으므로 같은 key의 다른 payload를 `IDEMPOTENCY_KEY_REUSED`로 판정할 수 있다.

- 최초 요청은 OpenAI/검색 연산 전에 원자적 Lua script로 `IN_PROGRESS` 실행권을 획득한다.
- 같은 key와 payload가 실행 중이면 HTTP 409 `REQUEST_IN_PROGRESS`와 `Retry-After: 5`를 반환한다.
- 완료됐다면 저장된 HTTP 200 JSON 응답을 그대로 반환한다.
- 같은 key의 payload가 다르면 HTTP 409 `IDEMPOTENCY_KEY_REUSED`를 반환한다.
- Redis 조회 또는 쓰기가 실패하면 연산을 시작하거나 성공 응답을 반환하지 않고 HTTP 503 `IDEMPOTENCY_STORE_UNAVAILABLE`과 `Retry-After`를 반환한다.
- `ok`, `not_found`, `needs_clarification`, deterministic `invalid_request`만 완료 cache한다. 내부 5xx, OpenAI/DB timeout 및 `failed` 응답은 완료 cache하지 않는다.

오류 body는 `{"status":"error","error":{"code":"...","message":"..."}}` 구조다. Header가 없으면 항상 HTTP 400 `IDEMPOTENCY_KEY_REQUIRED`, header의 requestId/stage가 body와 다르면 HTTP 400 `INVALID_IDEMPOTENCY_KEY`다.

`IN_PROGRESS` TTL은 60초, `COMPLETED` TTL은 1시간이며 heartbeat는 없다. execution token이 일치할 때만 완료 또는 해제가 가능하다. 공식 [OpenAI Responses create 계약](https://developers.openai.com/api/reference/cli/resources/responses/methods/create)에는 provider idempotency key가 제공되지 않으므로, OpenAI 요청 전송 후 Redis 완료 기록 전에 프로세스가 종료되는 극단적 구간의 exactly-once는 보장하지 않는다.

[체크포인트와 재시도 동작](../POLICY_ko.md)

[영문 문서](../../../../eng/search-engine/application/code/IDEMPOTENCY.md)
