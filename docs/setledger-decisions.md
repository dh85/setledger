# SetLedger: design decisions

Decisions agreed while grilling the move from a Spotify playlist utility to SetLedger, a provider-independent archive of DJ sets and a tool for planning new ones. They feed the spec. Terms are defined in `GLOSSARY.md`. A decision that is hard to reverse gets an ADR in `docs/adr/` as well.

Status: agreed on 2026-12-28. Nothing is implemented yet. The next steps are `/to-spec` and then `/to-tickets`, in the order in item 44.

## Sets

1. **Every dated playlist imported from history is a performed set**, and it is trusted as exactly the songs played, in that order. A song with a preferred recording shows that recording, not necessarily the one played (ADR 0006). Planned and performed are statuses of one set, not separate records: a planned set becomes a performed set once its set date has passed (item 25).
2. **A set is identified by its venue and set date: a venue has at most one set per set date.** The set date is the night the set started, even when it ran past midnight. A theme (in practice Xmas or Halloween) is an optional label and doesn't identify the set.
3. **Duplicate sets are never resolved automatically.** The first import from history reports every duplicate set it finds, and so does every later import or new set. The DJ decides each case.

## Venues

4. **Every venue has one standard name, taken from how it is spelled in Spotify** (DD Rock, Pepsi Blues, Peaches & Cream). The first import from history proposes the list of standard names for the DJ to confirm. A venue name that doesn't match a standard name, a typo for example, is reported and the DJ decides what it is. Nothing is merged automatically.
5. **A venue changes its name in one step.** The DJ renames the venue in SetLedger, and every set at that venue takes the new name, in SetLedger and in its playlist in Spotify. It stays one venue with one history. Old names in the history, such as Double D Rock for DD Rock, are resolved during the first import: the DJ confirms they're the same venue, and the playlists are renamed to the standard name in Spotify, once SetLedger can write to it (item 6). SetLedger remembers a former name, so a playlist still carrying it is recognised.
6. **The DJ corrects a set's details in SetLedger, and SetLedger makes the same correction in Spotify,** renaming the playlist, so the two stay in sync. SetLedger therefore needs permission to change the DJ's playlists, not only to read them. That permission arrives with two-way sync (step 5 of item 44). Until then, corrections are kept in SetLedger, and they're pushed to Spotify once it does.

## Keeping SetLedger and Spotify in sync

7. **Syncing happens only when the DJ runs a command, or asks Claude to (item 51).** Nothing runs in the background.
8. **A playlist renamed in Spotify is picked up by SetLedger** the next time it syncs. A rename that changes the set's venue, set date or theme, or that no longer fits the pattern in item 37, is reported first, as item 37 reports odd names, and checked for duplicate sets (item 3). Only a rename that keeps all three is applied without asking.
9. **A performed set whose playlist's tracks changed in Spotify is reported.** If the DJ accepts the change, SetLedger updates the set to match Spotify. If not, SetLedger puts the playlist in Spotify back to the set's tracks, in order.
10. **A performed set whose playlist was deleted in Spotify is reported.** If the DJ confirms the deletion, SetLedger deletes the set too. If it was a mistake, SetLedger restores the playlist in Spotify from the archive.
11. **When both sides changed and the difference can't be resolved automatically, the DJ reviews both versions and chooses one.**

So the archive must hold enough to rebuild a set's playlist in Spotify: each track's Spotify identity, in order, as well as the details SetLedger shows.

## Tracks Spotify no longer has

