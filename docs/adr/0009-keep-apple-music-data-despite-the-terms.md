# Keep the Apple Music data the archive needs, despite Apple's terms

SetLedger keeps Apple Music data indefinitely: each set's playlist, and each track's catalogue ID, ISRC, title, artists, length and release date. The Apple Developer Program License Agreement (3.3.6(D)) bars using the API "for purposes unrelated to facilitating access to Your end users' Apple Music subscriptions", and says music-related text "may not be used separately from music playback or managing playlists". A permanent archive is hard to square with either, and there can be no archive without that data. Section 3.3.3(D) also bars an app from caching or analysing Apple's data, except data Apple "expressly provides", which may or may not cover this. The maintainer accepted the risk, as ADR 0003 did for Spotify: SetLedger is a personal tool with a single user. The quotes are in `docs/research/apple-music-2026-12.md`.

## Consequences

- Apple could act against the whole developer account, not only SetLedger's access. The archive would survive.
- Whether the DJ plays from Apple Music at venues is still open, and so is any risk in that. This decision covers only keeping the data.
- SetLedger keeps no artwork, previews, lyrics or editorial text.
- Real Apple Music data is never put into tests, examples or AI-assisted development tools. The exception is the DJ's own conversation in Claude (ADRs 0004 and 0007), and what it reads through SetLedger's tools is all that leaves the user's machine.
- Each user brings their own Apple developer key. SetLedger never ships one.
