# Apple Music and HTTPX2 facts that matter for SetLedger

Read on 2026-12-31. This is not legal advice: check the live pages before relying on them.

Sources:

- Apple Music API: https://developer.apple.com/documentation/applemusicapi
- MusicKit on the Web: https://js-cdn.music.apple.com/musickit/v3/docs/index.html
- Apple Developer Program License Agreement: https://developer.apple.com/support/terms/apple-developer-program-license-agreement/
- HTTPX2: https://pydantic.dev/docs/httpx2/

## Documented

- **Developer token:** every request needs one, a JWT signed with ES256 and a MusicKit private key, lasting at most 15,777,000 seconds (6 months).
- **Music User Token:** requests for the user's library need one as well, in the `Music-User-Token` header. On the web, MusicKit JS gets it when the user logs in. A problem with the developer token is a 401, and with the user token a 403.
- **Library playlists** have `name`, `canEdit`, `hasCatalog` and `isPublic`, and optionally `dateAdded`. No owner or change date is documented. `lastModifiedDate` is documented only for catalogue playlists.
- **A playlist's tracks** are ordered library songs and library music videos, 25 a page by default and 100 at most.
- **Library songs** have a title, one `artistName`, a length and sometimes a release date, but no ISRC. Their `catalog` relationship leads to the catalogue song, if there is one.
- **Catalogue songs** can have an ISRC, and have an `artists` relationship. Up to 300 can be asked for by ID at once. One ISRC can be several catalogue songs.
- **IDs:** a library ID isn't the catalogue ID, and it changes when an item is removed and added again.
- **Paging:** `next` is a path within the API, not a full URL.
- **Limits:** too many requests is a 429. Apple gives no figures, and doesn't mention `Retry-After`.
- **Changing playlists:** creating one, and adding tracks to its end. No endpoint is documented to rename, reorder, remove from or delete one.
- **HTTPX2** has a synchronous client, a 5-second default timeout and a mock transport for tests. It retries only failures to connect. It doesn't follow redirects unless told to.

## To be shown by a live proof of concept

- That a page on this machine can log in and pass on the user token, and how long the token lasts. Reports say about 6 months, with no refresh.
- That `include=catalog` works on a playlist's tracks.
- Whether library playlists have `lastModifiedDate`, as others report, and whether every edit moves it.
- What withdrawn, uploaded and duplicate songs look like, and what an empty playlist returns.
- Whether `canEdit` is true for someone else's collaborative playlist.

## Keeping Apple Music data

From section 3.3.6(D) of the licence agreement:

- "You agree not to call the MusicKit APIs or use MusicKit JS (or otherwise attempt to gain information through the MusicKit APIs or MusicKit JS) for purposes unrelated to facilitating access to Your end users' Apple Music subscriptions."
- "album art and music-related text from the MusicKit API may not be used separately from music playback or managing playlists".
- "Metadata from users (such as playlists and favorites) may be used only to provide a service or function that is clearly disclosed to end users and that is directly relevant to the use of Your Application".
- No clause found there says in so many words whether metadata may be kept.
