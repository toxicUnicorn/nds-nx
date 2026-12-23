# Changes

**English** | [Українська](CHANGELOG.uk.md)

What each version changed, newest first. How each game plays: [COMPATIBILITY.md](COMPATIBILITY.md).

## Unreleased (towards 1.0)

- A crash on the console can be played again on the PC: each session keeps what was pressed, frame by frame
  (`input.txt` beside `log.txt`), and the save as it began (`session.sav`); `tools/repro.py` builds the game from
  the sources at hand (check out the commit the log's build line names) and plays it, and says whether it ends the
  same way.
- The games' work folders on the PC are kept under about 3 GiB: the folders of the games built longest ago are removed
  (a build of such a game starts from the beginning).
- `nds-nx report <folder>`: a game's folder from the card as one zip to attach to an issue (logs, input, the build's
  manifest and map, a crash's places named by the build's ELF; never the save).
- A cartridge file named in Cyrillic (no Latin letter or digit) builds under the cartridge's own title.
- All the repository's checks run with one command: `python tests/check.py` (`--full` before a release).

## 0.6.0 (23 December 2026)

Stability first, then speed that was measured.

- Castlevania: a game thread the game will not come back to gives its 16 MiB stack to the next one (it ran out of
  memory after the prologue).
- Mario Kart: a thread stack running past its end now stops the game with `exit: STACK_OVERFLOW`, and a VRAM bank going to or from the
  ARM7 is logged, for the next crash to name its cause.
- Each build names itself: a `build:` line near the start of the log; the ELF, map and manifest stay in
  `diagnostics/builds/<id>`; the log's last line says how the session ended.
- Faster: palette writes mid-frame no longer wait for the 2D threads (Animal Crossing); code a game copies into
  memory is built ahead of time from its profile (Kingdom Hearts); a capture of a clear-only 3D picture needs no
  GPU wait; cheaper thread switches.
- Measured as it is: exact FPS and a `session:` line (average, 1% low, frames over 33.4 ms); the capture's,
  the interpreter's and the geometry's share in the `perf` line.
- Tools: the compatibility list from `compat/games.json`; `tools/switch_logs.py` (logs from the console: summary,
  comparison, import); 3D checked against melonDS; 22 regression ROMs.

## 0.5.0 (23 December 2026): Architecture Baseline

- The point later versions are measured against (`baseline/v0.5.0`): stage 4 (what melonDS and DeSmuME do better:
  the timers, DMA, the 3D rules, captures) and a review's fixes.
- The window and the command line in Rust (`nds-nx.exe`): no Python or Qt for the user.

## 0.4.0 (22 December 2026)

- The first public version: Nintendo DS games to Switch homebrew by static recompilation; the Windows installer.
