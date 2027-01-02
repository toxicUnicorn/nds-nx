# Changes

**English** | [Українська](CHANGELOG.uk.md)

What each version changed, newest first. How each game plays: [COMPATIBILITY.md](COMPATIBILITY.md).

## Not released yet

- More of a game's code is known ahead of time: the routines of threaded code, each of which ends by going on to the next
  along a list. The sound mixer of The Sims 2 is such code: the interpreter had 45% of the emulation's time in the game's
  streets and has 1.6% now; a frame takes 7.8 ms instead of 11.4 on the Switch. Of 96 cartridges the code of no other changes.
- So are the routines that go on to the next by a table, as an emulator's do, one for each instruction, and a function that
  only a pointer names and that lies right after zeros. In Sonic Classic Collection the interpreter takes 0.33 ms of a frame
  instead of 1.69 on the Switch. Two other cartridges of 96 get a few more entries into code known before.
- A cartridge changed by a patch or damaged, whose ARM9 program says of itself what cannot be, is refused with the reason,
  the numbers and what to do, instead of "lies outside the cartridge". Which cartridges are taken has not changed.
- The log counts the time that the interpreter runs changed code as the interpreter's: it was given to the ARM9.
- `tools/switch_logs.py missed` says from the logs which code the recompiler missed, why, and what it cost.
- "Show clocks and load" no longer counts the game's wait for the last picture, and for the 3D it reads back, as the CPU's
  work: games that capture the 3D showed 98 to 100% with time to spare. The log says both waits apart.
- A log with lines lost (the card did not take them in time) counts each line, and `tools/switch_logs.py` marks such a log
  as not whole and imports nothing from it; how the game ended stays as it was.
- The compatibility list: 25 more games were taken past their openings to play itself by automatic runs on the Switch. Of 97
  cartridges, 95 are playable, 1 has minor faults and 1 needs an accessory.

## 1.1.1 (1 January 2027)

**Compatibility and accuracy.** Install 1.1.1 and **build your games again**: updating nds-nx alone changes nothing in a
`.nro` built earlier. The saves on the card stay.

Faults that 57 more games showed. Each is mended for any game, none by its name.

- A game that gives the 3D more commands than the DS's queue holds now waits for room, as on the DS. Need for Speed: Most
  Wanted hung, and the console with it.
- A save chip of 512 bytes is recognised by the game's first read, not its first write: Dora's Big Birthday Adventure, Big
  Hero 6, Captain America and Modern Warfare: Mobilized said that their save could not be used.
- A game that talks to the save chip by itself no longer waits for ever for it to be free: Dementium II showed a white screen.
- An interrupt handler that puts its return address together in a way of its own no longer ends the game: Diddy Kong Racing DS.
- Games with a scheduler of their own written in assembly no longer end with a fault or fill the stack: Final Fantasy
  Tactics A2, X-Men Origins: Wolverine.
- Polygons on the far plane, such as a flat map, are no longer missing above 1x: Civilization Revolution had black squares.
- A game that shows both screens from captured pictures no longer shakes above 1x: Big Hero 6.
- More of a game's code is translated ahead of time: jumps whose address comes by several paths or from a table of addresses,
  and Thumb functions that return by `mov pc, lr`. C.O.P.: The Recruit fell to 40 FPS as it loaded and in its films, and now
  averages 60.

Tested: automatic runs of about three minutes on the Switch, handheld, at 5x and stock clocks, mostly of a game's beginning. The
mended games and nine new ones averaged about 60 FPS with no crash ([table](COMPATIBILITY.md)). No game was played
through. Docked mode, 6x and sound were not tested; a save was seen to load in Dora alone.

## 1.1.0 (31 December 2026)

**Performance & Stability Update.** Install 1.1.0 and **build your games again**: updating nds-nx alone changes nothing in a
`.nro` built earlier. The saves on the card stay.

In automatic runs on the Switch, handheld, at 5x and stock clocks, 38 games averaged about 60 FPS. What that does and does
not say is below, under "Tested".

Speed:

- The 3D costs the GPU much less: decoded textures are kept and used again, most polygons have short shaders, what is hidden or clear all
  over is not worked out, and a scene is drawn again only when something in it has changed.
- The picture is made on another core while the game goes on with its next frame, and the 3D's geometry is shared between
  cores. A game no longer waits for the 2D at each line it changes.
