# Compatibility

What each game was seen to do on a Switch, with the build it was played with. Made by `tools/compat.py` from [compat/games.json](compat/games.json): edit that, not this page. [Українською](COMPATIBILITY.uk.md).

Only the games listed here were tested; nothing is said of the rest of the DS library. A new build makes a game *untested* until it is played again.

🟢 Playable: 4 · 🟡 Minor issues: 5 · 🟠 In-game: 2 · ⚪ Untested: 24

| Game | Code | Status | FPS | Graphics | Audio | Saves | Resolution | Build | Tested |
|---|---|---|---|---|---|---|---|---|---|
| Chrono Trigger | YQUE USA | 🟢 Playable | — | ✅ | — | — | max, docked | `v0.5.0` | 2026-12-23 |
| Dragon Quest IX: Sentinels of the Starry Skies | YDQE USA | 🟢 Playable | — | ✅ | — | — | max, docked | `v0.5.0` | 2026-12-23 |
| Final Fantasy III | AFFE USA | 🟢 Playable | — | ✅ | — | — | max, docked | `v0.5.0` | 2026-12-23 |
| Front Mission | AFOE USA | 🟢 Playable | — | ✅ | — | — | max, docked | `v0.5.0` | 2026-12-23 |
| Animal Crossing: Wild World | ADME USA rev 1 | 🟡 Minor issues | — | — | — | — | max, docked (6x → 4x) | `v0.5.0` | 2026-12-23 |
| GoldenEye 007 | BJCE USA | 🟡 Minor issues | — | — | — | — | max, docked (6x → 4x) | `v0.5.0` | 2026-12-23 |
| Kingdom Hearts Re:coded | BK9E USA | 🟡 Minor issues | — | — | — | — | max, docked (6x) | `v0.5.0` | 2026-12-23 |
| Metal Slug 7 | YM7E USA | 🟡 Minor issues | — | ✅ | — | — | max, docked (6x) | `v0.5.0` | 2026-12-23 |
| New Super Mario Bros. | A2DE USA | 🟡 Minor issues | — | — | — | — | max, docked (6x) | `v0.5.0` | 2026-12-23 |
| Castlevania: Dawn of Sorrow | ACVE USA | 🟠 In-game | — | — | — | — | max, docked (6x) | `v0.5.0` | 2026-12-23 |
| Mario Kart DS | AMCE USA | 🟠 In-game | — | — | — | — | max, docked (5x) | `v0.5.0` | 2026-12-23 |
| Brain Age: Train Your Brain in Minutes a Day! | ANDE USA | ⚪ Untested | — | — | — | — | — | — | — |
| Final Fantasy IV | YF4E USA | ⚪ Untested | — | — | — | — | — | — | — |
| Fire Emblem: Shadow Dragon | YFEE USA | ⚪ Untested | — | — | — | — | — | — | — |
| GTA: Chinatown Wars | YGXE USA | ⚪ Untested | — | — | — | — | — | — | — |
| Inazuma Eleven | YEEP EUR | ⚪ Untested | — | — | — | — | — | — | — |
| Kirby Super Star Ultra | YKWE USA | ⚪ Untested | — | — | — | — | — | — | — |
| Mario & Luigi: Bowser's Inside Story | CLJE USA | ⚪ Untested | — | — | — | — | — | — | — |
| Metroid Prime Hunters | AMHE USA rev 1 | ⚪ Untested | — | — | — | — | — | — | — |
| Phoenix Wright: Ace Attorney | AGYE USA | ⚪ Untested | — | — | — | — | — | — | — |
| Pokémon Black Version 2 | IREO USA/EUR | ⚪ Untested | — | — | — | — | — | — | — |
| Pokémon Diamond | ADAE USA rev 5 | ⚪ Untested | — | — | — | — | — | — | — |
| Pokémon HeartGold | IPKE USA | ⚪ Untested | — | — | — | — | — | — | — |
| Pokémon Pearl | APAE USA rev 13 | ⚪ Untested | — | — | — | — | — | — | — |
| Pokémon White Version | IRAO USA/EUR | ⚪ Untested | — | — | — | — | — | — | — |
| Rhythm Heaven | YLZE USA | ⚪ Untested | — | — | — | — | — | — | — |
| Sonic Rush | ASCE USA | ⚪ Untested | — | — | — | — | — | — | — |
| Star Fox Command | ASFE USA | ⚪ Untested | — | — | — | — | — | — | — |
| Super Mario 64 DS | ASME USA | ⚪ Untested | — | — | — | — | — | — | — |
| The Legend of Zelda: Phantom Hourglass | AZEE USA | ⚪ Untested | — | — | — | — | — | — | — |
| The Legend of Zelda: Spirit Tracks | BKIE USA rev 1 | ⚪ Untested | — | — | — | — | — | — | — |
| The World Ends with You | AWLE USA | ⚪ Untested | — | — | — | — | — | — | — |
| WarioWare: Touched! | AZWE USA | ⚪ Untested | — | — | — | — | — | — | — |
| Xenosaga I & II | AXSJ JPN | ⚪ Untested | — | — | — | — | — | — | — |
| Yoshi's Island DS | AYWE USA rev 1 | ⚪ Untested | — | — | — | — | — | — | — |

