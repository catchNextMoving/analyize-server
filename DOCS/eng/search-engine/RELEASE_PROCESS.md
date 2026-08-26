# Production Release Process

## Branches and deployment approval

- `develop` integrates features and fixes.
- `main` contains only code approved for production release.
- A production release pull request must come from this repository's `develop` branch and target `main`; feature branches and forks cannot trigger a release.
- A user manually merging a correctly titled `develop -> main` release pull request is the final production deployment approval.
- The repository must allow **Create a merge commit** as the only pull-request merge method so release ancestry remains auditable and an invalid merge cannot update `main` before deployment validation.
- The merge must use **Create a merge commit** so release ancestry remains auditable.
- The workflow creates an annotated version tag on the merge commit and starts publication and deployment.
- Do not commit directly to, force-push, or move release tags on `main`.

```text
feature/* or fix/*
        -> PR -> develop
        -> release PR -> main
        -> user merge approval
        -> annotated tag
        -> GHCR image and digest
        -> central deployment
```

## Pull request tests

`.github/workflows/develop-pull-request-test.yml` runs one `개발 브랜치 일반 자동 테스트` check for pull requests targeting `develop`. `.github/workflows/pull-request-test.yml` runs one `운영 브랜치 일반 자동 테스트` check for pull requests targeting `main`. Both install the required test extras, run Ruff lint and format checks, and run `python -m pytest -q -m "not integration and not local_regression"`. PostgreSQL, Redis, and OpenAI are represented by fakes or mocks.

Pull requests targeting `develop` therefore show only the automated-test check. Pull requests targeting `main` additionally run `.github/workflows/release-metadata-validation.yml`, whose check is `배포용 릴리즈 정보 검증`, so main release PRs show exactly two checks. After a main release PR is merged, the release workflow confirms that both check runs succeeded before tagging or deployment.

Automated tests never call paid OpenAI providers. Tests that require the ignored local `testImg` directory use the `local_regression` marker and are explicitly excluded from pull-request automation. Developers run those search and OCR regression checks only when needed with `python -m pytest -q -m local_regression`. Synthetic in-memory image unit tests remain part of the general automated suite because they require no repository image assets or external services.

Tests marked `integration` are also excluded from pull-request automation. Run `python scripts/run_integration_tests.py` from the project virtual environment when validating repository, protocol, or multi-process behavior. The runner starts isolated `redis:8.2-alpine` and `pgvector/pgvector:pg18` containers on random loopback ports, supplies all required environment variables, and removes the containers afterward.

## Version policy

Releases use Semantic Versioning:

- `MAJOR`: incompatible contract change
- `MINOR`: backward-compatible functionality
- `PATCH`: backward-compatible correction
- Beta: `-beta.N` suffix before a stable release

A production release PR title must be exactly one of:

```text
release: vMAJOR.MINOR.PATCH
release: vMAJOR.MINOR.PATCH-beta.N
```

The title version must equal `app.__version__`. The release workflow rejects an existing tag, a version older than or equal to the latest release, or a title/application-version mismatch. A release preparation change therefore updates `app.__version__` and its affected contract tests before opening the main pull request.

## Merge, tag, image, and deployment

After the user merges the main release pull request, `.github/workflows/publish-and-deploy.yml`:

1. verifies that the main PR automated tests and release metadata validation both succeeded;
2. verifies that the PR came from the same repository's `develop` branch;
3. validates the exact PR title, application version, merge commit, and `main` ancestry;
4. fails before tagging when the central deployment GitHub App configuration is missing;
5. creates or safely reuses the annotated tag on that merge commit;
6. reuses the existing digest when both release-version and source-SHA image tags already point to the same image, otherwise builds and publishes one `linux/amd64` image;
7. passes the exact immutable digest to the central deployment workflow.

| Target | Example |
|---|---|
| Application version | `0.1.0-beta.1` |
| Git tag | `v0.1.0-beta.1` |
| Release image tag | `ghcr.io/catchnextmoving/analyize-server:v0.1.0-beta.1` |
| Source image tag | `ghcr.io/catchnextmoving/analyize-server:<source SHA>` |
| Deployed image | `ghcr.io/...@sha256:<digest>` |

The source workflow succeeds only when image publication or verified digest reuse and central workflow dispatch succeed. Verify the central Blue/Green deployment, readiness, and smoke checks separately. Publish a GitHub Release only after operational verification and only when the user explicitly requests it.

## Failure and rollback

- Never move, delete, or reuse a published release tag after a failure.
- A workflow rerun must reuse an existing image digest; it must not rebuild or overwrite an existing release-version or source-SHA image tag.
- Roll back by redeploying the previous healthy image digest through the central deployment process.
- Fix code under a new PATCH or beta version rather than rebuilding an existing version.
- A `main` hotfix must be merged back into `develop`.
