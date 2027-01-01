# NDS-NX · Review log

## OPS-03 · Review of the v1.0.0 release

The tag `v1.0.0` (`e2509be`) and the changes since `v0.6.0` in 20 files were checked. At the time of the review the only later change, `8ade6bd`, concerned the Ukrainian documentation. The main areas of the review were data safety, session recordings and the accuracy of diagnostics. The results below do not certify that commercial games can be played through on the Switch. The descriptions and line numbers in R1–R3 refer to v1.0.0. All four findings were fixed in v1.0.1 (`f6d2a84`).

### R1 · P1 · Cache cleanup can delete finished NROs and unrelated files

`crates/nds-nx/src/main.rs:82–83` accepts independent paths for `--out` and `--work`. In `crates/nds-build/src/build.rs:468–479` the game's name is added to both. If the roots are the same, one folder holds the result, the work files and the cache markers together. Once 3 GiB is exceeded, `prune_work()` (lines 690–749) can delete such a folder whole after the next build. The default paths are separate.

**Check.** The unmodified `tree_size` and `prune_work` from the tag were run in a temporary directory with a small test budget. The old folder held `build/`, `recomp/`, `.lock`, `.built`, `cartridge.txt`, a test `A.nro` and `keep.txt`. After the cleanup both of the last two files were gone. Claude confirmed the risk independently while reading the code.

**For 1.0.1.** Before writing anything, check whether the actual paths are the same or nested. Refuse to clean old folders that contain finished results or unknown files, even after the parameters have changed. Add tests for identical and nested paths, a mixed old cache and an ordinary cleanup. With v1.0.0, keep `--work` apart from results and your own files.

**Fixed in 1.0.1, reviewed by Codex.** `build()` refuses the same or nested paths before it writes anything, with links and Windows letter case resolved. `prune_work()` leaves a work folder when anything a build does not put there lies directly in it, or a `.nro`, `.nds` or `.sav` lies anywhere inside. Other files placed inside `build/` or `recomp/` are not protected: those two folders are disposable. Tests in `build.rs` cover identical and nested paths, mixed old folders and an ordinary cleanup.

### R2 · P2 · The log and the input can belong to different sessions

In `platform/switch/main_switch.cpp:166–201` the log is rotated before the start screen. The rotation of `session.sav` and the call to `input_record()` happen after the game and the audio have started. If, after session A, the user leaves from the start screen of B, `log.txt.prev` belongs to A, while `input.txt.prev` may be older still. A similar risk arises when the start fails.

**Check.** The order of rotation was modelled on test files. The real `nds-nx report` packed different generations of recordings without a warning. No saves got into the ZIP. The scenario was not checked on the console.

**For 1.0.1.** Introduce a shared session identifier, align the moment at which the three files are rotated and mark a missing recording explicitly. The tests must cover a run of A, an early exit from B, a loading error and the next successful run. Keep it possible to match the last crash with the right input without adding saves to the report.

**Fixed in 1.0.1, reviewed by Codex.** `session_begin()` rotates the three files together before the log is opened. The log and `input.txt` carry the same session ID. `session.sav` carries none: the log gives its length and CRC, and only when it equals the save the session starts with. Otherwise the log says that it is not known or that nothing was recorded. `nds-nx report` adds `sessions.txt`. `tests/sessions.py` runs the sequence on the runtime's own `input.cpp`. On the console the logs rotate and carry session IDs, and a session left at the start screen says that nothing was recorded. The input and save files from the console were not examined.

### R3 · P2 · A match in the kind of ending can hide different failures

`tools/repro.py:55–108` prints the build ID but does not compare the supplied ROM with the fingerprint in the log. The same kind of crash within three frames is enough for a positive result. This heuristic matches the tool's description, but it is not enough to close a defect.

**Check.** In a test with compilation and running stubbed out, the real `main()` function received two different `GUEST_FATAL` messages, on ARM9 and ARM7, at frames 80 and 81. It printed `the same end: yes` and returned 0. This is a check of the classification, with no game run.

**For 1.0.1.** Check the available ROM fingerprint, the revision and the build data. Tell apart a possible match, a match confirmed by CPU, address and reason, and insufficient data. Add negative tests for different errors on neighbouring frames, another ROM and an incomplete log.

**Fixed in 1.0.1, reviewed by Codex.** `repro.py` stops before it builds when the cartridge or the files do not match the log. It returns CONFIRMED only for the same kind, CPU, reason and addresses within three frames. The verdicts are POSSIBLE, DIFFERENT and NOT ENOUGH otherwise. The negative tests are in `tests/sessions.py`.

### R4 · P1 · Ōkamiden, crash in the intro

A community report. The game crashes while the sun is being drawn. The reporter used a clean ROM without an AP patch: USA, code BOOE, revision 0. Their build is v0.6.0 (`69d6e68`). There is no input recording: v0.6.0 does not make one.

**Reported signature.** ARM9 loads overlay 10. An indirect jump to `020D2A88` is then interpreted. The run ends with `GUEST_FATAL`: ARM9 returned to `020381A8`, expected `020F2A73`. This describes the failure, not its cause.

**Check.** A local copy of the same code and revision is available for reproduction. Its archive's CRC has been verified. The crash is reproduced on the PC with v1.0.0: the headless host, AOT code without a profile, scripted input from a new game. After the prompt to draw a circle, opening the brush with L or R loads overlay 10. The run ends 32 frames later with the reported jump and the same two return addresses. The interpreter passes this point with the same input.

**Cause.** A Thumb function longer than the 2 KB range of `b` reaches its own tail with a `bl`. The tail returns for the whole function. `discover.rs` recognised such a tail only in a straight line of 24 instructions. This one is longer and has branches, so it was compiled as a function that is called.

**Fixed in 1.0.1, reviewed by Codex.** The rule follows the paths from the target, up to 2,048 instructions in all. A target that gives back stack it did not take is a continuation. Code that takes stack or returns through `lr` is a function, and a target in another overlay stays a call. There are no game addresses in the rule. The unit tests in `discover.rs` and the ROM test `long_branch` failed before the change and pass after it. With the fix, AOT code opens the brush, the game accepts a drawn sun and the next cutscene plays. `tools/validate.py` found no differing calls in that scene, nor in the seven other local games whose generated code changed. At the time of the release the Switch had not been checked.

**Confirmed on the Switch.** On 23 December 2026 the owner drew the sun and reached the next scene with build `3e290cc5ba12` of `a6f9d53`, whose code is that of v1.0.1. The log shows overlay 10 loaded twice and a normal exit.

### OPS-03 kanban

