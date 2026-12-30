---
paths:
  - "src/**"
  - "tests/**"
---

# Testing

Coverage, mutation testing, lint and types are enforced by the checks. These are the calls they can't make.

- Change behaviour test-first (with the `mattpocock-skills:tdd` skill when installed). If that isn't feasible, say why.
- Test through public interfaces (ADR 0001): the command line, `main(argv, library=...)` and the deprecated `spotify_playlist(argv, library=...)`; the operations in `setledger.operations`; the MCP server's tools, called in-process through the SDK's `Client`; opening the archive with `open_archive`; the music library interface; the Spotify adapter's `playlists` and `items`. Never test private names.
- Test most behaviour through the operations, with `FakeMusicLibrary` and a real archive in `tmp_path`, answering their questions directly. Keep the command-line tests to prompts, exit codes and messages, and the MCP tests to tool names, inputs, results and refusals.
- Pick the test for the behaviour: a unit test for one rule, a property test (`hypothesis`) for what must hold for every input, a command-line test end to end.
- A test that generates sequences of operations gets `@pytest.mark.generates_sequences`, which leaves it out of every mutation run, so that a mutant's result doesn't depend on which sequences were generated. Example tests must still catch every mutant: one that only such a test catches needs an example test, not an entry in `tests/harmless_mutants.toml`.
- Check exact wording only in files ending `_screens.py`. Elsewhere, check names, counts and results.
- Use `GLOSSARY.md` terms in test names and data.
- A `# pragma: no cover` or an entry in `tests/harmless_mutants.toml` needs a reason a reader can check. Only add a mutant if no user could notice the change, and say so in the PR.
- Tests run in parallel and in random order: each sets up everything it needs, with `tmp_path` and `monkeypatch`.
- An open bug gets a strict `xfail` in `tests/test_known_bugs.py` with its issue number.

## Spotify (ADR 0005)

- Only `src/setledger/spotify.py` imports `spotipy`, which `uv run lint-imports` checks. Other code and its tests use `FakeMusicLibrary` (`tests/support.py`).
- A rule the rest of SetLedger relies on goes in `tests/music_library/test_music_library_contract.py`, which runs against both adapters. A rule only Spotify has goes in `tests/music_library/`, in the `test_spotify_*.py` file for its subject.
- Test the Spotify adapter over HTTP with `responses` and `tests/spotify_json.py`. Never mock `spotipy` objects.
- No test touches the network, opens a browser, needs credentials or reads the real token cache.
- `pytest-socket` blocks the network while a test runs, name lookups through `getaddrinfo` and `gethostbyname` included (`--disable-socket` in `pyproject.toml`). A test that needs a connection to its own machine, or runs an asyncio event loop, gets `pytest.mark.allow_hosts(["127.0.0.1", "::1"])` with the reason. Only `connect` is checked there: name lookups, UDP and `connect_ex` aren't blocked. Never use `enable_socket` or `socket_enabled`.
- The block doesn't reach other processes a test starts, code run on import or a fixture's cleanup, so check yourself that they stay off the network.
