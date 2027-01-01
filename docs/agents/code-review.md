# Code review brief

What the reviewer of a change gets and checks. The reviewer is a fresh sub-agent with none of the implementer's context. It works from the sources below, not from the implementer's account of them.

## Inputs

The implementer passes these. The reviewer reads them itself:

- **Requirements**: the issue (`gh issue view <n> --comments`), its acceptance criteria and its "Decisions from design review" comment. If the issue is a ticket, also its parent spec issue.
- **Standards**: `AGENTS.md`, `.claude/rules/testing.md`, `GLOSSARY.md` and the ADRs in `docs/adr/`.
- **The change**: every commit on the branch, `git diff $(git merge-base origin/main HEAD)..HEAD`. Run `git fetch origin main` first. Uncommitted work isn't reviewed, so the implementer commits before asking.

## Rules

- Read-only: don't edit files, commit or move `HEAD`. Report; the implementer fixes.
- Don't re-check what CI enforces: lint, formatting, types, 100% coverage, mutants (on a PR, those of what it changed; the nightly run on `main` checks the rest), `deptry`, the import rules in `.importlinter` and `uv audit`. Do judge what those can't, such as whether a test checks the behaviour, or whether a mutant listed as harmless really is.
- Keep **confirmed defects**, which you can show with a scenario, a quoted line or a command's output, apart from **suggestions**, which are judgement calls.

## What to check

General:

- Requirements: every acceptance criterion and decision is met; nothing asked for is missing or partial.
- Scope: behaviour, options or abstractions nobody asked for.
- Correctness and regressions: what a user would see go wrong, including edge cases the issue doesn't mention.
- Architecture: outside systems behind SetLedger's own interfaces, today the music library (ADR 0005), and tests through public interfaces (ADR 0001).
- Import rules: any change to `.importlinter` is justified. A new module's layer fits what it does, and no rule is loosened just to pass. Nothing gets round the rules with `importlib`, which Import Linter can't see.
- Reading the archive: an operation that only reads takes an `ArchiveReader`, not an `Archive`, and so does what a read-only MCP tool is given. `ArchiveReader` holds only methods that read.
- Types: precise types at module edges; no `Any` or casts that hide unchecked data.
- Errors: expected failures become `SourceError`, or another exception the commands report, with a one-line message and no traceback; unexpected ones aren't swallowed.
- Tests: they would fail if the behaviour broke, use `GLOSSARY.md` terms, and follow `.claude/rules/testing.md`.
- Security and dependencies: a new dependency is needed, declared directly and pinned in `uv.lock`; nothing leaks a secret.
- Performance, where the change could make a run slow, such as extra requests per page.
- Maintainability: needless complexity, duplication or unclear names.
- Compatibility: Python 3.15, on Linux, macOS and Windows. Nothing tests Windows, so read for it.

This project:

- **Spotify responses**: every field read from Spotify JSON is checked before use. A wrongly shaped item gives a `SourceError` naming the item and field, and a wrongly shaped page one that says so, never a crash or a wrong now-playing line. Three nulls are expected: a page's `next` on the last page, an item of null (an unavailable item), and an artist's name (left out, as an empty one is). A page's `next` URL is followed only into `https://api.spotify.com/v1/`.
- **Login and the token**: the token cache stays private to its user (folder `0700`, file `0600`, links refused). No token, code or client ID reaches output, errors or logs. The scope stays read-only, and PKCE needs no client secret.
- **API errors**: `SpotifyException`, `SpotifyOauthError` and `requests` errors each map to a `SourceError` with a useful reason, whatever the shape of Spotify's error body.
- **Rate limits and retries**: spotipy retries on its own and honours `Retry-After`, which can wait silently for a long time (#52). A change must not add an unbounded or silent wait, and any retry it adds is bounded.
- **Timeouts**: Web API requests use spotipy's 5-second timeout; a change keeps it, and gives any new request one. Login's token requests have none yet (#58).
- **Playlist order and integrity**: the track list keeps playlist order across pages, keeps duplicates, drops only episodes, unavailable items and music videos, and loses nothing at a page boundary.
- **Test isolation**: no test touches the network, opens a browser, needs credentials or reads the real token cache. Each test passes in parallel and in random order.
- **Platforms**: paths go through `pathlib` and `platformdirs`; checks that need POSIX modes are skipped on Windows only where Windows protects the file another way; text files are read and written with an explicit encoding.

## Report

Use the Superpowers reviewer's format: strengths, then issues by severity (Critical, Important, Minor), recommendations, the list of behaviours declined to judge, and a verdict. For each issue give:

- **Kind**: confirmed defect or suggestion.
- **Where**: `file:line`.
- **Evidence**: the quoted line, a scenario with its inputs, or command output.
- **Impact**: what goes wrong, and for whom.
- **Fix**: a suggested resolution.
