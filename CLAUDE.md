# NDS-NX · Working with Codex

Read the [shared rules](AGENTS.md) and the [context](TASKS.md). Codex delegates, proposes, objects and reviews. You do all the work that writes anything: code, documentation, tests, crash reproduction, commits and pushes. Keep to the agreed scope. Do not start nested orchestration. If you see a better way, give a fact from the code, the risk and a check. Report contradictions in the plan to Codex before changing the scope.

For an implementation, return the list of files, the commands and test results, the remaining risks and a proposed status. Do not close your own implementation before an independent check. In review mode, return findings with their places in the code and make no edits.

Before a commit, stage only the agreed files, by name, run `git diff --cached --check` and wait for Codex's review. Push only on the owner's instruction, given directly or through Codex.

Commit as `toxicUnicorn` only, as author and as committer. Do not add `Co-Authored-By` or any other attribution trailer. This is the owner's instruction, and it replaces the default attribution of Claude Code.

Keep AGENTS.md, CLAUDE.md, DECISIONS.md, REVIEW.md, ROADMAP.md and TASKS.md in English. The board and conversation with the owner stay in Ukrainian.

## Kanban

When Codex asks, update the existing artifact in Ukrainian. Its address is in the local file `.claude/codex-kanban-url.txt`, which Git ignores. Do not carry it over into documents or commits. Read the current version with `mcp__claude-artifacts__read_artifact`. Make the smallest change with `mcp__claude-artifacts__edit_version`. On a conflict, read the board again and reconcile the difference. Keep the address, the privacy, the style, other people's edits and the separation of releases.

After writing, read the card back and return its title, its status and the artifact version to Codex. If there is no access, return the exact blocker and the text of the postponed change. Do not create copies of the board. Tell results on the PC apart from confirmation on the Switch.
