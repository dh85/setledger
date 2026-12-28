# Plan through the DJ's own Claude, over a local MCP server

SetLedger doesn't call an AI. It runs a local MCP server, and the DJ plans sets in Claude Desktop or Claude Code on their existing Pro plan: Claude suggests and critiques, and SetLedger's tools supply the archive, Spotify and Last.fm lookups, and the rules. The DJ has subscriptions, not API access, and didn't want to pay for an API. The rules are enforced by the tools, so a suggestion that breaks one can't be saved, however the conversation goes.

## Considered Options

- **The Claude API, called by SetLedger:** planning could live in SetLedger's own interface, but it means per-use API charges on top of a subscription already paid for.
- **A remote MCP server so ChatGPT could connect as well:** ChatGPT only connects to remote servers over HTTPS, so the archive and Spotify write access would be reachable from the internet through a tunnel, and reports disagree on whether Plus and Pro accounts can use write tools.

## Consequences

- Tests exercise the MCP tools directly. No AI is faked.
- Planning needs Claude Desktop or Claude Code. Everything else in SetLedger works without them.
