# Claude gets open questions back from an import

An import or sync asks questions only the DJ can answer. Through Claude, no call waits for an answer: a call does everything it can, leaves out what depends on an open question, and returns those questions. Claude puts them to the DJ and passes the answers to a separate tool, which carries on. This works in any MCP client, and a conversation that ends part way leaves nothing half-finished, because an unanswered question is asked again next time.

## Considered Options

- **MCP elicitation**, where the server asks the DJ directly through a form, so Claude can't answer for them. Claude Code supports it, but in December 2026 reports disagreed on whether Claude Desktop, the DJ's main client, does. Desktop is also reported to end a call after about four minutes, which waiting for the DJ could use up. Rejected for now.
- **A paused import held in the server's memory**, which carries on from where it stopped. It would ask in the terminal's order and read each playlist once, but it's lost whenever Claude restarts the server. Rejected.

## Consequences

- The server can't prove that the DJ answered. The tool that takes answers is separate from the one that imports, so the DJ can approve each use of it, and each answer repeats its question in words the DJ can check.
- An answer counts only for the question exactly as it was asked. If the playlist has changed since, the answer is refused and the new question asked.
- Every question needs a "later" answer that leaves its set out.
- Questions can come in two or three rounds, and a set with an open question is read from the provider again.
- The terminal still asks each question as it comes up and waits for the answer.
