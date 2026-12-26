# AGENTS.md

## Change workflow

Every change, however small, goes through this:

1. Open a GitHub issue for it (see `docs/agents/issue-tracker.md`).
2. Work on a branch, never on `main`.
3. Open a PR that closes the issue (`Closes #<n>`).
4. Merge only when every check on the PR passes (`checks.yml`, and `mutants.yml` when it runs). Squash-merge.
5. After a successful merge, delete the branch on GitHub and locally, and switch back to an up-to-date `main`.

## Agent skills

### Issue tracker

Issues are tracked in GitHub Issues, using the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Uses the default labels: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` and one `docs/adr/` at the repo root. See `docs/agents/domain.md`.
