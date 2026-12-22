# v0.5.0: Architecture Baseline

Where the project stood before stage 6's optimisations: what later builds are measured against. Tag `v0.5.0`,
source commit `cb012c7` (all of stage 4 and the review of 869d7cc). Українською: нижче.

| File | What it holds |
|---|---|
| [roms.txt](roms.txt) | `tests/roms.py`: the 21 synthetic cartridges, each run recompiled, interpreted and checked: 21 pass |
| [checksums.txt](checksums.txt) | 2D checksums of the six games that stand for the rest, after 1200 frames of the same input (`quick.sh`) |
| [vsmelon-AMCE.txt](vsmelon-AMCE.txt), [-AZEE](vsmelon-AZEE.txt), [-YM7E](vsmelon-YM7E.txt) | `tools/vsmelon.py --3d` against melonDS: each screen and the 3D alone, every 100 frames |
| [rust-tests.txt](rust-tests.txt) | `cargo test` of nds-core (29) and nds-build (6) |
| [toolchain.txt](toolchain.txt) | the compilers, libraries and the melonDS revision these were made with |

Still to add: FPS of the 35 games on the Switch (average and 1 % low), once they are played with this build; they go to
[compat/games.json](../../compat/games.json) and so to [COMPATIBILITY.md](../../COMPATIBILITY.md).

Reading the melonDS comparison: the pictures are matched by the game's own VBlank count, so a difference where a game
waits on loading (melonDS's card is slower: Zelda frames 200-400) or on its own clock (fades, a turning kart: Mario
Kart 1100-1200, Metal Slug's animations) is timing, not a fault. A regression shows as a new difference, or a larger
one, at the same frame.

## Українською

Стан проєкту перед оптимізаціями етапу 6: з ним порівнюються наступні збірки. Тег `v0.5.0`, коміт `cb012c7`.

- `roms.txt`: 21 синтетичний ROM, кожен у трьох режимах: усі 21 проходять.
- `checksums.txt`: контрольні суми 2D шести ігор після 1200 кадрів однакового вводу.
- `vsmelon-*.txt`: порівняння з melonDS, обидва екрани й окремо 3D, кожні 100 кадрів.
- `rust-tests.txt`, `toolchain.txt`: тести Rust і версії компіляторів, бібліотек та melonDS.

Ще бракує: FPS 35 ігор на Switch (середній і 1 % low) після перевірки на консолі. Вони йдуть у
`compat/games.json`, а звідти на сторінку сумісності.

Розбіжність із melonDS там, де гра чекає завантаження (картридж melonDS повільніший) або живе за власним годинником
(фейди, анімації), означає таймінг, а не помилку. Регресію видно як нову або більшу розбіжність на тому самому кадрі.
