# Architecture

**English** | [Українська](ARCHITECTURE.uk.md)

What comes from ndskit, what is this project's own, and where things are.

## Who does what

| Layer | By | What |
|---|---|---|
| Recompiler | **this project**, `core/` (Rust) | the cartridge, ARM and Thumb instructions, function discovery, overlays as separate modules, IR, C++ generation |
| Runtime | ndskit `runtime/` | both CPUs in virtual time, interrupts, the BIOS (HLE), I/O, DMA, timers, the cartridge and saves, the 2D engines, the 3D geometry, sound, an interpreter for code that no module holds |
| Host | **this project**, `platform/switch/` | the screen, 3D rasterisation, sound output, input, coroutines |
| Program | **this project**, `crates/` (Rust) | `nds-build`: the build, `.nro` packing, the Switch tools, sending, reports. `nds-nx`: the command line and the window (Slint) |

ndskit expects a few functions from its host (`ndskit/runtime/display.h`): `display_open`, `display_frame`,
`display_read3d`, `display_shot`, `audio_open`, `audio_frame`, `audio_close`, and the coroutines of `coro.h`.
On the PC, ndskit's `display.cpp` + `render_gl.cpp` (SDL3, OpenGL 4.5), `audio.cpp` and `coro.cpp` provide them,
and `platform/headless/` for the checks with no window. The Switch build takes the other files of ndskit's runtime, with
our changes (`ndskit/VENDORED_FROM.txt`), and puts its own in place of these.

## The recompiler: `core/`

| File | What it does |
|---|---|
| `rom.rs` | the cartridge: the ARM9 and ARM7 programs, autoloads, overlays, BLZ decompression, overlays in an LZ that the game unpacks itself |
| `arm.rs` | one ARM (v5TE, v4T) or Thumb instruction → `Insn` |
| `memory.rs` | segments at the addresses where they run, and marks on those addresses |
| `discover.rs` | functions: descent along branches and calls, `switch` tables, pointers in data, prologues |
| `ir.rs` | `Body`: what each instruction does, without its encoding. pc values and constants are already in place, flags are computed only where they are read, every branch knows where it goes |
| `cpp.rs` | `Body` → C++. Another backend (AArch64) would only need to read the same `Body` |
| `locals.rs` | the ARM9's registers and flags in the C++ function's own variables: what a call, a safe point or a return has to store of them, and what is read again after it |
| `recompile.rs` | all of it together: modules, the queue of branches between overlays until it runs dry, tables, files |

Overlays are analysed in parallel; descents shared with the main program are reused. The discovery rules come from
ndskit, and `python core/tests/compare.py core/bin/nds-core --code GAME.nds` compares the generated C++ with its
output. Before 1.0.1 it was the same for every instruction form and for 35 games (with `--rounds 1`; without it the core
finds more, since it follows chains of overlays further).

Since 1.0.1 the core has a rule of its own for a Thumb `bl` that continues its function in a distant tail: `discover.rs`
follows the paths from the target to tell such a tail from a function that is called. The code of games that have such
places can therefore differ from ndskit's. The comparison with ndskit has not been repeated on the 35 games since.

After 1.0.2 three more rules are the core's own. A guessed function (from a pointer or a call that may be meant for another
overlay at the same address) is dropped when the function before it runs on into it, or branches to it on a condition from
right before. And a plain ARM `b` from one overlay into another is followed like a call. What a function
of the program's goes to in an overlay is looked for there also when only another overlay led to that function; and a call
to an address that a single overlay has needs no further sign that a function begins there. How well functions are found is
measured with `tools/decomp.py` against the lists of two decompilation projects: of 15,666 functions of New Super Mario
Bros. 15,601 are the same (15,261 before these rules), of 24,608 of Phantom Hourglass 24,510 (24,397).

A profile of a game (`tools/profile.py`: a PC build that counts as it plays) can be passed to the core with
`--profile`: places that ran in the interpreter become functions, calls through registers that nearly always go to
one function become direct, and the hot functions are compiled harder. A profile is there for speed, and a game
does not need one to run.

## Is the code in memory still the same

A game can replace its code: load another overlay, overwrite the ITCM, decrypt a function, change a constant. So
every converted function checks on entry (`ARM_GUARD`) that its bytes in the DS's memory are the ones it was built
from, the constants put in place included. If not, what lies there runs instead: another overlay's function or the
interpreter.

