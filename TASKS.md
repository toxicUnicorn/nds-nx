# NDS-NX · Handover

Claude's kanban board holds the current cards and priorities. This file keeps the context needed to resume work between sessions.

- **Roles.** Codex delegates and reviews, Claude Code makes all changes, tests, commits and pushes. [Decision D06](DECISIONS.md).
- **OPS-01.** Codex gave Claude the plan, received a review and asked for the kanban board to be updated. [Result of the check](REVIEW.md).
- **OPS-02.** [GNU/Linux L1–L6](ROADMAP.md) covers the shared Rust/Slint client, the installer and acceptance on clean systems. Implementation and the release number wait for a priority to be set.
- **OPS-03.** The [v1.0.0 review](REVIEW.md) produced candidates R1–R3 for 1.0.1, and R4 came from the community. All four cards are on the board, outside the 1.0 figures. The fixes for 1.0.1 are written and have passed Codex's review. They have not been checked on the Switch.
- **R4 · Ōkamiden.** Reproduction on the PC is assigned to Claude Code. The reporter's game is BOOE revision 0, built with v0.6.0 (`69d6e68`), and the local copy is the same revision. The crash was reproduced on the PC with v1.0.0 and is fixed for 1.0.1: the cause and the evidence are in the [review](REVIEW.md). The sun can be drawn and the next cutscene plays on the PC. The next step is to check the scene on the Switch.
- **Switch v1.0.0.** We are waiting for the owner's manual run. Once the logs arrive, match the build ID and the scene, reproduce the failure on the matching revision and define a task by the shared mechanism. Do not attribute earlier results to a new build.
- **Lua.** [Plan 8–9](ROADMAP.md) is the working version for the repository. The first possible implementation step is 8.2. The code has not been changed yet.

## After the 1.0.1 release

The checklist starts only when the release is available on GitHub. It is not a list of defects and not a promise of a release.

- [ ] Check the release page, the files and the installer's checksum.
- [ ] Check the release notes and the [compatibility page](COMPATIBILITY.md) against the actual results.
- [ ] Claude prepares a draft announcement in English for GBAtemp for the owner. It must have links to the release and its notes and to COMPATIBILITY.md, verified changes only, and short instructions for reporting a problem with `nds-nx report`, without saves or ROMs.
- [ ] Codex reviews the draft. Only the owner posts it.

For the next handover, give the card's ID, the limits, the expected result, the evidence of the checks and any postponed board changes.
