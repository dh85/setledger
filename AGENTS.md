# AGENTS.md

## Change workflow

Every change gets a GitHub issue (see `docs/agents/issue-tracker.md`) and its own branch, never `main`. Dependabot PRs are the exception: the PR is the record. Size the rest to the change:

| Tier        | The change                                                                          | Requirements step                                    |
| ----------- | ----------------------------------------------------------------------------------- | ---------------------------------------------------- |
| Trivial     | Docs, a dependency bump, or a one-line fix whose behaviour the issue already states | The issue is enough                                  |
| Standard    | One behaviour or bug                                                                | Grill the issue                                      |
| Substantial | Several behaviours, a new module or seam, or a change to an ADR or `GLOSSARY.md`   | Grill with docs, write a spec, split it into tickets |

When in doubt, take the higher tier.

1. **Requirements.** To grill an issue, use the `grilling` and `domain-modeling` skills, then post the decisions as a "Decisions from design review" comment. Skip this if the issue already has one. For a substantial change, the maintainer runs `/grill-with-docs`, `/to-spec` (a spec issue) and `/to-tickets` (one sub-issue per independently verifiable slice). Without a spec, ask the maintainer to run them.
2. **Implement** test-first with `tdd` when the change has behaviour to test, following `.claude/rules/testing.md`. The maintainer starts a ticket with `/implement #<n>`. For a bug, find the root cause with `systematic-debugging` before changing code.
3. **Review.** Commit, then have a fresh sub-agent (not a fork) review the branch through Superpowers' `requesting-code-review`, with the brief in `docs/agents/code-review.md`. Weigh what it reports with `receiving-code-review`. Fix every confirmed defect, and every Critical or Important issue that holds up; for one you leave, give the reason in the PR body. Review again after any later commit, unless it only changes wording; then say in the PR that it wasn't reviewed again. This is self-review by an agent, not independent human review (see #39).
4. **Verify.** Run the checks below, then use `verification-before-completion`: a claim that work is done or passing cites this run's output.
5. **PR.** Open a PR that closes the issue (`Closes #<n>`). Its body gives the review's verdict, the findings fixed and those left with reasons, and the checks run.
6. **Merge** when every check on the PR passes and step 3's review covers every commit since, apart from those the PR names as changing only wording. Squash-merge, from the branch.
7. **Clean up.** GitHub deletes the branch after the merge. Delete it locally and switch back to an up-to-date `main`.

GitHub enforces the PR, the `checks` and `mutants` statuses, and squash merging on `main`. The rest is up to us.

## Checks

CI runs all of these, and `main` requires them, though on a pull request its mutation run is the `--pull-request` one below, and the mutation script's tests run only when they're needed. CI tests only Linux, so run them on a Mac before opening one and after every later commit, with `--pull-request` for the mutation run after a later commit: those runs are the only macOS check. Nothing tests Windows, but keep the code and tests that allow for it.

```sh
uv run ruff check && uv run ruff format --check
uv run ty check
uv run deptry src && uv run deptry tests --exclude '^$' --ignore DEP002,DEP004
uv run lint-imports                          # which code may import which
uv run pytest --cov                          # 100% lines and branches
uv run python scripts/mutants.py             # every mutant caught or listed in tests/harmless_mutants.toml
uv run pytest -m starts_mutation_runs        # the mutation script's own tests, only when a file listed below changed
uv run python scripts/smoke.py               # the built wheel, installed: its commands, MCP server and migrations
uv audit --locked --preview-features audit-command
uv run python scripts/secret_rules.py        # .gitleaks.toml catches made-up credentials
scripts/secret_scan.sh                       # no credential in any commit on the branch
shellcheck scripts/*.sh .githooks/* && actionlint   # the shell scripts and the GitHub Actions workflows
```

`.importlinter` holds the import rules, each with its reason. When one fails, fix the import, or ask the maintainer if the rule looks wrong. Never loosen a rule or add an exception just to pass. A new top-level module, or a new one in `operations`, fails until you give it a layer there. Nothing fails for a new outside library, so give it an owner there when you add it.

When gitleaks finds something, in the pre-commit hook or in CI:

- **A real credential that was pushed** is public, even once removed. Tell the maintainer at once, as only they can revoke or replace it, and do nothing else first. Then remove it from the code, and rewrite the PR's branch without it, since CI scans every commit. Rewrite any other history only if the maintainer decides to.
- **A real credential that wasn't pushed**: take it out of the change, and out of any local commit that has it.
- **A false alarm**: ask the maintainer before excusing it, with a `gitleaks:allow` comment on its line that gives the reason. The comment has to be in the commit that added the line, as CI scans each commit, so if that's already made, rewrite the PR's branch. Never excuse a folder, `tests/` included.
- **A credential already in `main`'s history**, which can't be rewritten or given a comment: once it's revoked, and with the maintainer's approval, list its exact fingerprint in `.gitleaksignore`. Use that file for nothing else.

Never commit with `--no-verify`. If the hook says gitleaks is missing, run `mise install gitleaks`. Gitleaks reads only file changes, so keep credentials out of commit messages, issues and PRs too.

If shellcheck or actionlint is missing, run `mise install aqua:rhysd/actionlint shellcheck`. Without shellcheck, actionlint skips the shell in the workflows and still passes, so don't run it alone. When either finds something, fix it. If it's a false alarm, ask the maintainer before excusing it: for shellcheck, with a `# shellcheck disable=<code>` comment that gives the reason, and for actionlint's own rules, with an entry in `.github/actionlint.yaml` that does.

`uv run pytest --cov` leaves out the tests of `scripts/mutants.py`, as they start real mutation runs, which is slow. Run them when `scripts/mutants.py`, `tests/mutation_runs.py`, `tests/test_mutants_script.py`, `pyproject.toml`, `uv.lock`, `mise.toml` or `.github/workflows/checks.yml` changed. CI does the same on a pull request, and runs them on every push to `main`. The list is in `checks.yml` too: keep them the same.

There are four mutation runs. All leave out tests marked `generates_sequences` (see `.claude/rules/testing.md`):

- **While working**, `scripts/mutants.py --changed` gives quick feedback. It retests only the mutants of functions whose own code changed since the last run, and those not caught then, apart from the harmless ones. It leaves changes to tests, test helpers, `pyproject.toml` and `uv.lock` for the next of the runs below, so it doesn't notice a test that no longer catches what it did. It leaves them any mutant that took too long too, as it may not be caught.
- **Before opening a PR**, `scripts/mutants.py` with no option tests every mutant from a clean start, in a few minutes. Only this finds another function's mutant that the change let survive, which the PR's CI would miss. Do it again after a later commit that changes a lot of code.
- **After every later commit**, `--pull-request` is the run a PR's CI does. It keeps the last run's results, and retests what `--changed` does and what that left. It also retests the mutants that a changed or removed test caught, every mutant a test file covers when anything else in it changed, such as a helper or an import, and every mutant when `pyproject.toml`, `uv.lock` or a test helper changed.
- **Every night**, CI runs every mutant on `main`. It also does so after a merge that changes a file that makes the next PR retest every mutant, such as `uv.lock` or `tests/support.py`.

Markdown, YAML, `.claude/hooks/*.py`, `scripts/benchmark.py`, `scripts/secret_rules.py` and `scripts/smoke.py` can't change a mutant's result, so these need no mutation run:

- **A PR that changes nothing else**, locally or on CI. A change to `mutants.yml` still runs it on CI, to try the workflow out.
- **A later commit**, locally, when nothing else changed since the last full or `--pull-request` run that passed. A `--changed` run doesn't count, as it leaves some mutants untested.

The other checks still apply.

The nightly run finds what the others missed, such as a mutant that survives only once two PRs are merged. When it fails, fix `main` first. The first run on a machine has nothing to start from, so it runs every mutant.

## Agent skills

The skills come from two plugins: Matt Pocock's skills for planning and building, Superpowers for review, debugging and verification. The README's Development section says how to install them, and `CLAUDE.md` which skills stand in for overlapping ones.

### Issue tracker

Issues are tracked in GitHub Issues, using the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Uses the default labels: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` and one `docs/adr/` at the repo root. See `docs/agents/domain.md`.
