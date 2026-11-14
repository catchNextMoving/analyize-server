# Production Release Process

## Branches and deployment approval

- `develop` integrates features and fixes.
- `main` contains only code approved for production release.
- A production release pull request must come from this repository's `develop` branch and target `main`; feature branches and forks cannot trigger a release.
- A user manually merging a correctly titled `develop -> main` release pull request is the final production deployment approval.
- A release pull request must be merged with GitHub's `Create a merge commit`. Squash and rebase merges do not trigger an authorized release.
- The workflow creates an annotated version tag on the commit applied to `main` by GitHub and starts publication and deployment.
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

Both test jobs pin their runner to `ubuntu-24.04`, which has an `actions/setup-python` build for the pinned Python `3.14.4`. Runner upgrades must check Python artifact availability before changing the operating-system version.

`.github/workflows/develop-pull-request-test.yml` runs one `개발 브랜치 일반 자동 테스트` check for pull requests targeting `develop`. `.github/workflows/pull-request-test.yml` runs one `운영 브랜치 일반 자동 테스트` check for pull requests targeting `main`. Both use pinned uv to install the exact development, vision, and OCR dependency set from `uv.lock` with `uv sync --frozen --extra dev --extra vision --extra ocr`, run Ruff lint and format checks, and run `uv run --frozen pytest -q -m "not integration and not local_regression"`. PostgreSQL, Redis, and OpenAI are represented by fakes or mocks.

Pull requests targeting `develop` therefore show only the automated-test check. Open pull requests targeting `main` additionally run `.github/workflows/release-metadata-validation.yml`, whose check is `배포용 릴리즈 정보 검증`, so main release PRs show exactly two checks. Edits made after a pull request is closed or merged skip this validation because the release tag may already exist by then. After a main release PR is merged, the release workflow confirms that both pre-merge check runs succeeded before tagging or deployment.

Automated tests never call paid OpenAI providers. Tests that require the ignored local `testImg` directory use the `local_regression` marker and are explicitly excluded from pull-request automation. After the frozen development sync, developers run those search and OCR regression checks only when needed with `uv run --frozen pytest -q -m local_regression`. Synthetic in-memory image unit tests remain part of the general automated suite because they require no repository image assets or external services.

Tests marked `integration` are also excluded from pull-request automation. After the frozen development sync, run `uv run --frozen python scripts/run_integration_tests.py` when validating repository, protocol, or multi-process behavior. The runner starts isolated `redis:8.2-alpine` and `pgvector/pgvector:pg18` containers on random loopback ports, supplies all required environment variables, and removes the containers afterward.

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

The release workflow rejects an existing tag or a version older than or equal to the latest release. The release tag and container image version are derived from the pull request title. The publish job passes that version through the `RELEASE_VERSION` Docker build argument, and the resulting container reports the same value from its root, health, readiness, and OpenAPI metadata.

## Release pull request description

Before creating or updating a production release PR, inspect the actual `main...develop` diff and the merged PRs included in that range. The PR description must summarize the real release contents rather than repeat generic release wording or a chronological commit log.

Describe each applicable category and omit categories with no content:

- added functionality;
- fixed bugs;
- contract or externally observable behavior changes;
- operational, configuration, migration, or deployment changes.

## Merge, tag, image, and deployment

After the user merges the main release pull request, `.github/workflows/publish-and-deploy.yml`:

1. verifies that the main PR automated tests and release metadata validation both succeeded;
2. verifies that the PR came from the same repository's `develop` branch;
3. validates the exact PR title and `main` ancestry, then verifies that the release commit has the `develop` head as its second parent;
4. fails before tagging when the central deployment GitHub App configuration is missing;
5. creates or safely reuses the annotated tag on that release commit;
6. reuses the existing digest when both release-version and source-SHA image tags already point to the same image, otherwise builds and publishes one `linux/amd64` image;
7. passes the exact immutable digest to the central deployment workflow.

| Target | Example |
|---|---|
| Runtime health version | `0.1.0-beta.1` |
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