- The check is cheap: one byte of state per function. The CRC is computed only after a write to that function's bytes.
- All of the DS's memory lies in one array, `g_mem`, so a write is noticed whichever CPU wrote it and through
  whichever mirror. DMA, the BIOS and the loader write the same way.
- A function rewritten while it runs is left by the runtime after a call returns, on the next turn of a loop, or after
  the instruction cache is flushed. Before a constant put in place, the core asks again (`ARM_STILL`) if the function
  has written something or could have yielded to an interrupt since the last check. A word read across its alignment
  is never put in place.
- Writes to VRAM are not tracked, so code that lies there is compared on every entry. The exception: the ARM7 with none
  of these steps between a write and the changed instruction.

## Compatibility checks

`python tools/validate.py FOLDER` (Linux or WSL) converts each game, builds it for the PC and plays it four times:
recompiled code, the interpreter alone, a check where function calls are run both ways and the results compared, and
recompiled code with the 2D on threads, as on the console. `PASS` means all four runs got to the end without errors, the
comparisons happened and agreed, threads changed nothing, and the picture moved.
Otherwise it is `BUILD_FAILED`, `TIMEOUT`, `INTERPRETER_CRASH` (the machine is at fault), `NATIVE_CRASH` (the
recompiler is), `CHECK_FAILED`, `CHECK_INCOMPLETE`, `SEMANTIC_MISMATCH`, `THREAD_MISMATCH` or `NO_PROGRESS` (often the game simply waits
for other input: `--input`).

A call that disagreed with the interpreter is kept in `case-*.bin` together with all of memory. It can be replayed on
its own, also after a change to the recompiler: `NDS_REPLAY=case-….bin headless GAME.nds 0`.

Each of the core's optimisations can be turned off: `--off fold` (constants from the program), `flags` (only the flags
needed), `calls` (direct calls to known functions), `blocks` (a block of words, `ldm`/`stm`/`push`/`pop`, in one memory
moves with one `memcpy`), `regs` (the ARM9's registers and flags in the C++ function's own variables between calls and
safe points) or `all`; `--plain FILE` does it for chosen functions. `tools/diagnose.py` rebuilds the game
with each one off in turn, replays the kept cases and says which optimisation the disagreement comes from. With
`--apply` it writes those functions into `plain.txt`: `build.py --plain` builds them without optimisations and the
rest as fast as before.

