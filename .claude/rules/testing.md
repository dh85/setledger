---
paths:
  - "src/**"
  - "tests/**"
---

# Testing

Coverage, mutation testing, lint and types are enforced by the checks. These are the calls they can't make.

- Change behaviour test-first (with the `mattpocock-skills:tdd` skill when installed). If that isn't feasible, say why.
- Test through public interfaces (ADR 0001): the command line, `main(argv, library=...)` and the deprecated `spotify_playlist(argv, library=...)`; the operations in `setledger.operations`; the MCP server's tools, called in-process through the SDK's `Client`; opening the archive with `open_archive`; the music library interface; the Spotify and Apple Music adapters' `playlists` and `items`, and the Apple Music adapter's `connect`; the JSON API module's `JsonApi`. Never test private names.
- Test most behaviour through the operations, with `FakeMusicLibrary` and a real archive in `tmp_path`, answering their questions directly. Keep the command-line tests to prompts, exit codes and messages, and the MCP tests to tool names, inputs, results and refusals.
- Pick the test for the behaviour: a unit test for one rule, a property test (`hypothesis`) for what must hold for every input, a command-line test end to end.
- A test that generates sequences of operations gets `@pytest.mark.generates_sequences`, which leaves it out of every mutation run, so that a mutant's result doesn't depend on which sequences were generated. Example tests must still catch every mutant: one that only such a test catches needs an example test, not an entry in `tests/harmless_mutants.toml`.
- A test that starts real mutation runs gets `@pytest.mark.starts_mutation_runs`, which leaves it out unless `-m starts_mutation_runs` asks for it. Any other `-m` replaces that default, so one that could pick up these tests needs `and not starts_mutation_runs`.
- Check exact wording only in files ending `_screens.py`. Elsewhere, check names, counts and results.
- Use `GLOSSARY.md` terms in test names and data.
- A `# pragma: no cover` or an entry in `tests/harmless_mutants.toml` needs a reason a reader can check. Only add a mutant if no user could notice the change, and say so in the PR.
- Tests run in parallel and in random order: each sets up everything it needs, with `tmp_path` and `monkeypatch`.
- An open bug gets a strict `xfail` in `tests/test_known_bugs.py` with its issue number.

## Random sequences

The tests marked `generates_sequences` are the state machine (`tests/test_state_machine.py`), which checks the archive's core rules after every step, and the interrupted import (`tests/test_interrupted_import.py`). The normal run tries a few cases, always the same ones on CI.

- **Add a step to the state machine** with any new operation that changes the archive, or any new way an existing one can change it, such as a new answer to an import's question. The step updates the test's own record of what the archive should hold, never by reading that from the archive. When a change alters a core rule on purpose, update the check with it. Then run with `--hypothesis-show-statistics` to see that sequences often reach the new step's interesting cases.
- **Do the longer run** before a risky change to how the archive is stored or matched: `uv run python scripts/random_sequences.py` (`mise run random-sequences`) tries new cases on every core for about 10 minutes, or for `--minutes <n>`. CI does the same every night, on Linux, and runs any test with the mark.
- **When either finds a failure**, its log shows the shortened sequence, which Hypothesis can take about 5 minutes to find, and a `@reproduce_failure(...)` line. To run that sequence again, check out the commit that failed and put the line above the test function or, for the state machine, above `class _SetLedger`. It works only while the tests that generate the sequence stay as they were, and it fails with `DidNotReproduce` once the sequence passes. Never commit it.
- **When it's a bug in SetLedger**, open an issue with the shortened sequence. Add the sequence as an example test through the operations: a strict `xfail` in `tests/test_known_bugs.py` until the bug is fixed, and an ordinary test after. If the tests would keep running into it, have them allow for it, with the issue's number, and say in the issue to remove that with the fix.
- **When the test itself is wrong**, fix the test, in an issue of its own.

## The JSON API module

- Only `src/setledger/json_api.py` imports `httpx2`, which `uv run lint-imports` checks. Its own rules, such as timeouts, retries, rate limits, refused links and what's logged, are tested once, in `tests/test_json_api.py`.
- Test it with `httpx2.MockTransport` and a replaced `wait`, so that no test touches the network or sleeps.

## Apple Music (ADR 0005)

- A rule only Apple Music has goes in `tests/music_library/`, in the `test_apple_music_*.py` file for its subject.
- Test the adapter over HTTP, with the fake in `tests/apple_music_json.py`. Use made-up data only, never a real library's.
- Test the key and the login through `connect`, with the `apple_login` fixture, which makes up a key and plays the browser. The page's own JavaScript isn't tested, as MusicKit JS can't run here: the maintainer tries it by hand.

## Spotify (ADR 0005)

- Only `src/setledger/spotify.py` imports `spotipy`, which `uv run lint-imports` checks. Other code and its tests use `FakeMusicLibrary` (`tests/support.py`).
- A rule the rest of SetLedger relies on goes in `tests/music_library/test_music_library_contract.py`, which runs against every adapter. A rule for something a provider doesn't have, such as an episode in Apple Music, leaves its adapter out. A rule only Spotify has goes in `tests/music_library/`, in the `test_spotify_*.py` file for its subject.
- Test the Spotify adapter over HTTP with `responses` and `tests/spotify_json.py`. Never mock `spotipy` objects.
- No test touches the network, opens a browser, needs credentials or reads the real token cache.
- `pytest-socket` blocks the network while a test runs, name lookups through `getaddrinfo` and `gethostbyname` included (`--disable-socket` in `pyproject.toml`). A test that needs a connection to its own machine, or runs an asyncio event loop, gets `pytest.mark.allow_hosts(["127.0.0.1", "::1"])` with the reason. Only `connect` is checked there: name lookups, UDP and `connect_ex` aren't blocked. Never use `enable_socket` or `socket_enabled`.
- The block doesn't reach other processes a test starts, code run on import or a fixture's cleanup, so check yourself that they stay off the network.
