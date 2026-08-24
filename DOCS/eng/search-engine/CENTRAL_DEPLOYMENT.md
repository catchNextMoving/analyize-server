# Central Automated Deployment

## Trigger and sequence

A push to `main` runs `.github/workflows/deploy.yml`. The workflow performs these steps in order:

1. Install the development, vision, and OCR dependencies and run the complete pytest suite.
2. Build the production Docker image for `linux/amd64`.
3. Publish `ghcr.io/catchnextmoving/analyize-server:<commit-sha>` to GHCR.
4. Read and validate the immutable digest returned by the image push.
5. Dispatch the central deployment workflow with the digest-pinned image reference.

The central dispatch is unreachable when dependency installation, tests, image build, image publication, digest validation, or GitHub App token creation fails.

## Central dispatch contract

The workflow invokes `deploy-service.yml` at ref `main` in `catchNextMoving/deployment` through the GitHub Actions `workflow_dispatch` API. It sends:

- `service`: `analyize-server`
- `image`: `ghcr.io/catchnextmoving/analyize-server@sha256:<digest>`
- `source_repository`: `catchNextMoving/analyize-server`
- `source_sha`: the triggering `github.sha`

The cross-repository request uses a short-lived installation token from `actions/create-github-app-token@v2`. `CNT_DEPLOY_APP_ID` is a repository variable, and `CNT_DEPLOY_APP_PRIVATE_KEY` is a repository secret. The token is limited to owner `catchNextMoving` and repository `deployment`. The workflow's `GITHUB_TOKEN` has only `contents: read` and `packages: write` permissions and is not used for the central dispatch.

## Responsibility boundary

This repository builds and publishes the immutable service image and requests deployment. It does not own production-server SSH, self-hosted runners, Docker Compose, PostgreSQL operations, external Nginx, Blue/Green switching, or rollback. The central deployment repository owns those responsibilities.
