# NDS-NX · GNU/Linux client and Lua after v1.0

## Technical plan behind the Jira issues

**Status.** The latest release is v1.1.1 (`896f442`), after v1.1.0 (`cb7ccad`); their number is not that of the Lua plan's "v1.1" below. Before them came v1.0.4, v1.0.3 (`e1e50c7`), v1.0.2 (`306aa3b`) and v1.0.1 (`f6d2a84`). None of v1.0.4, v1.0.3 and v1.0.2 has been checked on the Switch. 17 games have been played on the Switch with the code of v1.0.1. The other games are pending. The analysis of the example in 8.1 is finished. The Lua implementation has not been started. Stages 8 and 9 are not part of the v1.0 completion percentage. Versions v1.1 and v1.2 are tentative.

**Retesting games.** The owner played 17 games on the Switch on 23 December 2026, in builds of `a6f9d53`, whose code is that of v1.0.1. The [compatibility page](COMPATIBILITY.md) has the results. For the games not played yet, use automated tests and input recordings. If needed, reproduce only a specific regression. Keep the earlier reports with the numbers of their builds.

When a game is played, record baseline results without scripts. For each game, note the build, the ROM revision, the console mode, the clocks, the resolution, the scene and the result. Check separately the transition to the next track in Mario Kart, the completion of the prologue in Castlevania and the smoothness of Animal Crossing at a reading of 60 FPS. For Lua acceptance in v1.1, limit the manual run to control scenarios and related regressions.

## v1.0.1 · Released on 23 December 2026

| ID | Priority | Task | Acceptance criterion | Status |
|---|---|---|---|---|
| R1 | P1 | Protect finished files during cache cleanup | Overlapping paths and mixed folders do not lead to data loss. | Fixed, checked on the PC |
| R4 | P1 | Ōkamiden, crash while the sun is drawn in the intro | Reproduce, find the cause, check the transition to the next scene on the Switch. | Fixed, the scene passes on the PC and on the Switch |
| R2 | P2 | Consistent rotation of the log, the input and the starting save | After an early exit, files of different sessions are not mixed. | Fixed, tested on the PC. On the Switch the logs rotate and carry session IDs. The input and save files were not examined |
| R3 | P2 | Accuracy of the verdict that a crash was repeated | Two different crashes of the same kind on neighbouring frames are not taken for a confirmed repeat. | Fixed, checked on the PC |

The [release review](REVIEW.md) gives the evidence for R1–R3. R4 came from the community. According to the report, a clean ROM without an AP patch was used. The reporter's game is USA, code BOOE, revision 0, and the build is v0.6.0 (`69d6e68`). The crash was reproduced on the PC with v1.0.0 and a local copy of the same revision. All four fixes are in v1.0.1 with tests of the shared mechanisms. The owner has confirmed the scene of R4 on the Switch. What remains is to examine R2's input and save files from the console.

## v1.0.2 · Released on 24 December 2026

The cards come from the console run of v1.0.1. S1, S2 and S4 are in the release. S3, S5 and S6 are not.

| ID | Task | Status |
|---|---|---|
| S1 | Text in Dragon Quest IX's battles | Fixed, checked on the PC. The Switch is pending |
| S2 | Link's shadow in Phantom Hourglass comes and goes | Fixed, checked on the PC. The Switch is pending |
| S3 | Animal Crossing feels like 30 FPS at a reading of 60 | No defect proven. melonDS changes the picture at a similar pace in the scene compared. Not changed |
| S4 | Waits for the GPU inside display captures | "Lower it when slow" now counts them, and the read-back has less work. The gain has to be measured on the Switch |
| S5 | GoldenEye below 60 FPS | Open. The time goes to ARM9 code and to geometry |
| S6 | FPS at 6x in New Super Mario Bros., Super Mario 64 DS, GTA and Zelda | Open. It can only be measured on the Switch |

The [review](REVIEW.md) gives the evidence for S1, S2 and S4.

## v1.0.3 · Released on 26 December 2026

Stability and recompiler accuracy. The evidence is in the [review](REVIEW.md).

