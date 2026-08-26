#!/usr/bin/env bash

set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "Usage: $0 <release-pr-title>" >&2
    exit 2
fi

pr_title="$1"
release_pattern='^release: (v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-beta\.[1-9][0-9]*)?)$'

if [[ ! "$pr_title" =~ $release_pattern ]]; then
    echo "Release PR title must use release: vMAJOR.MINOR.PATCH or release: vMAJOR.MINOR.PATCH-beta.NUMBER." >&2
    exit 1
fi

printf '%s\n' "${BASH_REMATCH[1]}"
