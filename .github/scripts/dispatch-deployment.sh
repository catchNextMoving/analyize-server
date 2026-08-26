#!/usr/bin/env bash

set -euo pipefail

if [[ $# -ne 4 ]]; then
    echo "Usage: $0 <service> <image@digest> <source-repository> <source-sha>" >&2
    exit 2
fi

service="$1"
image="$2"
source_repository="$3"
source_sha="$4"

if [[ ! "$image" =~ @sha256:[0-9a-f]{64}$ ]]; then
    echo "Deployment image must be pinned by sha256 digest: $image" >&2
    exit 1
fi
if [[ ! "$source_sha" =~ ^[0-9a-f]{40}$ ]]; then
    echo "Source SHA must be a full 40-character commit SHA: $source_sha" >&2
    exit 1
fi

payload_file="${RUNNER_TEMP}/deploy-${service}-payload.json"
jq -n \
    --arg service "$service" \
    --arg image "$image" \
    --arg source_repository "$source_repository" \
    --arg source_sha "$source_sha" \
    '{
      ref: "main",
      inputs: {
        service: $service,
        image: $image,
        source_repository: $source_repository,
        source_sha: $source_sha
      }
    }' > "$payload_file"

gh api \
    --method POST \
    -H "Accept: application/vnd.github+json" \
    -H "X-GitHub-Api-Version: 2022-11-28" \
    /repos/catchNextMoving/deployment/actions/workflows/deploy-service.yml/dispatches \
    --input "$payload_file"
