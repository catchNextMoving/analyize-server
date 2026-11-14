# 실행 환경 코드와 공유 자원

환경값과 한도는 [운영 설정](../operations/CONFIGURATION_ko.md)에서 관리하고, 이 문서는 객체 수명 주기와 실행 코드를 설명한다.

## 검색 실행

`SearchTaskRunner`가 AnyIO `CapacityLimiter`와 `to_thread.run_sync`로 블로킹 검색을 실행한다. 요청 deadline은 슬롯 획득 전에 시작하며 deadline-aware 제공자·저장소 호출은 남은 시간을 전달받는다. CPU 작업을 deadline에 맞춰 강제로 종료하는 방식은 아니다.

## 공유 클라이언트

FastAPI 프로세스마다 멱등 Lua 연산용 Redis 클라이언트·풀을 하나 생성하고 종료 시 닫는다. claim, complete, release는 이를 재사용한다.

PostgreSQL 풀도 프로세스마다 repository와 readiness가 공유하며 application lifespan이 열고 닫는다. pool 대여 단계에서 연결 생존 여부를 확인한 뒤 코드에 전달한다. 검색 repository는 전체 읽기 작업을 `PostgresConnectionFactory.run_read` 경계로 명시하며, 재시도 가능한 연결 오류가 발생했을 때만 이 경계가 새 연결에서 최대 한 번 반복된다. 제네릭 `connect()` context manager는 호출자 블록을 임의로 재생하지 않는다. 따라서 검사와 실제 쿼리 사이의 경쟁 상황을 막으면서 쓰기나 영구 DB 오류에는 자동 재시도를 적용하지 않는다.

V1과 V2 후보 저장소 모두 이 읽기 경계를 사용한다. V2 재시도는 새 연결에서 트랜잭션별 HNSW 설정을 다시 적용하고 모든 조회 lane과 주변 캔들 로딩을 반복한다. 실패한 시도의 부분 결과는 버린다. statement timeout과 sidecar 누락·호환 오류는 재시도하지 않으며, 재시도도 최초 요청의 남은 시간을 공유한다.

OpenAI 제공자가 활성화되면 SDK 클라이언트와 HTTP 풀 하나를 메타데이터·의도 해석 호출이 공유하고 종료 시 닫는다. 예상한 timeout·API·구조화 응답 오류는 타입이 있는 실패와 명시된 로컬 fallback으로 변환한다. 프로그래밍 오류는 삼키지 않는다. 진단 로그에는 요청 ID·단계·시간·오류 타입을 남기고 자격 증명·원문 프롬프트·이미지 데이터는 남기지 않는다.

## 테스트의 설정 변경

`Settings`가 기본값과 의미 검증을 소유하며 서비스·DB·이미지·멱등성·실행 설정으로 검증 책임을 나눈다. 환경변수 도우미는 값의 타입만 해석하고 `Settings`의 기본값을 사용한다. 환경 로딩 시 검색 동시성에 따른 DB 풀 크기와 메타데이터 모델에 따른 의도 해석 모델의 동적 기본값은 유지한다.

설정은 캐시한다. 환경 입력을 의도적으로 바꾸는 테스트나 초기화 코드는 새 설정으로 애플리케이션을 만들기 전에 `clear_settings_cache()`를 호출한다.

[영문 문서](../../../eng/search-engine/code/RUNTIME.md)
