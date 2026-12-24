#!/usr/bin/env bash
# Propose a generated formula to the tap. Safe to run again for the same release.
# Usage: RELEASE_TAG=vX.Y.Z TAP_REPO=owner/homebrew-name open_homebrew_pull_request.sh FORMULA TAP
set -euo pipefail

formula="$1"
tap="$2"
version="${RELEASE_TAG#v}"
branch="ethernity-$version"

current="$(grep -m1 -E '^ *url ' "$tap/Formula/ethernity.rb" |
  sed -nE 's|.*/v([0-9]+\.[0-9]+\.[0-9]+)[/.].*|\1|p')"
if [[ -z "$current" ]]; then
  echo "cannot read the version in the tap's formula" >&2
  exit 1
fi
if [[ "$current" == "$version" ]]; then
  echo "The tap already has ethernity $version."
  exit 0
fi
if [[ "$(printf '%s\n' "$current" "$version" | sort -V | tail -n 1)" == "$current" ]]; then
  echo "the tap has ethernity $current, which is newer than $version" >&2
  exit 1
fi

cp "$formula" "$tap/Formula/ethernity.rb"
git -C "$tap" switch --create "$branch"
git -C "$tap" add Formula/ethernity.rb
git -C "$tap" \
  -c user.name="github-actions[bot]" \
  -c user.email="41898282+github-actions[bot]@users.noreply.github.com" \
  commit --message "ethernity $version"
git -C "$tap" push --force origin "$branch"

open="$(gh pr list --repo "$TAP_REPO" --head "$branch" --state open --json url --jq '.[].url')"
if [[ -n "$open" ]]; then
  echo "Updated $open"
  exit 0
fi
gh pr create --repo "$TAP_REPO" --base master --head "$branch" \
  --title "ethernity $version" \
  --body "Formula for [Ethernity $version](https://github.com/$GITHUB_REPOSITORY/releases/tag/$RELEASE_TAG).

When \`brew test-bot\` passes, run the \`brew pr-pull\` workflow with this pull request's number. Do not use the merge button: it skips the bottles."
