// nds-nx — the game on the Switch: ndskit's machine with the
// console's screen, sound and controls (display_dk.cpp, audio_switch.cpp).
//
// The cartridge is your own dump, built into the .nro's RomFS (romfs:/game.nds)
// as 3ds-nx does: one file on the SD card. A .nro built without it looks for
// the dump next to itself (sdmc:/switch/<game>.nro → <game>.nds).
//
// Everything the game writes is in one folder per game, named by the
// cartridge's game code as 3ds-nx names its by title ID, beside the games:
//   sdmc:/switch/nds-nx/<code>/save.sav       the cartridge's save (save2.sav ... save9.sav: the other slots)
//   sdmc:/switch/nds-nx/<code>/settings.ini   the menu's settings (+ and - together)
//   sdmc:/switch/nds-nx/<code>/log.txt        the run's notes (log.txt.prev: the run before;
//                                             logs/: the 50 before that)
//   sdmc:/switch/nds-nx/<code>/input.txt      what was pressed, and session.sav the save as the run began: the run
//                                             played again on the PC (tools/repro.py); .prev: the run before
// What an earlier version kept in sdmc:/nds-nx/saves/<code>/ is copied over at the first start (and left there).
#include "display.h"
#include "log_writer.h"
#include "end_words.h"
#include "menu.h"
#include "nds.h"
#ifdef NDS_REPLAY
#include "replay.h"
#include "rt.h"
Replay g_replay;                                   // (display_dk.cpp: whose buttons the game gets)
// Started by the program that talks to the PC, with "--replay CODE": that game's recorded run or nothing, and back to that
// program at the end, whatever it was. It starts only builds that have these words in them, for they keep to that.
static const char kReplayBuild[] = "nds-nx replay build, contract 1";
static const char kProbe[] = "sdmc:/switch/nds-nx-usb-probe.nro";
#endif
#ifdef NDS_SAMPLE
#include "sample.h"
static Sampler g_sampler;
#endif
static bool g_log_lost;                             // the log's thread could not write all it had
static bool g_unattended;                           // ... and then nobody is there to press a button
#include <switch.h>
#include <algorithm>
#include <atomic>
#include <cerrno>
#include <cstdio>
#include <cstring>
#include <string>
#include <utility>
#include <sys/stat.h>

void display_close();                              // display_dk.cpp
void display_thread_gone();
bool display_start_screen();
void display_session_report();                     // the run's frame times, before the log's exit line
void display_game_time(uint64_t ticks);

