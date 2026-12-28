# Every outside system behind our own interface, with a fake and a contract

ADR 0002 put Spotify behind a small playlist source that only read a playlist's tracks. SetLedger needs much more from Spotify (listing, searching, creating, renaming, replacing and deleting playlists), plus Last.fm and, later, other providers and DJ software. So the pattern widens: each outside system sits behind an interface in SetLedger's own terms (a music library, listener counts), with an in-memory fake and one contract test suite run against the fake and the real adapter. Only an adapter imports its client library (`spotipy` for Spotify). The domain model and its rules depend on nothing, and storage keys recordings by SetLedger's own identity, with each provider's ID kept alongside.

## Considered Options

- **Spotify throughout until a second provider arrives:** quicker to start, but every rule's tests would need a fake Spotify. Generalising later means changing the schema and the domain at once.

## Consequences

- ADR 0002's testing rules carry over: adapters are tested over HTTP with stored JSON, never by mocking their client library, and no test touches the network.
- A new provider is a new adapter and a new provider name, with no change to the schema.