| Issue | Task | Status |
|---|---|---|
| KAN-307 | Automatic tests, on the PC and on GitHub, and the defects they found | In the release |
| KAN-5, KAN-6, KAN-7 | The functions found against two decompilation projects, and what that showed, fixed | In the release, checked on the PC |
| KAN-9 | What the core and the runtime take for the SDK's; a game's own thread switching goes on | In the release, checked with synthetic ROMs |
| KAN-373 | A plain ARM branch between overlays | In the release, checked on the PC |
| KAN-8 | New Super Mario Bros.: the world map against a level at 1x and 6x | Open. The logs of a series of runs are kept by the game now. The runs are the owner's |

## v1.0.4 · Released on 27 December 2026

One fix: games built with the compiler that the Windows program downloads crashed as they started. The evidence is in the [review](REVIEW.md). The Switch is pending.

## v1.1.0 · Released on 31 December 2026

Performance and stability. The evidence is in the [review](REVIEW.md), the limits of the testing in the [changelog](CHANGELOG.md).

| Issue | Task | Status |
|---|---|---|
| KAN-397, KAN-491, KAN-499 | About 60 FPS on the Switch, handheld, 5x, stock clocks | Seen in automatic runs of 38 games |
| KAN-532, KAN-533 | Faults on any thread, little memory, stacks that grow | Seen on the Switch in 11 games and ten faults put in. Ninja Gaiden's reported crash is not confirmed as mended |
| Production build | The installer, the players' program and the game it makes | Checked on the PC, the installer by its twin with another application id. That game ran and ended normally on the Switch |

## v1.1.1 · Released on 1 January 2027

Compatibility and accuracy.

Faults that the 48 games of 31 December 2026 and the nine of 1 January 2027 showed. All are mended, by the DS's mechanism and none by the game ([review](REVIEW.md)).

| Issue | Task | Status |
|---|---|---|
| KAN-537 | The 3D's command queue has a limit, as on the DS | Seen on the Switch |
| KAN-538 | A save chip of 512 bytes is known by the first read | Seen on the Switch in all seven games, a save loaded in one |
| KAN-539 | A return put together by an interrupt handler | Seen on the Switch |
| KAN-540, KAN-541 | A game's own coroutines | Seen on the Switch, three minutes each |
| KAN-542 | Polygons on the far plane | Seen on the Switch |
| KAN-543 | Both screens shown from captures | Measured on the Switch |
| KAN-544 | The save chip's busy bit is only read | Seen on the Switch |
| KAN-545 | Jumps through a register and a table of addresses are translated | Seen on the Switch |

## GNU/Linux · Graphical client and installation

**Planned after v1.0.** The date and the release number are open. The proposal for the first build is x86_64, a portable archive and installation for the current user. The work is independent of Lua. It is ready when, on a clean system, a user opens the client from the graphical menu, chooses their own dump, gets an NRO and copies it to the SD card or sends it over FTP.

### L1 · Audit of the shared client

Keep one Rust/Slint interface in `crates/nds-nx` and the `nds-build` library. The old PySide6 window in `client/` is kept for reference only. Check the actual build on Linux with the commands `cargo build --locked --release -p nds-nx --no-default-features` and `cargo build --locked --release -p nds-nx --features gui`. Keep separate results for the CLI and the GUI. Document the libraries needed to run, the system utilities needed for conversion and the development dependencies separately.

### L2 · The window and process handling

Check Wayland and X11, file selection, drag and drop, scaling, Ukrainian fonts, paths with spaces and Cyrillic letters, and opening the result with `xdg-open`. Allow for a missing `~/Documents` and keep the existing data in `~/.nds-nx`. Check `kill_tree()` in `gui.rs`. After a cancellation, no Ninja, compiler or downloader processes may be left. A repeat build must start without manual cleanup.

For Linux, check that the whole group of child processes is stopped. At present `kill_tree()` only calls `Child::kill()` outside Windows. Implement copying the log to the clipboard and test it in both kinds of graphical session. At present `copy_text()` returns `false` outside Windows.

### L3 · Building an NRO outside the repository

List the resources from the real build process and package them next to the client. The function `root()` in `crates/nds-build/src/build.rs` looks for `ndskit/runtime/arm.h`. Check a start from the menu with an arbitrary working directory and no `NDS_NX_ROOT`. Test the user's own devkitPro and the download through the existing `linux()` function in `toolchain.rs`. Check missing dependencies, an interrupted download, recovery and a repeat offline build once the tools are ready. Compare the results of the GUI and the CLI on the same test image.

