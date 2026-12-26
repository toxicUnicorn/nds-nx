// tests/sessions.py's: a session of the Switch host as its files see it (platform/switch/main_switch.cpp's order), on
// the runtime's own input.cpp.   sessions DIR ID left|failed|played [SAVE [THERE]]
// (the player's save is copied to session.sav, unless THERE is given: what lies there instead, "none" for nothing)
#include "nds.h"
#include "rt.h"
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>

static void say(const char* fmt, va_list ap) {
    std::fprintf(stderr, "[    0:000 -] ");
    std::vfprintf(stderr, fmt, ap);
    std::fprintf(stderr, "\n");
}
void nds_note(const char* fmt, ...) { va_list ap; va_start(ap, fmt); say(fmt, ap); va_end(ap); }
void nds_fatal(const char* fmt, ...) { va_list ap; va_start(ap, fmt); say(fmt, ap); va_end(ap); std::exit(1); }
void mmio_set_keys(uint16_t keys, uint16_t) { std::printf("%03X\n", keys); }
void spi_set_pen(bool, int, int) {}

int main(int argc, char** argv) {
    if (argc == 3 && !std::strcmp(argv[1], "replay")) {     // (what the PC reads of it)
        if (!input_replay(argv[2])) return 1;
        input_vblank(7);
        input_replay_frame();
        return 0;
    }
    if (argc < 4) return 2;
    const std::string dir = argv[1], how = argv[3];
    const bool kept = session_begin(dir, std::strtoull(argv[2], nullptr, 16));
    if (!std::freopen((dir + "/log.txt").c_str(), "w", stderr)) return 2;
    nds_note("session id: %016llx", std::strtoull(argv[2], nullptr, 16));
    if (!kept) nds_note("logs: lost");
    if (how == "left") { nds_note("recording: none (left from the start screen)"); return 0; }
    if (how == "failed") { nds_note("recording: none (the game did not start)"); return 0; }
    auto put = [&](const char* name, const char* text) {
        FILE* f = std::fopen((dir + name).c_str(), "wb");
        if (!f) std::exit(2);
        std::fputs(text, f);
        std::fclose(f);
    };
    const bool save = argc > 4 && *argv[4];
    if (save) put("/save.sav", argv[4]);
    if (save && argc == 5) put("/session.sav", argv[4]);
    if (argc > 5 && std::strcmp(argv[5], "none")) put("/session.sav", argv[5]);
    input_record(dir, save ? dir + "/save.sav" : "");
    input_vblank(5);
    input_host(0x3FE, 0x7F, false, 0, 0);
    input_record_flush();
}
