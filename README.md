# Spotify Playlist

A command-line app that prints a Spotify playlist as a track list of now-playing lines, in TextMeshPro rich text.

## Setup

It runs on Linux, macOS and Windows, with Python 3.15. CI tests Linux and Windows on every pull request, and all three on `main` and weekly. You need [uv](https://docs.astral.sh/uv/), which fetches Python 3.15 if you don't have it. If you use [mise](https://mise.jdx.dev/), this installs the right versions of uv and Python, along with the GitHub CLI:

```sh
mise install
```

### Spotify app

The app reads playlists as you, so it needs a Spotify app of your own:

1. In the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard), create an app with the Web API.
2. Add `http://127.0.0.1:8888/callback` as a redirect URI. Use exactly that: `http`, `127.0.0.1` rather than `localhost`, and the `/callback` path.
3. Give the app its client ID and the redirect URI. With mise, put them in `mise.local.toml` in the project folder, which git ignores, and run `mise trust` once:

   ```toml
   [env]
   SPOTIPY_CLIENT_ID = "<your app's client ID>"
   SPOTIPY_REDIRECT_URI = "http://127.0.0.1:8888/callback"
   ```

   mise sets them whenever you're in the project folder. Without mise, export them in your shell instead:

   ```sh
   export SPOTIPY_CLIENT_ID=<your app's client ID>
   export SPOTIPY_REDIRECT_URI=http://127.0.0.1:8888/callback
   ```

   In PowerShell on Windows:

   ```powershell
   $env:SPOTIPY_CLIENT_ID = "<your app's client ID>"
   $env:SPOTIPY_REDIRECT_URI = "http://127.0.0.1:8888/callback"
   ```

No client secret is needed. The first run opens your browser to log in to Spotify. The token is kept in your user cache folder, so later runs don't ask again:

- Linux: `~/.cache/spotify-playlist/` (or `$XDG_CACHE_HOME/spotify-playlist/`)
- macOS: `~/Library/Caches/spotify-playlist/`
- Windows: `%LOCALAPPDATA%\spotify-playlist\spotify-playlist\Cache\`

## Usage

```sh
uv run spotify-playlist <playlist>
```

`<playlist>` is a playlist URL, a `spotify:playlist:` URI or a bare ID. Put a URL in quotes in any shell: a share link like `https://open.spotify.com/playlist/<id>?si=…` has characters shells treat specially. In zsh, for example, the `?` is a wildcard, so unquoted it fails with `zsh: no matches found` before the app runs.

```sh
uv run spotify-playlist 'https://open.spotify.com/playlist/<id>?si=<share-code>'
```

The track list goes to stdout, one line per track in playlist order:

```
<sprite name="musical-notes_1F3B6"> <color=#FACC15><b>NOW PLAYING</b></color> • <color=#D47FAA><noparse>Daft Punk — One More Time</noparse></color>
```

Podcast episodes and unavailable items are left out. Write the list to a file with `uv run spotify-playlist <playlist> > track-list.txt`.

## Troubleshooting

**Spotify's login page says `redirect_uri: Not matching configuration`.** The redirect URI the app sends, `SPOTIPY_REDIRECT_URI`, isn't one saved for that client ID. In the Dashboard, open the app's Settings and check that:

- `http://127.0.0.1:8888/callback` is in the redirect URIs exactly: `http`, `127.0.0.1` rather than `localhost`, and no trailing `/`;
- you clicked **Save** at the bottom of the settings after adding it;
- the app's Client ID is the one in `SPOTIPY_CLIENT_ID`.

## Development

Changes follow the workflow in [AGENTS.md](AGENTS.md): an issue, a branch, tests first, a review, and every check passing before the PR is merged. AGENTS.md lists the checks.

With [Claude Code](https://claude.com/claude-code), install the skills the workflow uses once per machine:

```sh
claude plugin install mattpocock-skills@claude-plugins-official --scope project
claude plugin install superpowers@claude-plugins-official --scope project
```
