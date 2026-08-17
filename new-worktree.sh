#!/bin/bash
# Create an isolated worktree for one working session.
#
# Two mistakes this exists to prevent, both of which have cost real time:
#
#   1. Branching from `main`. origin/main is an empty "Initial commit" holding
#      only a README, so a worktree cut from it has no project in it at all.
#      The live branch is claude/review-fixes.
#   2. Editing the main checkout. launchd runs both supervisors from there, and
#      two sessions sharing it have already produced a duplicated commit, one
#      session committing another's half-finished files, and a merge conflict.
#
# Usage: ./new-worktree.sh <short-name>

set -euo pipefail

BASE_BRANCH="claude/review-fixes"

mode="create"
if [ "${1:-}" = "--done" ]; then
    mode="done"
    shift
fi

name="${1:-}"
if [ -z "$name" ]; then
    echo "usage: $0 <short-name>          create a worktree" >&2
    echo "       $0 --done <short-name>   remove it, keeping the branch" >&2
    echo "example: $0 caption-rewrite" >&2
    exit 2
fi

if ! [[ "$name" =~ ^[a-z0-9][a-z0-9-]*$ ]]; then
    echo "error: name must be lowercase letters, digits and dashes" >&2
    exit 2
fi

root="$(git rev-parse --show-toplevel)"
# A worktree's toplevel is itself, so resolve to the main checkout either way.
root="$(git -C "$root" rev-parse --path-format=absolute --git-common-dir)"
root="$(dirname "$root")"

path="$root/.claude/worktrees/$name"
branch="claude/$name"

if [ "$mode" = "done" ]; then
    if [ ! -e "$path" ]; then
        echo "error: no worktree at $path" >&2
        exit 1
    fi
    dirty="$(git -C "$path" status --porcelain | wc -l | tr -d ' ')"
    if [ "$dirty" != "0" ]; then
        echo "error: $name has $dirty uncommitted change(s); commit or stash first" >&2
        git -C "$path" status --short >&2
        exit 1
    fi
    unmerged="$(git -C "$root" rev-list --count "$BASE_BRANCH..$branch" 2>/dev/null || echo 0)"
    if [ "$unmerged" != "0" ]; then
        echo "warning: $branch has $unmerged commit(s) not in $BASE_BRANCH" >&2
        echo "the branch is kept, so nothing is lost - merge it when ready" >&2
    fi
    git -C "$root" worktree remove "$path"
    echo "removed $path (branch $branch kept)"
    exit 0
fi

if [ -e "$path" ]; then
    echo "error: $path already exists" >&2
    exit 1
fi
if git -C "$root" show-ref --verify --quiet "refs/heads/$branch"; then
    echo "error: branch $branch already exists" >&2
    exit 1
fi
if ! git -C "$root" show-ref --verify --quiet "refs/heads/$BASE_BRANCH"; then
    echo "error: base branch $BASE_BRANCH not found" >&2
    exit 1
fi

git -C "$root" worktree add -b "$branch" "$path" "$BASE_BRANCH"

# config.py reads env_file=".env" relative to the process's cwd, so a worktree
# without this sees none of the credentials and silently falls back to defaults.
# Symlinked rather than copied: one file, one set of secrets on disk.
ln -sfn "$root/.env" "$path/.env"

cat <<EOF

Worktree ready.

  path    $path
  branch  $branch (from $BASE_BRANCH)
  .env    symlinked to the main checkout

Work here, not in $root - launchd runs the supervisors from there.

Note that runs/ is per-worktree: ledgers, audit logs and captured data written
here do NOT appear in the main checkout's runs/, because those settings are
relative paths resolved against cwd. That is the isolation working; just do not
read one and conclude the other is empty.

When the work is done and green:
  git -C "$root" merge $branch
  ./new-worktree.sh --done $name    # removes the worktree, keeps the branch
EOF
