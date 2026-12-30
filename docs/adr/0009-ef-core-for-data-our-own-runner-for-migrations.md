---
status: proposed, until the spike's go or no-go
---

# EF Core for the archive's data, our own runner for its migrations

In the C# version (ADR 0008), EF Core reads and writes the archive, but it doesn't change the schema. Migrations are numbered SQL scripts, run by a small runner of our own through Microsoft.Data.Sqlite. The archive must never be left locked or half-migrated when a process is killed, and EF Core's own migrations don't promise that on SQLite. EF Core holds its migration lock as a row in a table, and [Microsoft's documentation](https://learn.microsoft.com/en-us/ef/core/providers/sqlite/limitations) says that a row left by a killed process makes every later attempt wait indefinitely.

The runner holds the archive, backs it up, turns foreign keys off, runs every pending script in one transaction, checks the foreign keys, and only then commits.

## Considered Options

- **EF Core for both:** the conventional choice, with tooling that writes the migrations. We'd have to work around the lock. Adding a check, a foreign key or a unique constraint also rebuilds the table, and we'd have to prove what a crash part way through leaves behind.
- **No EF Core, only SQL:** the fewest dependencies, and it leaves Native AOT open. But merging recordings and grouping songs change many tables together, and would be longer and easier to get wrong by hand.

## Consequences

- We write table rebuilds by hand, following SQLite's documented steps.
- A test compares EF Core's model with the migrated schema, as one does for SQLAlchemy and Alembic today.
- Holding the archive while it's migrated also settles #147. An archive that's up to date still opens without a hold.
- SetLedger is published as a self-contained program, not with Native AOT: Microsoft calls [EF Core's support for that](https://learn.microsoft.com/en-us/ef/core/performance/nativeaot-and-precompiled-queries) highly experimental.
