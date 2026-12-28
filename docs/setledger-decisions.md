# SetLedger: design decisions

Decisions agreed while grilling the move from a Spotify playlist utility to SetLedger, a provider-independent archive of DJ sets and a tool for planning new ones. They feed the spec. Terms are defined in `GLOSSARY.md`. A decision that is hard to reverse gets an ADR in `docs/adr/` as well.

Status: agreed on 2026-12-28. Nothing is implemented yet. The next steps are `/to-spec` and then `/to-tickets`, in the order in item 40.

## Sets

1. **Every dated playlist imported from history is a performed set**, and it is trusted as exactly what was played, in that order. Planned and performed are statuses of one set, not separate records: a planned set becomes a performed set once it's played.
2. **A set is identified by its venue and set date: a venue has at most one set per set date.** The set date is the night the set started, even when it ran past midnight. A theme (in practice Xmas or Halloween) is an optional label and doesn't identify the set.
3. **Duplicate sets are never resolved automatically.** The first import from history reports every duplicate set it finds, and so does every later import or new set. The DJ decides each case.

## Venues

4. **Every venue has one standard name, taken from how it is spelled in Spotify** (DD Rock, Pepsi Blues, Peaches & Cream). The first import from history proposes the list of standard names for the DJ to confirm. A venue name that doesn't match a standard name, a typo for example, is reported and the DJ decides what it is. Nothing is merged automatically.
41. **A venue changes its name in one step.** The DJ renames the venue in SetLedger, and every set at that venue takes the new name, in SetLedger and in its playlist in Spotify. It stays one venue with one history. Old names in the history, such as Double D Rock for DD Rock, are resolved during the first import: the DJ confirms they're the same venue, and the playlists are renamed to the standard name. SetLedger remembers a former name, so a playlist still carrying it is recognised.
5. **The DJ corrects a set's details in SetLedger, and SetLedger makes the same correction in Spotify,** renaming the playlist, so the two stay in sync. The Spotify integration therefore needs permission to change the DJ's playlists, not only to read them.

## Keeping SetLedger and Spotify in sync

6. **Syncing happens only when the DJ runs a command.** Nothing runs in the background.
7. **A playlist renamed in Spotify is picked up by SetLedger** the next time it syncs.
8. **A performed set whose playlist's tracks changed in Spotify is reported.** If the DJ accepts the change, SetLedger updates the set to match Spotify. If not, SetLedger puts the playlist in Spotify back to the set's tracks, in order.
9. **A performed set whose playlist was deleted in Spotify is reported.** If the DJ confirms the deletion, SetLedger deletes the set too. If it was a mistake, SetLedger restores the playlist in Spotify from the archive.
10. **When both sides changed and the difference can't be resolved automatically, the DJ reviews both versions and chooses one.**

So the archive must hold enough to rebuild a set's playlist in Spotify: each track's Spotify identity, in order, as well as the details SetLedger shows.

## Tracks Spotify no longer has

42. **Every position in a set is kept, with what's known about it.** A track that has disappeared from Spotify stays at its position with the details SetLedger already has, or as an unknown track if it never had them. Local files and greyed-out tracks are kept with whatever details they have. A local file is its own recording, which the DJ can link to a song. An episode in a set playlist is reported for the DJ to keep or treat as a mistake. A restore puts back everything Spotify allows and lists what it couldn't.
43. **Sets with tracks that have disappeared from Spotify are reviewed periodically.** For each one, SetLedger asks the DJ whether to replace it with another version or to delete it. Nothing runs in the background (item 6), so the review is part of syncing. 
44. **The archive always keeps what was played.** If the DJ finds another version, the Spotify playlist gets that version, and the archive keeps the original recording at that position and notes which recording stands in for it on Spotify. If no other version can be found, the archive keeps the track as played, marked as no longer available in Spotify, and stops asking about it. The track comes out of the Spotify playlist. Rules and statistics always use what was played. A restore uses the stand-ins and leaves out tracks marked no longer available.

## Spotify data

11. **SetLedger keeps whatever Spotify data syncing and restoring need, indefinitely, knowingly against Spotify's Developer Terms** (ADR 0003). There is no compliant way to sync or restore, because both need the Spotify IDs kept. SetLedger is a personal tool used by one person. Real Spotify data still never goes into tests or AI tools.

## Songs and recordings

