# Spotify terms and Web API facts that matter for SetLedger

Read on 2026-12-28. Quotes are from the pages below. This is not legal advice: check the live pages before relying on them.

Sources:

- Developer Terms, "Last Updated: December 8, 2026": https://developer.spotify.com/terms
- Developer Policy, "Effective as of 7 January, 2027": https://developer.spotify.com/policy. This is the version the page showed on 2026-12-28, ten days before it takes effect. The version in force until then wasn't read.
- Web API changes: https://developer.spotify.com/documentation/web-api/references/changes/february-2026, `.../march-2026`, `.../december-2026`
- Access tiers: https://developer.spotify.com/documentation/web-api/concepts/access-tiers

## Keeping Spotify data

- "Spotify Content" is "any content, data, information or material made available through or obtained by using the Spotify Platform", and includes "metadata, playlists, and user data". Track and artist names count. IDs and URIs aren't named, but fall under "data".
- Terms IV.3.1.1: "you may not create persistent copies of, store, aggregate or create compilations or databases of Spotify Content." Temporary storage is allowed only "to the extent it is essential for the immediate operation", and "You may not store Spotify Content indefinitely."
- Terms IV.3.2: caching only "as strictly necessary to enhance the performance", and only for metadata and cover art.
- Policy III.13 bars analysing Spotify Content "for any purpose".
- Terms V.3: "You will only request the data you need to operate your SDA."
- Terms IV.4: Spotify Content may not be input into AI-assisted development tools. (Our reading: tests and examples given to an agent must use made-up data, never real playlist data.)
- Policy III.10: "Spotify is for personal, non-commercial use which means it can't be broadcast or played publicly from a business."

## The Web API in December 2026

- Development Mode is now the **Personal tier**: for "a personal, non-commercial project", the app owner plus up to five users, and the owner needs Premium.
- `external_ids` (ISRC) on tracks was removed in February 2026 and restored in March 2026.
- Playlist endpoints: `GET`/`POST`/`PUT /playlists/{id}/items`, `PUT /playlists/{id}` for the name, `POST /me/playlists` to create. The old `/tracks` and `/users/{id}/playlists` paths are gone.
- `GET /search` returns at most 10 results.
