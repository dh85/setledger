---
status: proposed, until the spike's go or no-go
---

# Our own small Spotify client

The C# version (ADR 0008) talks to Spotify through a small client of its own, built on .NET's `HttpClient` and `System.Text.Json`, not through a library. SetLedger uses few of Spotify's endpoints, and it must check every field it reads whichever client fetches it. Much of the Python adapter works around its library, `spotipy`: it recovers the reason when `spotipy` fails on an odd error body (#45), and takes Spotify's message out of text that also holds the request's URL. Two waits hidden inside `spotipy` are still open bugs (#52 and #58).

ADR 0005 still holds: the client is an adapter behind the music library interface, with a fake and one contract test suite for both.

## Considered Options

- **A community library, such as `SpotifyAPI.Web`:** it covers login and paging. Rejected because we'd still check every field, and would wait for someone else to follow Spotify's changes, such as the 2026 rename of playlist `/tracks` to `/items`.

## Consequences

- We own the login: PKCE, a listener on `127.0.0.1` for the redirect, renewing the token, and keeping it in a file only the user can read.
- Every request has a timeout. A rate limit is reported with the wait Spotify asked for, and never waited out silently. Spotify's own errors (500, 502, 503 and 504) get a short, bounded retry.
- It's tested over a fake HTTP handler with made-up JSON. The login is also tried by hand on each system.
