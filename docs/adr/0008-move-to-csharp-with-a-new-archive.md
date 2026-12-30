---
status: proposed, until the spike's go or no-go
---

# Move SetLedger to C#, starting with a new archive

The maintainer wants to own, review and extend SetLedger in C# for the long term, so it moves from Python to C# on .NET 10. This is a preference, not a performance claim: when it was decided, the Python command line started in about 0.3 s and its 898 test cases ran in 10 s. Type safety and an install that needs no uv or clone are secondary benefits. It happens now, before the rules, sync, Last.fm and planning are built, because each of those would otherwise be written twice. A throwaway spike must first pass the proofs in `docs/csharp-migration.md`, one of which is that the maintainer would rather maintain its code than the Python.

The C# version starts with an empty archive under another filename, and never reads or changes the Python one. The DJ runs the first import again.

## Considered Options

- **Stay on Python, and fix the specific gaps:** distinct ID types with `NewType`, and a packaged download. Much cheaper, and the right answer if the spike fails, but it doesn't meet the main reason.
- **Read archives made by Python:** it keeps the DJ's answers, but C# would have to take over Alembic's history, restore older backups and share a lock with Python. Rejected, because the maintainer doesn't need the existing data.
- **Convert a Python archive once, at the latest schema only:** cheaper than full compatibility, and rejected for the same reason.

## Consequences

- The DJ is asked the import's questions again, and any `ungroup` is lost. A track Spotify has removed since the Python import is an unavailable item this time: its set waits until the DJ replaces it, or agrees to keep it as an unknown track. A set playlist deleted in Spotify since then isn't imported, and one renamed or edited is imported as it is now.
- Going back is easy until Python is removed: its archive is untouched, and lacks only what's been done in C#: the sets imported, the answers given and any `ungroup`.
- Python takes no new features meanwhile, so importing through Claude (#112) and everything after it waits for the cutover.
- Behaviour must match, not the database file. It's checked with ported tests and with answers recorded from the Python version.