After a forced stop, check that exactly this operation's directory is cleaned up. On Linux the temporary folder `devkitpro-part-<pid>-…` is created in the parent directory, while the existing cleanup looks for `part-<pid>-…`. Do not touch neighbouring builds. For a repeatable installation, pin a verified digest of the devkitPro image instead of depending on the moving `latest` tag. Show the compiler version in the diagnostics.

### L4 · Transfer to the Switch

The first scope is a mounted SD card and FTP. Check write permissions, a lack of space, a device being disconnected, cancellation and repeating the transfer. Do not run `powershell.exe` from Linux. Disable Windows USB/MTP in the window, and handle a saved choice of USB and the CLI flag with an explanation of the ways available. Evaluate native MTP separately.

### L5 · Package and installer without administrator rights

Prepare a versioned `.tar.gz` with a SHA-256 checksum, the licences, the resources and instructions. Add an optional installation into the home folder with a `.desktop` shortcut, an icon and a CLI command. Offer updating with rollback, and removal of the installed components only. Keep settings, games, tools and build results. Check running without installation, updating from the previous package and removal.

### L6 · Acceptance and documentation

Check the package on clean Ubuntu and Fedora without the project tree. Record the system versions, the session type, the results of L1–L5 and the limitations. In CI, build the CLI and the GUI and run a short start test and a conversion of a synthetic image, without commercial ROMs. On Windows, check that the shared changes have kept USB and the regular build working. In the README, in Ukrainian and in English, separate installing the client from building from source. A repeat run of the game library is not needed to check the installer.

## Lua and analog control

**Goal.** A player adds a local control script to a compatible NRO without converting the ROM again. The developers maintain one API for all games. The first scenario is smooth movement with the left stick in Super Mario 64 DS, plus a check on a separate ROM hack.

### v1.1 · Stage 8 · Lua and analog control

- ✅ **8.1 Analysis of a community example.** `Super Mario 64 DS.lua` for DraStic has been examined. The script uses buttons, axes and the stylus without access to RAM. The check on the Switch is planned in 8.8.
- ○ **8.2 Unified input handling.** Keep the values of both sticks before they are turned into the D-pad. Separate the Switch's system actions, the physical input and the resulting DS buttons and touch. Use a shared path on the Switch and in the PC tests.
- ○ **8.3 Native analog profile.** Add a universal conversion of the stick into a stylus gesture, with settings for the centre, the radius, the dead zone and the release. Check movement in the game before integrating Lua.
- ○ **8.4 Restricted Lua runtime.** One local text script per game, one call per DS frame, limits on memory and work. On an error the current frame gets the regular controls. Scripts are off by default.
- ○ **8.5 Input API v1.** Reading buttons and sticks, producing DS buttons and one touch. The system menu is always available. Direct access to memory, files and the network is not part of the first version.
- ○ **8.6 DraStic adapter.** Implement the subset of the input API needed to run the supplied file unmodified. Check the timings and the absence of double input on the PC.
- ○ **8.7 Script management on the Switch.** Choosing, enabling, disabling and reloading from the menu, and starting without scripts. Show the API version, whether the ROM matches and the reason for disabling.
- ○ **8.8 Testing and release.** Tests on the PC, in handheld mode and in the dock. Compare the regular controls, the native profile and Lua. Publish UK/EN documentation, examples and a list of the revisions checked.

### v1.2 · Stage 9 · Community scripts

- ○ **9.1 Package format.** Manifest, author, licence, API, version, matching ROM revisions, instructions and reference input recordings.
- ○ **9.2 Compatibility with third-party scripts.** Describe the supported functions of actual scripts. Add adapters only for verified operations. Decide on access to guest memory separately.
- ○ **9.3 Catalogue and import.** A reviewed catalogue on GitHub, local import through the Rust GUI and CLI, a compatibility check before the transfer to the SD card. Updates with explicit confirmation and rollback.
- ○ **9.4 Checking contributions.** Automated tests of the manifest, the limits and the recorded actions. Separate compatibility statuses for the game and the script. Examples of a contribution, a bug report and the withdrawal of a problematic version.

