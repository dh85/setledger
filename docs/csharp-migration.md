# Moving SetLedger to C#: requirements

Agreed on 2026-12-30 while grilling the move from Python to C# (#161). It feeds the spec: the next steps are `/to-spec` and then `/to-tickets`. Terms are defined in `GLOSSARY.md`, which doesn't change. The decisions that are hard to reverse are in ADRs 0008 to 0010.

Status: **no-go, decided by the maintainer on 2026-12-30,** before the spike was finished. SetLedger stays in Python, whose long mutation runs are being fixed there instead (#156). As item 7 says, the freeze on Python features has ended and ADRs 0008 to 0010 are rejected. The rest is kept as a record of what was considered.

## Why

1. **The main reason is long-term ownership.** The maintainer would rather own, review and extend SetLedger in C#. If the spike shows otherwise, the move stops.
2. **Type safety and easier installation are secondary.** Neither would justify the move alone.
3. **Speed isn't a reason, but it mustn't get worse, and mutation tests must be fast.** They're only useful while they're quick enough to run on every change, so item 28 gives them targets. Python on 2026-12-30, on an Apple M4 unless it says CI:

   | | Python |
   |---|---|
   | `setledger --help` | about 0.3 s |
   | Importing the MCP server's module | about 0.5 s |
   | 898 test cases, in parallel | 10 s |
   | A mutation run on CI that retests every mutant | 10 to 15 minutes in recent runs on `main`, and 40 on #160 |
   | A pull request's mutation run on CI | typically about 10 minutes |

## Python during the move

4. **Features are frozen in Python from now, the spike included.** It takes only fixes for bugs that could damage the archive or stop the DJ using it, apart from #160, and dependency updates until its checks are suspended (item 6). Its schema stays at revision 0006.
5. **The parity reference is a tagged commit on `main`,** tagged once #160 is merged. #158 and #159 are dropped, so #155 closes with #157. After an emergency fix to Python, the fixed commit is tagged as the new reference, the answers it changes are recorded again, and C# gets the same fix. "The tagged version" below means the newest.
6. **Python's checks are suspended when the first C# pull request is merged:** its tests, lint, types, mutation runs, security audit and dependency updates. They can still be started by hand, and an emergency fix to Python must pass them before it's merged. They aren't deleted, so a port that's abandoned can turn them back on.
7. **If the spike is a no-go,** the freeze ends and Python carries on, ADRs 0008 to 0010 are marked as rejected, and #158 and #159 can be taken up again. If it's a go, the issues about Python's mutation script (#50, #125, #128 and #156) are closed.

## The spike

8. **It's thrown away.** It lives on a branch that's never merged, and the port starts again, test-first, under every gate. Only its findings and its made-up test data are kept.
9. **It builds three thin slices, what their proofs need, and nothing else:**
   - the song-matching rules, `same_song_automatically` and `near_miss`, with no database;
   - `list_sets` through MCP, which only reads the archive;
   - `ungroup` in the terminal, the smallest command that holds the archive, backs it up and changes it.

   They use a data folder of their own, never the real one, so no made-up set is left where the port keeps its archive. Their proofs also need the migration runner with at least two migrations, backing up and restoring in storage with no command for them, and a helper that fills an archive with made-up sets and songs.
10. **It must prove seven things.** A failure means no-go when there's no reasonable fix within the spike's scope. The maintainer judges what's reasonable.

    | # | Proof | It passes when | If it fails |
    |---|---|---|---|
    | 1 | The archive | C# creates, migrates, backs up and restores its own archive. A process killed part way through a migration leaves the archive as it was, and the next one isn't blocked | No-go |
    | 2 | Song matching | It gives the same answers as Python for a large generated set of made-up titles, with accents, odd casing, brackets and more than 200 characters among them. On Linux, macOS and Windows | No-go |
    | 3 | Holding the archive | Of two C# processes, the second is refused at once, and a killed one lets go. On Linux, macOS and Windows | No-go |
    | 4 | MCP | `list_sets` gives the same results as in Python over the same made-up sets. Its arguments have the same names, types and defaults, and the same ones are required. It refuses the same calls, one with an unknown argument included, and SetLedger's own refusals match word for word. It works in Claude Desktop and Claude Code | No-go |
    | 5 | Publishing | One file for each system runs on a machine without .NET, and on Linux without ICU, the system's Unicode library. It starts no slower than Python on all three systems, measured as below | No-go |
    | 6 | Mutation testing | Stryker.NET gives the same results twice, a single harmless mutant can be excused with a reason, and the port is projected to meet every target in item 28 | The maintainer chooses: a slower target, a weaker gate, or no-go |
    | 7 | Ownership | The maintainer has read the code and would rather maintain it than the Python | No-go |

    **Startup** is timed for `--help`, and from starting the server to its first MCP answer. Python is started as the DJ starts it, with `uv run setledger`, on the same machine. Each is run once and then ten times more. C#'s median of the ten may be at most 10% above Python's, to allow for ordinary variation. The first run is reported, but isn't part of the proof.

    **Mutation runs** are timed on the slices, one with no database and one with, and projected from the number of mutants the whole port is likely to have. One of the runs timed is a pull request that makes Stryker retest every mutant.

11. **It also settles which versions work together:** xUnit, its test platform, the coverage tool, FsCheck, the architecture test library and Stryker.NET. It reports the published file's size. It also chooses where .NET's Unicode data comes from, since on Linux .NET uses whichever ICU the system has: bundled with the program, or a mode that needs none and still passes proof 2.
12. **It ends with a written go or no-go** on its ticket: the evidence for each proof, and the maintainer's decision. On a go, ADRs 0008 to 0010 become accepted.

## The design

13. **.NET 10**, the long-term support version, and the C# version that comes with it. No ASP.NET Core, MediatR, repository for each table or dependency-injection container, beyond what the MCP SDK needs for itself.
14. **Six projects, whose references enforce most of today's import rules:**

    | Project | Holds | May use |
    |---|---|---|
    | `Core` | Domain rules, the music library interface, text helpers | Nothing |
    | `Storage` | The archive, migrations, backups and the hold. The only user of EF Core and SQLite | `Core` |
    | `Operations` | Import, grouping, queries, restore, settings and now-playing lines | `Core`, `Storage` |
    | `Spotify` | The Spotify adapter. The only user of HTTP | `Core` |
    | `Mcp` | The MCP tools. The only user of the MCP SDK | `Core`, `Operations`, `Storage` |
    | `Cli` | The commands and prompts, and starting everything. The only user of System.CommandLine | All of them |

    References and packages aren't passed on to a project that didn't ask for them, or `Cli` could use EF Core through `Storage`. What a project doesn't mean to share is `internal`.
15. **Architecture tests check what references can't:** queries can't reach importing, grouping, restoring or the music library, namespaces have no cycles, and an outside library is used only by the project that owns it. What only reads the archive is given a read-only interface, as `ArchiveReader` is today.
16. **Types say what's meant.** Songs, recordings and artists each have an ID type of their own, so one can't be passed for another. Questions, their answers and what's at a set's position are closed sets of records. "Later" is a named answer, never `null`.
17. **The archive is `setledger.db`,** in the same data folder as the Python one, which is never read or changed. Both versions keep their backups in the `backups` folder, so C# lists and restores only those whose names start with `setledger-`. Its first migration makes the tables, constraints and checks of revision 0006. A difference needs a reason.
18. **EF Core handles data, and our own runner the migrations** (ADR 0009).
19. **Holding, backups and restoring keep today's guarantees:**
    - only one import, `ungroup` or restore runs at a time, across processes, and a second is refused at once;
    - the hold ends with its process, however that ends, and the archive can be read meanwhile;
    - storing a set, with all its merging and grouping, happens whole or not at all;
    - a backup is made with SQLite's backup function, and gets its name only once it's complete;
    - a backup that couldn't be opened is refused before anything changes, and a restore works while Claude's server is running.
20. **The Spotify client is our own** (ADR 0010). Its token goes in its own file, so the DJ logs in once more. The app's details stay in `SPOTIPY_CLIENT_ID` and `SPOTIPY_REDIRECT_URI`, so both versions run with the same setup. `settings.toml` stays where it is, and both versions read it.

## Parity

21. **Every Python test case is accounted for.** A checklist in the repository maps each to its C# test, or gives the reason it has none, such as a test of Alembic. The tests go through the same public interfaces (ADR 0001), with the same made-up data.
22. **Python's answers are recorded.** A script, outside `src/setledger`, runs the tagged version on made-up inputs and saves the results as JSON, which the C# tests must match. The files are kept outside the test projects, as Stryker retests every mutant a test project covers when a file in it that isn't C# changes. The nightly run finds any mutant that a changed answer lets survive. The answers cover:
    - **the text rules**, with thousands of generated cases: set names, dates, song titles, near-misses, and which spelling or artist is suggested first;
    - **whole imports**, several in a row: the questions asked, in order, the summary and the sets;
    - **the queries**, and the exact wording of SetLedger's own prompts, summaries, errors and refusals.
23. **Python's text handling is the likeliest source of differences.** .NET has no built-in match for `SequenceMatcher`, which changes how it works from 200 characters, or for `casefold`. Unicode data can also differ between systems, so the text rules are tested on all three. Sorting, Unicode normalisation and the regular expressions' `\w`, `\s` and `\b` need checking as well. So do the names and values SetLedger quotes in its messages, which C# must quote as Python's `repr` does: `'DD Rock'`, but `"Ed's Bar"`.
24. **Only these differences are allowed:**

    | Difference | Why |
    |---|---|
    | Help and usage text | System.CommandLine lays it out its own way. Commands, arguments and exit codes stay the same |
    | No `spotify-playlist` command | It's already deprecated |
    | A rate limit is reported with its wait, and login times out | Fixes #52 and #58. Spotify's own errors (500, 502, 503 and 504) still get a short, bounded retry |
    | An archive that's held isn't migrated | Fixes #147 |
    | Text written by a library, such as why a date, `settings.toml` or a connection was refused | It comes from pydantic, `tomllib`, `requests` and others, which C# doesn't use. The same input is still refused, the argument or file at fault is still named, and SetLedger's own words around it stay the same |

    Any other difference is a bug in C#, or a decision for the maintainer that's added here.
25. **No real Spotify data** goes into tests, recorded answers or examples (ADR 0003).

## Quality gates

26. **The bar stays where it is:**

    | Python | C# |
    |---|---|
    | `ruff`, `ty` | Nullable reference types, .NET's analysers and code style, with every warning an error, and `dotnet format` |
    | `lint-imports` | Project references and the architecture tests |
    | `deptry`, `uv.lock` | Central package versions, and lock files that CI refuses to change |
    | `uv audit` | NuGet's audit as an error, and weekly |
    | 100% of lines and branches | The same, leaving out only code the compiler generates |
    | Hypothesis | FsCheck |
    | mutmut and `scripts/mutants.py` | Stryker.NET |

27. **Every mutant is caught, or excused where it is** by a comment with a reason a reader can check.
28. **Stryker.NET is used without a wrapper.** A pull request tests what changed since `main`, with Stryker's own option. Every night, everything is tested, with a job for each project. The same full run starts on `main` after a merge that changes a test helper, the central package versions or a lock file, as Stryker can miss what those affect in a pull request. When a full run fails, `main` is fixed first. Its targets, timed from start to finish with jobs in parallel:

    | Run | Target |
    |---|---|
    | A pull request, on CI | A median of 5 minutes or less over the last 20 that changed C# code, or over all of them until there are 20, and never over 10 |
    | A pull request that makes Stryker retest every mutant, such as one that changes a test project's lock file | 15 minutes or less, and left out of the median |
    | Every mutant, on CI | 15 minutes or less |
    | One changed source file, on the maintainer's Mac | 1 minute or less |

    Waiting for a CI machine doesn't count. CI reports each run's time. A missed target is fixed before the next step starts, by making tests faster or splitting jobs. Only the maintainer can lower the bar or change a target. Stryker's newer test runner is a preview, and reusing an earlier run's results is experimental, so neither is used unless the spike shows it gives the same results as the standard setup.
29. **A timeout counts as caught,** but the run lists them, and a rise is looked into.
30. **Pull requests are tested on Linux and Windows,** and `main` on macOS too. The run on a Mac before a pull request stays.

## Publishing

31. **Each release has one self-contained file for each system:** macOS on Apple silicon, Windows on x64 and Linux on x64. It's compiled partly in advance, and not trimmed. It goes on a GitHub release when a version is tagged.
32. **CI tests the published file on each system:** it starts, makes an archive and answers an MCP call. On Linux, that's a machine without ICU. Until Python is removed, CI also compares its startup with Python's, as in item 10.
33. **It isn't signed with a paid certificate.** The README says how to install it from the terminal, how to point Claude at it, and that on Windows Claude must be closed before it's replaced. There's no Homebrew, winget or automatic update.

## Side by side in one repository

34. **C# lives in `dotnet/src` and `dotnet/tests` on `main`.** Python's folders stay where they are. The glossary, ADRs and issues are shared.
35. **`checks` and `mutants` stay the statuses `main` requires.** While Python's checks are suspended, they cover the C# code.
36. **`AGENTS.md`, the testing rules, the review brief and the Stop hook get a C# part** with the first pull request, so agents don't follow Python's rules in C# code.
37. **Nothing in C# is released before cutover.** Trial builds are for the maintainer's own checks, and use a data folder of their own.

## The steps

One behaviour at a time, each finished from the terminal to the database where it has both. Each step is one or more pull requests, and each pull request closes a ticket of its own. After any step, `main` passes its checks, and Python is as it was, as its source hasn't changed.

Every ticket's criteria include: its Python test cases are ported and ticked off, its recorded answers match, every gate passes, and no Python source has changed. A test case or a recorded import belongs to the first step that has everything it needs.

| Step | Done when |
|---|---|
| 1. Foundation | The six projects build. Every gate in item 26 runs on CI, and a deliberate breach of each was seen to fail. The agent setup covers C#. Python's checks are suspended. The reference commit is tagged, the checklist in item 21 lists every Python test case, and the script in item 22 records its first answers. CI reports how long mutation runs take |
| 2. Text rules | Set names, dates, version suffixes, automatic grouping and near-misses match every recorded answer |
| 3. The archive | It's created, migrated, held, backed up and restored with every guarantee in item 19, tested with processes that are killed. EF Core's model and the migrated schema agree |
| 4. First import | Made-up set playlists become performed and planned sets, with new venue names confirmed in the terminal. A recording is known again by its provider's ID or its ISRC. Importing again changes nothing and asks nothing |
| 5. Import questions | Odd names, themes, venue and theme spellings, duplicate sets, unavailable items, episodes, and one recording held twice in a set, each in its own pull request. A set playlist that can't be read, Ctrl-C and a lost connection keep the sets stored before them |
| 6. Recordings and songs | Matching tracks with no ID or ISRC, such as local files, by their details, merging two recordings that turn out to be the same, automatic grouping, near-misses in batches, recordings kept apart, `ungroup`, linking a local file, and a song held twice in a set as two recordings. A property test shows that two recordings kept apart are never in one song |
| 7. Asking | The queries match their recorded answers. The five MCP tools have the same names, inputs, results and refusals, and nothing but MCP messages reaches standard output |
| 8. Spotify | Reading playlists passes the contract tests, and every wrongly shaped response is reported by position and field. Login works by hand on each system, and the token is private. `now-playing` prints the same lines |
| 9. Publishing | CI builds item 31's files and tests them as item 32 says. Nothing is released yet |
| 10. Cutover | The conditions below |

Steps 7 and 8 don't depend on each other. **Step 6 is the hardest:** its Python code had bugs #143, #150 and #153. It gets the most generated cases, and a review of its own.

## Cutover

38. **C# takes over once all of these are true:**
    1. Every Python test case is accounted for, and every recorded answer matches.
    2. A full mutation run on `main` passes, mutation runs meet item 28's targets, and so do the published files' tests on all three systems, startup included.
    3. The maintainer has run a first import from their own Spotify account with the published file, starting with no `setledger.db`. Run again, it changes nothing.
    4. Python and C# agree on the maintainer's own playlists. Python imports into an empty data folder, leaving its own archive alone, and both are given the same answers. The maintainer compares the summaries and some of the sets. No agent sees that output (ADR 0003).
    5. Claude Desktop and Claude Code answer questions through the C# server.
    6. The maintainer has backed up, restored, and stopped an import part way with Ctrl-C.
39. **Cutover is a release and a change to Claude's settings.** No data is converted.
40. **Going back is easy.** Until Python is removed, point Claude at it again: its archive lacks only what's been done in C#: the sets imported, the answers given and any `ungroup`. Afterwards, check out the tagged commit, which has the code and its locked dependencies.
41. **Python is removed after two weeks of normal use** that include at least two imports of new sets, with no serious bug open. One pull request deletes it. Another moves C# to the top level and changes nothing else.
42. **Features resume once Python is removed,** so going back never loses one. The open specs (#62, #86 and #112), their tickets, `docs/setledger-decisions.md` (items 41, 42 and 43) and the ADRs that name Python libraries are brought up to date first. Work resumes with #112.

## Out of scope

- Reading, converting or restoring a Python archive.
- New features, and any change to the rules in `GLOSSARY.md`.
- Native AOT, other processors, paid signing and package managers.
- Anything that changes `src/setledger`, apart from an emergency fix (item 4).

## For the spec to settle

- The tag's name, and how versions are numbered.
- What replaces the Python hooks in `.claude/hooks` once Python is removed.
- How the folder names platformdirs gives on each system are matched in .NET.
- How a spike or trial build is given its own data folder on each system.
- Which library reads `settings.toml`. `Operations` owns it.