12. **There are two levels of sameness: recordings and songs.** A recording is identified by its ISRC, or by its Spotify ID when it has no ISRC. A local file is its own recording. A song groups recordings, and a cover or a live version is a different song from the original. SetLedger only asks when it's genuinely uncertain:
    - a recording with no similar recording is its own song, without a question;
    - titles and artists that are identical once standard version suffixes ("Remastered", "Radio Edit", "Extended Mix") are removed are grouped automatically, and listed in a summary the DJ can undo;
    - live versions and covers are never grouped;
    - only near-misses are put to the DJ, in batches, and the answers are remembered.

## The eight-set rule

13. **A planned set is checked against the venue's eight most recent performed sets before today,** or all of them when there are fewer than eight. Earlier planned sets at the same venue count as well. The window is counted in sets, not time.
14. **A repeat is reported, not refused.** Each one shows the song and the set and set date it came from. The DJ can keep it on purpose, for example a guest's request for something played last week, and the choice is remembered.
15. **The same song never appears twice in one set,** request or not. A planned set can't hold a song twice. A performed set in the archive that holds one twice, for example from a mistake in an old playlist, is reported for the DJ to resolve.
16. **Songs played recently at other venues are discouraged, not reported as repeats.** Fresh songs are preferred over any song played elsewhere recently, and the more recently it was played, the more strongly it's discouraged. There is no fixed cross-venue window: each song in a planned set shows where and when it was last played at any venue.
17. **A lead artist may appear only once in a set,** except in a dedication set or for a request. A request that brings a lead artist back is allowed, with a warning. Other credited artists appearing again are only noted. Artists are identified by their Spotify artist ID. A local file's artist is matched by name, once the DJ confirms the match.
18. **Artist variety across a venue's sets is preferred but not enforced.** The same artist with a different song is fine. When an artist does come back, a different song by them is preferred.

## From planned to performed

19. **The DJ builds a planned set in SetLedger,** which creates its playlist in Spotify. SetLedger suggests a set and reviews it adversarially: does it flow, does it follow the repeat rules, does it keep things fresh, does it balance new and deep cuts with more mainstream songs. It asks which slot the DJ has, first, middle or last, and in the first slot it keeps the strongest songs back from the quiet first 15 to 20 minutes. AI is part of this, as items 24 to 28 set out.
20. **On the night, the DJ edits the playlist in Spotify:** adding requests and deleting songs that weren't played. SetLedger picks up those changes afterwards.
21. **A planned set becomes performed automatically once its set date has passed.** It doesn't need confirming.
22. **A cancelled gig's planned set is deleted by the DJ.**
23. **Requests aren't recorded.** The archive holds what was played and nothing about why.

## Planning with AI

24. **The DJ plans in their own Claude (Claude Desktop or Claude Code, on a Pro plan), through a local MCP server that SetLedger provides** (ADR 0004). SetLedger never calls an AI API itself, and there is no ChatGPT support. SetLedger's tools hold the rules: saving a planned set that breaks one (a repeat not kept on purpose, a song twice, a lead artist twice) is refused, and a song Spotify doesn't have can't be added. SetLedger ships a "plan a set" prompt that takes Claude through the steps below. The rules and the freshness ranking are useful on their own, without Claude.
25. **Planning starts with a direction.** The AI reads the rules and the venue's recent sets, and proposes a direction (alt rock or metal, for example) that differs from recent weeks. The DJ accepts it or picks another.
26. **The AI then suggests a set, songs from outside the archive included.** Every suggested song is checked against Spotify to confirm it exists, and its real duration is used to confirm the set fits the DJ's set length.
27. **The DJ challenges and refines the suggestion with the AI** until it's settled. Every revision is checked against the rules again.
28. **SetLedger creates the settled set as a playlist in Spotify,** where the DJ reviews it and fixes anything wrong. SetLedger picks up those fixes and saves them.

Song titles, artists and the DJ's play history reach Anthropic through the DJ's Claude conversation. The maintainer accepted this (ADR 0003).

## Mainstream and deep cuts

29. **How mainstream a song is comes from its Last.fm listener count,** not from the AI's judgement. Last.fm becomes a third integration, kept behind SetLedger's own interface like Spotify and the AI, and its terms are checked when it's built.
30. **"Mainstream" is absolute and "deep cut" is relative to the artist.** A song is mainstream when its listener count is above a set number, a million to start with. It's a deep cut when its listener count is under a share of that artist's most-listened song, 10% to start with. Both thresholds are settings to tune against the real archive. A song Last.fm doesn't know is marked unknown, never guessed.
31. **"New" is split into two terms: unplayed (never played by the DJ in any set) and new release (first released recently).** The review balances the two separately. A new release is dated by the earliest release SetLedger knows of for any of the song's recordings, so a re-release on a compilation doesn't count as new. "Recently" is a setting, the last 12 months to start with.

