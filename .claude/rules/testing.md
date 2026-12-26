---
paths:
  - "src/**"
  - "tests/**"
---

# Testing

- Make every behaviour change test-first with the `mattpocock-skills:tdd` skill. If test-first isn't feasible, say why and add the test afterwards.
- `uv run pytest --cov` must reach 100% of lines and branches. Give each `# pragma: no cover` a reason on the same line.
- Test through public interfaces, so tests survive any change that keeps behaviour the same (`docs/adr/0001-test-through-public-interfaces.md`). Today that means:
  - the command line, `main(argv, source=...)` in `src/spotify_playlist/__init__.py`, tested in `tests/test_cli.py` and `tests/test_screens.py`;
  - the playlist source interface (`Track`, `PlaylistSource`, `InvalidPlaylist`, `SourceError`) in `src/spotify_playlist/playlist_source.py`, checked against every adapter in `tests/test_playlist_source_contract.py`;
  - the Spotify adapter, `SpotifyPlaylistSource.tracks` in `src/spotify_playlist/spotify.py`, tested in `tests/test_spotify_module.py`.

  When another module with a clear boundary lands, name it and its test file here.
- Match the test to the behaviour:
  - **Unit**: one rule of a module, through that module's public interface.
  - **Property** (`hypothesis`): anything that must hold for all inputs, such as one now-playing line per track for any mix of items.
  - **Integration**: the command line end to end, from arguments to output and exit code. Call `main(argv)` in-process and read the output with `capsys`.
- Check the exact wording of screens (track lists, usage and error messages) in `tests/test_screens.py` only. Elsewhere, check names, counts and results.
- Use the terms in `GLOSSARY.md` in test names and test data.
- Before opening a PR that changes code or tests, run `uv run python scripts/mutants.py`. It must pass. Catch each reported mutant with a test. Add it to `tests/harmless_mutants.toml` only if no user could notice the change, with the reason, and point it out in the PR. Running `mutmut` directly can show out-of-date results.

## Spotify

Spotify sits behind our own playlist source (`docs/adr/0002-spotify-behind-our-own-playlist-source.md`).

- Only the playlist source module imports `spotipy`. Everything else, and every test of it, uses `FakePlaylistSource` from `tests/support.py`.
- `tests/test_playlist_source_contract.py` runs the same tests against both adapters, the Spotify one over HTTP and the fake. A rule the command line relies on goes there, so the fake can't drift from Spotify. A rule only the Spotify adapter has, such as parsing a URL, URI or ID, goes in `tests/test_spotify_module.py`.
- Test the playlist source itself at the HTTP level with `responses`, building Spotify's JSON with `tests/spotify_json.py`. Give it `spotipy.Spotify(auth="test-token", retries=0)`. Never mock `spotipy` objects.
- Test the wiring to Spotify (`main(argv)` with no source) end to end in `tests/test_cli.py`: store a token in the cache first, or for a first login feed the redirect URL in on `sys.stdin` and serve the token endpoint.
- No test touches the network, opens a browser, needs Spotify credentials or reads the real token cache.

## Isolation

Tests run in parallel and in random order, so each one sets up everything it needs.

- The autouse `isolated_environment` fixture in `tests/conftest.py` removes every `SPOTIPY_*` variable, points the user cache folder at `tmp_path` and makes opening a browser fail. A test that needs them sets its own.
- Don't share files or environment between tests. Use `tmp_path` and `monkeypatch`.
- Hypothesis reuses one `tmp_path` for every example in a test, so create a fresh path inside the test body when a property writes files.

## Known bugs

An open bug gets a strict expected failure in `tests/test_known_bugs.py`, with its issue number. A fix makes the test pass, which fails the suite until you remove the mark and move the test to the file it belongs in.
