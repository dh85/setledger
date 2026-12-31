# Apple Music replaces Spotify, though SetLedger can't change its playlists

Apple Music is the DJ's main service, so it becomes SetLedger's only provider and Spotify support is removed. Apple's documented API can create a playlist and add tracks to its end, but it can't rename or reorder a playlist, take tracks out of one or delete one. So SetLedger gives up making those changes itself, and lists them for the DJ to make by hand.

## Considered Options

- **Both providers.** This keeps every kind of sync with Spotify. But the same sets are mostly in both, so SetLedger would have to link sets, recordings and artists across them and settle their differences, all for a service the DJ is leaving. Rejected.
- **Apple's undocumented endpoints**, to rename and delete playlists. They could break at any time and put the developer account at risk. Rejected.
- **Controlling the Music app.** It works only on a Mac, and SetLedger runs on Linux too. Rejected.

## Consequences

- The provider-independent parts stay: the music library interface with its fake and contract tests (ADR 0005), and each provider's IDs in their own tables. DJ software may be a provider later.
- Syncing and preferred recordings were designed for a provider SetLedger can change, so they're to be redesigned before they're built.
- Sets that are only in Spotify have to be copied to Apple Music before Spotify is removed.
