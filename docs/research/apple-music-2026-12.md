# Apple Music and HTTPX2 facts that matter for SetLedger

Read on 2026-12-31. This is not legal advice: check the live pages before relying on them.

Sources:

- Apple Music API: https://developer.apple.com/documentation/applemusicapi
- MusicKit on the Web: https://js-cdn.music.apple.com/musickit/v3/docs/index.html
- Apple Developer Program License Agreement: https://developer.apple.com/support/terms/apple-developer-program-license-agreement/
- HTTPX2: https://pydantic.dev/docs/httpx2/

## Documented

- **Developer token:** every request needs one, a JWT signed with ES256 and a MusicKit private key, lasting at most 15,777,000 seconds (6 months).
- **Music User Token:** requests for the user's library need one as well, in the `Music-User-Token` header. On the web, MusicKit JS gets it when the user logs in. A 401 is a problem with the developer token or, for the user's library, a user who isn't signed in or has no valid subscription. A 403 is a problem with the user token, or an account that hasn't accepted the "Media and Apple Music privacy setting".
- **Library playlists** have `name`, `canEdit`, `hasCatalog` and `isPublic`, and optionally `dateAdded`. No owner or change date is documented. `lastModifiedDate` is documented only for catalogue playlists.
- **A playlist's tracks** are ordered library songs and library music videos, 25 a page by default and 100 at most.
- **Library songs** have a title, one `artistName`, a length and sometimes a release date, but no ISRC. Their `catalog` relationship leads to the catalogue song, if there is one.
- **Catalogue songs** can have an ISRC, and have an `artists` relationship. Up to 300 can be asked for by ID at once. One ISRC can be several catalogue songs. Every catalogue request names a storefront, the user's country, which `/v1/me/storefront` gives.
- **IDs:** a library ID isn't the catalogue ID, and it changes when an item is removed and added again.
- **Artists of a catalogue song:** `include=artists` gives 10 at most, and a `next` link when there are more.
- **Paging:** `next` is a path within the API, not a full URL. In Apple's examples it says only where the page starts (`offset`), not the `limit` or `include` first asked for.
- **Limits:** too many requests is a 429. Apple gives no figures, and doesn't mention `Retry-After`.
- **Changing playlists:** creating one, and adding tracks to its end. No endpoint is documented to rename, reorder, remove from or delete one.
- **HTTPX2** has a synchronous client, a 5-second default timeout and a mock transport for tests. It retries only failures to connect. It doesn't follow redirects unless told to.

## Shown by a live proof of concept

Run on 2026-12-31 against the maintainer's own library, reading only and printing no titles, names or IDs. Apple documents little of this, so it could change.

- **Login:** a page on `http://127.0.0.1` can log in with MusicKit JS, and `authorize()` returns the user token.
- **Refused keys:** when Apple refuses the developer key, MusicKit JS reports only "Storefront Country Code error". The developer token can be checked alone first, against `/v1/test` and the catalogue.
- **401s from a good key:** while the key was new, Apple refused some requests and accepted the same ones moments later, once twice running. In one run, 10 of 586 were refused. The token's age made no difference. Why isn't known: the key may still have been spreading across Apple's servers.
- **Playlists:** every library playlist had `canEdit` and `lastModifiedDate`. A few had no `name` or no `dateAdded`.
- **Changes:** reordering a playlist, removing a song from it and renaming it each moved `lastModifiedDate` and kept the playlist's ID. The API showed each within about 10 seconds. Apple Music wouldn't add a second copy of a song when asked to, and adding a different song wasn't tried, so whether adding one moves the date isn't known.
- **Tracks:** `include=catalog` works on a playlist's tracks. About 95% came with a catalogue song, and every one of those had an ISRC. Every track had a title and an artist, even with no catalogue song.
- **Songs that have lost their catalogue song:** almost all the rest still named a catalogue ID, in `playParams.catalogId`, that the catalogue no longer finds. Asked with `filter[equivalents]` for 210 such IDs, 25 at a time, Apple returned 209 songs, all with an ISRC. Whether each is the same song wasn't checked, nor whether the reply says which ID each is for.
- **Artists:** `include=artists` on catalogue songs gives each artist's name and ID. For a few songs with one linked artist, that name isn't the whole `artistName`.
- **Repeats:** a playlist can hold a song twice, and both copies have the same library ID.
- **Speed:** requests made one at a time took about 0.6 seconds each on average, and the slowest 8.3 seconds. Several hundred in a row brought no 429.

Not seen: music videos, empty playlists, someone else's playlist shared for editing, and how long a login lasts. Reports say about 6 months, with no refresh.

## Keeping Apple Music data

From section 3.3.6(D) of the licence agreement:

- "You agree not to call the MusicKit APIs or use MusicKit JS (or otherwise attempt to gain information through the MusicKit APIs or MusicKit JS) for purposes unrelated to facilitating access to Your end users' Apple Music subscriptions."
- "album art and music-related text from the MusicKit API may not be used separately from music playback or managing playlists".
- "Metadata from users (such as playlists and favorites) may be used only to provide a service or function that is clearly disclosed to end users and that is directly relevant to the use of Your Application".
- No clause found there says in so many words whether metadata may be kept.

Section 3.3.3(D) comes closest: an application may not "use any robot, spider, site search or other retrieval application or device to scrape, mine, retrieve, cache, analyze or index software, data or services provided by Apple or its licensors [...] except the data that Apple expressly provides or makes available to You in connection with such services". Data from the Apple Music API may well fall under that exception, but the agreement doesn't say so.
