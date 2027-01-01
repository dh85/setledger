# SetLedger

A DJ's archive of sets, and a planner for new ones. For now it's a command-line app that imports your set playlists from Spotify into an archive, lets you ask Claude about them, and prints a playlist as a track list of now-playing lines, in TextMeshPro rich text.

## Setup

It runs on Linux and macOS, with Python 3.15. CI tests Linux, and the maintainer tests macOS on their own Mac. It's written to run on Windows too, but it isn't tested there. You need [uv](https://docs.astral.sh/uv/), which fetches Python 3.15 if you don't have it. If you use [mise](https://mise.jdx.dev/), this installs the right versions of uv and Python, along with the GitHub CLI:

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

No client secret is needed. The first run opens your browser to log in to Spotify, with permission only to read your playlists. The token is kept in your user cache folder, so later runs don't ask again:

- Linux: `~/.cache/setledger/` (or `$XDG_CACHE_HOME/setledger/`)
- macOS: `~/Library/Caches/setledger/`
- Windows: `%LOCALAPPDATA%\setledger\setledger\Cache\`

If you used the app when it was called Spotify Playlist, you log in once more after the rename: the old token, in a `spotify-playlist` cache folder, isn't moved or used. You can delete that folder.

## Usage

### Importing your sets

```sh
uv run setledger import
```

This reads every playlist you own, and imports each one whose name is exactly `<venue> <YYYY.MM.DD>`, with an optional ` (<theme>)`, such as `DD Rock 2026.12.22` or `DD Rock 2023.12.19 (Xmas)`, as a set with its tracks in order. A set dated before today is a performed set, and one dated today or later a planned set. It only reads from Spotify: nothing there changes.

The first time it sees a venue name, it asks whether it's a standard venue name. If you say no, it asks whether the name is another spelling of a venue you've confirmed, such as a typo or a former name, listing the most alike first. Sets at a spelling you resolve are filed under that venue, and their playlists are listed as waiting to be renamed in Spotify, once SetLedger can change playlists. The spelling is remembered, so it isn't asked about again. Sets at a name you neither confirm nor resolve are left out and named in the summary, and you're asked again next time. When two or more new playlists name the same venue and set date, it asks which of them is the set. Only that one is imported, and the summary names the others, so you can rename or delete them in Spotify. If you leave it for later, or the one you chose isn't imported this time (because you didn't confirm its theme, say), none of them is imported, and you're asked again next time. A new playlist naming a set already in the archive is left out and named too. When a set playlist has items that aren't available on Spotify, it names their positions and asks whether you'll replace them: if you will, that set is left out until the next import reads it again; if not, it's imported with an unknown track at each of those positions, and the summary names it. It asks about each podcast episode in a set playlist: one you say is a mistake is left out. When a performed set holds the same song more than once, even as two recordings of it, it asks whether it was played each time: you can name the positions that are mistakes, which are left out, or leave it for later, and the set waits for the next import, asking about each of its songs again. The summary names the set playlists that lost items this way, so you can take them out in Spotify too. A lead artist with more than one song in a performed set is only a warning in the summary, since it was probably a request. The first time it sees a theme, it asks whether it's a theme you use. If you say no, it asks whether it's another spelling of a theme you've confirmed, as for venue names, and remembers your answer. It leaves out a set whose theme you neither confirm nor resolve, asking again next time.

A playlist whose name holds a date in any format but doesn't fit the pattern, such as `DD Rock 22.12.2026`, `DD Rock 22 Dec 2026`, `DD Rock 2026.02.30`, `2026.12.22` or `DD Rock 2026.12.22 late`, has an odd name. The import asks about each one: say it's a set and give its venue, set date and theme, which it shows back as the set's name for you to confirm, say it isn't a set, or leave it for later. Your answer is remembered while the playlist keeps that name, so you're asked again only about one you left for later or have renamed since. A set imported under a corrected name keeps its Spotify name for now, and the summary lists the name it will get once SetLedger can change your playlists. Playlists with no date in their names, and playlists you follow but don't own, are skipped and only counted.

Recordings are grouped into songs. Recordings with the same artists whose titles match once version suffixes such as "Remastered", "Radio Edit" or "Extended Mix" are removed are grouped without asking, and the summary lists each one with a command to undo it: `uv run setledger ungroup <number>` shows what the recording is grouped with and, once you confirm, backs up the archive and makes the recording its own song, never grouped automatically with that song again. Live, acoustic and unplugged versions, and covers by another lead artist, are never grouped with the original. Once every set playlist is read, it asks about near-misses, ten at a time: recordings by the same lead artist with nearly the same title, such as a demo or a remix crediting its remixer. Answer y if they're one song, n if they're different songs, or later to be asked again next time. Your answers are remembered. It also asks about two recordings that match once version suffixes are removed but that your earlier answers left as different songs, such as two you've each ungrouped from the same song: it never groups those by itself. When a recording turns out to be the same as another, for example because Spotify now gives its ISRC, your answers about different songs still hold: the summary lists each song the recording had to leave because of them. If that's wrong, restore a backup from before you gave the answer, as described below: a later one still holds it, so the next import would do the same again. A local file played again, with the same title, artists and length, is the same recording. It's its own song for now: a command to link one to a song will come once SetLedger can find songs.

Running it again imports only new playlists, and asks only about new venue names and spellings, themes, odd names, duplicate sets and near-misses. A playlist already imported isn't read again, even if you've renamed it or changed its tracks since. A set playlist that can't be read, for example because it was deleted while the import ran, is left out and named in the summary with the reason, and the next run tries it again. So is a playlist Spotify lists in an unexpected shape, named by its place in your list of playlists. A problem with Spotify as a whole, such as a lost connection, or Ctrl-C, stops the import instead: it shows what it did so far, says which playlist it stopped at, keeps the sets imported before it, and the next run picks up the rest. It shows each set playlist as it reads it, and ends with a summary of what it imported and left out.

The archive is a SQLite database in your user data folder:

- Linux: `~/.local/share/setledger/archive.db` (or `$XDG_DATA_HOME/setledger/`)
- macOS: `~/Library/Application Support/setledger/archive.db`
- Windows: `%LOCALAPPDATA%\setledger\setledger\archive.db`

Before each import, `ungroup` or `restore`, and before the archive's schema is updated to a new version, a copy goes into the `backups` folder beside it, named for when it was made, in UTC. Old backups aren't deleted yet.

To undo an import, such as one where you gave a wrong answer, put back a backup made before it:

```sh
uv run setledger restore
```

It lists your backups, newest first, by when each was made on your computer's clock, and asks which one to restore and whether you're sure. **Everything since that backup is undone**: the sets imported, the answers you gave and any `ungroup`. The next import picks up any later sets again, and asks its questions again. The archive as it was goes into the `backups` folder first, so you can undo a restore by restoring that. A backup that can't be restored, such as a damaged one or one from a newer version of SetLedger, is refused with the reason, and the archive stays as it was. If SetLedger can't open the archive itself because the file is damaged, move `archive.db` to another folder first, and then restore a backup. You don't need to quit Claude first. Claude can't restore a backup itself.

Only one import, `ungroup` or `restore` changes the archive at a time. A second one, even in another terminal, is refused and changes nothing, so run it again when the first has finished. Updating the archive for a new version of SetLedger counts as a change too: if something else is changing the archive, a command or a question from Claude that needs it updated waits up to 5 seconds, and then it's refused. Otherwise, you can still ask Claude about your sets while one runs. SetLedger uses the empty file `archive.db.lock`, beside the archive, for this. It stays there when nothing is running, and never needs deleting. While one runs, `archive.db.lock-journal` appears too. If the run is killed, that file is left behind until the next one removes it.

### Asking Claude about your sets

SetLedger runs as a local MCP server, so you can ask about your archive in Claude Desktop or Claude Code, on the plan you already have. Import your sets first. Claude starts the server itself: you only tell it how, once. The server never changes your sets, though like any command it creates the archive, or updates it to a new version of SetLedger, when that's needed. It doesn't need your Spotify app's details. What Claude looks up, such as song titles, artists and set dates, goes to Anthropic as part of your conversation.

You need two full paths:

- this project's folder: run `pwd` in it, or `(Get-Location).Path` in PowerShell;
- uv: run `which uv`, or `(Get-Command uv).Source` in PowerShell. If mise installed uv, run `mise which uv` instead.

**Claude Desktop.** Open its settings from the Claude menu in the menu bar, not the ones inside the window, then choose **Developer** and **Edit Config**. That shows the file `claude_desktop_config.json`. Add SetLedger to it, with your two paths:

```json
{
  "mcpServers": {
    "setledger": {
      "command": "<full path to uv>",
      "args": ["--directory", "<full path to this folder>", "run", "setledger", "mcp"]
    }
  }
}
```

If the file already has other settings, keep them and add only what's missing. On Windows, write each `\` in a path as `\\`. Then quit Claude Desktop completely and open it again.

**Claude Code.** Run this once, with your two paths. `--scope user` makes it available in every folder:

```sh
claude mcp add --scope user setledger -- "<full path to uv>" --directory "<full path to this folder>" run setledger mcp
```

`claude mcp list` then shows `setledger` as connected.

Now ask, for example, "What did I play at DD Rock on 2025.10.31?" "Who are my most-played artists at Pepsi Blues this year?" or "Which songs haven't I played for longest?". Claude has these tools, and combines them:

- `list_sets` lists your sets, newest first, optionally only those at a venue, in a date range or with a theme;
- `show_set` shows one set's tracks in order;
- `find_songs` finds songs by venue, date range, artist, play count or when they were last played, and those that are unplayed or new releases;
- `play_counts` counts plays by song, artist or venue, optionally only at a venue or in a date range;
- `rediscoveries` lists the songs you've played before, those you haven't played for longest first.

They count songs, not recordings, so plays of a radio edit and an album version add up. Only performed sets count as plays. All but `show_set` list 50 at most unless you ask for more, and always say how many there are.

You can name a venue or theme in any case, or by another spelling you resolved during an import.

### Settings

You don't need a settings file. To change a setting, make a file called `settings.toml` with a line for it:

```toml
new_release_months = 12  # how recently a song was first released to be a new release
```

It goes in SetLedger's config folder:

- Linux: `~/.config/setledger/settings.toml`
- macOS: `~/Library/Application Support/setledger/settings.toml`
- Windows: `%LOCALAPPDATA%\setledger\setledger\settings.toml`

A change counts from your next question.

### The track list

```sh
uv run setledger now-playing "<playlist name>"
```

Give the playlist's name exactly as it is in your library, capitals and spaces included, whether it's your own or one you only follow. Put it in quotes, as most names have spaces:

```sh
uv run setledger now-playing "DD Rock 2026.12.22"
```

If the name has a `$`, a backtick or a `!`, use single quotes instead, as shells treat those specially. If it starts with a hyphen, put `--` before it: `now-playing -- "-party"`. It doesn't take a link, a URI or an ID. If no playlist has that name, or more than one does, it says so and prints no track list.

The track list goes to stdout, one line per track in playlist order, and any error to stderr:

```
<sprite name="musical-notes_1F3B6"> <color=#FACC15><b>NOW PLAYING</b></color> • <color=#D47FAA><noparse>Daft Punk — One More Time</noparse></color>
```

Podcast episodes and unavailable items are left out. Write the list to a file with `uv run setledger now-playing "<playlist name>" > track-list.txt`.

The old command, `spotify-playlist "<playlist name>"`, still works for now. It takes a name too, and prints the same track list, with a note on stderr that it's deprecated, so a redirected track list stays clean.

## Troubleshooting

**Spotify's login page says `redirect_uri: Not matching configuration`.** The redirect URI the app sends, `SPOTIPY_REDIRECT_URI`, isn't one saved for that client ID. In the Dashboard, open the app's Settings and check that:

- `http://127.0.0.1:8888/callback` is in the redirect URIs exactly: `http`, `127.0.0.1` rather than `localhost`, and no trailing `/`;
- you clicked **Save** at the bottom of the settings after adding it;
- the app's Client ID is the one in `SPOTIPY_CLIENT_ID`.

**Claude Desktop doesn't connect to SetLedger.** Run the server yourself, with the same two paths: `<full path to uv> --directory <full path to this folder> run setledger mcp`. If it's working, it waits without an error; stop it with Ctrl-C and then Enter. Otherwise it says what's wrong. Claude Desktop keeps the server's own messages in `mcp-server-setledger.log`, in `~/Library/Logs/Claude` on macOS, `%APPDATA%\Claude\logs` on Windows and `~/.config/Claude/logs` on Linux.

## Development

Changes follow the workflow in [AGENTS.md](AGENTS.md): an issue, a branch, tests first, a review, and every check passing before the PR is merged. AGENTS.md lists the checks.

Turn on the pre-commit hook once per clone. It has [gitleaks](https://github.com/gitleaks/gitleaks) refuse a commit that contains a credential, such as a Spotify token:

```sh
mise install gitleaks
git config core.hooksPath .githooks
```

Without [mise](https://mise.jdx.dev), install gitleaks yourself, at the version in `mise.toml`. CI scans every commit too, but by then a pushed credential is already public.

The mutation run is one of the checks. Before opening a pull request, `uv run python scripts/mutants.py` (`mise run mutants`) tests every mutant, in a few minutes. After later commits, `--pull-request` (`mise run mutants:pull-request`) is enough. It keeps the last run's results and retests only the mutants of functions that changed since, those that a changed or removed test caught, and those a test file covers when anything else in it changed, such as a helper or an import. It retests every mutant when a dependency, a setting or a test helper changed. While working, `--changed` (`mise run mutants:changed`) is quicker: it retests only functions that changed and mutants not caught last time, and leaves the rest for the next `--pull-request` run. A pull request's CI run is a `--pull-request` run, starting from `main`'s last full run. A change to one function can let another function's mutant survive, which only a full run finds, so CI also runs one on `main` every night, and after a merge that changes a dependency, a setting, the test helpers or a migration. Changes to Markdown, YAML, `.claude/hooks/*.py`, `scripts/benchmark.py`, `scripts/secret_rules.py` and `scripts/smoke.py` can't change a mutant's result. A pull request that changes only those needs no mutation run, and CI skips it too, unless the mutation workflow itself changed. After a later commit, you can skip it if nothing else changed since your last full or `--pull-request` run that passed. A `--changed` run doesn't count.

Some tests try random sequences of operations on an archive. The normal test run tries a few, the same ones every time on CI. To try new ones for about 10 minutes, as CI does every night, before a risky change to how the archive is stored or matched:

```sh
uv run python scripts/random_sequences.py
```

`mise run random-sequences` does the same, and `--minutes <n>` changes how long it goes on. [The testing guidance](.claude/rules/testing.md#random-sequences) says what to do when it finds something.

Before opening a pull request that changes how the archive is stored, matched or queried, time the archive on an idle Mac:

```sh
uv run python scripts/benchmark.py
```

It builds made-up archives of 100, 500 and 2,000 sets in a temporary folder, in a minute or two, and prints how long imports, questions, backups and restores take. It never opens your archive or uses the network. Large, 2,000 sets, is the size that counts: about 20 years at two sets a week. A time over its limit there is marked `OVER`, but fails nothing, and CI doesn't run it, as timings vary too much there. If one is marked, run it again with the Mac idle. If it's still over, open an issue with a profile showing where the time goes, and only then change an algorithm or add an index. `--stress` adds 10,000 sets, which takes several minutes more and only shows how the times grow: a slow time there isn't a reason to change code.

With [Claude Code](https://claude.com/claude-code), install the skills the workflow uses once per machine:

```sh
claude plugin install mattpocock-skills@claude-plugins-official --scope project
claude plugin install superpowers@claude-plugins-official --scope project
```
