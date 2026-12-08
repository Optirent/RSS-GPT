#!/usr/bin/env bash
set -euo pipefail

expected_commit=$(git rev-parse HEAD)
gh api --method POST "repos/$GITHUB_REPOSITORY/pages/builds"
for attempt in $(seq 1 60); do
  build=$(gh api "repos/$GITHUB_REPOSITORY/pages/builds/latest")
  build_commit=$(jq -r .commit <<< "$build")
  build_status=$(jq -r .status <<< "$build")
  if [ "$build_commit" = "$expected_commit" ] && [ "$build_status" = "built" ]; then
    echo "Published $expected_commit"
    exit 0
  fi
  if [ "$build_commit" = "$expected_commit" ] && [ "$build_status" = "errored" ]; then
    jq .error <<< "$build"
    exit 1
  fi
  sleep 5
done
echo "Pages publication was not confirmed within five minutes."
exit 1