| Check | What it compares |
|---|---|
| `cargo test -p nds-core` | Each module of the core, on small programs |
| `cargo test -p nds-build --no-default-features` | The build: work folders and their clean-up, build IDs, reports |
| `tests/instructions.py` | The forms of instructions (which ran, which not and why: `forms.txt`) and the edge cases: registers, flags, memory |
| `tests/arm_arm.py` | The expected values of `tests/instructions_table.py` against ARM's manual: two evaluators written from its pseudo-code (arithmetic; memory and changes of state), which use none of the project's models; every value made wrong must be noticed |
| `tests/code_changes.py` | Code and constants that change in memory: a synthetic cartridge |
| `tests/fuzz.py` | Random ARM and Thumb programs (10–500 instructions: loops, pools, calls, memory): the reference model `armemu`, the interpreter and the core's code must reach the same result; reproducible by seed. `--matrix short` and `all`: the same programs with each of the core's optimisations off, all of them, or every set of them, each against `armemu` |
| `tests/roms.py` | Small cartridges, each about one thing a DS does (literals, unaligned reads, code by copy and by DMA, the cache, timers and interrupts, IntrWait, IPC, memory shared by both CPUs, DMA in step with the display, main memory display, a Thumb `bl` as a long branch; `tests/roms_threads.py`: thread switches and exception returns that are not the SDK's; `tests/roms_memory.py`: alignment, repetitions, the width of register accesses, VRAM banks, DIV and SQRT, addresses with nothing there; `tests/roms_events.py`: timers, DMA modes, masked interrupts, the IPC FIFO, the GXFIFO's request; both by numbered cases); each writes PASS or FAIL itself, and some have a fault put in that must be seen |
| `tests/geometry.py` | The 3D geometry's two halves: random commands and reads, all at once and with the drawing half on other threads, in rings of several sizes: the same polygons, matrices and registers; under the thread, address and undefined behaviour checkers; the ARM64 vector code against the portable; and faults put in on purpose, which must be seen |
| `tests/dma_count.py` | How many units a DMA copies for each count, 0 above all (the ARM9's 200000h are too many for a cartridge) |
| `tests/functions.py` | The functions the core finds in a synthetic program against the map it was made with: entries, code, data, every form of `switch`; and what each function answers, recompiled and interpreted |
| `tests/decomp.py` | `tools/decomp.py` itself, on made-up lists: each function's state, the balance, where branches go |
| `tests/optimisations.py` | Each optimisation on small programs where it acts and where it must not: the code, and the result written down by hand, with every set of them off |
| `tests/sessions.py` | The files sessions leave on the console (log, input, starting save) one after another, and what `tools/repro.py` makes of them and of two ends |
| `tests/display.py` | The parts of the Switch's renderer that need no GPU: which pixels edge marking may touch, the room of the depth test "equal", when "Lower it when slow" acts, the words of a display capture |
| `tests/render.py` | The Switch's renderer itself (`display_dk.cpp`, its shaders) run on the PC, OpenGL under deko3d's calls (`tests/dk_gl.cpp`): polygons, shadows and depth tests in Z and W against melonDS's colours, made-up triangles against each pixel's nearest, every texture format; needs devkitPro's headers |
| `tests/keeps.py` | Captured pictures shown at the 3D's own scale: both screens drawn in turn stay still at 1x to 6x, VRAM is as without, and what was written over, blended or stretched is shown from VRAM |
| `tests/tls.py` | No `thread_local` in what runs on the Switch: the sources, and the machine code of each file at -O1 to -O3 by the compiler that is there (Arm's GCC takes the thread pointer from a register libnx does not use); `--built FILE`: a built game's |
| `tests/scenes.py` | Small 2D pictures and 3D jobs with the colours worked out by hand; the raster part against melonDS where it is built, else skipped; the VBlanks that bring a new 3D picture |
| `tests/fuzz.py --minimise`, `--regressions` | A failing function reduced to the smallest one that still fails in the same way and kept in `tests/regressions/` with the optimisations that were off; all kept cases again, as they were kept |
| `tests/lines.py` | The 2D engines' lines on other threads while a made-up game writes on: video memory, palettes, sprites, banks, captures, against each line drawn at once; with the threads held, so that a fault shows for certain; under the thread, address and undefined behaviour checkers; and faults put in on purpose |
| `tests/workers.py` | A fault put into each of the program's other threads (the 2D's, the geometry's, the picture's) in each way there is, two at once, as the game saves, as it ends and while it does not answer: the run ends by itself, once, with the right kind, the save whole and the player told; `--inject DIR` puts the same into a copy for the console |
| `tests/stacks.py`, `tests/log_writer.py`, `tests/abi.py` | How deep a stack went and a call that never ends; the log's thread, a card that stands still with it; code made for another runtime does not link, and both builders link with the same words |
| `tests/props.py`, `tests/repeat.py` | Properties tried on made inputs (BLZ, a cartridge's tables, memory, RomFS, the order of changes to a build), a failure made small and its seed told; the same C++ on any number of threads |
| `tests/installer.py` | The package and the Windows installer's whole life: only on a machine to throw away (GitHub's release check); `--self`: what needs none |
| `tests/player_build.py` | A player's build, whole: the installed program makes a real `.nro` of a cartridge written there, under plain names and under Cyrillic ones with spaces, and the `.nro` is read back (GitHub's release check; `--app DIR`: by a program that is there already; `--self`: the reader alone) |
| `tests/blocks.py` | The comparison with the interpreter basic block by basic block (`nds-core --blocks`, `NDS_CHECK=1`): a fault put into the generated C++ is named with its block |
| `tests/harness.py` | The checks themselves: what they count, what an empty or a hanging one is, what may leave GitHub as an artifact |
| `tests/cover.py` | Which lines and branches the checks run, in Rust, C++ and Python ([the baseline](tests/cover/BASELINE.md)) |
| `tests/mutants.py` | Whether the checks notice a small fault put into the code: apart from everything of the user's, by hand and at night |
| `tools/decomp.py` | The functions found in a game against those a decompilation project lists (address, size, ARM or Thumb): a second opinion, not the truth. The lists stay outside this repository; without them it says "skipped". What was found last in two games is kept in `baseline/decomp/baseline.json`, and fewer functions alike or more of any other state is a failure |
| `tools/diagnose.py` | Which optimisation a game's disagreement with the interpreter comes from |
| `tools/coverage.py` | Which of everything there is (instruction forms, IR steps, hardware registers, DMA modes, interrupts) the games have met; what none has met needs a synthetic test |
| `tools/benchmark.py` | Frames a second of builds made different ways, with checksums of the picture and memory (an optimisation must not change them); `--commits A B`: two commits in turn on the synthetic workloads of `tests/workloads.py`; `--trend`: against a kept baseline |
| `core/tests/compare.py` | The core against ndskit: instructions, segments, C++ (`--code`) |
| `tests/validate_status.py` | `validate.py`'s verdicts themselves |

