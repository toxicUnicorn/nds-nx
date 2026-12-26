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
