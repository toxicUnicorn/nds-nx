# nds-nx

**English** | [Українська](README.uk.md)

**Turn your own Nintendo DS dumps into native Nintendo Switch programs.**

### [⬇ Download for Windows](https://github.com/toxicUnicorn/nds-nx/releases/latest)

[Compatibility](COMPATIBILITY.md) · [Changelog](CHANGELOG.md)

nds-nx converts a game's ARM code to C++ and compiles it for the Switch, all on your PC. This is called static
recompilation. Each game becomes its own `.nro`, ready for the Homebrew Menu.

- **Recompiler:** written in Rust. It translates the game's code ahead of time.
- **Runtime:** based on [ndskit](https://github.com/vs-sr-dev/ndskit) (MIT). It emulates the rest of the DS hardware
  and interprets code that could not be translated ahead of time.
- **Switch side:** deko3d graphics, sound, controls and touch.

The idea and the look of the menus come from [3ds-nx](https://github.com/Olmectron/3ds-nx), which does the same for the 3DS.

> **Status**
>
> - **On the Switch:** results depend on the game and the build. The [compatibility table](COMPATIBILITY.md) shows which
>   build each game was played with.
> - **On the PC, v1.0.1:** Ōkamiden no longer crashes when you draw the sun in the intro. This has not been checked on
>   the console yet.
>
> **After updating nds-nx, build your games again to get the fixes.** Your saves on the console are kept.

nds-nx includes no games, BIOS, firmware or other Nintendo files. Use only dumps of games you own.

## Why not an emulator?

An emulator works through every instruction of the game while it runs: it interprets it or translates it on the fly
(JIT). Here the translation is done once, on the PC, and a C++ compiler optimises the game's code like any other
program: the game's own code runs natively. The DS's other hardware (2D and 3D engines, sound, DMA, timers) is still
emulated by the runtime, as in any emulator.

Measured on the PC, the same build with the game's code recompiled and with all of it interpreted (`NDS_INTERP`):

| Game | CPU time a frame, recompiled | interpreted | CPU faster | whole game faster |
|---|---|---|---|---|
| GoldenEye 007 | 1.14 ms | 6.02 ms | 5.3x | 2.6x |
| Mario Kart DS | 0.46 ms | 3.14 ms | 6.8x | 2.2x |
| Zelda: Phantom Hourglass | 0.58 ms | 3.75 ms | 6.5x | 2.3x |

The whole game gains less than the CPU because the emulated 2D, 3D and sound then take most of the frame.

What that gives you:

- **Less work for the Switch's CPU.** No instruction is decoded during play, and the CPU's constants and flags are
  computed only where they are used. The time saved goes to 3D at higher resolution: up to 5x handheld, 6x docked.
- **The CPU's behaviour is checked, not hoped for.** Every ARM and Thumb instruction form is tested against an
  interpreter and a reference ARM model (tens of thousands of fuzzed cases), and whole games are played both ways and
  compared call by call. The accuracy of the rest of the hardware depends on the runtime, as with an emulator.
- **Steadier frame times.** No pauses to JIT-compile new code: everything on the cartridge is already compiled.
- **Each game is its own program**, with its own icon in the Homebrew Menu, its own saves and settings.
- **No JIT needed**, so no special permissions to run code generated at run time.

Honest limits:

- Each game has to be built once on a PC (a few minutes).
- The project is a work in progress: 35 games are tested so far, and how others behave is not known until they are
  tested. Code a game loads or decrypts while it runs goes through the built-in interpreter, which is slower.
- Not yet: savestates, DS wireless and the microphone. They are planned.

## Building a game: Windows

1. Download and run the installer from [Releases](https://github.com/toxicUnicorn/nds-nx/releases). No administrator
   rights needed. It downloads Arm's GCC and the Switch libraries from devkitPro's official image (about 530 MB) by
   itself; untick them if you already have them.
2. Drag a `.nds` dump into the nds-nx window and press "Build".
3. "Send to console": over USB (DBI → Run MTP responder), to an SD card in the PC, or over FTP.

The app is available in English and Ukrainian: switch the language at the bottom left of the window.

Without the installer: `nds-nx.bat` (needs Python 3.10+); the Switch tools come from a button on the Setup page.

**Updating.** Run the new version's installer over the old one: it replaces the program and keeps your settings, the
downloaded tools and the built games (Documents\nds-nx). A game gets a new version's fixes only when it is built
again: build it again and send the new `.nro`. Saves on the console are kept by every version (each session also
leaves `session.sav`, the save as it began). To go back, run an older version's installer from Releases; each
release names its installer's SHA-256 to check the download against.

## Building a game: command line (Windows, Linux)

You need Python 3.10+, Ninja (`pip install ninja`) and the Switch tools: those `python tools/get_toolchain.py` installs,
or your own from [devkitPro](https://devkitpro.org/wiki/Getting_Started) (the `switch-dev` group).
On the console: Atmosphère and the Homebrew Menu.

```bash
python tools/build.py mygame.nds            # → games/mygame/mygame.nro
```

Time on a PC with 32 threads (first build; a rebuild with no changes takes a few seconds):

| Game | Recompilation, before | Recompilation, now |
|---|---|---|
| Castlevania: Dawn of Sorrow | 65 s | 15 s |
| Final Fantasy III | 100 s | 14 s |
| New Super Mario Bros. | 213 s | 26 s |

Then comes the C++ compilation: `-O1` (the default) is twice as fast as `--opt=-O2`, and the game about 2% slower
(measured on the PC).

The dump is embedded in the `.nro` (as in 3ds-nx), so the SD card only needs `sdmc:/switch/mygame.nro`.
With `--no-rom` it is not embedded; then put it beside the program as `sdmc:/switch/mygame.nds`.

Everything a game writes lives in one folder, as in 3ds-nx, with a subfolder per game code (for example `ASKE`):

```
sdmc:/switch/nds-nx/<code>/save.sav       the cartridge's save (save2.sav … save9.sav: other slots)
sdmc:/switch/nds-nx/<code>/settings.ini   the menu's settings
sdmc:/switch/nds-nx/<code>/log.txt        the log (log.txt.prev: the run before)
```

Saves and settings of earlier versions (`sdmc:/nds-nx/saves/<code>/`, and of the first builds `sdmc:/switch/<game>/`) are
copied there by themselves on the first start.

The save memory type (EEPROM from 512 bytes to 128 KB, or flash from 256 KB) is found from how the game writes.
A save reaches the SD card a second after the game finished writing it, not only on exit.

Analysing a game takes a few seconds; the rest is the C++ compiler (`--jobs N` sets the number of cores). Running games
in application mode (hold R while starting any game) is better.

The recompiler is built by `bash core/build.sh` (Linux or WSL, needs [Rust](https://rustup.rs)); the installer already
has it. If a game's `log.txt` (beside its saves) has "interpreted" lines, pass it to the next build: `--log log.txt`.
The places among them that are on the cartridge get converted too. Code a game decrypts or puts together itself while
it runs stays with the interpreter.

Checking a game on the PC, with no window (Linux or WSL): `python tools/validate.py GAME.nds`.
If a game behaves oddly, build it again with `--conservative`: the recompiler's optimisations are off. Slower, but it
tells whether they are the cause. `tools/diagnose.py` finds which one, and `--plain` turns it off for just the
functions concerned.

## Controls

| Switch | DS |
|---|---|
| A, B, X, Y, L, R | the same buttons |
| + / − | START / SELECT |
| D-pad or left stick | D-pad |
| Touch screen over the DS's bottom screen | stylus |
| Right stick + ZR | stylus without the touch screen (cursor and touch) |
| Left stick press | next screen layout |
| ZL | next screen layout (in the menu: swap screens instead, or nothing) |
| + and − together | menu (the game pauses) |

## Start screen and menu

The look comes from 3ds-nx. Before the game there is a screen with the cartridge's icon: A to start, Y for settings,
B to quit. In the game, + and − together open the menu. Sections on the left, options on the right, an explanation
below them. Use the D-pad or touch. Settings are kept per game.

| Section | Options |
|---|---|
| General | save slot (1–9, only before the game starts); show FPS; show load and clocks; CPU boost (1785 MHz); GPU boost (460 MHz handheld, 768 MHz docked, memory 1600 MHz), both only without Horizon OC or sys-clk; reset settings |
| Graphics | 3D resolution handheld (1x–5x) and docked (1x–6x, a 1920x1080 picture); lower it when the GPU cannot keep up |
| Screens | screen layout; swap the screens |
| Controls | cursor on the right stick (ZR touches); what ZL does |
| Start screen | whether to show the screen before the game |

With "show load" on, the log also gets a `perf` line every 10 seconds: where the frame's time goes (ARM9, ARM7,
interpreter, 2D, 3D, sound).

## Known limitations

- No savestates, no DS wireless (local or online play) and no microphone.
- DSi-only games and DSi features are not supported; a game made for both runs as on a DS.
- Code a game deciphers or builds while it runs is interpreted (slower) unless a profile of the game, made on the PC
  with `tools/profile.py`, records it for the next build.
- Some heavy 3D games are below 60 FPS at stock clocks (GoldenEye needs the CPU boost); a lower 3D resolution helps
  when the GPU cannot keep up.
- The first build of a game takes minutes; later builds compile only what changed.
- The window is Windows only; on Linux, the command line builds the same games.

## If something goes wrong

The game's folder on the SD card, `sdmc:/switch/nds-nx/<game code>/`, holds what is needed to find the cause:

| File | What it is |
|---|---|
| `log.txt` | the session's notes; its last line says how it ended (`exit: ...`); `log.txt.prev`: the session before |
| `input.txt` | what was pressed, frame by frame: the session can be played again on the PC (`tools/repro.py`); not there when the session ended before the game started. Its session number is the log's |
| `session.sav` | the save as the session began, when there was one (it is your save: share it only if you want to) |

The build that made the game is named near the start of the log (`build: <id>; ...`); its ELF and map are on the PC (the last three builds of each game) in
`%LOCALAPPDATA%\nds-nx\diagnostics\builds\<id>`. With the folder copied to the PC, `nds-nx report <folder>` makes
one zip of it to attach: the logs and the input (never the save), whether they are of one session, the build's
manifest and map, and the places of a crash of the program named. Open an issue with it, the game's title and code, and what you did just before; a dump
of the game itself is never needed or wanted.

## How it works

```
mygame.nds
  │ core/bin/nds-core          ARM9, ARM7 and all overlays → C++ (one C++ function per game function)
  ▼
games/<name>/recomp/            the game as C++ (never committed)
  │ tools/build.py (Ninja)     + ndskit's runtime + the Switch layer: deko3d, audout, AArch64 coroutines, HID
  ▼
<name>.nro                      → sdmc:/switch/
```

More: [ARCHITECTURE.md](ARCHITECTURE.md).

## Layout

| Path | What is there |
|---|---|
| `core/` | The recompiler in Rust: cartridge → instructions → functions → IR → C++ |
| `ndskit/` | A copy of [ndskit](https://github.com/vs-sr-dev/ndskit) (MIT); its version and our patches in `ndskit/VENDORED_FROM.txt`. The runtime (`runtime/`) goes into every game; the Python recompiler stays as the reference for the core's tests |
| `platform/switch/display_dk.cpp` | The DS's 3D renderer and the two screens' composition on **deko3d** (instead of ndskit's OpenGL and SDL), screen layouts, buttons and touch |
| `platform/switch/shaders/` | ndskit's shaders rewritten for deko3d (uniform blocks, storage buffers instead of buffer textures) |
| `platform/switch/menu.cpp` | Start screen, menu and settings; the console's font from libnx |
| `platform/switch/audio_switch.cpp` | Sound through audout: 32 728 Hz → 48 kHz with tempo correction |
| `platform/switch/coro_a64.cpp` | Switching the game's threads (ndskit's coroutines) in AArch64 assembly: newlib has no ucontext |
| `platform/switch/main_switch.cpp` | Start-up: the dump from the `.nro`'s RomFS (or beside it), saves, the main loop |
| `tools/build.py` | All in one step: dump → `.nro`; `build_switch.sh` calls it too |
| `tools/nro.py`, `tools/icon.py` | `.nro` packing (NACP, the cartridge icon as JPEG, RomFS) without devkitPro's utilities |
| `nds-nx.bat`, `client/` | The Windows window (PySide6): building and sending to the console, two languages |
| `installer/` | The Windows installer (Inno Setup), built by `tools/package.py` |
| `tools/` | Also the Switch tools without root (`get_toolchain.py`), the cartridge's name and icon (`rominfo.py`) |
| `tools/switch_logs.py` | The games' logs from the console: each game's speed and how it ended, two sets compared, imported into `compat/games.json` |
| `platform/headless/` | A game with no window: measure speed and compare builds (checksums of the picture and memory) |
| `tests/`, `core/tests/`, `tools/validate.py` | Checks: code that changes in memory; instructions; the core against ndskit; whole games |
| `tests/check.py` | All the checks in one run: the set for every change, `--full` before a release |
| `legacy/` | The first framework of our own (before ndskit), for reference only |

ndskit is a copy, not a submodule: it carries our changes, listed in `ndskit/VENDORED_FROM.txt`.

## Plan

The architecture: static recompilation (AOT), an interpreter for code that is not on the cartridge, and a profile of
the game (PGO). A profile only makes a game faster; without one the game runs just as correctly. No JIT is planned
unless measurements on the console show the interpreter taking a noticeable share of the time.

1. Measure on the console where a frame's time goes (the `perf` log, on with "show load" in the menu).
2. Hardware accuracy: DMA, interrupts, IPC, timers, ARM7 and ARM9 synchronisation.
3. More synthetic tests and fuzzing of ARM/Thumb instructions.
4. 2D, 3D and sound speed.
5. ~~Code a game loads while it runs: record it in the profile and compile it into the next build.~~ Done in 0.6.0.
6. Savestates, DS wireless and the microphone.

## Related projects

Checked on 21.12.2026. None of the projects below builds games for the **Switch**: all make PC ports (or, like
melonDS, emulate).

| Project | What it is | License | Relation to nds-nx |
|---|---|---|---|
| [vs-sr-dev/ndskit](https://github.com/vs-sr-dev/ndskit) | A kit for DS ports: cartridge parsing, ARM/Thumb → C++, a runtime with both CPUs, 2D/3D (OpenGL), sound, an interpreter for missed code. Four game ports are built on it | **MIT** | The base of this project, which replaces its SDL3/OpenGL 4.5 with libnx and deko3d |
| [RetroPortingToolKit/ndsrecomp](https://github.com/RetroPortingToolKit/ndsrecomp) | An ARM → C recompiler plus Dynarmic JIT, both CPUs, demos on SM64DS, Mario Kart DS, Metroid Prime Hunters. "Very early pre-alpha" | Mixed: **PolyForm Noncommercial** for most, GPL-3.0 for the parts from melonDS, MIT for runner/oracle | Reference only: no code taken (the noncommercial license does not mix with open ones) |
| [Yzdraall/DSRecomp](https://github.com/Yzdraall/DSRecomp) | A DS → safe Rust recompiler, overlays as separate modules, 3D GX and SPU, shown on synthetic ROMs only | MIT / Apache-2.0 | Ideas and tests |
| [melonDS-emu/melonDS-switch](https://github.com/melonDS-emu/melonDS-switch) | The melonDS emulator for the Switch (last changes in 2024) | GPL-3.0 | The reference for hardware behaviour |

There are also dozens of recompilations of single DS games for the PC (Inazuma Eleven, Castlevania, Pokémon Mystery
Dungeon and others), mostly on ndsrecomp or ndskit.

## License

[GPL-3.0](LICENSE). Copies and changed versions may be distributed only as open source, under the same license.

The copy of ndskit in `ndskit/` stays under MIT (`ndskit/LICENSE`, © Samuele Voltan). What else the installer includes
and what it downloads is listed in `installer/NOTICE.txt`.

## Thanks

This project was developed with the help of [Claude](https://claude.ai) by Anthropic and other tools, for which I am
grateful.

It was inspired by [3ds-nx](https://github.com/Olmectron/3ds-nx): the idea of one game as one Switch program, and the
look of the menu and the start screen. Thanks to its authors. No 3ds-nx code is used here.

Thanks also to the authors of [ndskit](https://github.com/vs-sr-dev/ndskit), on which the runtime is built, and of
[melonDS](https://melonds.kuribo64.net), against which the hardware's behaviour was checked.

## Disclaimer

Unofficial software, provided "as is", without warranty of any kind. Use only dumps of games you own, and back up your
SD card and saves. Nintendo DS and Nintendo Switch are trademarks of Nintendo, which has nothing to do with this
project.