## Graphics: `platform/switch/display_dk.cpp`

Each frame is one deko3d command buffer. If the 3D is made of the same things as last time (`Render3dJob::serial`),
the first step is skipped: a game with 3D at 30 frames a second costs the GPU half as much.

1. **3D.** The frame's polygons (`render3d.h`: already transformed, lit and clipped by ndskit's geometry) are drawn
   into a 256x192 x 3 (768x576) target: colour, fog flags, depth and stencil. The shader reads DS textures the way the
   DS's texture unit does: all seven formats, compressed 4x4 included, repeat, mirroring, transparent colour 0. Then
   a pass for fog and edges, where a polygon or the clear plane has the fog's flag and the table some fog, or a polygon can have
   edges (`seen_after` in `texels.h`).
2. **2D.** The words of both 2D engines (colour and the rules for blending with 3D) are copied into a 256x384 RG32UI
   image.
3. **Composition.** One pass draws both screens into the swap chain's image (1280x720, 1920x1080 docked; there are
   three), each into its own rectangle (the layout), blending 2D with 3D by the DS's rules.

The deko3d device is created with OpenGL's conventions (depth -1..1, origin at the bottom left), so ndskit's shader
maths stayed unchanged. Two frames can be in flight: each has its own memory for vertices, textures, 2D words and
uniforms, and its own fence.

The vertex gives the depth, so the GPU can reject hidden pixels before the fragment shader. In frames with a w-buffer the depth
is 1/w, which goes straight across the screen as w does not, with the comparison turned round (`depth.h`). Only the test
"equal" in such a frame has a second shader variant (`WBUFFER`) that writes the depth itself.

Two of the DS's rules the GPU does not have are worked out per vertex. Edge marking touches only pixels on a polygon's
own sides, so in frames that use it each vertex carries its distance to them (`edges.h`). The depth test "equal" lets a
decal be off by 0x200 of the depth or 0xFF of W, so such a polygon is brought nearer by that much (`depth.h`, with the
differences from the DS that stay).

How the shaders differ from ndskit's: uniforms are grouped into blocks (uam accepts no loose uniforms), and the DS's
texture and palette slots are read as storage buffers of words instead of buffer textures.

**Captured pictures.** A DS game that wants 3D on both screens draws them in turn, and shows each the other frame as a
display capture left it in VRAM: 256x192, corners on whole pixels. Next to a live picture at 5x such a screen jumped at
every frame. So the 2D engine remembers what a capture of the 3D wrote and where (`gpu2d_keep` in `nds.h`), and the renderer
keeps that frame's 3D at its own scale, whichever it is, in one of three slots (a game may show both screens from captures and capture a third
picture meanwhile). A direct-colour background, a bitmap sprite or
the VRAM display that reads those pixels, unchanged, tells the compositor which pixel of which slot it is. The decision is
made by the capture's registers and VRAM's contents alone. VRAM and what the game reads of it stay at the DS's size, and
anything in doubt is shown from VRAM: written over, blended, turned, stretched, or every slot in use. The picture is kept by a change of images,
not copied.

A capture needs its frame's 3D at the DS's size, known from line 215 and read at the next line 192. The GPU has one queue, so
while a game captures, the last frame's large picture is sent at line 215 behind that small one, not at its own VBlank before
it (`held` in `display_dk.cpp`): the capture no longer waits for the large picture, which is shown 23 lines later instead.

The image a picture goes to may still be on the screen, up to its next refresh. Only the last pass, the one that draws into it,
waits for that (`dkCmdBufWaitFence`). deko3d's own `dkQueueAcquireImage` makes all of the queue wait: the frame's 3D, and the small
3D of the next capture, which the game's thread waits for.