---

## Technical implementation plan

### 8.1 · Analysis of Super Mario 64 DS.lua — finished

The archive `Super Mario 64 DS.zip` contains one file of 1964 bytes. Static analysis confirmed that the script does not read RAM, does not change the game's code and does not need ARM hooks. All the operations it needs can be implemented at the input level. The ROM revision, the control mode in the game and compatibility on the Switch have not been checked yet.

| Action | Behaviour of the original script |
|---|---|
| Enabling | Initially off. After L and R are pressed together, the mode switches once both buttons are released. |
| Buttons | In the active mode it replaces Y with A, even during a manual touch. |
| Dead zone | Movement starts if the magnitude of at least one axis is strictly greater than 0.1. The zone is square. |
| Start of movement | The first 10 consecutive calls with a deflection hold the stylus at the centre (128, 96). From the 11th on, the coordinates depend on the stick. |
| Direction and strength | The vector is multiplied by 35 and its length is limited to 35 pixels. Both offsets are rounded down before the centre is added. |
| Return to the centre | The stylus is held at the centre for 5 more calls, and on the 6th the touch disappears. The start-of-movement counter is reset. |
| Manual touch | While the TOUCH bit is set, the script skips the handling of the axes and leaves the counters unchanged. |

**Edge case.** The `release` counter starts from zero. If the mode is enabled with the stick in neutral, the script produces up to five touches at the centre. Switching with L + R does not by itself reset the counters.

**Route for 8.8.** Record the control mode in the game, the region and the ROM revision. Check slow walking, running, a full circle, diagonals, stopping, entering the menu and returning. For an available hack, note the patch version, the image's fingerprint and the result separately. If there is no hack, leave its status as unchecked.

### 8.2 · Separate the physical input from the Nintendo DS state

The references are to the local code at commit `8ade6bd`. Check them against the current build before implementing.

| Where | Current behaviour | Proposed change |
|---|---|---|
| `platform/switch/display_dk.cpp` · `read_input()` | The left stick's directions are merged with the D-pad. The right stick moves the cursor, ZR imitates a touch. | Read both axes of each stick and a separate state of the physical D-pad. Convert the finger's coordinates into the lower screen's system. |
| `platform/switch/main_switch.cpp` · game loop | Calls `nds_run_frame()`, then the sound, the autosave and `display_frame()`. | Use the last complete input snapshot. Check the first frame and the latency before and after the change. |
| `ndskit/runtime/input.cpp` · `input_vblank()` | Test scenarios set the buttons and the stylus by VBlank. | Separate ready DS input for the existing tests from a recording of physical input for checking profiles. |
| `ndskit/runtime/machine.cpp` · `nds_count_vblank()` | Marks a DS frame and calls the handling of the scenario. | Define a single point at which the result is applied. Do not run Lua again because of drawing or on both CPUs. |
| `crates/nds-build/src/build.rs` and the headless build | Compile the runtime for different platforms. | Include the same Lua version and a shared input module. Keep a test configuration without Lua. |

Proposed data flow

~~~text
Joy-Con / Pro Controller / touch screen / recording from the PC
    → Switch system actions and pause
    → snapshot of the physical input
    → regular DS layout
    → one selected mode (standard, native profile or Lua)
    → check of the result and priority of a real touch
    → input_host (applies the DS input and records changes in input.txt)
~~~

Keep the moment at which input passes from `read_input()` to `input_host()`. Compute changes before this call, in the host's loop. Avoid applying them a second time from VBlank. Check the first frame and the latency relative to v1.0.

**Replay.** Keep `nds-input 1` and the recording's six fields unchanged. `input.txt` receives the final DS input, including the result of Lua or the regular input after an error. Replay through `input_replay_frame()` bypasses the profiles and Lua. For tests of the profiles themselves, store a separate set of physical data with the frame number, the axes, the buttons, the touch and the pause events. Compare the final input with the DS recording frame by frame.

**Conflict rules.** Lua does not run while the system menu is open. The combination that opens the menu and the change of layout stay with the host. A real touch on the lower screen has priority over a virtual one. During active analog movement, remove only the directions created by the left stick. The physical D-pad stays available. On a pause, a controller disconnection or a loss of focus, reset synthetic presses.

