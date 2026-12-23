# NDS-NX · Decisions

| ID | Decision | Reason |
|---|---|---|
| D01 | The owner follows the status on Claude's kanban board. Codex delegates and checks, Claude makes the changes to the board. The board's address is kept only locally. | One visible plan, with no messages copied by hand. |
| D02 | For compatibility we fix shared mechanisms and add a minimal regression test. | Checking thousands of ROMs by hand is unrealistic. |
| D03 | The main way of running DS code is AOT with a profile and a fallback interpreter. JIT is postponed. | To be revisited on measurements of real load on the Switch. |
| D04 | A full repeat manual run on v1.0. After that we reproduce specific scenes and regressions. | The cost of manual checking. A build's tag does not by itself confirm that games can be played through. |
| D05 | Lua after 1.0. First the input and a subset of DraStic without access to RAM. | The first script supplied needs only buttons, axes and the stylus. |
| D06 | Codex delegates, proposes, objects and reviews. Claude Code does all the writing: code, documentation, tests, reproduction, commits and pushes. A commit comes after a review of the staged changes. | The owner's instruction. One performer changes files, and the review stays independent. |
| D07 | The six coordination documents are kept in English. The board and conversation with the owner stay in Ukrainian. | The owner's instruction. |