## Cores

The game (both CPUs, 3D geometry, sound) runs on core 0, and the DS's two 2D engines on cores 1
and 2. The commands of a frame's picture are written by a thread of its own on core 2 while the game goes on (`aside.h`): it says
as it goes when the 3D's job is read, when the 2D's pixels are, and when all is given to the GPU, and the game's thread waits
only where it would write over one of these. A line is handed over together with the registers as they were at its start. The palettes'
colours go with it, and so does a copy of each 16 KB page of 2D video memory that the game writes while lines are drawn
(`Version` in `gpu2d.cpp`; a copy is brought up to date by pieces of 256 bytes): from the first such write on, the game does
not wait for it, but for the first write to a page, a page of two banks at once or of a kept capture, and where the 8 pages
of an engine or the 64 copies are all in use. Whoever writes to OAM, to other 2D video memory or to the banks' mapping first waits for the lines already
handed over (`gpu2d_sync`). So the picture is exactly as on one core (`tests/lines.py`).

The 3D geometry has two halves (`gx.cpp`). The game's half decodes the commands, counts them for GXSTAT and the FIFO, and
keeps the matrices and their stacks, since a game reads those. The drawing half (vertices, light, clipping, polygons) is needed
by the picture alone. With "3D geometry on more cores" (menu, Diagnostics; on unless turned off) the drawing half's
commands go into a ring that the 2D engines' cores empty when they have no line to draw, one of them at a time and in the
order given. The game's thread waits for them at line 215, where the new picture is taken; when it reads the count of
polygons and vertices (RAM_COUNT), or the overflow bit of DISP3DCNT while an overflow is possible; and when the ring is full: it
then does the work itself. The DS's time never depends on when a thread ends its work, and what the game sees is the same either
way (`tests/geometry.py`).

"Show clocks and load" in the menu shows what holds the game back: CPU load, waiting for the GPU, clocks. The same is
written to `log.txt` every 10 seconds, with a `perf` line: the frame's time by part (ARM9, ARM7, interpreter, 2D, 3D,
sound, other), each part timed on its own (time in a part entered from another is not counted twice), with the mean,
P95, P99 and the slowest frame, and how often the interpreter was entered. It costs up to some 6% of a game's speed,
so it runs only while the load is shown.

Every 10 seconds the log also has a `window:` line: every frame of them counted (mean, P95, P99, the longest), and whether
the clocks, the 3D's scale, the dock or the menu changed meanwhile. A window in which something changed is not to be compared
with another. "GPU waited for" is the CPU's time at a fence, with all the GPU had to do before in it. The GPU's own time is
measured with "Measure the GPU" (menu, Diagnostics; off otherwise, and then no command more is sent): the GPU writes the time
as each pass ends (the 3D, fog and edges, the 2D going up, the two screens; the small 3D of a capture and its copy, and the wait for the screen's image, which is no part of a picture's time), and the
`gpu` lines give each pass, the fragments shaded and passed in layers of the whole picture, and what a capture's wait was made
of: the pictures before it in the queue, what else was before it (the GPU idle, or waiting for the display to give an image back),
its own 3D, its copy. "Leave out of the 3D" draws a wrong picture on purpose, to see what a part costs ("The depth drawn first" and "The short shaders" alone: the same picture, by more work). The clean part of this is
`platform/switch/gpu_time.h`, held by `tests/display.py`; that the numbers are right only the console can say.

Most polygons are drawn by short shaders (`render_fsh.glsl`, KIND) from textures already decoded: a word a texel, its colour
looked up (`platform/switch/decoded.h`). The CPU decodes a texture once and holds it to its bytes when the texture memory
changes (a shadow of that memory by pages; no copies by texture). A texture's place is used again only when the GPU is done with
every list that reads it, by the fences waited for anyway (`oldest_list`). A texture with no room, or past what one frame may decode, is drawn from the DS's own format by the older shaders,
which also do decals and wireframes. Both give the same pixels.