**Completion condition.** A recording of physical input can be replayed on the PC. With the profiles off, the old tests give the same DS buttons and coordinates. There are no repeated calls in the menu, after a pause or while drawing is skipped.

### 8.3 · Native Stick to Stylus profile

This is the first prototype for checking the hypothesis about SM64DS. It will also be available from Lua, so that script authors can reuse the verified maths.

- Normalise the stick to the range from −1 to 1. Align the direction of the Y axis between the controller and the screen.
- Compute the vector's length, apply a circular dead zone and renormalise the rest of the range. Limit the radius so that a diagonal does not give a higher speed.
- Make the length of the initial hold at the centre and the release delay configurable in DS frames. Zero means immediate action. For a comparison with the example, use 10 and 5 frames.
- Limit the coordinates to X 0–255 and Y 0–191. Provide different thresholds for starting and ending a touch, to protect against jitter.
- Add parameters for the centre, the radius, the dead zone, the sensitivity and the activation button. Make it possible to return quickly to the regular controls in the game's menu.

**Check.** On one route, walk straight at three stick deflections, make a circle through the intermediate angles, change direction sharply and stop. Assess the changes in the speed and direction of the character itself. Record the control mode needed in the game. Repeat on one available ROM hack.

**Decision after the prototype.** If the touch mode gives only discrete movement, say so in the documentation. Lua support for buttons and the stylus will not by itself extend what this scheme can do. Consider direct control through RAM separately in 9.2.

### 8.4 · Lua in the runtime

The proposed option is an embedded Lua 5.4 interpreter without JIT. Pin a verified version of the sources and the licence notices. Do not change the ARM/Thumb generation, the IR or the rules for choosing between AOT and the DS interpreter.

**Life cycle.** Create one Lua environment, and only after it is explicitly enabled. Read the script once and accept only text source. Limit the size before loading. Check the API version and that the handler function exists. During the game, do not read the file from the SD card on every frame. Reload only through the menu, with a new environment and the old input reset.

**Execution limits.** Expose only the maths, string and table functions that are needed. Do not provide the file system, the network, the OS, debug, package, dynamic loading, bytecode, system pointers or arbitrary libraries. Apply memory accounting, an instruction counter and limits for expensive host calls. The limits also apply during initialisation. Do not let the script reset or bypass the counter.

**Starting limits for the prototype.** Up to 64 KiB of source text, up to 1 MiB of Lua memory, up to 50,000 instructions for handling a frame. Refine them after measurements. Separately limit the complexity of the exposed library operations and the volume and frequency of messages. These limits do not guarantee the safety of arbitrary third-party code.

**Recovery.** Compute changes in a temporary object. Publish them only after successful completion and a check. On an error, a lack of memory, an exceeded budget or invalid coordinates, discard the whole result, disable the script and apply the regular controls in the same frame. Write the identifier, the version, the frame and a short reason to the log. Do not restart a faulty script in a loop.

### 8.5 · Minimal API v1

The proposed contract is given below. The fields and the example describe a future implementation.

| Element | Meaning |
|---|---|
| `on_input(frame)` | One call per logical frame of the game. The function returns changes, or nil for the regular layout. |
| `frame.index` | The sequence number of the DS frame, for reproducible scenarios. |
| `frame.left`, `frame.right` | Normalised x and y fields of both sticks. |
| `frame.buttons`, `frame.touch` | The physical buttons without the system combinations, the state of the touch and its DS coordinates. |
| `frame.ds` | The initial state of the buttons and the stylus after the regular conversion. |
| `input.stick_to_stylus(stick, options)` | The native helper returns the coordinates and the pressed state. |
| `buttons`, `touch`, `consume_left_stick` | In the response, only the named fields change. Unknown buttons or invalid values are rejected. |

~~~lua
-- API demonstration. The coordinates are not calibrated for a specific game.
function on_input(frame)
    if frame.touch.down then return nil end
    local pen = input.stick_to_stylus(frame.left, {
        cx = 128, cy = 96, radius = 60, deadzone = 0.15
    })
    if not pen.down then return nil end
    return { consume_left_stick = true, touch = pen }
end
~~~

