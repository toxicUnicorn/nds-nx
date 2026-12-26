# Coverage: the baseline and what it leaves open

Measured on 26 December 2026 on `adfb5d6` with the checks as they were (12 groups, seeds 1-4), before any test was
added for a gap below. Again: `python3 tests/cover.py`; against another report: `python3 tests/cover.py --compare`.
Two runs of it gave the same lines and branches. rustc 1.100.1, GCC 13.3.0, Python 3.12.3, coverage.py 7.18.0.

| Part | Lines that ran | Branches taken |
|---|---:|---:|
| Rust: `core/src` | 86.4% (2985 of 3455) | not measured (needs a nightly compiler) |
| Rust: `crates/nds-build/src` | 20.6% (408 of 1979) | not measured |
| Rust: `crates/nds-nx/src/main.rs` | 0% (0 of 115) | not measured |
| C++: `ndskit/runtime` | 52.9% (2277 of 4303) | 35.0% |
| C++: `platform/headless` | 58.3% (70 of 120) | 37.5% |
| C++: `platform/switch`, the headers with no GPU in them | 100% (38 of 38) | 85.7% |
| Python: `ndskit`, `ndskit/recomp` | 62.6% (3142 of 5020) | 58.8% |
| Python: `tools` | 23.9% (466 of 1949) | 21.5% |

deko3d, SDL and the window (`display_dk.cpp`, `menu.cpp`, `gui.rs` and others) are not built by any check: not measured.
A line that ran is not a line whose result was checked. There is no threshold.

What the checks met of the DS (`python tools/coverage.py ROMS INSTRUCTIONS FUZZ --all`, folders of `check.py --out`): 66.8% of
the ARM forms and 89.1% of the Thumb ones (conditions and pc apart), 40 of 193 I/O registers of the ARM9 and 6 of 138 of
the ARM7, DMA start modes 5 of 8 and 1 of 4, no interrupt of the ARM7.

## Gaps, by what a fault there would do

High: a wrong result or a crash in a game, or a user's data lost.

| Gap | A fault would | What touches it now | Closed by |
|---|---|---|---|
| `core/src/discover.rs`: 17% never ran, among it forms of jump tables | leave code out or take data for code: a crash (as R4 was) | 8 unit tests, `long_branch` | UT3 |
| `core/src/ir.rs`, `Opts`: each optimisation off by itself never ran, no test of live flags, calls and blocks | change a result silently | all off together, in the full set only | UT4 |
| `core/src/recompile.rs`: 15% never ran (profiles, rounds) | call code that is no longer there | `code_changes`, 3 overlays in one order | UT5 |
| `ndskit/runtime/mmio.cpp`, `video.cpp`: a third never ran; widths and masks of registers, VRAM banks | wrong pictures, a hang | what 23 cartridges happen to use | UT6 |
| `ndskit/runtime/system.cpp`, `machine.cpp`: DMA modes, the ARM7's interrupts, full queues | lost events, a hang | one narrow case each | UT7 |
| `ndskit/runtime/gpu2d.cpp` (32%), `gx.cpp` (32%) | wrong pictures | headless runs that look at no pixel | UT8 |
| `crates/nds-build`: `nro.rs`, `rominfo.rs`, `icon.rs` 0%, `build.rs` 44% | a stale or a damaged `.nro` | 9 tests of `build.rs` | UT10, UT11 |
| `crates/nds-build/src/send.rs`, 0% | write a wrong file to the console, or half of one | nothing | UT10 (recognising a damaged `.nro`); the sending itself: the owner's decision |

Medium: a wrong measurement or a wrong report.

| Gap | What touches it now | Closed by |
|---|---|---|
| Expected results come from one model, `armemu`: a fault it shares with the core is not seen | `instructions.py`, `fuzz.py` | UT2 |
| 163 of the 480 random functions of seeds 1 and 2, and 328 of those of seeds 1-4, have no call `armemu` finishes: nothing of them is compared | counted as incomplete since this report | the generator, since: 4 of 960 left |
| 18 of 23 cartridges: the checked run compares no call, as all of them touch hardware | counted as incomplete | UT6, UT7 |
| `platform/switch/display_dk.cpp`: the frame statistics are in a file no check builds | nothing | UT9 |
| `tools/benchmark.py`, 0%: a failed run or different checksums do not change its exit code | nothing | UT13 |
| Whether a test that runs a line would notice it changed is not known | nothing | UT14 |