A puff of smoke or a wave is a large polygon, most of it clear, and one of alpha 31 is drawn twice, for its opaque texels and
for the others. For the two formats with an alpha of their own the decoder keeps where those texels are, and
`platform/switch/cut.h` works out where on the screen they can come: the GPU draws within that box only. The pixels are the
same (`tests/cut.cpp` looks each up by itself). And a scene is drawn again only when something its picture is made of has
changed (`gx_render_start`): not for DISP3DCNT's bits 12 and 13, which some games acknowledge at each VBlank.

`tools/gxwork.py` counts the same work on the PC from a saved 3D job, and says which of the game's functions asked for it.
`tests/gpu_loads.py` makes one cartridge of 20 known loads, reads the console's logs of it and holds two builds to each other. With
`--passes` it makes another, of scenes with edges marked, with fog and with both.

## Clocks

`appletSetCpuBoostMode(FastLoad)` raises the CPU clock but at the same time **drops the GPU to its minimum**: it is the
mode for loading screens. So "CPU boost" and "GPU boost" set the clocks separately, through clkrst, and restore the
original ones on exit.

## Sound: `platform/switch/audio_switch.cpp`

ndskit's sound unit gives a frame of 16-bit stereo at 32 728 Hz. It is resampled linearly to 48 kHz and goes to audout
through a queue of 8 buffers. The tempo is adjusted slightly (up to 0.5%) to keep about three buffers in the queue: the
picture holds 60 Hz, and the audio device has a clock of its own.

## Switching the game's threads (coroutines): `platform/switch/coro_a64.cpp`

DS games have threads of their own, which Nintendo's SDK switches. Here each of them runs on its own stack, and
ndskit's runtime switches between them itself, on one core: they are coroutines. newlib for the Switch has no `ucontext`, so the switch is
written in AArch64 assembly: it saves the registers AAPCS64 makes the callee preserve (x19-x30, d8-d15). The first
function of a new stack has `.cfi_undefined x30`, so that C++ exception unwinding (ndskit uses it to return to saved
contexts) stops at the stack's edge.

A stack is 16 MiB while there is plenty of memory, and all of it is taken at once: the Switch gives homebrew no memory by
the page. The games tried have 9 to 117 threads. A program started from the Album has some
440 MB in all, the cartridge's dump in it, so there a stack is 1 MiB (`coro_stack`). The deepest stack measured in 38 games is
184 KiB, that of most of them under 16. The log tells how deep they went (`stacks:`, `coro_depth.h`: words of a known pattern are
laid through a new stack, and the deepest of them that is gone tells), and a call that never comes back ends the run as `STACK_OVERFLOW` before it is through the stack's floor.

The SDK's context save is known by its shape (`saves_itself` in `discover.rs`), its load by the exception return. A
The C library's `setjmp` is known by its shape as well (`is_setjmp`), and so is a game's own change from one of its tasks to
another (`changes_stacks`: the registers and lr kept on one stack, then taken from another): a `longjmp`, or a task that comes
back, goes to the call that waits for it, and the calls it leaves are gone from the host's stack. A program with a switch or an exception return of its own goes on too, slower: a place that names no known thread is run by
the interpreter (`tests/roms_threads.py`).

## Start-up: `platform/switch/main_switch.cpp`

The `.nro` takes the dump from its own RomFS (or from beside itself), reads the cartridge's name and icon, shows the
start screen, starts the machine with the chosen slot's save (`sdmc:/switch/nds-nx/<code>/`) and runs the loop: a frame
of the machine, sound, autosave, the screen. On a fatal error the GPU is released too (`g_exit_hook`); otherwise the
whole console would hang.

**A fault on another thread.** The 2D, the geometry and the picture have threads of their own, and none of them ends the program: the
fault is kept, and the game's thread, wherever it waits for them, tells it and ends the run (`nds_worker_check`). Whoever
begins the end has it alone. The save is written first, then the report, then the GPU is given back. A thread that cannot go
on is ended by `threadExit`; one that stands in a call to the GPU cannot be ended, and then the whole process goes instead of
the GPU's memory being freed under it. A watch closes the process where giving the GPU back takes over 20 seconds.

**The player's message** is shown by the same `.nro` started anew (`--say`): once deko3d is closed, libnx's console cannot have
the screen again.

**The log's lines** go to the card by a thread of their own (`log_writer.h`): a line takes the card some 2 ms, and a game that
starts eighty threads at once lost a tenth of a second to them. All of it is out before the run's last lines. Where the card
does not answer for three seconds, the rest is in `log-end.txt`.
