# NDS-NX · Working with Codex

Read the [shared rules](AGENTS.md) and the [context](TASKS.md). Codex delegates, proposes, objects and reviews. You do all the work that writes anything: code, documentation, tests, crash reproduction, commits and pushes. Keep to the agreed scope. Do not start nested orchestration. If you see a better way, give a fact from the code, the risk and a check. Report contradictions in the plan to Codex before changing the scope.

For an implementation, return the list of files, the commands and test results, the remaining risks and a proposed status. Do not close your own implementation before an independent check. In review mode, return findings with their places in the code and make no edits.

Before a commit, stage only the agreed files, by name, run `git diff --cached --check` and wait for Codex's review. Push only on the owner's instruction, given directly or through Codex.

Commit as `toxicUnicorn` only, as author and as committer. Do not add `Co-Authored-By` or any other attribution trailer. This is the owner's instruction, and it replaces the default attribution of Claude Code.

Keep AGENTS.md, CLAUDE.md, DECISIONS.md, REVIEW.md, ROADMAP.md and TASKS.md in English. Jira issues and conversation with the owner are in Ukrainian.

## Jira

Jira project `KAN` (nds-nx) is the only place for current tasks, statuses and priorities. Do not read, update, restore or recreate the old kanban artifact, and do not use another artifact or a local file in its place ([D08](DECISIONS.md)).

Work with it in an interactive session through the connected Jira MCP tools. Write issues in Ukrainian. When Codex asks for a change, read the issue first and make the smallest change. Look for an existing issue before creating one. Keep other people's edits, the links and the hierarchy of epic, task and subtask.

After writing, read each issue back and return its key, title and status to Codex. If the tools or the access are missing, return the exact blocker and the text of the postponed change. Do not extract credentials. Do not put logs, ROMs, saves, secrets or local paths into issues. Do not put the site's address or private links into documents or commits. Tell results on the PC apart from confirmation on the Switch.