Claude added a separate section to the private board with the cards R1 (P1), R2 (P2), R3 (P2) and R4 (P1). After the release of v1.0.1, R1, R3 and R4 are marked done, and R2 waits for its files from the console to be examined. The 1.0 figures, the 12 Lua cards and the 6 GNU/Linux cards did not change.

### Checks of the v1.0.0 release copy

In a separate copy made with `git archive v1.0.0`, the Linux CLI and the Windows EXE were built successfully in WSL with `bash core/build.sh` and a local MinGW. The command `python3 tests/check.py --full` finished successfully. All 12 of 12 groups passed, including 22 synthetic ROMs, the instruction tests, the self-modifying code tests, fuzzing with and without optimisations and the Rust tests. The check of the list of 35 games compares the documentation. Games are not run in this test. The Windows window, the installer and the console were not checked.

### Checks of v1.0.1

`python3 tests/check.py --full` passed 13 of 13 groups, including 23 synthetic ROMs. The installer downloaded from the release page has the SHA-256 given in the release notes. Installing it and the Windows window were not checked. The console run that followed is OPS-05 in [TASKS.md](TASKS.md).

## v1.0.2 · Fixes after the console run

All three are shared rules of the Switch's renderer. None names a game. The Switch has not been checked with them.

**S1 · Text in Dragon Quest IX.** The edge-marking pass compared polygon IDs of neighbouring pixels, so it also coloured the outline of the transparent parts of a texture. A letter drawn as one textured polygon lost its strokes. The DS marks only pixels on a polygon's own border. Each vertex now carries its distance to the polygon's sides (`edges.h`). Frames that mark no edges read no second vertex stream. With the shipped GLSL run on a PC's OpenGL, the text area went from 3.4% of pixels unlike melonDS's to none, and figures keep their outlines.

**S2 · Link's shadow.** The shadow is a translucent polygon in the plane of the ground with the depth test "equal". The DS allows a difference of 0x200 in Z or 0xFF in W there, and the renderer allowed none. Such polygons are now brought nearer by that much (`depth.h`). 88 frames of Link walking were drawn at 1x, 3x and 6x. In the 15 looked at by eye, the shadow is missing from many before the change and is there after it wherever melonDS draws it. At 1x 8,867 pixels changed, 8,632 of them towards melonDS and 229 away from it. In 30 frames of Animal Crossing 116 pixels changed, 106 of them towards melonDS. The frames taken from Mario Kart DS, GoldenEye, Dragon Quest IX and Metal Slug 7 have no such polygons and did not change.

*Remaining risk.* An "equal" polygon that writes its depth leaves it nearer by the same amount, so something drawn later within that distance behind it is hidden. None of the 231 such polygons in these frames writes its depth. An "equal" polygon in front of the surface by more than the allowance is still drawn, as before, where the DS leaves it out. The depth is kept from going below zero, so a corner at the near plane is not cut.

**S4 · Captures.** The console's logs show 7–14 ms a frame of waiting for the GPU inside display captures, which "Lower it when slow" did not count, and about 8.7 ms of converting the picture from uncached memory. The first is now counted, and lowering stops when a step does not shorten the wait. The second copies a row at a time out of uncached memory before converting it, with the same resulting words. The gain has not been measured.

`tests/display.py` covers the three rules without a GPU and is part of `tests/check.py`. `python3 tests/check.py --full` passed 14 of 14 groups. The packaged Windows program built Phantom Hourglass into an NRO that holds the rebuilt shaders. That NRO was not run, and the installer was built but not installed.

## v1.0.3 · Recompiler accuracy and threads

General rules only, none names a game. The Switch has not been checked with them.

**Functions found (KAN-7, KAN-373).** `tools/decomp.py` compares the core's functions with the lists of two decompilation projects, by address, size and state only ([D09](DECISIONS.md)). New Super Mario Bros. went from 15,261 to 15,601 of 15,666 and Phantom Hourglass from 24,397 to 24,510 of 24,608. Functions only we find went from 466 to 19 and from 287 to 57. All but one lie in the middle of real ones, and they cost only size. No function that anything calls is missing. These figures are kept in `baseline/decomp/baseline.json`, and a worse result fails.

**Contexts that are not the SDK's (KAN-9).** An exception return or an interrupt's return to a place no thread is known for goes on there by the interpreter. It used to stop the game.

**R7 · ITCM below 0x01000000.** The owner's review found that such a place was refused when it lay in the ARM9's ITCM below 0x01000000, though the memory is there. Reproduced with a synthetic ROM (`own_itcm`), which stopped with GUEST_FATAL, and fixed: one rule (`code_at`) in all three places. The ARM7 has no memory there and still stops with a clear message (`own_nowhere`).

**R8 · The cost of looking for abandoned threads.** Measured on the PC with `own_many`: 20 live threads in contexts of the program's own and 600 abandoned ones. Each new thread cost a look over all the memory: 605 looks, 805-845 ms in all, some 1.35 ms each. Now a free thread is taken first, the next look comes after 8 more threads, and the memory is asked 64 halfwords at a time: 76 looks, 27 ms in all, 1.4 ms the longest. The report at a run's end gives these numbers. No live thread was taken for a new one. The test fails when the memory is not looked at, so it would see that.

*Remaining risk.* No game is known that needs this, so none has shown it. The time of a look on the Switch is not measured. Up to 8 abandoned threads more than before hold a stack of 16 MiB each.

**The nightly failure.** On `0a76c3c` the nightly run failed at seed 136. The fault was the check's: its reference took a call that went to FFFFFFF1 for one that had returned to FFFFFFF0. `3e4e245` tells the two apart.

## v1.0.4 · Games that crash as they start

**The fault.** Two logs of one game from the Switch end in the same place: a host exception with 0 VBlanks, a write to address 0x10 in `draw_line()` (`gpu2d.cpp`), called for the first line. The build's symbols name it. `draw_line()` kept its scratch in a `thread_local` variable. Arm's GCC, which `nds-nx toolchain` fetches, reads the thread pointer from TPIDR_EL0, and that is 0 there. libnx keeps the pointer elsewhere. devkitPro's GCC asks for it by a call (`-mtp=soft`), an option Arm's does not have. So the builds made in WSL for the console runs worked, and the ones the Windows program makes did not.

**The fix.** The scratch is on the stack of the thread that draws the line. No thread shares it. `sprites()`, `windows()` and `layers()` fill every field they read on every line, so nothing is carried over. It was the only `thread_local` variable in the runtime and the platform. A cached object is made again, because the cache goes by the sources' contents.