- The games' own code is cheaper: registers live in variables, the main memory is reached by a shorter way, and overlays
  that a game unpacks itself are recompiled too (all 366 of Golden Sun: Dark Dawn's are such).
- Lines of the log are written to the card by a thread of their own.

Pictures:

- A game with 3D on both screens no longer jerks above 1x: a captured picture is kept at the scale it was drawn at.
- A screen shown live and captured in turn no longer flickers a step lighter and darker.
- Fog, edge marking and toon colours are read right on the Switch. Mosaic of backgrounds and sprites.

Stability:

- Games with a scheduler of their own no longer leave calls on the stack, which grew as they were played: Metal Slug 7 and
  Kirby Super Star Ultra.
- With little memory a game's threads take smaller stacks, and want of memory is told instead of the game closing without a
  word. Tried with 360 MB, about what a start from the Album leaves; a start from the Album itself was not. A cartridge of 256 MB or more still needs all of the console's memory: start it over a game (R held).
- When a fault is noticed, on any thread or in the GPU, nds-nx tries to write the save first, then says in the log and on the
  screen what it was. A card or a GPU that stands still for good can still hold it up.
- The ARM9's DMA no longer writes over the memory that is the processor's own, as on the DS.

Building:

- Code made for another version of the runtime is told apart and refused, with the reason said.
- On Windows games build where the user's name or a folder is written in Cyrillic or other letters than English ones. Before,
  the compiler could not find its own files there ("cannot open linker script file"). Where Windows leaves no way to do it
  (a disk without short names, letters foreign to the system), the program says so and asks for another folder.

Tested:

- The 38 games were played by recorded buttons, from 1 to 19 minutes each and mostly at their beginning, by a build shortly
  before this one. **No game was played through.** Their averages were 59.99 to 60.06 FPS; single slow frames remain where a
  game loads or starts a scene (Golden Sun's slowest hundredth of frames runs at 43 FPS).
- With the last changes 11 of them were run again, Metal Slug 7 for 33 minutes, and three saved and loaded.
- Not tested: docked mode, 6x, sound, long play by hand.
- A player reported that Ninja Gaiden Dragon Sword closes after its prologue. It was not seen here. Little memory may be
  the cause and is mended, but **this is not confirmed**. If it still happens, please open an issue with the log.

How each game was seen: [COMPATIBILITY.md](COMPATIBILITY.md).

## 1.0.4 (27 December 2026)

A fix for games that crash as they start. The new code is checked on the PC, not yet on the console. **Install 1.0.4 and
build your games again**: a `.nro` built earlier keeps the fault.

- Games built with the compiler that nds-nx downloads on Windows closed at once, before their first picture. The log ends
  with `exit: HOST_EXCEPTION` after `0 VBlanks`. A variable kept for each thread was looked for where the Switch has none,
  so the first line drawn was a write to a wrong address. The runtime has no such variables now. Versions since 0.5.0 have
  the same code; games built with devkitPro's own compiler are not affected.
- The checks compile everything that runs on the Switch and look for such an access in the machine code. The release check
  does it with the same compiler that players get.

## 1.0.3 (26 December 2026)

Stability and recompiler accuracy. Checked on the PC, not yet on the console. **Build your games again to get it**: a
`.nro` built earlier keeps the old code.

- The recompiler finds a game's functions more exactly. Held to the function lists of two decompilation projects (only
  addresses, sizes and ARM or Thumb are read), it agrees on 15,601 of 15,666 functions in New Super Mario Bros. (15,261
  before) and on 24,510 of 24,608 in Phantom Hourglass (24,397 before). Functions that only we found went from 753 to 76
  in the two games together. This is a measure of the recompiler, not of how well a game plays.
- Less code is left to the interpreter: a plain ARM branch from one overlay into another is followed, and so are a
  program's calls that lead into an overlay.
- Rare mistakes in finding functions are fixed: a return address used after a call through a register, a long Thumb
  function with its tail elsewhere, a small function right after code of the other kind, a jump table with holes, and
  bytes read from a place that another part of the program covers.
- A game with its own thread switching, not the SDK's, goes on instead of stopping with an error. This holds for code it
  put into the ITCM too. Shown with small test programs; no game is known to need it.
- The build goes by what is in the files, not by their times: a damaged or changed file in the work folder is made
  again. Sending over USB no longer takes a certain damaged `.nro` on the console for ours.
- The console keeps the logs of the last 50 earlier sessions in the game's `logs/` folder, and the log says whether the
  console was docked and whether the 3D's scale was fixed.
- Far more automatic checks: instructions against ARM's manual, overlays, memory, timers, DMA, interrupts, 2D and 3D,
  damaged files and the installer, on GitHub at every push and every night.

## 1.0.2 (24 December 2026)

Checked on the PC, not yet on the console. A game gets the fixes once it is built again.

- Text drawn as textured polygons keeps its strokes (the battle messages of Dragon Quest IX). In frames with edge
  marking, the outline of the holes in a texture was coloured as if it were the polygon's edge. Now only a polygon's own
  sides are marked, as on the DS.
- Shadows and other pictures laid on the ground no longer come and go (Link's shadow in Phantom Hourglass). The DS's depth
  test "equal" allows a small difference, and ours allowed none.
- "Lower it when slow" also counts the time a game waits for the GPU while it captures the 3D picture (the opening of
  Phantom Hourglass, the course preview in Mario Kart DS). It stops lowering the resolution for that when a step does
  not shorten the wait. A capture's picture is also read from the GPU's memory in larger pieces. What this gives on the
  console is not measured yet.

## 1.0.1 (23 December 2026)

- Ōkamiden no longer crashes when the brush is opened to draw the sun in the opening (checked on the PC, not yet on
  the console). A Thumb function longer than 2 KB can go on, by a `bl`, in a tail of its own: such a tail was
  taken for another function when it was long or had branches. The same rule keeps a real call a call when the function called
  lies between the two parts. A game gets the fix once it is built again.
- `nds-nx build`: `--out` and `--work` must be apart (not one folder, nor one in the other), and the clean-up of old
  work folders leaves a game's work folder alone when anything but the build's own files lies directly in it, or a
  `.nro`, `.nds` or `.sav` anywhere in it. Its `build` and `recomp` folders stay disposable: other files put inside
  them can still be removed.
- A session's log, input and starting save are set aside together, so a run that ends at the start screen no longer
  leaves a log beside another session's input. The log and the input carry the same session number; the save has
  none, and is matched by the length and CRC in the log. `nds-nx report` adds `sessions.txt`,
  which says whether each log and input belong together.
- `tools/repro.py` checks the cartridge and the files against the log before it plays, and says CONFIRMED only for
  the same CPU, reason and addresses; otherwise POSSIBLE, DIFFERENT or NOT ENOUGH.

## 1.0.0 (23 December 2026)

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