## Known issues

**Chrono Trigger**
- About 10 minutes played, docked, 60 FPS, no crash.

**Dragon Quest IX: Sentinels of the Starry Skies**
- Docked, 60 FPS, no crash.

**Final Fantasy III**
- 60 FPS in play.

**Front Mission**
- The top screen stays white for a while before its text appears (not yet known whether the DS shows the same).

**Animal Crossing: Wild World**
- About 60 FPS shown, yet the game feels slow: frame pacing and the 2D threads' waits to check.
- Seen with an earlier build: Slower, uneven frame pacing (Dec 2026).

**GoldenEye 007**
- At stock clocks 43-58 FPS; with the CPU overclocked, 60.
- Seen with an earlier build: 40-45 FPS at 4x, CPU load 110-140 % (21 Dec 2026).

**Kingdom Hearts Re:coded**
- FPS drops in some cutscenes (interpreted code, up to 78 ms a frame); fine in play.

**Metal Slug 7**
- FPS drops in the menus (screen captures take most of the frame); fine in play.
- Seen with an earlier build: FPS drops (Dec 2026).

**New Super Mario Bros.**
- FPS drops on the world map (waiting for the GPU); fine in levels.

**Castlevania: Dawn of Sorrow**
- Crashes after the prologue: no memory for a coroutine's stack.

**Mario Kart DS**
- Crashes going on to the next track of a Grand Prix (the log ends as the ARM7 runs 0600C180, in VRAM, interpreted).
- Seen with an earlier build: At 4x: drops to about 30 at a race's start; transparent karts (fixed since), then artifacts and an FPS drop in the course flyover with dual-screen capture (fix not yet seen on the console) (Dec 2026).

**Final Fantasy IV**
- Seen with an earlier build: 60 FPS at 4x (21 Dec 2026).

**Metroid Prime Hunters**
- Seen with an earlier build: FPS drops (Dec 2026).

**Pokémon HeartGold**
- Seen with an earlier build: FPS drops (Dec 2026).

**Sonic Rush**
- Seen with an earlier build: 60 FPS at 4x (21 Dec 2026).

**Super Mario 64 DS**
- Seen with an earlier build: 60 FPS at stock clocks, occasional drops in the intro (21 Dec 2026).

**The Legend of Zelda: Phantom Hourglass**
- Seen with an earlier build: 60 FPS in play; intros and above all the main menu drop to 30 (21 Dec 2026).

**The Legend of Zelda: Spirit Tracks**
- Seen with an earlier build: Slow intro (Dec 2026).

**The World Ends with You**
- Seen with an earlier build: Crashed (Dec 2026).


## Statuses

- 🟢 **Perfect**: played through, no known problem
- 🟢 **Playable**: played, nothing that stops it
- 🟡 **Minor issues**: small faults in the picture or sound
- 🟠 **In-game**: it plays, with serious problems
- 🔴 **Boots**: only its start or menu works
- ⚫ **Broken**: it does not start
- ⚪ **Untested**: not played with this build

Graphics, audio, saves: ✅ fine, ⚠️ small faults, ❌ broken, — not seen. Resolution: the one it was played at (OC: CPU overclocked); in brackets, the scale the log shows (lowered by the runtime when the GPU is late).
