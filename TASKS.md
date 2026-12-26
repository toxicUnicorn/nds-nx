# NDS-NX · Handover

Jira project `KAN` (nds-nx) holds the current issues, statuses and priorities, and nothing else does ([D08](DECISIONS.md)). Mentions of a board or cards in older entries are history: that board was deleted on 26 December 2026. This file keeps the context needed to resume work between sessions.

- **Roles.** Codex delegates and reviews, Claude Code makes all changes, tests, commits and pushes. [Decision D06](DECISIONS.md).
- **OPS-01.** Codex gave Claude the plan, received a review and asked for the kanban board to be updated. [Result of the check](REVIEW.md).
- **OPS-02.** [GNU/Linux L1–L6](ROADMAP.md) covers the shared Rust/Slint client, the installer and acceptance on clean systems. Implementation and the release number wait for a priority to be set.
- **OPS-03.** The [v1.0.0 review](REVIEW.md) produced R1–R3, and R4 came from the community. All four are fixed in the published v1.0.1 (`f6d2a84`). On the board R1, R3 and R4 are done, and R2 waits for its files from the console to be examined. They are outside the 1.0 figures.
- **R4 · Ōkamiden.** The reporter's game is BOOE revision 0, built with v0.6.0 (`69d6e68`), and the local copy is the same revision. The crash was reproduced on the PC with v1.0.0 and is fixed in v1.0.1: the cause and the evidence are in the [review](REVIEW.md). The sun can be drawn and the next cutscene plays on the PC. The owner has confirmed the scene on the Switch.
- **OPS-04.** Check of all tracked Markdown files against the code and v1.0.1. The versioned baseline, the changelog's history, ndskit's own README and the generated compatibility pages stay as they are.
- **OPS-05 · Switch.** On 23 December 2026 the owner played 17 games in builds of `a6f9d53`, whose code is that of v1.0.1. Every build ID in the logs matches a local manifest. The results are on the [compatibility page](COMPATIBILITY.md). To fix by the shared mechanism: the message text in Dragon Quest IX, the shadows in Zelda: Phantom Hourglass, the pace of Animal Crossing (it feels like 30 or less at a reading of 60 FPS, cause unknown), the course preview in Mario Kart, GoldenEye's speed, and FPS at 6x in New Super Mario Bros., Super Mario 64 DS, GTA and Zelda. The logs of Animal Crossing and Chrono Trigger are of handheld sessions, and some samples there and in Zelda have raised clocks. Do not attribute earlier results to a new build.
- **v1.0.2.** Released on 24 December 2026 (`306aa3b`) with the fixes for S1 (text), S2 (shadows) and S4 (captures), checked on the PC only. The installer downloaded from the release page has the SHA-256 given in the release notes. It has not been installed. The evidence and the remaining risk are in the [review](REVIEW.md). S3 has no proven defect. S5 and S6 are open. On the Switch, check a battle message in Dragon Quest IX, Link walking on the beach in Phantom Hourglass, and the opening of Phantom Hourglass and the course preview in Mario Kart DS with "Lower it when slow" on.
- **KAN-307 · Tests.** The epic's work is on `main` since 26 December 2026. What the checks cover, what they do not and whether they notice a fault: [the baseline](tests/cover/BASELINE.md). Three workflows run on GitHub: `checks` on a push and a pull request, `nightly`, and `release check` by hand, which publishes nothing. All of it was checked on the PC and on GitHub, nothing on the Switch. The defects it found are in issues of their own, KAN-364 to KAN-374. What a review of the epic left for later: a pull request from a real fork (KAN-375, the owner's second account is needed) and known cases held by name, not by number (KAN-376).
- **Lua.** [Plan 8–9](ROADMAP.md) is the working version for the repository. The first possible implementation step is 8.2. The code has not been changed yet.

## After the 1.0.1 release

The release has been available on GitHub since 23 December 2026. This is not a list of defects.

- [x] Check the release page, the files and the installer's checksum.
- [x] Check the release notes and the [compatibility page](COMPATIBILITY.md) against the actual results.
- [x] Claude prepares a draft announcement in English for GBAtemp for the owner. It must have links to the release and its notes and to COMPATIBILITY.md, verified changes only, and short instructions for reporting a problem with `nds-nx report`, without saves or ROMs.
- [x] Codex reviews the draft. It has been reviewed and given to the owner. Only the owner posts it, and whether it has been posted is not known here.

For the next handover, give the Jira key, the limits, the expected result, the evidence of the checks and any postponed Jira changes.
