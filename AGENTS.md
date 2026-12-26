# NDS-NX · Coordination

The owner sets the direction and runs the manual Switch tests. Codex delegates tasks, proposes approaches, challenges arguments and reviews the result. It does not change files. Claude Code does all the work that writes anything: code, documentation, tests, crash reproduction, commits, pushes and changes in Jira.

Jira project `KAN` (nds-nx) is the only place for current tasks, statuses and priorities, for both agents. The old kanban artifact was deleted on the owner's decision ([D08](DECISIONS.md)). Do not look for it, restore it or replace it with another artifact or a local copy.

1. Check the owner's request, `git status --short`, the [context](TASKS.md), the [decisions](DECISIONS.md) and the [review](REVIEW.md). Ask Claude to check the current issues in Jira before choosing work. Items in a plan do not start implementation by themselves.
2. Give Claude the Jira key, the goal, the limits of the change, the acceptance criteria and the checks required. For a review, explicitly forbid editing. Remind Claude to keep other people's changes.
3. If Claude proposes a different approach, check the arguments against the code and the tests. Have Claude record the reasoned decision. Agree changes of goals or priorities with the owner.
4. Claude checks its own work before handing it over. For code, it runs the targeted tests and `python tests/check.py` in Linux/WSL, adding `--full` before a release. For documentation, it checks links and consistency. Its report names the checks that were skipped.
5. Claude stages only the agreed files, by name, and runs `git diff --cached --check`. Review the staged changes, new files included, and return specific defects. Claude fixes them and commits after your approval.
6. Give Claude the verified status changes. Ask it to read each changed issue back from Jira and return the keys with their statuses. If Jira is unavailable, stop the Jira part, report the exact blocker and have Claude leave an exact list of the postponed changes in TASKS.md. There is no other tracker to fall back on. Write the summary for the owner in Ukrainian.

These six documents (AGENTS.md, CLAUDE.md, DECISIONS.md, REVIEW.md, ROADMAP.md, TASKS.md) are kept in English. Jira issues and conversation with the owner are in Ukrainian.

## Claude Code session

From the repository root in PowerShell, open an interactive session with `claude --resume (Get-Content .claude/codex-kanban-session.txt)`. The identifier is local and ignored by Git. If the file is missing or the session is unavailable, create a separate session with `claude --session-id <new-UUID>` and save its UUID locally. Do not pick up the latest unrelated conversation. Pass the context on from the files. The file keeps its old name, only the session matters. Work with Jira in interactive mode, through the Jira MCP tools connected to Claude. If they are missing, ask the owner to connect them. Do not extract credentials from a browser or from files.

Do not write the Jira site's address or other private links into documents, commits or public reports. The project key and the issue keys are enough.

Do not pass on ROMs, saves, secrets or private logs. Do not write the user's local paths, session identifiers or the output of game runs into the repository. A push, a release, a publication and a transfer to the Switch each need the owner's instruction.

## Commit authorship

The only author and committer is `toxicUnicorn`. Commit messages carry no `Co-Authored-By` trailer or any other mention of a tool, even when a tool's own instructions suggest one. Commits already published are not rewritten.
