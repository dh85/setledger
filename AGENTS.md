# AGENTS.md

## Change workflow

Every change, however small, goes through this:

1. Open a GitHub issue for it (see `docs/agents/issue-tracker.md`). Dependabot PRs are the exception: the PR is the record.
2. Before implementing an issue, grill it with the `grilling` and `domain-modeling` skills (what `/grill-with-docs` runs; agents can't invoke that one), unless it already has a "Decisions from design review" comment. Post the decisions as that comment.
3. Work on a branch, never on `main`.
4. Open a PR that closes the issue (`Closes #<n>`).
5. Merge only when every check on the PR passes. Squash-merge.
6. After a successful merge, GitHub deletes the branch there. Delete it locally and switch back to an up-to-date `main`.

GitHub enforces the PR, the `checks` and `mutants` statuses, and squash merging on `main`. The issue is up to us.

## Checks

Claude Code runs the first four lines when it stops. CI runs all of them, and `main` requires them.

```sh
uv run ruff check && uv run ruff format --check
uv run ty check
uv run deptry src && uv run deptry tests --exclude '^$' --ignore DEP002,DEP004
uv run pytest --cov                # 100% lines and branches
uv run python scripts/mutants.py   # every mutant caught or listed in tests/harmless_mutants.toml
uv audit --locked --preview-features audit-command
```

## Agent skills

The engineering skills come from a plugin. On a new machine: `claude plugin install mattpocock-skills@claude-plugins-official --scope project`.

### Issue tracker

Issues are tracked in GitHub Issues, using the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Uses the default labels: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` and one `docs/adr/` at the repo root. See `docs/agents/domain.md`.
