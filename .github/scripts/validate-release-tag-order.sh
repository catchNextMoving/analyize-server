#!/usr/bin/env bash

set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "Usage: $0 <release-tag>" >&2
    exit 2
fi

candidate="$1"
version_pattern='^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-beta\.([1-9][0-9]*))?$'

version_parts() {
    local tag="$1"
    if [[ ! "$tag" =~ $version_pattern ]]; then
        return 1
    fi

    local stability=1
    local beta_number=0
    if [[ -n "${BASH_REMATCH[5]}" ]]; then
        stability=0
        beta_number="${BASH_REMATCH[5]}"
    fi

    printf '%s %s %s %s %s\n' \
        "${BASH_REMATCH[1]}" \
        "${BASH_REMATCH[2]}" \
        "${BASH_REMATCH[3]}" \
        "$stability" \
        "$beta_number"
}

compare_versions() {
    local left="$1"
    local right="$2"
    local left_parts right_parts
    left_parts="$(version_parts "$left")"
    right_parts="$(version_parts "$right")"

    local left_major left_minor left_patch left_stability left_beta
    local right_major right_minor right_patch right_stability right_beta
    read -r left_major left_minor left_patch left_stability left_beta <<< "$left_parts"
    read -r right_major right_minor right_patch right_stability right_beta <<< "$right_parts"

    local left_values=("$left_major" "$left_minor" "$left_patch" "$left_stability" "$left_beta")
    local right_values=("$right_major" "$right_minor" "$right_patch" "$right_stability" "$right_beta")

    for index in "${!left_values[@]}"; do
        if (( 10#${left_values[$index]} > 10#${right_values[$index]} )); then
            printf '1\n'
            return
        fi
        if (( 10#${left_values[$index]} < 10#${right_values[$index]} )); then
            printf '%s\n' '-1'
            return
        fi
    done

    printf '0\n'
}

version_parts "$candidate" > /dev/null

latest=""
while IFS= read -r existing; do
    if ! version_parts "$existing" > /dev/null; then
        continue
    fi
    if [[ -z "$latest" || "$(compare_versions "$existing" "$latest")" == "1" ]]; then
        latest="$existing"
    fi
done < <(git tag --list 'v*')

if [[ -n "$latest" && "$(compare_versions "$candidate" "$latest")" != "1" ]]; then
    echo "Release tag must be newer than the latest existing release tag $latest." >&2
    exit 1
fi

if [[ -n "$latest" ]]; then
    echo "Release tag order is valid: $latest -> $candidate"
else
    echo "Release tag order is valid: first release $candidate"
fi