12. **Every position in a set is kept, with what's known about it.** A track that has disappeared from Spotify stays at its position with the details SetLedger already has, or as an unknown track if it never had them. Local files and greyed-out tracks are kept with whatever details they have. A local file is its own recording, which the DJ can link to a song. An episode in a set playlist is reported for the DJ to keep, treat as a mistake, or leave for later (item 52). A restore puts back everything Spotify allows and lists what it couldn't.
13. **Sets with tracks that have disappeared from Spotify are reviewed on every sync, until each is resolved.** For each one, SetLedger asks the DJ whether to replace it with another recording of the song or to mark it as no longer available, taking it out of the Spotify playlist (item 14). Nothing runs in the background (item 7), so the review is part of syncing.
14. **The archive keeps what was played, for songs without a preferred recording.** A song with a preferred recording shows it in every set instead, in the archive and in Spotify, and a disappeared track of that song is replaced by it (ADR 0006). For any other song: if the DJ finds another recording of the song, the Spotify playlist gets that recording, and the archive keeps the original recording at that position and notes which recording stands in for it on Spotify. If no other recording can be found, the archive keeps the track as played, marked as no longer available in Spotify, and stops asking about it. The track comes out of the Spotify playlist. Rules and statistics always use the songs played. A restore uses the stand-ins and leaves out tracks marked no longer available.

## Spotify data

15. **SetLedger keeps whatever Spotify data syncing and restoring need, indefinitely, knowingly against Spotify's Developer Terms** (ADR 0003). There is no compliant way to sync or restore, because both need the Spotify IDs kept. SetLedger is a personal tool used by one person. Real Spotify data still never goes into tests, examples or AI-assisted development tools. The DJ's own conversation in Claude is the exception (ADRs 0004 and 0007).

## Songs and recordings

