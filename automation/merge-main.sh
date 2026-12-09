#!/usr/bin/env bash
# Bring an automated product branch up to date with main. GitHub runs no pull_request
# workflows while a PR conflicts with its base, so a conflicting product PR would wait for
# required checks that never start.
#
# Product branches add data/products/<new id>/ and edit automation/backlog.yaml, where
# parallel branches touch neighbouring lines. In the backlog, main's side of a conflicting
# hunk wins (it only holds hints for the agent); the branch's other backlog edits stay.
# Any other conflict is left for a human: the merge is aborted, the conflicting files are
# printed and the script exits 1.
#
# Usage: automation/merge-main.sh "<commit message>"   (needs git user.name/user.email)
# Stdout carries only the conflicting files; git's own messages go to stderr.
set -euo pipefail
msg=${1:?usage: merge-main.sh "<commit message>"}
git fetch -q origin main
git merge-base --is-ancestor origin/main HEAD && exit 0
git merge -q --no-edit -m "$msg" origin/main >&2 && exit 0
files=$(git diff --name-only --diff-filter=U)
git merge --abort >&2
if [ "$files" = "automation/backlog.yaml" ]; then
  git merge -q --no-edit -X theirs -m "$msg" origin/main >&2
  exit 0
fi
echo "$files"
exit 1