## Interfaces

32. **The terminal and Claude first, and a local web app later if it's needed.** The import from history, syncing and the now-playing track list are subcommands that ask their questions in the terminal. Browsing the archive and its statistics happens in Claude, through the same MCP tools used for planning. The web app would sit on the same core.

## Importing playlists

33. **A playlist is a set candidate only if the DJ owns it and its name exactly matches `<venue> <YYYY.MM.DD>`, with an optional ` (<theme>)`.** A past set date makes it a performed set and a future one a planned set. A name that looks like a set but doesn't fit (another date format, an impossible date, no venue, extra text) is reported. The DJ either resolves it as a set, and SetLedger renames the playlist in Spotify to match, or marks it as not a set. Either answer is remembered. A playlist with no date is skipped and only counted. A theme seen for the first time is confirmed, like a new venue. Every sync looks for new dated playlists, so a set made directly in Spotify is found.

## The shape of a planned set

34. **The DJ gives the set length each time they plan,** and the venue's last set length is suggested as the default. The real Spotify durations of a planned set's recordings must add up to between 100% and 110% of the set length. The tolerance is a setting. Requests aren't planned for. Each slot has a short description that the "plan a set" prompt gives Claude. The first slot keeps its strongest songs back from the quiet first 15 to 20 minutes.
37. **A themed set is checked twice:** against the venue's eight most recent performed sets, as usual, and against that venue's previous two sets with the same theme. Two is a setting. Repeats from either are reported and can be kept on purpose. Themed sets count normally in the window for later sets. The theme sets the set's character, and Claude proposes a direction within it.

## Asking about the archive

39. **Claude answers questions about the archive through a few general query tools that it combines:** find songs (by venue, date range, artist, play count, last played, mainstream or deep cut, unplayed), list sets (by venue, date range, theme), show a set, and play counts (by song, artist or venue over a date range). Every answer uses the same definitions as the rules. Claude draws any charts.

## Storage

35. **SQLite, through SQLAlchemy 2's typed ORM, with Alembic for schema changes.** The database lives in the user's data folder, not the cache folder. SetLedger backs it up with SQLite's backup function before every schema change and every import or sync. Migrations ship inside the package and run on start-up, and a check confirms the models and the latest migration agree.

## Boundaries

36. **Every outside system sits behind an interface in SetLedger's own terms, with an in-memory fake and one contract test suite run against both** (ADR 0005, which supersedes ADR 0002). A music library interface (Spotify first) reads and writes playlists and looks up recordings. A listener counts interface covers Last.fm. The domain model and the rules have no dependencies and are tested as plain Python. Storage keeps provider IDs in their own table, linked to recordings, so a new provider is a new adapter with no change to the schema. The MCP server and the subcommands drive the same operations: import, sync, plan, check and save.

## Naming

38. **The name is SetLedger, and the rename is the first ticket, before any new feature.** The package and command become `setledger`, with subcommands. Today's behaviour becomes `setledger now-playing`, which takes a Spotify playlist as now and, once the archive exists, a set as well. `spotify-playlist` stays as an alias that prints a deprecation note until the DJ removes it. The Spotify login folder moves to `setledger`, and since SetLedger needs write permission, the DJ logs in again rather than the old token being moved. The maintainer renames the GitHub repository in GitHub's settings as part of the same ticket.

## Order of work

40. **Features arrive in this order, each usable on its own:**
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
46. **The first sync after a set date accepts the DJ's edits from the night without asking.** Only changes after that go through item 8.
47. **Deleting a set in SetLedger also deletes its playlist in Spotify.**
48. **In a performed set, a lead artist appearing twice is a warning,** because it was probably a request. A song twice is reported for the DJ to resolve (item 15).
49. **A repeat between sets is a warning the DJ can override,** never a refusal.
50. **When only one side changed, sync applies that change automatically.** Anything else goes to the DJ (item 10).

Items 16 (no fixed cross-venue window), 31 (how a new release is dated), 35 (backups, migrations on start-up, the models-and-migrations check), 41 (former venue names remembered), 42 (unusual items) and ADR 0003's consequences were confirmed as written.

## Still open

- What the middle and last slots should aim for: the DJ writes these descriptions before step 7.
- What the DJ plays from at venues, Spotify or DJ software. Needed for step 8.
