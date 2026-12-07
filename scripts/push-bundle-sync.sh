#!/usr/bin/env bash
# Commit staged bundle changes, preserving concurrent updates on the target branch.
set -euo pipefail
export LC_ALL=C

branch=${1:?Usage: push-bundle-sync.sh BRANCH}
max_attempts=3

git config user.name 'Openshift-AI DevOps'
git config user.email 'openshift-ai-devops@redhat.com'
git commit -m 'Sync changes from source repo'

for ((attempt = 1; attempt <= max_attempts; attempt++)); do
    echo "Bundle sync push attempt $attempt/$max_attempts"
    git fetch --no-tags origin "refs/heads/$branch"
    if ! git rebase FETCH_HEAD; then
        echo 'Concurrent changes conflict with the bundle sync; refusing to push.' >&2
        git rebase --abort
        exit 1
    fi

    if output=$(git push --porcelain origin "HEAD:refs/heads/$branch" 2>&1); then
        printf '%s\n' "$output"
        exit 0
    fi
    printf '%s\n' "$output" >&2

    # Retry only a stale branch, not permission, branch-protection or network errors.
    if ! grep -Eq '\[rejected\].*\((fetch first|non-fast-forward)\)' <<< "$output"; then
        exit 1
    fi
done

echo "Remote branch kept changing; giving up after $max_attempts push attempts." >&2
exit 1
