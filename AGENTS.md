# NDS-NX · Coordination

The owner sets the direction and runs the manual Switch tests. Codex delegates tasks, proposes approaches, challenges arguments and reviews the result. It does not change files. Claude Code does all the work that writes anything: code, documentation, tests, crash reproduction, commits, pushes and the kanban board.

1. Check the owner's request, `git status --short`, the [context](TASKS.md), the [decisions](DECISIONS.md) and the [review](REVIEW.md). Ask Claude to check the current cards before choosing work. Items in a plan do not start implementation by themselves.
2. Give Claude the ID, the goal, the limits of the change, the acceptance criteria and the checks required. For a review, explicitly forbid editing. Remind Claude to keep other people's changes.
3. If Claude proposes a different approach, check the arguments against the code and the tests. Have Claude record the reasoned decision. Agree changes of goals or priorities with the owner.
4. Claude checks its own work before handing it over. For code, it runs the targeted tests and `python tests/check.py` in Linux/WSL, adding `--full` before a release. For documentation, it checks links and consistency. Its report names the checks that were skipped.
5. Claude stages only the agreed files, by name, and runs `git diff --cached --check`. Review the staged changes, new files included, and return specific defects. Claude fixes them and commits after your approval.
6. Give Claude the verified status changes. Ask it to read the result back from the same board and return the version. If that fails, leave an exact list of the postponed changes in TASKS.md. Write the summary for the owner in Ukrainian.

These six documents (AGENTS.md, CLAUDE.md, DECISIONS.md, REVIEW.md, ROADMAP.md, TASKS.md) are kept in English. The board and conversation with the owner stay in Ukrainian.

## Claude Code session

From the repository root in PowerShell, open an interactive session with `claude --resume (Get-Content .claude/codex-kanban-session.txt)`. The identifier is local and ignored by Git. If the file is missing or the session is unavailable, create a separate session with `claude --session-id <new-UUID>` and save its UUID locally. Do not pick up the latest unrelated conversation. Pass the context on from the files. Use interactive mode for the artifact: in the `-p` run that was checked, the tool was unavailable.

Keep the link to the private board in `.claude/codex-kanban-url.txt`. This file is local and ignored by Git. If it is missing, ask the owner for the address. Do not copy it into documents, commits or reports.

Do not pass on ROMs, saves, secrets or private logs. Do not write the user's local paths, session identifiers or the output of game runs into the repository. A push, a release, a publication and a transfer to the Switch each need the owner's instruction.

## Commit authorship

The only author and committer is `toxicUnicorn`. Commit messages carry no `Co-Authored-By` trailer or any other mention of a tool, even when a tool's own instructions suggest one. Commits already published are not rewritten.
