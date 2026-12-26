# Test through public interfaces

Tests exercise a module only through its public interface, so that code can be restructured without rewriting the tests that protect it. The first public interface is the command line, `main(argv)`, from arguments to output and exit code.

## Considered Options

- **Unit tests for each function**: they would point more precisely at a failure, but would break as soon as those functions were split, renamed or moved, which is what the tests need to make safe.

## Consequences

- A failing command-line test shows what the user would see go wrong, not which function caused it.
- When a module with a clear boundary lands, it gets unit tests at its own public interface. The command-line tests stay.