Low: diagnostics and developers' tools. `tools/profile.py`, `diagnose.py`, `vsmelon.py`, `package.py` and `get_toolchain.py`,
`ndskit/lz.py`, `rom.py`, `sdat.py` and `melonds.py` never ran. The packaging is UT10's, the others need the owner's decision.

`tests/regressions` did not exist: its check said EMPTY and was not counted as a pass. Since UT4 it holds four cases of faults
put in on purpose; no real one has been found.

## After the tests of this epic

Measured on 26 December 2026 on the commit that adds this section, with the same command, seeds and tools. 22 groups of
checks where there were 12.

| Part | Lines, before | Lines, after | Branches, before | Branches, after |
|---|---:|---:|---:|---:|
| Rust: `core/src` | 86.4% | 95.9% (3542 of 3695) | - | not measured |
| Rust: `crates/nds-build/src` | 20.6% | 70.4% (1746 of 2480) | - | not measured |
| Rust: `crates/nds-nx/src/main.rs` | 0% | 0% (0 of 115) | - | not measured |
| C++: `ndskit/runtime` | 52.9% | 69.8% (3051 of 4374) | 35.0% | 52.2% |
| C++: `platform/headless` | 58.3% | 72.4% (89 of 123) | 37.5% | 58.8% |
| C++: `platform/switch`, the headers with no GPU in them | 100% | 100% (79 of 79) | 85.7% | 93.2% |
| Python: `ndskit`, `ndskit/recomp` | 62.6% | 36.2% (1846 of 5099) | 58.8% | 31.6% |
| Python: `tools` | 23.9% | 41.2% (953 of 2315) | 21.5% | 36.7% |

(Those lines of Rust still held five files that only a test build has, `testing.rs` and others: a mistake of `cover.py`, mended
since. The tests at the end of an ordinary file were never counted.) Python's `ndskit` went down, and no check was lost:
`tests/instructions.py` used to call ndskit's own recompiler for the programs it writes beside its C++, and threw that C++
away. The programs come from `ndskit/recomp/selftest.py` directly now, and that old recompiler (`__main__.py`, `emit.py`, most of
`discover.py`), which builds nothing here, is run by no check.

## After the review of the epic

Measured on 26 December 2026 on `294e1f1`, 23 groups of checks, seeds 1-4: the code of the programs, without its tests. The branches of Rust and
the functions are new here, so there is nothing to compare them with. A function is known by the line it begins on: one for
several types is counted once, and so are two that begin on the same line.

| Part | Lines | Branches | Functions |
|---|---:|---:|---:|
| Rust: `core/src` | 95.4% (3334 of 3495) | 87.9% (1698 of 1932) | 95.6% (500 of 523) |
| Rust: `crates/nds-build/src` | 64.7% (1321 of 2041) | 53.7% (349 of 650) | 62.8% (218 of 347) |
| Rust: `crates/nds-nx/src/main.rs` | 0% (0 of 115) | 0% (0 of 38) | 0% (0 of 15) |
| C++: `ndskit/runtime` | 69.6% (3044 of 4374) | 52.2% (3510 of 6728) | 76.2% (346 of 454) |
| C++: `platform/headless` | 72.4% (89 of 123) | 58.8% (107 of 182) | 72.2% (13 of 18) |
| C++: `platform/switch`, the headers with no GPU in them | 100% (79 of 79) | 93.2% (69 of 74) | 100% (11 of 11) |
| Python: `ndskit`, `ndskit/recomp` | 36.2% (1846 of 5099) | 31.6% (779 of 2462) | 42.3% (161 of 381) |
| Python: `tools` | 41.2% (953 of 2315) | 36.7% (327 of 892) | 44.8% (64 of 143) |

