# 운영 릴리스 절차

## 브랜치와 배포 승인

- `develop`은 기능과 수정사항을 통합한다.
- `main`은 운영 릴리스가 승인된 코드만 보관한다.
- 운영 릴리스 PR은 반드시 이 저장소의 `develop`에서 `main`으로 보내야 하며 feature branch와 fork는 릴리스를 시작할 수 없다.
- 사용자가 올바른 제목의 `develop -> main` 릴리스 PR을 수동으로 머지하는 것을 최종 운영 배포 승인으로 간주한다.
- 릴리스 PR은 GitHub의 `Create a merge commit`으로 머지해야 한다. squash와 rebase merge는 승인된 릴리스를 시작하지 않는다.
- Workflow는 GitHub가 `main`에 반영한 commit에 annotated version tag를 만들고 이미지 게시와 배포를 시작한다.
- `main`과 릴리스 tag에 직접 commit하거나 force push하지 않고, 게시한 tag를 이동하지 않는다.

```text
feature/* 또는 fix/*
        -> PR -> develop
        -> 릴리스 PR -> main
        -> 사용자 머지 승인
        -> annotated tag
        -> GHCR 이미지와 digest
        -> 중앙 배포
```

## PR 자동 테스트

두 테스트 작업은 고정된 Python `3.14.4`의 `actions/setup-python` 배포 파일이 있는 `ubuntu-24.04` 실행 환경을 사용한다. 실행 환경의 운영체제를 올리기 전에 해당 Python 버전의 배포 파일 제공 여부를 확인한다.

`.github/workflows/develop-pull-request-test.yml`은 `develop` 대상 PR에서 `개발 브랜치 일반 자동 테스트` check 하나를 실행한다. `.github/workflows/pull-request-test.yml`은 `main` 대상 PR에서 `운영 브랜치 일반 자동 테스트` check 하나를 실행한다. 두 Workflow 모두 고정된 uv로 `uv.lock`의 정확한 development, vision, OCR dependency 집합을 `uv sync --frozen --extra dev --extra vision --extra ocr`로 설치하고 Ruff lint·format 검사와 `uv run --frozen pytest -q -m "not integration and not local_regression"`을 실행하며 PostgreSQL, Redis, OpenAI는 fake 또는 mock으로 대체한다.

따라서 `develop` 대상 PR에는 자동 테스트 하나만 표시된다. 열려 있는 `main` 대상 PR에는 `.github/workflows/release-metadata-validation.yml`의 `배포용 릴리즈 정보 검증`이 추가되어 정확히 두 항목만 표시된다. PR이 닫히거나 머지된 뒤의 편집은 이미 릴리스 tag가 생성되었을 수 있으므로 이 검증을 건너뛴다. main 릴리스 PR이 머지되면 릴리스 Workflow가 머지 전 두 check run의 성공을 다시 확인한 뒤 tag 생성과 배포를 진행한다.

자동 테스트에서는 유료 OpenAI provider를 호출하지 않는다. Git에서 제외한 로컬 `testImg` 디렉터리가 필요한 테스트에는 `local_regression` marker를 사용하고 PR 자동화에서 명시적으로 제외한다. 개발자는 frozen development sync 이후 검색·OCR 회귀 확인이 필요할 때만 `uv run --frozen pytest -q -m local_regression`으로 실행한다. 저장소 이미지 자산이나 외부 서비스가 필요 없는 in-memory 합성 이미지 단위 테스트는 일반 자동 테스트에 계속 포함한다.

`integration` marker 테스트도 PR 자동화에서 제외한다. Frozen development sync 이후 repository, protocol, multi-process 동작을 검증할 때 `uv run --frozen python scripts/run_integration_tests.py`를 실행한다. 실행기는 random loopback port에 격리된 `redis:8.2-alpine`, `pgvector/pgvector:pg18` container를 기동하고 필수 환경변수를 주입하며 종료 시 container를 제거한다.

## 버전 정책