// (libnx's text console: drawn by the CPU, with nothing of deko3d, so it is there after a fault of the GPU too, once
// display_close has given the window back)
static void fail(const char* what) {
    consoleInit(nullptr);
    std::printf("nds-nx\n\n%s\n\nPress + to leave.\n", what);
    const u64 since = armGetSystemTick();
    consoleUpdate(nullptr);
    PadState pad;
    padConfigureInput(1, HidNpadStyleSet_NpadStandard);
    padInitializeDefault(&pad);
    while (appletMainLoop()) {
        padUpdate(&pad);
        if (padGetButtonsDown(&pad) & HidNpadButton_Plus) break;
        if (g_unattended && armTicksToNs(armGetSystemTick() - since) > 10'000'000'000ull) break;
        consoleUpdate(nullptr);
    }
    consoleExit(nullptr);
}

// Once the display was open its screen cannot be had again: libnx's console gets two pictures through, then the console's
// compositor has let go of the window (2349-0008, a new one of vi's too), and libnx ends the program for it, which takes the
// homebrew menu down. So the words are given to this same program started anew, right after this one has left. No memory is
// asked for: there may be none left.
static char g_self[512];
// ... and nothing is, where a thread still runs in this program or the GPU is not given back: the next one is started into the same
// process, and falls over them. Then all of the process ends, the homebrew menu with it (called by libnx, the first of its end).
extern "C" void userAppExit(void) { if (g_left_behind) svcExitProcess(); }
static void say_after(const char* what) {
    static char args[2048];
    const int n = std::snprintf(args, sizeof args, "\"%s\" %s ", g_self, g_unattended ? "--say-alone" : "--say");
    if (!g_self[0] || !envHasNextLoad() || n < 0 || n >= (int)sizeof args || !words_packed(args + n, sizeof args - n, what) || R_FAILED(envSetNextLoad(g_self, args)))
        nds_note("the player is not told: no program can be started after this one");
}

// The game ended by a fault: said to the player, who else sees the homebrew menu come back and no word of why. (Its own
// room: a stack may be what ran out, or the memory)
static char g_folder[64], g_words[1024];
static bool g_began;                                // the cartridge is in and its save read
static void tell(const char* kind, bool saved) {
    audio_close();
    say_after(end_words(g_words, sizeof g_words, kind, !g_began ? SAVE_NONE : saved ? SAVE_WRITTEN : SAVE_LOST, g_folder, nds_build_info ? nds_build_info : nullptr));
}

static bool exists(const std::string& p) {
    struct stat st;
    return stat(p.c_str(), &st) == 0;
}

// true when `to` is whole when it returns
static bool copy_file(const std::string& from, const std::string& to) {
    FILE* a = std::fopen(from.c_str(), "rb");
    if (!a) return false;
    bool done = false;
    std::string part = to + ".part";              // a copy cut short is not taken for a whole one
    FILE* b = std::fopen(part.c_str(), "wb");
    if (b) {
        char buf[16384];
        size_t n;
        bool ok = true;
        while (ok && (n = std::fread(buf, 1, sizeof buf, a)) > 0) ok = std::fwrite(buf, 1, n, b) == n;
        if (std::ferror(a)) ok = false;
        if (std::fclose(b)) ok = false;
        if (!ok || std::rename(part.c_str(), to.c_str())) std::remove(part.c_str());     // again the next time
        else done = true;
    }
    std::fclose(a);
    return done;
}

// A crash of the program itself (not the game's: those are nds_fatal's) still leaves a report in
// log.txt: where it was, as an offset into this .nro (addr2line -e <the .elf> -f -C <offset> names it),
// the words on the stack that point into the code (the calls it was in, most of them), then the two
// CPUs as nds_fatal gives them; the save is kept, the GPU given back.
extern "C" {
// (hidden: found from where the code is; by the table of addresses __start__, which lies in no section, comes out 0)
extern __attribute__((visibility("hidden"))) char __start__, __rodata_start;
alignas(16) u8 __nx_exception_stack[0x10000];
u64 __nx_exception_stack_size = sizeof(__nx_exception_stack);

void __libnx_exception_handler(ThreadExceptionDump* ctx) {
    nds_log_end();                                  // (what was given to the log before this is in it before this)
    // (one of the program's other threads: the game's ends the run, and this one is gone. nds.h)
    const bool home = nds_at_home();
    static std::atomic<bool> in[2];
    if (in[home].exchange(true)) {                  // a fault in the report itself; or of a second thread, the first told already
        if (home) svcExitProcess();
        nds_worker_dead("HOST_EXCEPTION", "");
    }
    const uint64_t base = (uint64_t)&__start__, end = (uint64_t)&__rodata_start;
    auto at = [&](uint64_t a) { return a - base < end - base ? a - base : 0; };
    std::fprintf(stderr, "host: crash %u: pc +%lX, lr +%lX, sp %016lX, fault address %016lX (esr %08X)\n  calls:",
                 ctx->error_desc, (unsigned long)at(ctx->pc.x), (unsigned long)at(ctx->lr.x), (unsigned long)ctx->sp.x,
                 (unsigned long)ctx->far.x, ctx->esr);
    // up to 8 KiB of the stack, as much of it as is there to read
    const uint64_t sp = ctx->sp.x & ~7ull;
    MemoryInfo mi{};
    u32 pi;
    uint64_t words = 0;
    if (R_SUCCEEDED(svcQueryMemory(&mi, &pi, sp)) && (mi.perm & Perm_R) && sp >= mi.addr)
        words = std::min<uint64_t>(1024, (mi.addr + mi.size - sp) / 8);
    for (uint64_t i = 0, n = 0; i < words && n < 24; ++i)
        if (uint64_t o = at(((const uint64_t*)sp)[i])) { std::fprintf(stderr, " +%lX", (unsigned long)o); ++n; }
    std::fprintf(stderr, "\n");
    if (!home) nds_worker_dead("HOST_EXCEPTION", "host: the program itself went wrong (the lines above say where)");
    gpu2d_abandon();                                // (what they are at is not waited for)
    nds_exit_kind("HOST_EXCEPTION");
    nds_fatal("host: the program itself went wrong (the lines above say where)");
}
}

int main(int argc, char** argv) {
    romfsInit();
    std::string self = argc > 0 && argv[0] ? argv[0] : "sdmc:/switch/game.nro";
    if (argc == 3 && (!std::strcmp(argv[1], "--say") || !std::strcmp(argv[1], "--say-alone"))) {    // (say_after)
#ifdef NDS_REPLAY
        g_unattended = !std::strcmp(argv[1], "--say-alone") && envHasNextLoad() && exists(kProbe) &&
                       R_SUCCEEDED(envSetNextLoad(kProbe, (std::string("\"") + kProbe + "\"").c_str()));
#endif
        words_unpacked(argv[2]);
        fail(argv[2]);
        romfsExit();
        return 0;
    }
    std::snprintf(g_self, sizeof g_self, "%s", self.size() < sizeof g_self ? self.c_str() : "");
    size_t dot = self.rfind('.');
    std::string base = dot == std::string::npos ? self : self.substr(0, dot);
    size_t slash = base.find_last_of('/');
    std::string name = slash == std::string::npos ? base : base.substr(slash + 1);

    std::string only;                              // the code that --replay named
#ifdef NDS_REPLAY
    for (int i = 1; i + 1 < argc; ++i) if (!std::strcmp(argv[i], "--replay")) only = argv[i + 1];
    if (!only.empty()) {
        g_unattended = true;
        if (!envHasNextLoad() || !exists(kProbe) || R_FAILED(envSetNextLoad(kProbe, (std::string("\"") + kProbe + "\"").c_str()))) {
            fail("The program that asked for this run cannot be started again after it.");
            romfsExit();
            return 1;
        }
    }
#endif
    NdsConfig cfg;
    cfg.rom = exists("romfs:/game.nds") ? "romfs:/game.nds" : base + ".nds";
    FILE* f = std::fopen(cfg.rom.c_str(), "rb");
    if (!f) {
        fail(("No cartridge in the .nro nor at " + cfg.rom + ".\nPut your own dump of this game there.").c_str());
        romfsExit();
        return 1;
    }
    char code[5] = {};                             // the header's game code (0x0C), e.g. AYWE
    std::fseek(f, 0x0C, SEEK_SET);
    if (std::fread(code, 1, 4, f) != 4) code[0] = 0;
    std::fclose(f);
    std::string id;
    for (char c : std::string(code))
        id += (c >= '0' && c <= '9') || (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ? c : '_';
    if (id.size() != 4) id = name;

    if (!only.empty() && only != id) {
        fail(("This is " + id + ", not " + only + ", whose recorded run was asked for.").c_str());
        romfsExit();
        return 1;
    }
    mkdir("sdmc:/switch", 0777);
    mkdir("sdmc:/switch/nds-nx", 0777);
    cfg.out = "sdmc:/switch/nds-nx/" + id;
    mkdir(cfg.out.c_str(), 0777);
    cfg.save = cfg.out + "/save.sav";
    [[maybe_unused]] std::string test, wrong;                       // a recorded run to play again: its folder, and why it cannot be
#ifdef NDS_REPLAY
    struct stat there;
    errno = 0;
    const bool asked = stat((cfg.out + "/test/input.txt").c_str(), &there) == 0;
    if (!asked && errno != ENOENT && errno != ENOTDIR) {   // (not known: then the player's own files are not to be opened)
        fail("The card cannot be read: is there a recorded run to play?");
        romfsExit();
        return 1;
    }
    if (!asked && !only.empty()) { fail("There is no recorded run to play."); romfsExit(); return 1; }
    if (asked) {
        test = cfg.out + "/test";
        char run[16];
        int n = 1;
        do std::snprintf(run, sizeof run, "/run-%04d", n); while (exists(test + run) && ++n < 10000);
        // (all from here on is in the run's folder: the player's save is not opened)
        cfg.out = test + run;
        if (mkdir(cfg.out.c_str(), 0777)) { fail(("No folder for the run: " + cfg.out).c_str()); romfsExit(); return 1; }
        cfg.save = cfg.out + "/save.sav";
        for (const auto& [from, to] : {std::pair{"/session.sav", "/save.sav"}, std::pair{"/settings.ini", "/settings.ini"}}) {
            errno = 0;
            const bool is = stat((test + from).c_str(), &there) == 0;
            // (one that cannot be looked at is not one that is not there: the run would begin elsewhere)
            if (is ? !copy_file(test + from, cfg.out + to) : errno != ENOENT) wrong = std::string(from + 1) + " cannot be copied";
        }
    }
#endif
    // The folder of 0.4.0 and before: its saves (every slot, a write cut short as .new included, which the
    // cartridge takes back) and settings, once. A slot that has either file here already is left as it is. When
    // that folder had anything, the older places below are not looked at: their saves are older still.
    std::string moved_note;
    bool had_040 = false;
    if (test.empty()) {
        std::string was = "sdmc:/nds-nx/saves/" + id + "/";
        for (const char* f : {"save.sav", "save2.sav", "save3.sav", "save4.sav", "save5.sav", "save6.sav", "save7.sav",
                              "save8.sav", "save9.sav", "settings.ini"}) {
            std::string to = cfg.out + "/" + f;
            bool sav = std::string(f) != "settings.ini";
            if (sav && (exists(was + f) || exists(was + f + ".new"))) had_040 = true;   // (settings alone: not played)
            if (exists(to) || (sav && exists(to + ".new"))) continue;
            // .new first, the newer: when it cannot be copied, the .sav is not either, and the next start tries again
            for (const std::string& x : sav ? std::vector<std::string>{".new", ""} : std::vector<std::string>{""})
                if (exists(was + f + x) && !copy_file(was + f + x, to + x)) {
                    moved_note += std::string(moved_note.empty() ? "" : ", ") + was + f + x;
                    break;
                }
        }
    }
    // the first builds kept the save and the settings beside the .nro, which was then
    // in sdmc:/switch/ itself: bring them over once
    for (const std::string& old : {base + "/", "sdmc:/switch/" + name + "/"}) {
        if (had_040 || !test.empty()) break;
        if (!exists(cfg.save) && !exists(cfg.save + ".new") && exists(old + name + ".sav")) copy_file(old + name + ".sav", cfg.save);
        if (!exists(cfg.out + "/settings.ini") && exists(old + "settings.ini")) copy_file(old + "settings.ini", cfg.out + "/settings.ini");
    }
    settings_load(cfg.out + "/settings.ini");
    if (!test.empty()) { g_set.start_screen = false; g_set.slot = 1; }
    cfg.window = true;
    cfg.dump = false;                              // no memory dumps on the console
    std::string log = cfg.out + "/log.txt";
    const uint64_t session = randomGet64();
    const bool kept = session_begin(cfg.out, session);   // the session before's log, input and save set aside, all at once
    [[maybe_unused]] const bool logged = std::freopen(log.c_str(), "w", stderr);        // ndskit's notes, for reports
#ifdef NDS_REPLAY
    if (!test.empty() && !logged) { fail("The run's log cannot be written."); romfsExit(); return 1; }
#endif
    static char logbuf[4096];                       // (its own: a write still goes out when memory has run out)
    std::setvbuf(stderr, logbuf, _IOLBF, sizeof logbuf);   // each line written at once: a crash keeps what came before it
    nds_note("session id: %016llx", (unsigned long long)session);
    u64 memory = 0;
    svcGetInfo(&memory, InfoType_TotalMemorySize, CUR_PROCESS_HANDLE, 0);
    const AppletType started = appletGetAppletType();
    nds_note("memory: %llu MiB for the program%s", (unsigned long long)(memory >> 20),
             started == AppletType_Application || started == AppletType_SystemApplication ? "" :
             ": started from the Album; over a game (R held as it starts) there is all of the console's");
    if (!kept) nds_note("logs: the log before the last session's could not be kept, and is lost");
    if (!moved_note.empty()) nds_note("saves: could not copy %s here; it is still there", moved_note.c_str());

#ifdef NDS_REPLAY
    if (!test.empty()) {
        appletSetAutoSleepDisabled(true);          // (nobody touches it for as long as the run is)
        if (wrong.empty() && g_replay.open(test, cfg.out, wrong) && !input_replay(test + "/input.txt")) wrong = "input.txt is not a session's input";
        if (!wrong.empty()) {
            nds_note("replay: NOT PLAYED: %s", wrong.c_str());
            nds_note("exit: NORMAL_EXIT");
            fail(("The recorded run cannot be played: " + wrong).c_str());
            romfsExit();
            return 1;
        }
        nds_note("%s", kReplayBuild);
        nds_note("replay: to VBlank %llu, %zu sums to compare with", (unsigned long long)g_replay.end, g_replay.want.size());
    }
#endif
    menu_read_banner(cfg.rom);
    // (threadExit: past it, by the system's own call, libnx takes the thread for one that runs and keeps its stack mapped, and the
    // next program to start finds the memory taken and is closed)
    g_worker_gone = [] { display_thread_gone(); threadExit(); };
    g_exit_hook = display_close;                   // on a fatal error too the GPU is given back, or the console goes down
    g_session_hook = display_session_report;
    std::snprintf(g_folder, sizeof g_folder, id.size() < 40 ? "switch/nds-nx/%s" : "switch/nds-nx", id.c_str());
    g_told_hook = tell;
    bool ok = display_open(true);
    if (ok && g_set.start_screen && !display_start_screen()) {
        nds_note("recording: none (left from the start screen)");
        nds_note("exit: NORMAL_EXIT");             // (left from the start screen: the log's last line)
        nds_closing();
        display_close();
        romfsExit();
        return 0;
    }
    cfg.save = slot_path(g_set.slot);
    if (!ok || !nds_boot(cfg) || !audio_open(true, "")) {
        nds_note("recording: none (the game did not start)");
        nds_closing();
        display_close();
        say_after(("The game does not start. See " + log).c_str());
        romfsExit();
        return 1;
    }
    g_began = true;
    // the log's lines by a thread of their own, on whichever core has the time, behind all of the game's
    static LogWriter& log_writer = *new LogWriter;
    std::fflush(stderr);
    if (log_writer.start(fileno(stderr), [] { svcSetThreadCoreMask(CUR_THREAD_HANDLE, 1, 7); svcSetThreadPriority(CUR_THREAD_HANDLE, 0x30); })) {
        g_log_hook = [](const char* line, size_t n) { return log_writer.put(line, n); };
        static const std::string late = cfg.out + "/log-end.txt";
        std::remove(late.c_str());                 // (an earlier session's)
        log_writer.elsewhere = [] {
            FILE* f = std::fopen(late.c_str(), "w");
            if (!f) return -1;
            std::setvbuf(f, nullptr, _IOLBF, 1024);
            stderr = f;                             // (this thread's, the one that ends the run: the report goes there too)
            return fileno(f);
        };
        g_log_end = [] { g_log_lost = !log_writer.end(); if (log_writer.left()) g_left_behind = true; };
    }
    // the game on this core (0), the DS's two 2D engines on the other two a homebrew may use
    g_thread_hook = [](int n) { svcSetThreadCoreMask(CUR_THREAD_HANDLE, n, 1u << n); };
    gpu2d_threads(2);
    if (!test.empty()) nds_note("recording: none (a recorded run is played)");
    else {   // the save as this session starts (as booting left it: a .new taken back), and (input_record) what is pressed
        // in it: a crash's run, played again on the PC (tools/repro.py); the session before's went aside with its log
        const std::string at = cfg.out + "/session.sav";
        if (exists(cfg.save) && !copy_file(cfg.save, at))
            nds_note("saves: %s cannot be copied: this session cannot be played again from its save", at.c_str());
        input_record(cfg.out, exists(cfg.save) ? cfg.save : "");
    }
#ifdef NDS_SAMPLE
    g_sampler.begin();
#endif
    for (;;) {
        g_2d_on = true;
        u64 t = armGetSystemTick();
        if (!nds_run_frame()) break;
        audio_frame();
        display_game_time(armGetSystemTick() - t);
        cart_autosave();                           // a save the game has just finished writing goes to the SD card now
        if (!display_frame()) break;
#ifdef NDS_REPLAY
        if (g_replay.on && !g_replay.frame(nds_vblanks(), [](uint32_t& ram, uint32_t& pic) {
                ram = nds_crc32(g_main, 0x400000);
                pic = nds_crc32((const uint8_t*)&g_2d.px, sizeof g_2d.px);
            })) break;
#endif
    }
#ifdef NDS_SAMPLE
    g_sampler.end();
#endif
#ifdef NDS_REPLAY
    if (g_replay.on) {
        const std::string v = g_replay.verdict();
        nds_note("replay: %s", v.c_str());
        nds_log_end();
        if (std::fflush(stderr) || std::ferror(stderr) || g_log_lost) {      // (the log could not take it: said here, or it is lost)
            nds_closing();
            audio_close();
            display_close();
            say_after(("The run's log cannot be written. " + v).c_str());
            nds_finish();
        }
    }
#endif
    nds_closing();                                 // the save first, then the console's things given back (the GPU above all)
    audio_close();
    display_close();
    nds_finish();                                  // the log's end, then exits
}