Start every frame from a fresh regular state. Returning nil after a stick deflection must release the virtual stylus if there are no other sources of touch. The script gets no references to mutable host structures.

**Helper state.** The host keeps the start and release counters separately for the active profile and stick. Update them no more than once per frame. Reset them on a manual touch, a pause, a disconnection, a change of profile, an error or a reload. These rules concern the native helper. A DraStic script manages its own counters itself.

### 8.6 · DraStic adapter for input

**Goal for v1.1.** Run the original file without editing. Limit support to the operations listed. Consider extending the API in 9.2 on real examples.

| Script API | Adapter contract |
|---|---|
| `on_load(game)`, `on_unload()` | Call on loading and on finishing. In the example both functions are empty. |
| `on_frame_update()` | One call per DS frame in place of `on_input(frame)`, even when showing the frame is skipped. |
| `drastic.get_buttons()` | A mask with ones for pressed buttons. Take the manual touch and the cursor with ZR into account. |
| `drastic.C` | Provide `BUTTON_L`, `BUTTON_R`, `BUTTON_Y`, `BUTTON_A`, `BUTTON_TOUCH`. Leave the conversion to the DS's active-low level to the host. |
| `drastic.set_buttons(mask)` | Write the mask into the temporary state. The TOUCH bit determines whether the stylus is pressed. |
| `drastic.set_touch(x, y)` | Keep the coordinates until the call ends. Apply them together with the final mask. |
| `android.get_axis_lx()`, `android.get_axis_ly()` | Return the normalised axes of the Switch's left stick. Check the sign of Y by moving up and down. |
| `math.atan2(a, b)` | Provide a compatible call through the two-argument `math.atan(a, b)`, keeping the order of the arguments. |

**Double movement.** Provide an option in the adapter's profile for handling the left stick separately. For this example, pass the physical D-pad to `get_buttons()` without the stick's directions. If the script did not call `set_buttons()`, leave the regular input together with the stick. If it did, use the returned mask. This way the normal controls come back after disabling with L + R. Do not read the internal variable `enable` and do not check the game's name in the core.

**Reference recording on the PC.** On the activation frame, deflect the stick to the right. Feed 11 frames with the axes (1, 0), then 6 neutral ones. Expect the centre on frames 1–10, (163, 96) on the 11th, the centre on the 12th–16th and a release on the 17th. Check separately activation at rest, the pair of axes (0.09, 0.09), the threshold 0.1, diagonals, Y → A, a manual touch and switching again. The native profile with its circular dead zone may differ from the script near the centre.

**Completion condition.** The unmodified file passes the reference recordings on the PC in the same restricted environment as API v1. An unsupported function gives a clear error and returns the regular input. Before publishing someone else's file, check its distribution terms.

### 8.7 · Menu and file placement

For v1.1, allow choosing a local `.lua` file without a manifest in the `scripts/` directory. In the menu, the user sets by hand the API, NDS-NX v1 or DraStic Input, and the option for handling the stick separately. Save the choice in the game's settings. When there is no metadata, show "unknown". For v1.2 packages, provide the following structure.

~~~text
sdmc:/switch/nds-nx/<code>/scripts/<identifier>/
    manifest.json
    main.lua
    README.md
~~~

In the menu Controls → Scripts, show the regular controls, the native profile and the list of local scripts. Before enabling, show the author, the version, the required API and whether this ROM revision is supported. Add Disable, Reload and a start without scripts through a reserved button, before Lua is initialised.

Bind the choice to the ROM's fingerprint, since the original and a hack may have the same code. After the contents of a package are replaced, require it to be enabled again. An unknown ROM does not inherit an active script from another image.

**Moving from older versions.** An NRO built before Lua support needs a one-time rebuild with the new runtime. After that, replacing a compatible script on the SD card does not require another conversion. Do not change the format of game saves.

### 8.8 · Acceptance tests for v1.1

