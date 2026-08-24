# 중앙 자동배포

## 실행 조건과 순서

`main`에 push되면 `.github/workflows/deploy.yml`이 실행된다. Workflow는 다음 작업을 순서대로 수행한다.

1. 개발, vision 및 OCR 의존성을 설치하고 전체 pytest suite를 실행한다.
2. `linux/amd64` 운영 Docker 이미지를 빌드한다.
3. `ghcr.io/catchnextmoving/analyize-server:<commit-sha>`를 GHCR에 게시한다.
4. 이미지 push 결과가 반환한 변경 불가능한 digest를 읽고 검증한다.
5. digest 고정 이미지 주소로 중앙 배포 Workflow를 호출한다.

의존성 설치, 테스트, 이미지 빌드, 이미지 게시, digest 검증 또는 GitHub App token 생성 중 하나라도 실패하면 중앙 배포 호출 단계에 도달하지 않는다.

## 중앙 호출 계약

Workflow는 GitHub Actions `workflow_dispatch` API로 `catchNextMoving/deployment` 저장소 `main` ref의 `deploy-service.yml`을 호출한다. 다음 값을 전달한다.

- `service`: `analyize-server`
- `image`: `ghcr.io/catchnextmoving/analyize-server@sha256:<digest>`
- `source_repository`: `catchNextMoving/analyize-server`
- `source_sha`: 실행을 발생시킨 `github.sha`

저장소 간 요청에는 `actions/create-github-app-token@v2`가 발급한 단기 installation token을 사용한다. `CNT_DEPLOY_APP_ID`는 repository variable이고 `CNT_DEPLOY_APP_PRIVATE_KEY`는 repository secret이다. token의 범위는 owner `catchNextMoving`과 repository `deployment`로 제한한다. Workflow의 `GITHUB_TOKEN`에는 `contents: read`와 `packages: write` 권한만 부여하고 중앙 Workflow 호출에는 사용하지 않는다.

## 책임 경계

이 저장소는 변경 불가능한 서비스 이미지를 빌드·게시하고 배포를 요청한다. 운영 서버 SSH, self-hosted runner, Docker Compose, PostgreSQL 운영, 외부 Nginx, Blue/Green 전환과 롤백은 담당하지 않는다. 이 책임은 중앙 deployment 저장소가 가진다.