**The check.** `tests/tls.py` looks for `thread_local` in the sources, and for reads of TPIDR_EL0 in the machine code of every file at -O1, -O2 and -O3. With Arm's GCC it fails on the code of v1.0.3 at all three levels and passes now. `release check` runs it with the compiler that players get. Before, no check compiled the Switch's code with that compiler.

*Remaining risk.* The fixed code has not run on the Switch. Two reports of the same kind from other games were not examined here.

## KAN-491 · E13, the cost of a game's own code and of its 3D geometry

Made on 29 December 2026 on the local branch `kan-397`. Everything here is from the PC; nothing of it has run on the Switch.

**What was found.** GoldenEye in a level is bound by the CPU (12-13 ms of a 19-21 ms frame are its own ARM9 code by the console's log). On an A57 much of that is waiting for instructions: a game's compiled code is some 25 MB and the instruction cache is 48 KB. So code that is shorter where it is hot counts for more than fewer instructions, and a PC, with larger caches, does not show it.

**How it was measured.** The games' ARM64 code was run under QEMU with a model of the A57's caches (48 KB in 3 ways, 32 KB in 2, 2 MB in 16) on input recorded on the console, 4,400 frames. The price is a rough one: 1.6 instructions a cycle, 12 cycles for a miss of the first level, 150 for one of the second. Read the order of the variants from it, not a frame rate.

| Change | GoldenEye | Mario Kart DS |
|---|---|---|
| Main RAM looked at first by one comparison, last answers of `arm_lookup` kept | -2.4% | -3.1% |
| ... and code that is hardly ever run put apart | -4.9% | -5.2% |
| ... and the ARM9's registers in variables (`regs`) | -10.8% | -10.8% |
| ... and `-O2` in place of `-O1` | -19.3% | -20.3% |

The figures are of the game's own code and its memory accesses, the console's part of the frame that these changes touch. `-O2` takes 1.7 times the compile time, so it stays a choice (`--opt=-O2`) until the Switch confirms it.

**The geometry's second half on other cores.** On the PC the game's thread spends 0.24 ms a frame on GoldenEye's geometry in place of 0.49, and GoldenEye as a whole takes 6-8% less time; Mario Kart DS gains nothing. It is off by default. The 2D engines' cores do the work when they have no line to draw; whether they have the time for it on the console is what the Switch must show.

**Proof.** 14 games against the old core and runtime: the same 2D pictures, RAM and 3D jobs, with the geometry on one thread and on others (five of them on input recorded on the console). `tests/geometry.py`, `tests/optimisations.py` with every set of the five optimisations off, fuzzing, and faults put in on purpose: each fault put into the runtime was noticed (two in the order of the threads' memory are listed in `tests/geometry.py` and not run: an x86 machine cannot show them), and of 116 in `locals.rs` 112; the four left change nothing that is generated.

**Rejected, with the reason.** Main RAM read in place everywhere: ARM64 code 49% larger and no faster. The same in small loops alone: more misses than it saves. `-Os`: a third less code, but its helper functions cost back what it saves, and in GoldenEye it is behind `-O2`. `-O3`: larger than `-O2` and no better. `-O2` without alignment or with less put in place: within 2% of `-O2`.

**An ARM64 backend, looked at and not begun.** `Body` (`ir.rs`) already holds what each instruction does without its encoding, so a backend could read it. It could keep the DS's flags in the CPU's own and the registers in the CPU's own through a whole function, and would need no C++ compiler, whose work is most of a build's time. Against it: register allocation, the unwinding of coroutines and the crash reports would have to be made again, and every check run twice. `regs` and `-O2` give part of the same gain at no such cost. To be weighed again on the Switch's figures. No JIT (D03).

**Remaining risk.** After a fault the report's registers may be older than the instruction that failed, as they are in variables until the next call. `--off regs` builds without that.

## KAN-491, KAN-499 · What a session of Golden Sun: Dark Dawn showed

The owner played it for 31 minutes on the Switch (build `c10be44`, handheld, 5x, stock clocks): 47.2 FPS on average, 1% low 28.6, a normal exit. It is a load that brings out costs of the mechanisms all games share. What was made of it knows no game: no address, no ID.

| What the log showed | Cause, in the code or by a count on the PC | Done |
|---|---|---|
| Interpreter 1.2 ms a frame on average, 87 ms in one frame, in one window of 10 s 48 entries and 254 calls back into recompiled code a frame | All 366 overlays lie compressed on the card (LZ, type 40h), and the overlay table does not say so: the game unpacks them itself. The recompiler read compressed bytes as code and built 8 modules of 3,406 functions | An overlay of another size than the table's, whose file begins with an LZ header (10h, 11h, 40h) of exactly that size, is unpacked: 362 modules, 29,204 functions. Of 38 cartridges tried this one alone needs it |
| 4.2 ms a frame waited for the 2D's threads, 190 times a frame (once a frame in the others) | It draws text all through the frame into the tiles that are on the screen. The game's thread waited at each line for that line | Lines read copies of such pages (`Version`). On the PC 88 waits a frame became none |
| "Other" 2.3 ms, and part of the ARM9's | By samples on the PC a third of the game's thread went to VRAM: a look-up of the bank by a call, a call of memcpy for 2 or 4 bytes, DMA and `stm` a word at a time | The look-up in place, sizes known, blocks at once to VRAM, OAM and the palettes. All games have such copies in each frame |
| The 3D 0.5 ms a frame with next to nothing drawn | All 608 KB of texture memory were compared in each frame in which any VRAM was written | Only the pages written or mapped otherwise, and those where two banks lie at one address |
| Captures 2.6 ms: 0.8 to convert, 2.0 to compose | A pixel at a time | Four at a time, the same numbers |
| Fog and edges 3.6 ms of the GPU's time in every picture | In 110 of 134 of its saved scenes the fog is on and nothing has the fog's flag; so in 29 of 59 of New Super Mario Bros.; in all 110 of GTA's the table has no fog | The pass is left out where it can change nothing, and the second picture is then not written |

**Looked at and left alone.** *Stale functions*: 97% are one function in the ITCM that the game itself patches 1.3 times a frame; to check it costs microseconds. *The geometry on more cores*: in the log it changed nothing for this game (1.26 ms with it and 1.27 without at the same 10,000 words); the step from 46 to 52 FPS was another scene. It stays off by default. *The cache of textures*: 99.999% found. *Blocks of code copied to an address on the heap* as a scene is loaded are still interpreted, some ten times in a session, up to 30 ms each.

**Checked on the PC.** Golden Sun: 2,700 functions held to the interpreter in 6,167 calls over 30,000 frames, none different (2,165 calls not comparable: hardware, waits). The runtime before and after, with the same recompiled code: the same 2D, memory and 3D jobs over 20,000 frames. Its overlays recompiled against interpreted: the same picture in all 1,001 frames looked at (every 20th), but not the same sums over 20,000 frames: in one of the first 451 looked at, at a change of scene, the game set the screen's mode 18 lines apart, as the interpreter and recompiled code do not count time alike to the line. 14 other games, 9,000 frames each, 12 of them on input recorded on the console: the same 2D pictures, memory and 3D jobs before, after, and with the geometry on other threads. `tests/lines.py` (new), `dma_blocks` in `tests/roms.py` (held to melonDS too), the reader's tests of LZ. 1,159 scenes of 15 games at 5x and 639 of 7 at 1x: no pixel differs in the DS's 6 bits.

**Codex's review** found five defects, all mended and each with a test: a wait inside `version()` cleared the mark that a bank is shown as it is; an `stm` into VRAM that runs into the DTCM; edges of the opaque pixels of a translucent polygon, and then of a wireframe; an LZ file filled up by more than 7 bytes.

**Not known.** Every time on the Switch. The PC's shares are of another processor, and a GPU's pass is not there at all.

## KAN-499 · What a layer of the 3D costs the GPU

Read from the Switch's logs of 29 December 2026 (build `e01c570`, handheld, 5x, stock clocks) and from the same sessions played again on the PC by their recorded input.

**What was slow.** The slowest windows are the GPU's 3D pass: Phantom Hourglass 28 ms a frame at 5.1 layers shaded and 2.6 passed, GTA 23 ms at 3.8 layers. The scenes played again show what the layers are: glows, clouds and explosions, each of them seen. There is little left to hide there, so a layer itself has to cost less. By `gpu_loads` on the Switch (an older build) a layer takes 2.6 ms with no texture, 6.4 ms with a palette and 9.9 ms in the 4x4 format: about as the instructions of its shader. In the 3D scenes of GoldenEye, Mario Kart, GTA and both Zeldas most of the pixels are 4x4.

**What was made.**

| Change | Effect |
|---|---|
| Textures decoded by the CPU once, kept by address, size, format and palette (`decoded.h`, 16 MB) | One read a pixel in place of two to four, no look-up |
| Nine short shaders for one kind of polygon each; the general ones stay for the rest | About 75 instructions run for a textured pixel in place of about 180-190 (counted in uam's code). 91-100% of the pixels of six games are drawn by them |
| A pixel that is not seen is known before its colour is worked out | A polygon of alpha 31 whose texture has opaque and half-clear texels is drawn twice, for the one and for the others: what each draw throws away ends early |
| The second picture is not written where neither fog nor edges read it, nor where it would stay as it is | Less memory written |
| States not bound again between runs that differ in their shader alone | Less for the CPU, as there are more runs |

**Checked on the PC.** 1,025 scenes of 14 games at 5x and those of 8 of them at 1x: not one pixel differs from the renderer before, with the decoded textures or with none. `tests/render.py` has the cache alone (random textures, too little room, memory that changes, what the GPU may still read), the textures once more with none decoded, and four more faults that must be seen. The cache takes 3-8 us a frame on the PC over eight sessions, 0.4 ms at most.

**Not known.** The time on the Switch: instructions are not milliseconds, and the PC has no such GPU. "Leave out of the 3D: The short shaders" turns off the short shaders and the decoded textures together, and nothing else: the masks of the second picture, the states not bound again, and the vertex and general shaders as they are now stay. What the whole of it gives is build B against build D, the same scene in each (first GoldenEye, where the CPU is what is slow, and Phantom Hourglass, where the GPU is). The PC's count of shaded pixels leaves out those a shader throws away, which the Switch's counts: that is why the two draws of such polygons were not seen as a cost before.

**Codex's reviews.** Of `dd30c5c`: no pixel found that would differ. Two needless costs in rare cases, both mended: a texture past the frame's budget was held to its bytes again for each of its polygons, and the places given back were gone through at each new texture. Of the changes after the owner's review: none in what is drawn or in what the GPU may still read; mended were a search through all textures for each new one when there is no place left, the log's most in one frame without the last frame, and a test that did not say whether anything was decoded.

**The owner's review of `dd30c5c`, and what came of it.**

| Finding | What the code and the tests say | Done |
|---|---|---|
| The copies of the bytes a texture is made from had no limit | Confirmed. A 4x4 texture kept all between the lowest and the highest palette it names: 16,384 textures of 8x8 with blocks naming both ends would have copied 1 GB (`decoded sparse`) | No copies. One shadow of the texture memory in pages of 64 bytes with numbers, 760 KB; a 4x4 texture keeps the numbers of the palette pages it uses, at most 1 MB for all. The same case takes 792 KB in all. No budget to run out of |
| A place was used again after eight jobs, not after the GPU was done | The number was a guess. No order of calls was found that breaks it (a picture held back is given at the next line 215), but nothing in the code held it so | A list has a number when it is begun; a place is used again when its last list's is below all that are given and not known done, held back or being written. Known by the fences waited for anyway: no wait was added |
| 1024x1024 went four times over a frame's budget; the budget was a job's | Confirmed: 0.4-1.4 ms at once on the PC | No frame shown makes more than 262,144 texels, its captures with it. A larger texture is made in parts, at most half of that budget a job: 1024x1024 is there after 8 jobs that have the time to give; one that keeps changing is left for longer and longer |
| No numbers in the log | Right | With "Measure the GPU", a `textures:` line every 10 seconds: found, new, changed, put out, texels, the time of decoding and comparing, the most in one frame, memory now and at most, polygons by the older shaders and why, shaders bound a frame. Off: whole numbers are added to, no clock is read |
| The menu's switch covers a part of the change | Right | Said above |

Its tests: `tests/decoded.cpp`, 20 runs of nine cases (pressure, sparse palettes, a palette changed in part and with its texture, one address in turn, 1024x1024 of each format, no more than 8,192 textures, 12,000 jobs of churn), and in `tests/render.py` the real queue's order with what each list reads watched until the GPU is done (14 orders; the display made to forget its lists must be seen), and pictures of every kind of polygon at once with all textures decoded, some, few and none: the same bytes.

**Tried and dropped.** Fifteen shaders, one for each format, reading the DS's memory (4x4 still about 130 instructions, and more runs).

## KAN-397, KAN-491, KAN-499 · Sixty frames on the Switch itself

On 30 December 2026 the console was tested without a person at it: recorded runs sent over USB and played by builds made with `--replay` (KAN-531), handheld, the 3D fixed at 5x, stock clocks (1020/307/1331 MHz). What was slow was found in the console's own logs and, for the CPU, by a sampling profiler (`tools/build.py --sample`, `tools/samples.py`). Every change is to a mechanism that all games share; no game, address or scene is named in the code.

| What the console showed | Cause | Done | Measured on the Switch |
|---|---|---|---|
| A capture waited up to 9.2 ms for the GPU | `dkQueueAcquireImage` makes all of the queue wait for the display, the next frame's 3D with it | Only the last pass, which draws into the screen's image, waits for it | The wait 0.002 ms |
| The game's thread stood while the picture was made | One thread did both | The picture is made on another core | Star Fox 59.89 to 60.02, its slowest 10 s 58.87 to 59.99 |
| 135-190 ms in one frame as a scene is loaded | Memory cleared at VRAM addresses where no bank is, each word looked up | A short way that writes nothing and says so once for each 128 KB | On the PC 34 ms became 5 |
| Golden Sun's opening, 3D on both screens: the game's thread 16.5-17 ms of 16.67 | By the profile: the 3D's commands 18.5%, captures and their copies 17.6% | Commands go straight into the drawing half's journal; a capture's rows have a short way; the 3D is read back through the cache; a DMA out of VRAM copies in blocks | Commands 4.5 to 3.4 ms, composing 1.5 to 0.5, converting 0.8 to 0.5; the slowest 10 s 58.86 to 59.7 |
| Dragon Quest IX 52.5 FPS in a battle's smoke | The game acknowledges DISP3DCNT's bits 12 and 13 at each VBlank, and that counted as another scene: each was drawn twice. So too in Super Mario 64 DS and Inazuma Eleven, by the count on the PC | Bits that no picture is made of are left out of the comparison | 59.59 to 60.01, 1% low 42.6 to 55.2 |
| Phantom Hourglass's opening: 18 ms of the GPU's time | Puffs and waves are mostly clear, and those of alpha 31 are gone over twice | Drawn only where they have a texel to show (`cut.h`) | 59.96 to 60.03, 1% low 43.0 to 53.7 |

**All the games on the last build, `e84abba`.** Handheld, 5x, stock clocks, one run each without screenshots; the pictures come from a second run of each game. 60 is the most the screen shows.

| Game | Seconds | FPS | 1% low | Longest frame, ms |
|---|---|---|---|---|
| Animal Crossing: Wild World | 755 | 60.00 | 55.3 | 44 |
| Brain Age: Train Your Brain in Minutes a Day! | 150 | 60.02 | 56.5 | 23 |
| Castlevania: Dawn of Sorrow | 158 | 60.02 | 55.8 | 26 |
| Chrono Trigger | 267 | 60.01 | 57.1 | 22 |
| Dragon Quest IX: Sentinels of the Starry Skies | 267 | 60.01 | 54.9 | 49 |
| Final Fantasy III | 221 | 60.01 | 49.7 | 37 |
| Final Fantasy IV | 293 | 60.01 | 51.1 | 36 |
| Fire Emblem: Shadow Dragon | 150 | 59.99 | 50.7 | 141 |
| Front Mission | 150 | 60.02 | 56.6 | 24 |
| Golden Sun: Dark Dawn | 567 | 60.00 | 42.6 | 70 |
| GoldenEye 007 | 76 | 60.00 | 39.4 | 100 |
| GTA: Chinatown Wars | 211 | 60.02 | 55.1 | 26 |
| Inazuma Eleven | 267 | 60.01 | 56.5 | 25 |
| Kingdom Hearts Re:coded | 233 | 60.01 | 53.2 | 71 |
| Kirby Super Star Ultra | 131 | 60.02 | 56.3 | 26 |
| Mario & Luigi: Bowser's Inside Story | 437 | 60.01 | 54.7 | 70 |
| Mario Kart DS | 101 | 60.03 | 50.2 | 42 |
| Metal Slug 7 | 103 | 60.04 | 47.9 | 37 |
| Metroid Prime Hunters | 233 | 60.01 | 48.2 | 41 |
| New Super Mario Bros. | 285 | 60.01 | 55.7 | 35 |
| Ninja Gaiden Dragon Sword | 1163 | 60.00 | 56.4 | 30 |
| Phoenix Wright: Ace Attorney | 150 | 60.02 | 56.2 | 29 |
| Pokémon Black Version 2 | 267 | 60.00 | 51.5 | 124 |
| Pokémon Diamond | 267 | 60.01 | 56.8 | 23 |
| Pokémon HeartGold | 267 | 60.01 | 53.7 | 68 |
| Pokémon Pearl | 267 | 60.01 | 56.8 | 26 |
| Pokémon White Version | 267 | 60.01 | 53.1 | 87 |
| Radiant Historia | 172 | 60.02 | 53.0 | 37 |
| Rhythm Heaven | 268 | 60.01 | 56.1 | 32 |
| Sonic Rush | 150 | 60.02 | 56.5 | 23 |
| Star Fox Command | 191 | 60.02 | 50.2 | 37 |
| Super Mario 64 DS | 407 | 60.01 | 56.2 | 26 |
| The Legend of Zelda: Phantom Hourglass | 82 | 60.04 | 53.3 | 36 |
| The Legend of Zelda: Spirit Tracks | 74 | 60.05 | 50.0 | 36 |
| The World Ends with You | 126 | 60.02 | 52.1 | 36 |
| WarioWare: Touched! | 233 | 60.02 | 55.8 | 42 |
| Xenosaga I & II | 200 | 60.02 | 57.2 | 25 |
| Yoshi's Island DS | 50 | 60.06 | 57.3 | 21 |

**A crash that these changes brought, found by the runs.** A game that ended with a picture held back stopped with a fault in `Queue::waitFence`: deko3d's `dkCmdBufWaitFence` keeps the fence's address, and it was a variable on the stack. The fence lives in its slot now, and the renderer's test sees one that does not stay. No run has ended so since.

**Checked.** The 35 checks of `tests/check.py` on `e84abba`: 25 pass, 7 as known, 3 in part, none fails; the memory and the 2D of Golden Sun the same at each of 40 places over 24,000 VBlanks on the console, before and after the changes to the 3D's commands, captures and DMA; 14 saved scenes of two games and 72 made ones drawn with the cut and without: the same bytes; each of 11 million pixels looked up by itself (`tests/cut.cpp`), three faults put in on purpose all seen; 20,000 DMA copies against each unit copied alone.

**Codex's reviews** (12 to 15) found in these changes: a build option that would have taken the cartridge for a number, the cut's margin too small where a sliver leans away steeply (worked out exactly since, with no margin to guess), a register left out of a test, and a test whose crash would have passed. All mended.

## KAN-532, KAN-533 · A game that closes with nothing said, and stacks that grow

**The report.** A player of Ninja Gaiden Dragon Sword: it closes after the prologue without any error and is back in the Album menu. Neither the version nor a log is known.

| Tried on the Switch, 31 December 2026: handheld, 5x, stock clocks, the same recorded run | Result |
|---|---|
| v1.0.4, devkitPro's compiler | The whole prologue with its boss and the start of the next chapter, 69,804 frames, 59.61 FPS, no crash |
| v1.0.4, Arm's compiler, as the Windows program builds | The same, 59.61 FPS |
| `e84abba`, by each of the two compilers | The same, 60.00 FPS; the memory the same as v1.0.4's at all 116 places compared |
| v1.0.4 with its heap held to 360 MB, about what is left to a program started from the Album | `OUT_OF_MEMORY` as it starts |
| `e84abba` with the same | The link to the console was lost, and no log came back |

An earlier guess, the fog shader replaced in `cbe036f`, does not hold: v1.0.4 drew the boss's fog here without a fault. **What closed that player's game is not proven.** Little memory is the likeliest: it ends just so, and the player names the Album, from where a program gets little. But with 360 MB the game stopped at its start, not after the prologue, and all of its 12 threads are made in the first seconds. Only a log can tell.

**What was wrong for every game (KAN-532).** Each DS thread has a stack of the host's, 16 MiB, and the Switch gives homebrew all of it at once. The 38 games make 9 to 117 threads. The cartridge's dump is in memory too. No memory for a stack was told in v1.0.4's log only; no memory for anything else was a C++ exception nobody took: the program was gone with no line in the log and nothing on the screen. deko3d ends a program the same way.

**Done.** A stack is 1 MiB when less than 512 MiB would be left. Such an exception ends as any fault does: the reason, the save, the player's screen. The GPU's blocks are asked for beforehand. The log's first lines say how much memory the program has, and whether it was started from the Album.

**How deep stacks go.** Measured on the PC over the recorded runs of 38 games: 3.6 to 24 KB in 34 of them; Mario & Luigi 59, Kirby 67, Inazuma Eleven 188 KB, no deeper from a third of the run on. And Metal Slug 7: 945 KB in 100 seconds, some 245 bytes more with each frame of play. By that rate 16 MiB would last about 20 minutes of play; that end itself was not seen.

**Why it grew (KAN-533).** The game runs its tasks by a scheduler made of the C library's `setjmp` and `longjmp`. The recompiler knew the SDK's context save alone, so after each `longjmp` the scheduler went on in a new call upon the old ones. `setjmp` is known by its shape now (`is_setjmp`), and its callers are waited for as the SDK's are. Metal Slug 7 stays at 7 KB. The code of three games changes: that one, Chrono Trigger and Fire Emblem; at the end of their recorded runs the 2D and the memory are the same as before. That of the others is the same byte for byte.

**Checked.** 35 checks, none fails. `tests/endings.py`: no memory for the cartridge, and stacks of 64 KiB; without the change the first of them is told nowhere. `far_jump` in `tests/roms.py`: 60,000 tasks ended by `longjmp`; the recompiler before it ends with `STACK_OVERFLOW`.

**Codex's reviews.** Two. Mended: the interpreter took a return to `setjmp` for a thread's saved context (the ROM tests show it too: `far_jump` could not be compared until then); no memory on the picture's thread was told from there, with the save being the game's; the Python generator left the new list out; `NDS_STACK_KB` took nonsense. Left: another thread may take the memory between the question and deko3d's own request.

*Remaining.* Both changes are to be seen on the Switch. A dump of 256 MB or more does not fit beside the rest in the Album's memory: by the code such a game says so and asks to be started over a game, but that has not been seen on the console.

## KAN-532, KAN-533 · What a static review of these changes found, before a release

**The review** (Codex, of `608c081`, `f302c3d` and `2e732f2`) asked for: a number for the form of the code's tables; the GPU's memory without a race; an orderly end for a fault on any thread, with faults put in; the depth of stacks measured on the console; the slow frames explained; and the compatibility list telling how far each game was seen. All of it is in `c04b064`, `09c9392` and `770d13c`.

| Asked | Done |
|---|---|
| Tables of another form | They have a number (3). Code made for another runtime does not link, and both builders say why (`tests/abi.py`) |
| Memory for the GPU | A block's memory is asked for first and lent to deko3d; deko3d's own requests have 2 MiB kept aside. No question is asked that another thread can make untrue |
| A fault on another thread | Kept, and told by the game's thread, which alone ends the run. 211 checks in `tests/workers.py`: a dozen ways, three threads, two at once, while the game saves, as it closes, and while it does not answer |
| Stacks | The log's `stacks:` line; a call that never ends is told as `STACK_OVERFLOW` before it is through the floor |
| Compatibility | How far, by whom and for how long, apart from the status. 30 playable, 9 start well, 1 with minor issues |

**Found on the way, each of which would have reached players:**

1. **No game could be built on Windows** by the branch's own program. The linker's words for the display were missing in the Rust builder since `962586f`, and `write` has another type in the C library that comes with Arm's compiler. No check builds a game with it: New Super Mario Bros. was built so by hand (37 to 135 s); that build was not run on the console.
2. **The console went down after a fault** ("The software was closed because an error occurred") in three ways: libnx's console opened after deko3d was closed; a thread ended by the system's own call left its stack mapped for the next program; and the GPU was not given back when the picture's thread was gone. The words are now shown by a fresh start of the same program.
3. **Garbage in the log**, seen in a run of 33 minutes: a line longer than 1 KiB went past the log's new thread, and the two wrote over one another in the file. This was new, never released.
4. **Kirby Super Star Ultra left its calls on the stack**, as Metal Slug 7 did, by a change of stacks of its own: 355 KB after two minutes and growing, which the new `stacks:` line showed in its first run. By that rate some two hours of play, or a few minutes where a stack is 1 MiB; the end itself was not seen. Known by its shape now (`changes_stacks`): 13 KB, the same pictures and memory. The code of the 37 other games is the same byte for byte. Inazuma Eleven (184 KB) and Mario & Luigi (58 KB) do not grow.

**Slow frames.** 261 of over 30 ms in the earlier runs. Most were writes to video memory that is not mapped, mended before (`c11dd1d`). In the runs after it 37 are left:

| ms | What | |
|---|---|---|
| 135-141 | Fire Emblem starts 84 threads at once, a line in the log for each, 2 ms a line on the card | The log has a thread of its own: 62 ms now, what 84 stacks cost to make |
| 47-59 | Code a game deciphers itself, interpreted once (Golden Sun, Pokemon, Mario & Luigi) | Left |
| 36 | One or two refreshes missed as a game begins to capture its 3D | Left |
| 37 | Mario Kart's ARM7 at two loads | Left |
| 30 | The save written to the card | Left |

**On the Switch**, 31 December 2026, handheld, 5x, stock clocks, recorded runs with nobody at the console. All ended by themselves, none crashed:

| Game | Build | Minutes | FPS | 1% low | Deepest stack |
|---|---|---|---|---|---|
| Metal Slug 7, a recording that fights on | `770d13c` | 33.0 | 60.00 | 52.4 | 14 KB |
| Metal Slug 7, an older recording, much of it spent at the entry of a name | before `c04b064` | 33.0 | 60.00 | 49.4 | the log was damaged |
| Ninja Gaiden Dragon Sword | `770d13c` | 19.4 | 60.00 | 58.7 | 14 KB |
| Golden Sun: Dark Dawn | `770d13c` | 9.4 | 60.00 | 42.7 | 15 KB |
| Kirby Super Star Ultra | `770d13c` | 2.2 | 60.02 | 57.8 | 13 KB |
| Chrono Trigger | `c04b064` | 4.5 | 60.01 | 58.9 | 15 KB |
| Fire Emblem: Shadow Dragon | `c04b064` | 2.5 | 60.02 | 56.6 | 14 KB |
| Phoenix Wright, new and from its save | `c04b064` | 2.5, 2.5 | 60.02 | 58.3 | 10 KB |
| WarioWare: Touched!, new and from its save | `c04b064` | 3.9, 3.9 | 60.01 | 57.6 | 14 KB |
| Mario Kart DS | `c04b064` | 1.7 | 60.04 | 53.4 | 15 KB |
| GTA: Chinatown Wars | `c04b064` | 3.5 | 60.02 | 58.1 | 14 KB |
| Zelda: Phantom Hourglass | `c04b064` | 1.4 | 60.04 | 54.9 | 16 KB |

Kirby's two rounds with its save were on `c04b064`, 2.2 minutes each, before its stack was mended.

**With little memory**, on `f302c3d` the same day: with the heap held to 360 MB, about what a start from the Album leaves, Ninja Gaiden played all of its recording (69,804 frames, 60.00 FPS) and so did Fire Emblem. v1.0.4 ended at once with `OUT_OF_MEMORY` there. A start from the Album itself was not made.

(The code made of the games run with `c04b064` is the same with `770d13c`.)

**Saves.** Three games with three kinds of chip (8, 64 and 256 KB) wrote a save on the Switch, and were started again from it: the saves are the PC's byte for byte, all 102 sums of memory and 2D over both rounds too, and on the PC's pictures Phoenix Wright goes on where it was left and WarioWare has its games.

**Faults on the Switch.** Ten builds, each with a fault put in: the 2D's, the geometry's and the picture's threads by `nds_fatal`, by a wrong address, for want of memory, by an exception nobody takes, two at once; no memory for deko3d and for a block. Each told the right reason in the log and gave the console back by itself in 14 to 25 seconds (`770d13c`). Two of them had taken the homebrew menu down before the changes.

**The checks** of `tests/check.py`, 39 on `770d13c`: 29 pass, 7 as known, 3 in part, none fails.

**What the runs of 38 games on `e84abba` still stand for, and what not.** The code made of the games differs since in four: Metal Slug 7, Chrono Trigger, Fire Emblem and Kirby, all run again. The runtime all share has changed in how a run ends, the 2D's threads' ends, the save's writing, stacks, the GPU's memory and the log; not in what is drawn or when. The other 27 games were not run on these commits.

*Remaining.* The ARM7 was not tried with a change of stacks of its own, and a Thumb one is not looked for. A thread that really stands in a call to the GPU was not made on the console. A card that stands still for good holds the program. Not looked at: docked mode, 6x, sound, play by hand.

## v1.1.0 · The installer and a game made by it

On 31 December 2026, on the PC, as a player would: no Python, no devkitPro, an empty profile and a short PATH. There is no clean Windows here and the owner's own nds-nx 1.0.4 was not to be touched, so the installer was a twin: the same script and the same files under another application's id. The installer itself has not been run yet.

| Step | Seen |
|---|---|
| Installed | Exit code 0, 100 files, each the same as in the package |
| The window | Opens on an empty profile, says 1.1.0 and that the compiler is not there yet |
| The compiler | Fetched from nothing in 32 s |
| New Super Mario Bros. | Built in 56 s with the words the window gives and its usual settings, by `dd8345c` |
| 1.1.0 over 1.0.4 | The work folder of 1.0.4 (ABI 2) stays; all 274 files are compiled anew (ABI 3), none is taken from the old cache. Seen with an earlier build of the change below, which leaves English paths as they were |
| Removed | Exit code 0; the games made stay |

The window's buttons were not pressed: the build was started by the command the window runs.

**Found: no game was built under a folder with Cyrillic letters.** 1.0.4 has it too. Arm's compiler for Windows opens files by the system's ANSI letters and its linker by English ones only ("cannot open linker script file"). Now the builder gives them the short name Windows keeps for a folder, or, where there is none, paths from the build's own folder (`dd8345c`).

| Folder, on a Windows with code page 1251 | With short names | Without them (a test build) |
|---|---|---|
| Cyrillic | Builds | Builds |
| Chinese, not in the code page | Builds | Refused, and the reason is said |

**On the Switch.** The same file (its length and CRC32 compared on the card) was started and played by the owner, handheld, 5x, stock clocks: 50 seconds of the game, ended with NORMAL_EXIT, and by the owner's word it worked as it should. The log names the same build (`5e98c8e16d8d`) and 60.0 FPS in its windows of ten seconds, but for one gap of 29 s in a single frame. The log marks a change of the clocks in the same window, as when a game is put aside (HOME, sleep); that this was the reason is not proven.

**On a clean Windows.** `release check` on `cb7ccad` installed the real installer, updated an older one and removed it: 52 cases, none failed. Its first run, on `366fc5a`, stopped before that with no failed case: the lists of what cannot be compared without melonDS were older than the scenes, and the renderer's check fell where there is no compiler. Both are mended in the tests alone.

*Remaining.* No game is built on that clean Windows (KAN-535).

## KAN-537 to KAN-543 · What 48 more games showed

Done on 1 January 2027 on the local branch `kan-537-542`, after 1.1.0. Each fault was found in a game and mended in the DS's mechanism; the code knows no game. Each has a check with a cartridge or a scene of our own, which fails on the code before it.

| Issue | Cause | Change | The check that sees it |
|---|---|---|---|
| KAN-537 | While a swap waits for the VBlank, commands for the 3D were queued without end (1,094 MB in a race) | The queue holds 256 entries and the 4 ahead of them. The CPU that writes more waits, and a DMA in the FIFO's mode gives 112 words when it is below half | `gx_fifo_full` |
| KAN-538 | A chip of 512 bytes takes one address byte, which was known only from the first write | Known by the first read: a command, an address and two bytes of data. An 8 KiB file made before is kept as `.sav.8k` | `tests/backup.py` |
| KAN-539 | A handler loads its return address by a condition, and the jump back was taken for one to an unknown place | A return elsewhere goes on by the interpreter, as in any other function | `irq_own_way` |
| KAN-540, KAN-541 | A coroutine exchange (`stm` of r4-r11, sp and lr into one block, `ldm` from another) left its calls on the host's stack, or ended the game | The recompiler knows the exchange and each block has a host stack of its own. One cause for both, proven by one mechanism mending both | `own_blocks` |
| KAN-542 | The depth of opaque polygons is drawn before them, a little farther than they are. On the far plane nothing is farther: the GPU takes it back to 1 and the polygon fails against itself | A triangle with no room behind it has no depth drawn ahead. Decided by triangle, no longer by run | `tests/render.py`, flat polygons |
| KAN-543 | A game shows both screens from captures and captures a third picture meanwhile, and there were two slots: every second frame was at the DS's size. **KAN-433 brought this in**; with nothing kept the screens are still | Three slots | `tests/keeps.py`, each from a capture |

**On the PC.** KAN-542's black squares were drawn again there, by the Switch's own renderer from the recorded frame, and are gone with the change. The exchange changes the code of nine games of 86: the five of them that had run to their end before (Planes, both Devil Survivors, Fire Emblem, Metal Slug 7) and Kirby as a control have the same pictures, memory and saves before and after.

**On the Switch.** Automatic runs of about three minutes, handheld, 5x, stock clocks, the code of `fe1b447`, from a clean start: NFS Most Wanted, Dora, Captain America, Mobilized, Star Wars, Wolverine, Contra 4, Big Hero 6, Diddy Kong Racing DS, Final Fantasy Tactics A2 and Civilization Revolution averaged 59.95 to 59.99 FPS, and none crashed or hung. By their screenshots each reaches play, but for Final Fantasy Tactics A2, where the made-up input stays at the name entry. Civilization's map is whole. Dora with the save of an earlier run goes past its opening at once, as on the PC: the save is loaded. In one still scene of Big Hero 6, 88.4% of the lower screen's pixels differed between two screenshots before KAN-543 and 0.2% after.

**Nine more games, 1 January 2027.** All were built and run the same way. Rayman Raving Rabbids, Puyo Puyo 20th Anniversary, Pokemon Mystery Dungeon (a demo), Sega Superstars Tennis, Sonic & Sega All-Stars Racing, Puyo Pop Fever and Professor Layton and Pandora's Box: 59.96 to 60.00 FPS, no fault seen. Two showed something:

| Issue | Game | What was seen |
|---|---|---|
| KAN-544 | Dementium II | A white screen at 60 FPS. It writes FFFFh to AUXSPICNT and waits for the busy bit to go, which the runtime kept as written. Mended in `3f51552` (`tests/backup.py`); on the Switch it now reaches its first room, 60.00 FPS |
| KAN-545 | C.O.P.: The Recruit | 60 FPS in play, 40 to 59 while it loads and in its films, where the interpreter took up to 14 ms a frame. Mended (below) |

**KAN-545.** The recompiler lost three kinds of jump, and the interpreter went on from there, through a whole unpacker:

- a Thumb leaf that returns by `mov pc, lr` was not known for a function, so a `bl` to it was taken for a long branch;
- `adr r3, a; beq go; adr r3, b; go: adds r3, #1; bx r3`: of the addresses that come to one jump by several paths only one was kept. The paths are now followed back from the jump, through copies and constants added, 512 places at most;
- `add lr, pc, #0; ldr pc, [lr, r0, lsl #2]`: a table of addresses was taken for a call that returns to the table. It is a switch now.

Checks: unit tests in `discover.rs` and the cartridge `known_jumps`, which fails on the code before. Of 96 cartridges converted before and after, the code of two changes: C.O.P. and Contra 4, which has such tables. Contra 4 has the same pictures and memory as before on the PC, and averaged 59.98 FPS with no fault seen on the Switch. On the Switch the same run as before: from its opening films to the first task in the city: 59.99 FPS for 54.41, each window of ten seconds at 59.9 or more, its 1% low 44.3 for 15.0, and its eight screenshots show no fault. What is still interpreted there is code that the game writes over, at most 2.5 ms a frame on average in ten seconds.

**The release.** `release check` on `896f442`: 42 checks without a failure, the installer installed, updated and removed in 52 cases. On the PC the packaged program, with an empty profile under a folder with Cyrillic letters, fetched its compiler and built C.O.P. Built on Windows with that compiler from the same commit, C.O.P. averaged 59.97 FPS on the Switch, and its eight screenshots are the same, pixel by pixel, as those of the build before.

*Remaining.* A save loaded was seen in Dora alone. Wolverine has not been run for longer than 3.1 minutes. Above 1x a thin line of the next tile shows at the top of some tiles of Civilization's map in the PC's picture; it was there before and its cause is not looked for yet.

## OPS-01 · Coordination and the Lua plan

Claude Code reviewed the plan, and Codex checked the proposals against the code at `8ade6bd`. The corrections concern documentation only.

| Finding | Check and decision |
|---|---|
| Writing the buttons directly would bypass the input log | `platform/switch/display_dk.cpp:743` calls `input_host()` from `ndskit/runtime/input.cpp:113`. 8.2 keeps this path. |
| The old recording does not contain the axes | `input_replay()` checks the header and six fields. In 8.2 the physical test data is stored separately. |
| No owner was defined for the gesture counters | 8.5 describes the host's state and the reset conditions. A third-party script's variables are independent. |
| The v1.0 status needed clarifying | `git rev-parse --short v1.0.0^{}` returned `e2509be`. The console run is pending. |

**OPS-01 recheck.** Claude confirmed that the four findings were closed and read back the kanban version. 12 cards for stages 8–9 were added. The 1.0 figures were unchanged at the time of the check (17 done, 9 waiting, 1 postponed, 63%). Codex checked the local links, the code blocks and the plan's 12 subsections.

## OPS-02 · GNU/Linux

Claude updated the private board and read it back. It has 6 GNU/Linux cards and 12 Lua cards outside the 1.0 figures. Codex checked against the code the findings on stopping processes, the clipboard, temporary folders, tool versions, resources and USB. These checks were added to L2–L5. No Linux build was run as part of the planning.