릴리스는 Semantic Versioning을 사용한다.

- `MAJOR`: 호환되지 않는 contract 변경
- `MINOR`: 하위 호환 기능 추가
- `PATCH`: 하위 호환 수정
- Beta: 정식 릴리스 전 `-beta.N` suffix

운영 릴리스 PR 제목은 다음 중 하나여야 한다.

```text
release: vMAJOR.MINOR.PATCH
release: vMAJOR.MINOR.PATCH-beta.N
```

기존 tag이거나 최신 릴리스보다 같거나 낮은 버전은 Workflow가 거절한다. 릴리스 tag와 컨테이너 이미지 버전은 PR 제목에서 결정한다. 이미지 게시 job은 해당 버전을 `RELEASE_VERSION` Docker build argument로 전달하며, 생성된 컨테이너의 root, health, readiness, OpenAPI metadata도 같은 값을 반환한다.

## 릴리스 PR 설명

운영 릴리스 PR을 생성하거나 갱신하기 전에 실제 `main...develop` diff와 해당 범위에 포함된 병합 PR을 확인한다. PR 설명에는 일반적인 릴리스 문구나 시간순 commit 기록이 아니라 실제 릴리스 내용을 요약해야 한다.

다음 분류 중 해당되는 내용을 구체적으로 작성하고 내용이 없는 분류는 생략한다.

- 추가된 기능
- 수정된 버그
- 계약 또는 외부에서 관찰 가능한 동작 변경
- 운영, 설정, migration 또는 배포 변경

## 머지, tag, 이미지와 배포

사용자가 main 릴리스 PR을 머지하면 `.github/workflows/publish-and-deploy.yml`이 다음을 수행한다.

1. main PR 자동 테스트와 릴리스 메타데이터 검증이 모두 성공했는지 확인한다.
2. PR이 같은 저장소의 `develop`에서 시작됐는지 검증한다.
3. 정확한 PR 제목과 `main` ancestry를 검증한 뒤 릴리스 commit의 두 번째 parent가 `develop` head인지 확인한다.
4. 중앙 배포 GitHub App 설정이 없으면 tag 생성 전에 실패한다.
5. 릴리스 commit에 annotated tag를 생성하거나 같은 commit의 올바른 기존 tag를 안전하게 재사용한다.
6. 릴리스 버전과 source SHA image tag가 이미 같은 image를 가리키면 기존 digest를 재사용하고, 둘 다 없을 때만 `linux/amd64` image를 빌드·게시한다.
7. 정확한 불변 digest를 중앙 배포 Workflow에 전달한다.

| 대상 | 예시 |
|---|---|
| 런타임 health 버전 | `0.1.0-beta.1` |
| Git tag | `v0.1.0-beta.1` |
| 릴리스 이미지 tag | `ghcr.io/catchnextmoving/analyize-server:v0.1.0-beta.1` |
| 소스 이미지 tag | `ghcr.io/catchnextmoving/analyize-server:<source SHA>` |
| 실제 배포 이미지 | `ghcr.io/...@sha256:<digest>` |

소스 Workflow는 image 게시 또는 검증된 기존 digest 재사용과 중앙 Workflow 호출이 모두 성공해야 성공한다. 중앙 Blue/Green 배포, readiness와 smoke check는 별도로 확인한다. GitHub Release는 운영 확인 후 사용자가 명시적으로 요청한 경우에만 게시한다.

## 실패와 롤백

- 실패 후에도 게시한 릴리스 tag를 이동·삭제·재사용하지 않는다.
- Workflow 재실행은 기존 image digest를 재사용해야 하며 기존 릴리스 버전이나 source SHA image tag를 다시 빌드하거나 덮어쓰지 않는다.
- 중앙 배포 절차에서 직전 정상 image digest를 다시 배포해 롤백한다.
- 기존 버전을 다시 빌드하지 않고 새로운 PATCH 또는 beta 버전으로 수정한다.
- `main` hotfix는 `develop`에도 다시 반영한다.
