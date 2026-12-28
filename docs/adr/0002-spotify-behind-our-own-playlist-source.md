---
status: superseded by ADR 0005
---

# Spotify behind our own playlist source

Only one module, the playlist source, talks to Spotify through `spotipy`, behind a small interface in our own terms: the items of a playlist. Everything else is tested against an in-memory fake of that interface, so tests are fast, need no network or credentials, and don't change when `spotipy` or the Spotify Web API does. The playlist source is tested at the HTTP level with stored Spotify JSON, so its paging and mapping run against the real `spotipy` client.

## Considered Options

- **Mock `spotipy` in each test**: ties every test to which `spotipy` methods are called and the shape of Spotify's JSON, which contradicts ADR 0001 and lets mutants survive tests that only check a call was made.
- **Record and replay real responses everywhere** (for example vcrpy): realistic, but recordings need credentials to refresh and every test would depend on Spotify's response shape.

## Consequences

- Spotify API changes, such as the 2026 rename of playlist `/tracks` to `/items`, touch only the playlist source and its stored JSON.
- The command line is tested in-process with `main(argv)`, so a fake playlist source can be passed in, rather than as a child process.
