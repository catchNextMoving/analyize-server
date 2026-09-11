# Central Deployment Integration

The source repository owns tests, the application image, GHCR publication, and the central workflow request. The `catchNextMoving/deployment` repository owns production Compose assets, secrets, Nginx switching, Blue/Green orchestration, readiness, smoke checks, and rollback.

## Source-to-central contract

After an approved main release pull request is merged, the source workflow dispatches `catchNextMoving/deployment/.github/workflows/deploy-service.yml` with:

| Input | Contract |
|---|---|
| `service` | `analyize-server` |
| `image` | `ghcr.io/catchnextmoving/analyize-server@sha256:<digest>` |
| `source_repository` | GitHub `owner/name` for this repository |
| `source_sha` | Full 40-character SHA applied to `main` by the release PR merge |

The dispatch is enabled only when both repository settings exist:

- Actions variable `CNT_DEPLOY_CLIENT_ID` containing the GitHub App Client ID
- Actions secret `CNT_DEPLOY_APP_PRIVATE_KEY`

Both settings are mandatory. If either is absent, the production release fails before creating the release tag or publishing the image. The GitHub App is installed only on the deployment repository with Actions write permission.

## Runtime dependency contract

The central deployment provides one shared PostgreSQL 18 + pgvector service and a dedicated search idempotency Redis independent of the Spring session/event Redis.

The search Redis contract is:

```dotenv
SEARCH_IDEMPOTENCY_REDIS_HOST=search-redis
SEARCH_IDEMPOTENCY_REDIS_PORT=6379
SEARCH_IDEMPOTENCY_REDIS_PASSWORD=<central secret>
SEARCH_IDEMPOTENCY_REDIS_DATABASE=0
SEARCH_IDEMPOTENCY_REDIS_SSL_ENABLED=false
```

Central Compose uses `redis:8.2-alpine`, requires a password, enables AOF, persists `/data`, and exposes Redis only on the internal Docker network. The application repository keeps `127.0.0.1:6380` as its local-development default; the production environment overrides it with the central values above.

Developer-run integration tests use `redis:8.2-alpine` and `pgvector/pgvector:pg18`, matching the deployed server versions. They do not reproduce production secrets or persistence, but they verify protocol and repository behavior against the deployed major/minor versions. Pull-request automation does not start these services.

## Deployment behavior

The central deployment starts the inactive search-server color with the immutable digest, waits for readiness, and switches the internal Nginx upstream only after success. A failed readiness or smoke check keeps the active color unchanged. The previous healthy color remains available as the immediate rollback target until the next deployment.

[Korean counterpart](../../../ko/search-engine/operations/CENTRAL_DEPLOYMENT_ko.md)
