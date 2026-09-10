# 중앙 자동배포 연동

소스 저장소는 테스트, 애플리케이션 이미지, GHCR 게시와 중앙 Workflow 요청을 담당한다. `catchNextMoving/deployment` 저장소는 운영 Compose 자산, secret, Nginx 전환, Blue/Green orchestration, readiness, smoke check와 rollback을 담당한다.

## 소스와 중앙 저장소 계약

승인된 main 릴리스 PR이 머지되면 소스 Workflow가 `catchNextMoving/deployment/.github/workflows/deploy-service.yml`을 다음 입력으로 호출한다.

| 입력 | 계약 |
|---|---|
| `service` | `analyize-server` |
| `image` | `ghcr.io/catchnextmoving/analyize-server@sha256:<digest>` |
| `source_repository` | 이 저장소의 GitHub `owner/name` |
| `source_sha` | 릴리스 PR 머지로 `main`에 반영된 전체 40자 SHA |

다음 repository 설정이 모두 있을 때만 중앙 호출을 활성화한다.

- GitHub App Client ID를 담은 Actions variable `CNT_DEPLOY_CLIENT_ID`
- Actions secret `CNT_DEPLOY_APP_PRIVATE_KEY`

두 설정은 모두 필수다. 하나라도 없으면 release tag를 만들거나 image를 게시하기 전에 운영 릴리스가 실패한다. GitHub App은 deployment 저장소에만 설치하고 Actions write 권한을 부여한다.

## 운영 dependency 계약

중앙 배포는 PostgreSQL 18 + pgvector 공용 서비스와 Spring session/event Redis에서 분리한 검색 멱등성 전용 Redis를 제공한다.

검색 Redis 계약은 다음과 같다.

```dotenv
SEARCH_IDEMPOTENCY_REDIS_HOST=search-redis
SEARCH_IDEMPOTENCY_REDIS_PORT=6379
SEARCH_IDEMPOTENCY_REDIS_PASSWORD=<central secret>
SEARCH_IDEMPOTENCY_REDIS_DATABASE=0
SEARCH_IDEMPOTENCY_REDIS_SSL_ENABLED=false
```

중앙 Compose는 `redis:8.2-alpine`을 사용하고 password와 AOF를 활성화하며 `/data`를 영속화하고 내부 Docker network에서만 Redis를 노출한다. 애플리케이션 저장소는 로컬 개발 기본값 `127.0.0.1:6380`을 유지하고 운영 환경에서 위 중앙 값으로 덮어쓴다.

개발자 실행 integration 테스트는 운영과 같은 `redis:8.2-alpine`, `pgvector/pgvector:pg18` 서버 버전을 사용한다. 운영 secret이나 persistence까지 재현하지는 않지만 실제 배포 major/minor 버전에 대한 protocol과 repository 동작을 검증한다. PR 자동화에서는 이 서비스들을 기동하지 않는다.

## 배포 동작

중앙 배포는 불변 digest로 비활성 검색 서버 color를 기동하고 readiness 성공 후에만 내부 Nginx upstream을 전환한다. readiness 또는 smoke check가 실패하면 기존 활성 color를 유지한다. 직전 정상 color는 다음 배포 전까지 즉시 rollback할 대상으로 남긴다.

[영문 문서](../../../eng/search-engine/operations/CENTRAL_DEPLOYMENT.md)