| Scenario | Expected result |
|---|---|
| The original Super Mario 64 DS.lua | Loads unmodified. The recordings of 8.6 and the route of 8.1 are passed. Directions, the change of speed and the return of the regular controls are checked. |
| Scripts are off | Lua is not initialised. The regular controls and the reference tests match the v1.0 baseline. |
| A short input recording is repeated twice | The sequence of buttons, coordinates and releases is identical frame by frame. |
| Diagonal, centre, drift, controller cut off | There is no stuck touch, double D-pad or jump on release. |
| Finger, ZR cursor, stick and system menu | A real touch has priority. Opening the menu always works. |
| Syntax error, endless loop, excess memory use, forbidden operation | The script does not start or is disabled. The game goes on with the regular input. |
| The script was changed or belongs to another revision | There is no automatic activation. The user sees the reason. |
| 100 reloads and 30 minutes of play | There is no steady memory growth, no double calls and no change to saves caused by the loader. |
| Switch docked and handheld | The sticks, the change of screen layout, pause, waking from sleep and working without the touch screen are checked. |

For performance, compare the same scenes in three modes: regular, native and Lua. Do at least three paired repeats at stock clocks. Record the P95/P99 frame time, the separate Lua time including garbage collection, the peak memory and the frames not shown. The initial target for the control example is up to 0.25 ms at P99 for Lua input handling. Measure the effect on the NRO's size separately. With the feature off, check that there is no regression beyond the spread of the repeats.

**Release condition.** There is UK/EN documentation, examples of remapping the buttons and the stick, safe disabling and a report on real tests. Publish a claim of analog movement for a specific version of SM64DS or a hack only after the route from 8.1 has been passed.

## Stage 9 · Implementing community support

### 9.1 · Versioned package

~~~json
{
  "id": "community.stick-touch",
  "name": "Stick to Stylus",
  "version": "1.0.0",
  "api": 1,
  "author": "Example",
  "license": "MIT",
  "entry": "main.lua",
  "permissions": ["input"],
  "targets": [{"scope": "generic"}]
}
~~~

This is an example of a universal package. For targeted profiles, give the code, the region, the revision and the ROM's fingerprint separately. The manifest must also describe control conflicts and the minimum runtime version. Reject an unknown required permission, an incompatible API version or a duplicate identifier unless the user explicitly chooses.

### 9.2 · Compatibility with existing scripts

For each example received, record the source emulator, the API functions, the moment of the call and the dependence on memory. Publish one of these results: works unmodified, needs an adapter, has a separate port, not supported. Review the distribution terms before adding someone else's script to the catalogue.

If the game's memory is needed, prepare a separate decision after assessing the risk. First investigate limited reading of permitted regions of guest RAM for an exact ROM fingerprint. Writing needs a separate permission from the user, checked bounds, the regular AOT invalidation mechanism and save integrity tests. Without these conditions, leave the feature out of the release. Free access to the Switch's memory, MMIO and save files is not planned.

### 9.3 · Catalogue and installation

Start with local import of a script's folder through a shared Rust library for the GUI and the CLI. Then add a GitHub catalogue with reviewed versions and a description of compatibility. Check the package's contents, paths, sizes and checksums before copying. Do not accept links that lead outside the directory. Show the permissions before activation.

Install a new version separately from the working one. Switch the choice after a full check, and keep the previous version for rollback. An interrupted USB or FTP transfer must not destroy the working package. No automatic downloads or code execution during the game.

### 9.4 · Publication and maintenance

- Add a separate registry of scripts. In the games database, keep the status of a clean run. For a test with a script, record its ID, version, API, ROM fingerprint, NRO build ID, mode and the scene checked.
- Check the manifest, negative scenarios and the replay of an input recording in CI. For a new adapter, require a test that its behaviour matches and a check on the Switch.
- Provide a mark for a withdrawn version, an explanation and a way to disable the package offline. A package cannot activate itself after a rollback.
- Publish instructions for authors, an example of a request to add a script, the review procedure and a report form without ROMs, private data or game saves.

**Release condition for v1.2.** A new author can add a package by following the documentation, and a user can check compatibility, install, disable, update and roll it back without losing saves. No script is needed for a standard start of NDS-NX.

## First three tasks for Lua

1. Separate the axes from the D-pad and fix the regular input in tests. Prepare the reference recordings from 8.6.
2. Check the native stylus gesture on the reference route. Use the result to refine the scope of the API and describe the limitations honestly.
3. Connect Lua 5.4 and the DraStic adapter on the PC, replay the same recording and check the failure cases. After that, move to the Switch and into the menu.