The lines that ran and what was compared are two things. What the checks do not compare is held to `tests/known.json`, by its number:

| Check | Not compared | Left out | Why |
|---|---:|---:|---|
| ROM tests | 37 | 6 | cartridges that touch hardware in every call; differences from the DS |
| instructions | 0 | 19 | unpredictable, or left to the implementation, in ARM's manual |
| code changed in memory | 0 | 2 | a plain `b` between overlays |
| the functions found | 0 | 2 | data that reads as a whole function |
| the Switch's renderer | 0 | 4 | the depth test "equal" near the edge of its room |
| 2D colours and 3D jobs | 0 | 3 | melonDS's rounding (without melonDS, as on GitHub: 65 not compared, 1 left out) |
| fuzzing, seeds 1-4; 5-32 | 4; 51 | 0 | functions with no call to compare |
| the programs that measure speed | 2 | 1 | hardware in every call; `NDS_PERF` misses entries (KAN-374) |
| Rust: the core | 0 | 1 | a property that is false on purpose |

A case that goes and another that comes are not told apart: the number is held, not the names.

The expected values of `tests/instructions_table.py` were first written from memory. Each was then compared with ARM's manual
by `tests/arm_arm.py`: none of them was wrong, several named the wrong section, and two cases left out for the ARM7 as
unpredictable are defined and run now. 36 rest on GBATEK's word, as the manual says unpredictable: a DS alone can settle them.

## Do the checks notice a fault?

`tests/mutants.py`, cargo-mutants 27.1.0, on 26 December 2026. A mutant of the core that `cargo test` misses is built and
given to the checks that run what it writes. "The same" is a mutant that changes nothing, each with its reason in
`equivalent.json`. The share is of those that are not the same and that compile; a timeout is not counted as a kill.

| Module, the functions chosen | Mutants | Killed | Missed | Timeout | Do not compile | The same | Killed, share |
|---|---:|---:|---:|---:|---:|---:|---:|
| `core/src/ir.rs` | 115 | 105 | 0 | 4 | 3 | 3 | 96% |
| `core/src/rom.rs` | 81 | 74 | 0 | 3 | 2 | 2 | 96% |
| `core/src/memory.rs` | 24 | 21 | 0 | 3 | 0 | 0 | 88% |
| `core/src/recompile.rs` | 83 | 77 | 0 | 0 | 5 | 1 | 100% |
| `core/src/discover.rs` | 330 | 319 | 2 | 1 | 1 | 7 | 99% |
| `nds-build`: `build.rs` | 95 | 91 | 0 | 1 | 0 | 3 | 99% |
| `nds-build`: `nro.rs` | 101 | 98 | 0 | 0 | 1 | 2 | 100% |
| `nds-build`: `toolchain.rs` | 19 | 19 | 0 | 0 | 0 | 0 | 100% |

(`ir.rs` has one more, a changed comment, which must live and does.) The two missed are in one line of `half_table`, the length of
a table marked as data the first time: each function is gone through again with the length its first descent kept, so
nothing was seen to change. It is not proven for every program, so they are not called the same.

The runtime: 15 faults by hand in `arm.h`, `interp.cpp`, `core.cpp`, `system.cpp`, `machine.cpp` and `gpu2d.cpp`, each
noticed; 3 in the checks themselves, each noticed; a changed comment, not noticed, as it should be. Three of the 15 (the
overflows a cascaded timer counts, the limit of a blended colour, the rounding of a darkened one) were noticed by nothing at
first: they have cases of their own since. One fault put alike into the runtime and into `armemu`, its model, is noticed by the
table of `tests/instructions_table.py` alone, whose expectations are written by hand.

`memory.rs`, `discover.rs` and `build.rs` were tried again after the review, on their mended code and on more of their functions
(`boundary`, `look_after_bl`, `forget`; `state`, `finished`, `written`). 29 mutants of `discover.rs` lived at first, 27 of them in the
functions added: these have tables of cases of their own since. (The last of them was put in by hand to see its test fail.)

The rest of these files, and the files not named, have not been tried. Nothing of this says anything of the GPU's code or
of the Switch.
