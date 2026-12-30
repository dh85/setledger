#!/bin/sh
# Have gitleaks look for credentials: in every commit on this branch, or with --staged, in what's about to be committed.
# It fails if gitleaks finds one or can't check properly. It never shows a value, as anyone can read CI's logs.

cd "$(git rev-parse --show-toplevel)" || exit 1

# Gitleaks reads git's diff, and finds nothing in a coloured one, which color.ui=always would give it.
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=color.diff GIT_CONFIG_VALUE_0=false

if [ "$1" = --staged ]; then
    set -- --pre-commit --staged
else
    # Without --diff-merges, git shows no changes for a merge commit.
    set -- --log-opts="--diff-merges=first-parent HEAD"
fi

# Findings go to standard output. When git fails or warns, gitleaks stops reading, says so on standard error, and
# still exits 0, so anything there is a failure.
{ errors=$(gitleaks git . "$@" --config .gitleaks.toml --redact --verbose --no-banner --log-level error 2>&1 >&3); } 3>&1
status=$?
if [ -n "$errors" ]; then
    echo "$errors" >&2
    echo "Gitleaks couldn't check properly." >&2
    exit 1
fi
exit "$status"
