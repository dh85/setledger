---
status: superseded by ADR 0009
---

# Keep the Spotify data that syncing and restoring need, despite Spotify's terms

SetLedger keeps Spotify data indefinitely in its own store: each set's playlist and each track's Spotify identity and details, in order. With that it can find changes, put back a playlist whose tracks were changed in Spotify, and rebuild one that was deleted. Spotify's Developer Terms (IV.3.1.1) bar persistent databases of Spotify Content, and its Policy (III.13) bars analysing it. No version of syncing and restoring can work without keeping Spotify IDs, so the maintainer accepted the risk: SetLedger is a personal tool with a single user, on Spotify's Personal tier. The cost is that Spotify can revoke the app's access, which would stop syncing but not lose the archive. The quotes are in `docs/research/spotify-terms-2026-12.md`.

## Considered Options

- **Keep only Spotify IDs, and take track details from MusicBrainz (CC0), looked up by ISRC.** This reduces the conflict but doesn't remove it, since the IDs are still Spotify Content. It also adds a second outside system, limited to one request a second. Rejected as complexity that wouldn't make the tool compliant.

## Consequences

- The Personal tier is for "a personal, non-commercial project", and Policy III.10 says Spotify "can't be broadcast or played publicly from a business". A DJ playing at venues may be outside both, depending on whether they play from Spotify there, which is still open. Whatever the answer, this ADR doesn't accept that risk: it's decided along with that question.
- Real Spotify data is never put into tests, examples or AI-assisted development tools (Terms IV.4). Tests keep using made-up playlists. The DJ's own conversation in Claude is the exception, below.
- Nothing kept from Spotify leaves the user's machine, except what the DJ's Claude conversation reads through SetLedger's tools while planning (ADR 0004), importing or syncing (ADR 0007): song and episode titles, artists, play history and playlist names. Those include the names of playlists that aren't sets but hold a date, because SetLedger asks about them. That also goes against Spotify's guidance not to feed its content to AI, and the maintainer accepted it in the same spirit.
