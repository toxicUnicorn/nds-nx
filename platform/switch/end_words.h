// nds-nx — what the player is told when a game ends by a fault: what happened, whether the save is safe, what to do, and
// below, for a report, the kind of the end and the build. The log's last line has the same kind (tools/switch_logs.py).
// The save's line is of the write itself, not of a hope. No memory is asked for: there may be none left. Nothing of the
// console in here: tests/endings.py reads it on the PC.
#pragma once
#include <cstdio>
#include <cstring>

inline const char* end_what(const char* kind) {
    static const char* const of[][2] = {
        {"GUEST_FATAL", "The game did something this program cannot do yet, and was stopped."},
        {"GPU_FAULT", "The console stopped the graphics because of an error in this program."},
        {"HOST_EXCEPTION", "This program itself failed. It is not the game's fault, nor yours."},
        {"OUT_OF_MEMORY", "There was not enough memory to go on.\nOpen the homebrew menu by holding R while a game starts, not from the album."},
        {"STACK_OVERFLOW", "The game's code called itself too deep, and was stopped."}};
    for (const auto& k : of) if (!std::strcmp(k[0], kind)) return k[1];
    return "The game was stopped by an error.";
}

enum EndSave { SAVE_LOST, SAVE_WRITTEN, SAVE_NONE };    // NONE: the game had not begun, nothing is said of a save

// The words as one argument of a program, and back: what an argument cannot hold (a space, a line's end, a quote) as other
// letters. Whether they fit in `room`.
inline bool words_packed(char* to, size_t room, const char* words) {
    size_t n = 0;
    for (; words[n] && n + 1 < room; ++n) to[n] = words[n] == ' ' ? 1 : words[n] == '\n' ? 2 : words[n] == '"' ? 3 : words[n];
    to[n] = 0;
    return !words[n];
}
inline void words_unpacked(char* words) {
    for (; *words; ++words) *words = *words == 1 ? ' ' : *words == 2 ? '\n' : *words == 3 ? '"' : *words;
}

// folder: the game's own on the SD card. build: nds_build_info (it begins with the ID), or nullptr. At most 78 letters in a
// line.
inline const char* end_words(char* to, size_t room, const char* kind, EndSave save, const char* folder, const char* build) {
    char id[16] = "?";
    if (build) std::sscanf(build, "%12[0-9a-f]", id);
    std::snprintf(to, room, "The game has stopped\n\n%s\n\n%s"
                  "You can start the game again. If it stops at the same place, please report it\n"
                  "with log.txt and, where they are there, input.txt and session.sav. (After the\n"
                  "next start their names end in .prev.) They are on the SD card, in\n%s\n\n%s, build %s\n",
                  end_what(kind), save == SAVE_WRITTEN ? "Your save is safe: all that the game had saved is on the SD card.\n\n" :
                  save == SAVE_LOST ? "YOUR LAST SAVE COULD NOT BE WRITTEN to the SD card. It may be full.\n\n" : "", folder, kind, id);
    return to;
}