16. **There are two levels of sameness: recordings and songs.** A recording has SetLedger's own identity. A provider's ID (Spotify's first) that SetLedger has seen before always means the same recording, even if the provider later gives it another ISRC. An ID it hasn't seen is matched through its ISRC. A streamed track with neither an ID nor an ISRC is matched by its title, artists and length. A local file is its own recording, matched only with other local files, by the same details. A song groups recordings, and a cover or a live version is a different song from the original. SetLedger only asks when it's genuinely uncertain:
    - a recording with no similar recording is its own song, without a question;
    - titles and artists that are identical once standard version suffixes ("Remastered", "Radio Edit", "Extended Mix") are removed are grouped automatically, and listed in a summary the DJ can undo, unless the DJ's answers have left them in different songs: then the DJ is asked (#195);
    - live versions and covers are never grouped;
    - only near-misses are put to the DJ, in batches, and the answers are remembered. Recordings the DJ keeps apart are never in one song, even when one turns out to be a recording already grouped with the other, unless they later link a local file to that song (#150).

## The eight-set rule

17. **A planned set is checked against the venue's eight most recent performed sets before today,** or all of them when there are fewer than eight. Earlier planned sets at the same venue count as well. The window is counted in sets, not time.
18. **A repeat is reported, not refused.** Each one shows the song and the set and set date it came from. The DJ can keep it on purpose, and the choice is remembered.
19. **The same song never appears twice in one set.** A planned set can't hold a song twice. A performed set in the archive that holds one twice, for example from a mistake in an old playlist, is reported for the DJ to resolve.
20. **Songs played recently at other venues are discouraged, not reported as repeats.** Fresh songs are preferred over any song played elsewhere recently, and the more recently it was played, the more strongly it's discouraged. There is no fixed cross-venue window: each song in a planned set shows where and when it was last played at any venue.
21. **A lead artist may appear only once in a planned set,** except in a dedication set. In a performed set, where a request may have brought them back, it's only a warning (item 48). Other credited artists appearing again are only noted. An artist has SetLedger's own identity, matched through each provider's artist ID (Spotify's first), so two bands with the same name stay apart. A local file's artist is matched by name, once the DJ confirms the match.
22. **Artist variety across a venue's sets is preferred but not enforced.** The same artist with a different song is fine. When an artist does come back, a different song by them is preferred.

## From planned to performed

23. **The DJ builds a planned set in SetLedger,** which creates its playlist in Spotify. SetLedger suggests a set and reviews it adversarially: does it flow, does it follow the repeat rules, does it keep things fresh, does it balance new and deep cuts with more mainstream songs. It asks which slot the DJ has, first, middle or last, and in the first slot it keeps the strongest songs back from the quiet first 15 to 20 minutes. AI is part of this, as items 28 to 32 set out.
24. **On the night, the DJ edits the playlist in Spotify:** adding requests and deleting songs that weren't played. SetLedger picks up those changes afterwards.
25. **A planned set becomes performed automatically once its set date has passed.** It doesn't need confirming.
26. **A cancelled gig's planned set is deleted by the DJ.**
27. **Requests aren't recorded.** The archive holds what was played and nothing about why.

## Planning with AI

28. **The DJ plans in their own Claude (Claude Desktop or Claude Code, on a Pro plan), through a local MCP server that SetLedger provides** (ADR 0004). SetLedger never calls an AI API itself, and there is no ChatGPT support. SetLedger's tools hold the rules: saving a planned set is refused while it holds a song twice, a lead artist twice outside a dedication set, or a repeat not yet marked as kept on purpose. A repeat is never refused outright, because the DJ can always keep it (item 18). A song Spotify doesn't have can't be added. SetLedger ships a "plan a set" prompt that takes Claude through the steps below. The rules and the freshness ranking are useful on their own, without Claude.
29. **Planning starts with a direction.** The AI reads the rules and the venue's recent sets, and proposes a direction (alt rock or metal, for example) that differs from recent weeks. The DJ accepts it or picks another.
30. **The AI then suggests a set, songs from outside the archive included.** Every suggested song is checked against Spotify to confirm it exists, and its real duration is used to confirm the set fits the DJ's set length.
31. **The DJ challenges and refines the suggestion with the AI** until it's settled. Every revision is checked against the rules again.
32. **SetLedger creates the settled set as a playlist in Spotify,** where the DJ reviews it and fixes anything wrong. SetLedger picks up those fixes and saves them.

Song and episode titles, artists, playlist names and the DJ's play history reach Anthropic through the DJ's Claude conversation, whether planning, importing or syncing. The maintainer accepted this (ADR 0003).

## Mainstream and deep cuts

33. **How mainstream a song is comes from its Last.fm listener count,** not from the AI's judgement. Last.fm becomes a second outside system, behind SetLedger's own interface like Spotify (item 42), and its terms are checked when it's built.
34. **"Mainstream" is absolute and "deep cut" is relative to the artist.** A song is mainstream when its listener count is above a set number, a million to start with. It's a deep cut when its listener count is under a share of that artist's most-listened song, 10% to start with. Both thresholds are settings to tune against the real archive. A song Last.fm doesn't know is marked unknown, never guessed.
35. **"New" is split into two terms: unplayed (never played by the DJ in any set) and new release (first released recently).** The review balances the two separately. A new release is dated by the earliest release SetLedger knows of for any of the song's recordings, so a re-release on a compilation doesn't count as new. "Recently" is a setting, the last 12 months to start with.

## Interfaces

36. **The terminal and Claude first, and a local web app later if it's needed.** The import from history, syncing and the now-playing track list are subcommands that ask their questions in the terminal. Later imports and syncing can also be done through Claude (items 51 to 63). Browsing the archive and its statistics happens in Claude, through the same MCP tools used for planning. The web app would sit on the same core.

## Importing playlists

37. **A playlist is a set candidate only if the DJ owns it and its name exactly matches `<venue> <YYYY.MM.DD>`, with an optional ` (<theme>)`.** A set date before today makes it a performed set. One dated today or later makes it a planned set, until its set date has passed (item 25). A name that looks like a set but doesn't fit (another date format, an impossible date, no venue, extra text) is reported. The DJ either resolves it as a set, and SetLedger renames the playlist in Spotify to match once it can write to it (item 6), or marks it as not a set. Either answer is remembered. A playlist with no date is skipped and only counted. A theme seen for the first time is confirmed, like a new venue. Every sync looks for new dated playlists, so a set made directly in Spotify is found.

## The shape of a planned set

38. **The DJ gives the set length each time they plan,** and the venue's last set length is suggested as the default. The real Spotify durations of a planned set's recordings must add up to between 100% and 110% of the set length. The tolerance is a setting. Requests aren't planned for. Each slot has a short description that the "plan a set" prompt gives Claude. The first slot keeps its strongest songs back from the quiet first 15 to 20 minutes.
39. **A themed set is checked twice:** against the venue's eight most recent performed sets, as usual, and against that venue's previous two sets with the same theme. Two is a setting. Repeats from either are reported and can be kept on purpose. Themed sets count normally in the window for later sets. The theme sets the set's character, and Claude proposes a direction within it.

## Asking about the archive

40. **Claude answers questions about the archive through a few general query tools that it combines:** find songs (by venue, date range, artist, play count, last played, mainstream or deep cut, unplayed), list sets (by venue, date range, theme), show a set, and play counts (by song, artist or venue over a date range). Every answer uses the same definitions as the rules. Claude draws any charts.

## Storage

41. **SQLite, through SQLAlchemy 2's typed ORM, with Alembic for schema changes.** The database lives in the user's data folder, not the cache folder. SetLedger backs it up with SQLite's backup function before every schema change and every import or sync (item 60 says when, for a call through Claude). Migrations ship inside the package and run on start-up, and a check confirms the models and the latest migration agree.

## Boundaries

42. **Every outside system sits behind an interface in SetLedger's own terms, with an in-memory fake and one contract test suite run against both** (ADR 0005, which supersedes ADR 0002). A music library interface (Spotify first) reads and writes playlists and looks up recordings. A listener counts interface covers Last.fm. The domain model and the rules have no dependencies and are tested as plain Python. Storage keeps provider IDs in their own table, linked to recordings, so a new provider is a new adapter with no change to the schema. The MCP server and the subcommands drive the same operations: import, sync, plan, check and save.

## Naming

43. **The name is SetLedger, and the rename is the first ticket, before any new feature.** The package and command become `setledger`, with subcommands. Today's behaviour becomes `setledger now-playing`, which takes a Spotify playlist as now and, once the archive exists, a set as well. `spotify-playlist` stays as an alias that prints a deprecation note until the DJ removes it. The Spotify login folder moves to `setledger`, and the DJ logs in again rather than the old token being moved. The permission stays read-only until two-way sync (step 5 of item 44), which asks the DJ to log in once more. The maintainer renames the GitHub repository in GitHub's settings as part of the same ticket.

## Order of work

44. **Features arrive in this order, each usable on its own** (item 64 adds importing through Claude, during step 3)**:**
    1. the rename;
    2. the first import from history, read-only, with corrections kept in SetLedger;
    3. the MCP server and its query tools;
    4. the rules, as a check on any planned set;
    5. two-way sync with Spotify, including write permission;
    6. Last.fm;
    7. planning in Claude;
    8. later, a web app and then DJ software.

## Details confirmed at the end of the review

45. **Loading playlists is an import.** "Migration" means a database schema change.
46. **The first sync after a set date accepts the DJ's edits from the night without asking.** Only changes after that go through item 9.
47. **Deleting a set in SetLedger also deletes its playlist in Spotify.**
48. **In a performed set, a lead artist appearing twice is a warning,** because it was probably a request. A song twice is reported for the DJ to resolve (item 19).
49. **A repeat between sets is a warning the DJ can override,** never a refusal. Saving waits only until it's marked as kept (item 28).
50. **A change made on only one side is applied automatically, except where an item says to ask.** A change made in SetLedger is pushed to Spotify, and a playlist renamed in Spotify is picked up (item 8). A performed set whose tracks changed in Spotify, or whose playlist was deleted there, is always reported (items 9 and 10). When both sides changed, the DJ chooses (item 11).

Items 20 (no fixed cross-venue window), 35 (how a new release is dated), 41 (backups, migrations on start-up, the models-and-migrations check), 5 (former venue names remembered), 12 (unusual items) and ADR 0003's consequences were confirmed as written.

## Importing and syncing through Claude

Agreed on 2026-12-29 while grilling #111. These change items 7, 12, 15, 36, 41 and 44, and what reaches Anthropic (after item 32). The spec is #112.

51. **The DJ can import and sync by asking Claude, as well as in the terminal.** The first import from history stays in the terminal: the MCP server refuses to import while the archive holds no sets.
52. **A call never waits for the DJ. It returns its open questions** (ADR 0007). It imports everything it can, leaves out each set with an open question, and returns the summary with the questions. A near-miss doesn't hold a set back: its two songs stay separate until it's answered. Nothing is kept for an unanswered question, which is asked again at the next import. If the DJ answers only some of the questions about a set's items, none of those answers is kept and all of them are asked again. Answers about names are always kept. Whether an episode is part of the set can be left for later too, as the other questions can.
53. **Claude passes on the DJ's answers and never gives its own.** One tool imports and takes no answers. A second takes the answers, each repeating its question in words, so the DJ can check them when approving the call. That tool asks for approval on every call wherever the client supports it, and its description tells Claude to put every question to the DJ and leave out any they skip.
54. **An answer counts only for the question exactly as it was asked.** If the playlist was renamed or changed since, that answer is refused and the new question asked. The other answers still apply.
55. **An import through Claude always covers every new set playlist,** as in the terminal, even when the DJ says "this week's". It names the archived sets whose playlists have changed in Spotify since, which only syncing picks up. Once syncing finds new playlists (#76), one sync tool replaces the import tool.
56. **A call stops starting new playlists after about two minutes** and says how many are left, so Claude can call again. Claude Desktop is reported to end a call after about four. It reports progress as it goes. The terminal has no limit.
57. **At most ten near-misses are returned at a time,** after the questions about sets, with a count of the rest. One left for later is passed over for the rest of that conversation's import.
58. **The server never logs in to Spotify.** Without a usable login it refuses and tells the DJ to log in from the terminal: once now, and once more when syncing needs write permission. The Spotify app's client ID and redirect URI go in Claude's settings for the server.
59. **Spotify's silent waits are fixed first** (#52 and #58). On a long rate limit, the import stops, keeps the sets already stored and says how long Spotify asked it to wait.
60. **A call through Claude backs up the archive just before it first stores something or changes anything in Spotify,** so a call that only finds questions makes no copy. Its result names the backup.
61. **`setledger restore` puts a backup back,** after backing up the current archive. It lists the backups to choose from, and undoes everything since the one chosen. It's in the terminal only, so Claude can't replace the archive.
62. **`ungroup` becomes a tool in two steps:** one shows what the recording is grouped with, and one, with the DJ's approval, changes it. Linking a local file to a song waits until Claude can find songs (#71).
63. **Each sync ticket (#75 to #78) adds its part to the sync tool,** under items 51 to 60. Renaming a venue and deleting a set through Claude also show what will change and need the DJ's approval.
64. **This comes next in the order of work (item 44):** #52 and #58, then importing through Claude, then the rest of the query tools (#71) and the rules. The query tools were then built first, as nothing in them waits for the others.

## Changing the archive

Agreed on 2026-12-31 (#207, and #147 for migrations).

65. **Only one operation changes the archive at a time, and it can always be undone.** Every operation that changes the archive holds it throughout. While one does, any other is refused at once and changes nothing. Each backs the archive up first:
    - an import from the terminal and a restore, always. An import through Claude follows item 60;
    - undoing a grouping and linking a local file, only when that will change something;
    - migrating an archive, before the migration. Opening the archive holds it only when it needs migrating, and waits up to 5 seconds for something else to finish before it's refused.

    An operation also checks the archive's version once it holds it, and is refused if another process has changed that since it was opened. Asking about the archive needs neither a hold nor a backup, unless opening it has to migrate it. Each operation says for itself when to back up, so there's no shared framework, and syncing and preferred recordings follow this when they're built. Each has a test that it's refused while the archive is held.

## Moving to Apple Music

Agreed on 2026-12-31. Where these differ from an earlier item, these hold. Items 75 to 81 come from a live proof of concept, whose results are in `docs/research/apple-music-2026-12.md`.

66. **Apple Music replaces Spotify as the only provider** (ADR 0008), and its data is kept as Spotify's was (ADR 0009). SetLedger can't rename, reorder or delete Apple Music playlists, or take tracks out of them, so it lists those changes for the DJ to make. Items 5, 6, 9, 10, 11, 12, 13, 14, 23, 32, 37, 44, 47 and 50, what items 43 and 58 say about logging in again for write permission, what item 60 says about changing Spotify, and the sync and preferred-recording specs, assume that it can, and are to be redesigned before those parts are built.
67. **The first release only reads.** It imports set playlists by the existing rules, in the terminal. The MCP server changes only where its wording names Spotify.
68. **A recording's Apple ID is its catalogue ID,** with the ISRC the catalogue gives. A library ID is never a recording's identity, because it changes when a song is removed and added again. Item 75 covers songs whose catalogue ID no longer works.
69. **Each user brings their own Apple developer key.** The team ID, the key ID and the path to the private key file come from environment variables. SetLedger signs a developer token for each run, and a new one after a 401 (item 80). It never stores a token it signs, or copies the key. The user token is kept in SetLedger's private cache folder, readable only by the user. When it expires, a command in the terminal opens the browser to log in again. The MCP server never logs in (item 58).
70. **One small HTTP module is shared by every adapter that needs one,** and only it imports HTTPX2, used synchronously. It holds what isn't about any one provider: timeouts of 10 seconds, one pooled client for each run, retries, rate limits, checking URLs, network errors, logging, and a transport that tests can replace. Login, paging, reading responses and the messages the DJ sees stay in the adapter.
    - Tokens go only to the provider's API, over HTTPS. Redirects aren't followed.
    - Only reads are retried, at most twice, after a lost connection, a timeout or a 502, 503 or 504. A 401 has its own rule (item 80).
    - After a 429 it waits only if asked to for 10 seconds or less, and each wait counts as one of the two retries. Otherwise the import stops, keeps the sets already stored and says how long to wait, or to try again later if the provider doesn't say. This replaces item 59.
    - `--verbose` prints a line for each request: its method, path, status, time and retry number. It never shows a token, a header, a query string or a body.
71. **`now-playing` takes a playlist's exact name.** If two playlists have that name, it says so and stops. A song whose catalogue ID no longer works is shown with the library's own title and artist, without looking for an equivalent. A music video is left out of the track list, and a note says so. The `spotify-playlist` command goes. This replaces what item 43 says about Spotify playlists and the alias. Taking a set as well is still to come (#72).
72. **The archive starts afresh from Apple Music.** First, any set that's only in Spotify is copied to Apple Music. Then the DJ moves the old data folder somewhere safe, because an import skips a set that's already archived.
73. **The change is one spec, in an order that keeps `main` working:** the HTTP module, the Apple Music adapter under the existing contract tests, the commands, then removing Spotify. It comes before importing through Claude, and #52 and #58 close with Spotify's removal. The removal also deletes the saved Spotify login, and tells the DJ that they can remove SetLedger's access in their Spotify account.
74. **SetLedger runs on macOS and Linux only,** WSL included. The code that allows for Windows is removed in an issue of its own.
75. **A track whose catalogue ID no longer works takes Apple's equivalent song,** if its title and its whole artist text (`artistName`) are the library's, ignoring only capitals and spacing. SetLedger stores the equivalent's catalogue ID and ISRC. Equivalents are looked up one song at a time, unless Apple's reply to several is shown to say which song each one is for. The import always tells the DJ about these songs, and what to do:
    - **An equivalent was found:** the set is imported without a question. The summary lists each such song once, with its title, its artist and the sets it's in. It says that SetLedger has recorded Apple's current version, so the archive needs nothing, and that the DJ can replace the old copy in the playlist with the current one if it no longer plays. It adds that the set then counts as changed since its import, which does no harm.
    - **No equivalent matched:** the import names the set, the position, the title and the artist, and asks whether the DJ will replace the song before the next import, as it does for an unavailable item. It says how: find the song in Apple Music, add it to the playlist, move it to the same position and remove the old copy. If they will, the set waits for the next import, because a set already archived isn't read again. If they won't, the track is kept with its title, its artist and its old catalogue ID. It has no ISRC and isn't a local file. The summary lists it as kept.
    - **A kept track's song:** its artist has no Apple ID, so SetLedger can't match them to an artist it knows. Instead, it compares the track by artist name with the archive's other recordings, and asks the DJ about any with the same or nearly the same title, as it asks about a near-miss. Grouping them makes the song's plays count together. It's never grouped without asking, because two artists can share a name. The artist stays in the archive twice, so what's counted by artist can be slightly wrong.
76. **A track with no catalogue ID is a local file,** by the rule the music library interface already has. An unavailable item is one Apple sends without a title.
77. **Artists come from the catalogue song's list,** each with its Apple ID. With no catalogue song, the library's artist text is a single artist with no ID. That text is never split, because some artists' names contain "&" or a comma. A second artist is missed where the catalogue links only one.
78. **A set playlist that holds a music video is skipped.** The import names the position and asks the DJ to swap in the song. The other sets still import.
79. **A playlist is the DJ's own if Apple says they can edit it** (`canEdit`), and its change marker is `lastModifiedDate`. Neither needs a migration: a missing date is stored as an empty marker, which is never compared. A playlist someone else shares for editing may count as the DJ's own, if it's named like a set. Apple doesn't document that date for library playlists, so without it an import carries on. When the date is missing now, or was when the set was imported, whether the set changed is unknown, and it's never counted as changed. Apple names no owner, so the music library interface stops asking for one.
80. **A read that gets a 401 is tried again up to three times,** after a short, growing wait and with a newly signed developer token, because Apple sometimes refuses a good key. If Apple still refuses it, SetLedger checks the key alone, without the user token, because a 401 can also mean that the user isn't logged in or has no Apple Music subscription.
    - Only if that fails too does it say that Apple doesn't accept the key. Otherwise it tells the DJ to log in again and to check their subscription. It forgets the saved login first, so that the next run in the terminal opens the browser (#231).
    - Login checks the key alone in the same way before it opens the browser, because MusicKit reports a refused key as a "Storefront Country Code error".
    - After a 403 the DJ is asked to log in again (item 69). If it happens again after that, SetLedger tells them to open Apple Music and accept its privacy notice. They log in at most once a run, so a 403 for a login made in the same run gives that message at once (#231).
81. **The limits are on requests, not seconds,** because Apple's speed varies: one a run to find the user's storefront, which every catalogue request needs, one for every 100 playlists listed, two for each new set of up to 100 tracks and one more for each song that needs an equivalent, and none for a set already archived. Retries, the key check and the login aren't counted. A first import can take about 10 minutes, so it shows its progress. Tests use made-up data and never contact Apple, the Apple adapter passes the same contract tests as Spotify's, and every check in `AGENTS.md` stays. Before the release, the maintainer tries the login and one import by hand.

## Still open

- What the proof of concept couldn't show about Apple Music: how long a login lasts, what an empty playlist and a music video look like, whether `canEdit` is true for someone else's shared playlist, whether adding a song moves `lastModifiedDate`, how many equivalent songs match by title and artist, and whether Apple's occasional 401s stop once a key has been in use for a while.
- What the middle and last slots should aim for: the DJ writes these descriptions before step 7.
- What the DJ plays from at venues, Apple Music or DJ software. Needed for step 8, and it settles the risk ADR 0009 leaves open. Steps 2 to 7 go ahead before it's answered.
- How a set is marked as a dedication set. Needed for step 4.

Details for the spec to settle, raised in review:

- What restoring a backup means once syncing has changed Spotify since (item 61). Needed for #75.
- When exactly a set date "has passed", given that sets run past midnight (items 25 and 46). For example, the morning after, or the first sync on a later day.
- Whether an unknown track takes part in the review of disappeared tracks (item 13), given that it has no details to search on.
- Whether "an earlier planned set" (item 17) means an earlier set date or one planned earlier.
- Whether a planned set may hold a local file (items 12 and 28).
- Whether the rename deletes the old `spotify-playlist` token cache, or tells the DJ to (item 43).
- How long backups are kept (item 41).
- What the mainstream and deep cut filters of the query tools (item 40, step 3) answer before Last.fm arrives in step 6. For example, unknown, as item 34 marks a song Last.fm doesn't know.
- How a song's listener count comes from its recordings' counts on Last.fm (items 33 and 34): the sum, the highest, or the original recording's.
- Whether a planned set outside the 100% to 110% length tolerance (item 38) is refused when it's saved, or only warned about. Needed for step 7.
