// ndskit runtime — the machine: what its parts share. arm.h is the CPUs as
// recompiled code sees them; this is the rest of the DS around them.
//
// Time is counted in ticks of the ARM9's clock (67.03 MHz); the system
// clock that the timers, the display and the ARM7 run on (33.51 MHz) is 2
// ticks. A line is 355 dots of 6 system cycles, a frame 263 lines.
#pragma once
#include "rt.h"
#include <cstdint>
#include <string>
#include <vector>

struct NdsConfig {
    std::string rom;                    // the cartridge
    std::string out = "build/run";      // where the run writes (memories, the save, logs)
    std::string save;                   // the backup memory's file (default: OUT/<rom>.sav)
    uint32_t save_size = 0;             // its size when the file does not exist yet (the chip's type); 0: found out
    uint64_t stop_vblanks = 0;          // stop after this many VBlanks (0: never)
    bool trace = false;                 // log the machine's events
    bool dump = true;                   // write the memories when the run stops
    int calls = 0;                      // trace calls, print the last N of each CPU at the end
    uint32_t break_at = 0;              // stop at the first call to this entry (key) of break_cpu
    int break_cpu = 9;
    uint32_t watch_lo = 0, watch_len = 0;   // report the stores to this range
    std::string input;                  // buttons and taps by VBlank (input.cpp)
    int ticks9 = 16;                    // ticks a safe point stands for on the ARM9
    int ticks7 = 24;                    // ... and on the ARM7
    bool window = false;                // a window, in real time, the keyboard and mouse as input
    int scale = 0;                      // the 3D's resolution: 256x192 times this (0: from the window)
    std::vector<uint64_t> shots;        // headless: both screens as PNGs at these VBlanks
    uint64_t shot_every = 0;            // ... and every N VBlanks
};
extern NdsConfig g_cfg;

static const uint64_t kLineTicks = 355 * 6 * 2;
static const uint64_t kFrameTicks = 263 * kLineTicks;
static const uint64_t kHBlankTicks = 256 * 6 * 2;  // into the line, where HBlank starts

// ---- logging ---------------------------------------------------------------------------
void nds_note(const char* fmt, ...);
extern bool g_count_io;                 // count each I/O register access, for nds_coverage (headless NDS_COVERAGE)
std::string nds_perf_report();          // g_perf: where the time went since the last report (empty the first time)
void nds_trace(const char* fmt, ...);                     // only with g_cfg.trace
void nds_exit_kind(const char* kind);                     // how a run ends, for nds_fatal's `exit:` line (GUEST_FATAL first)
void nds_out_of_memory();                                 // OUT_OF_MEMORY: the reserve given back, so that the report can be written
// The build's own line (its id, commit, cartridge, flags), from build_info.cpp of a build of the tools; none elsewhere.
extern "C" const char nds_build_info[] __attribute__((weak));
[[noreturn]] void nds_fatal(const char* fmt, ...);
// The host's way for the notes' lines (one whole each, with its end): false, or none, and they go to stderr at once. As a run
// ends g_log_end is called first, once: what was given must be out, and from then on all goes to stderr.
extern bool (*g_log_hook)(const char* line, size_t n);
extern void (*g_log_end)();
void nds_log_end();
void nds_line(const std::string& line);                    // a line that is no note, in its place among them
// A fault on a thread that is not the game's (the 2D's and the geometry's, the picture's). Only the game's thread ends the
// program: it writes the save, gives the GPU back and joins the others, none of which a thread that is itself waited for may do.
// So the other keeps what went wrong, the first of them, and is out of its work; the game's thread finds it in
// nds_worker_check, which it calls wherever it waits for the others and at each frame, and ends the run there.
struct NdsWorkerFault {};                                 // thrown by nds_fatal there
bool nds_ended_elsewhere();                               // does another thread end the run?
bool nds_at_home();                                       // is this the game's thread?
void nds_worker_fault(const char* kind, const char* text);        // (kind: as nds_exit_kind's)
extern int g_worker_faulty;                               // (nds_worker_check's alone)
void nds_worker_check_now();
inline void nds_worker_check() { if (__builtin_expect(__atomic_load_n(&g_worker_faulty, __ATOMIC_ACQUIRE), 0)) nds_worker_check_now(); }
void nds_guarded_fault();                                 // (in a handler: keeps the exception being handled)
template <class F> void nds_guarded(F&& work) {           // all of such a thread's work goes through here
    try { work(); } catch (...) { nds_guarded_fault(); }
}
// ... and one that cannot go on nor go back (the processor's exception, an exception through a library that knows none): it
// stands here till the game's thread has taken over, and is gone. Where that does not come in three seconds (it may wait for
// something this one held), the run is ended from here, the GPU not given back.
[[noreturn]] void nds_worker_dead(const char* kind, const char* text);
// The host is about to give its things back as the run ends by itself: the game's thread is the one that ends it from here on, the
// save is written, and what breaks down on another thread meanwhile is told by nds_finish (nds_worker_check does nothing till then).
void nds_closing();
extern bool g_left_behind;                                // a thread could not be ended: the host is not to leave as if there were none
extern void (*g_worker_gone)();                           // the host's: ends the calling thread for good, so that a join returns
void nds_coverage(const char* path);
void nds_profile_write(const char* path);                 // NDS_PROFILE builds: what was measured (core.cpp)                      // the I/O registers, DMA modes and interrupts used, counted
extern void (*g_session_hook)();                          // the host's summary of the run, before the log's exit line
extern void (*g_exit_hook)();                             // called by nds_fatal before it leaves, twice: the host's own things
// ... and then, once, with all given back and the log at its end: the player is told. saved: the card has all the game saved
extern void (*g_told_hook)(const char* kind, bool saved);
void nds_once(const char* what, uint32_t key, const char* fmt, ...);   // the first time only

// ---- the CPUs and time (machine.cpp) ---------------------------------------------------
struct NdsCpu {
    ArmContext c;
    int id;                             // 9 or 7
    uint64_t time;                      // its own clock, in ticks
    bool halted;
    uint32_t ime, ie, iflags;           // IME, IE, IF
};
extern NdsCpu g_cpus[2];
inline NdsCpu& nds_cpu(int cpu) { return g_cpus[cpu == 9 ? 0 : 1]; }
int     nds_running();                  // 9, 7, or 0 between quanta
uint64_t nds_now();                     // the running CPU's time, or the machine's
uint64_t nds_vblanks();

// Events: a callback at a time. One per id; scheduling again moves it.
enum NdsEvent {
    EV_HBLANK, EV_LINE,
    EV_TIMER9, EV_TIMER7 = EV_TIMER9 + 4,
    EV_CARD = EV_TIMER7 + 4,
    EV_COUNT
};
typedef void (*NdsEventFn)(uint64_t when);
void nds_event_set(int ev, NdsEventFn fn);
void nds_schedule(int ev, uint64_t when);
void nds_cancel(int ev);

// Interrupts: IF bits by number (0 VBlank, 1 HBlank, 2 VCount, 3-6 timers,
// 7 RTC, 8-11 DMA, 12 keys, 16 IPC sync, 17 IPC send empty, 18 IPC receive
// not empty, 19 card done, 21 geometry FIFO, 22 lid, 23 SPI).
void nds_irq_raise(int cpu, int bit);
void nds_irq_update(int cpu);           // after IME, IE or IF changed
void nds_halt(ArmContext& c);           // the CPU waits until IE & IF (an interrupt may be taken)
void nds_spend(ArmContext& c, uint64_t ticks);   // time a BIOS call takes
// The running CPU's bus is held while held() is true: time, the other CPU and the events go on, and it takes no interrupt
// until it runs again. Nothing where no CPU runs (an event's DMA).
void nds_stall(bool (*held)());
void nds_stop(const char* why);
void nds_count_vblank();
uint32_t nds_irq_marker(int cpu);       // the return address an interrupt pushes in the running thread
void nds_irq_return(ArmContext& c);     // after the BIOS's return from an interrupt: maybe another thread
void nds_cp15_boot();
bool nds_boot(const NdsConfig& cfg);    // the machine as the BIOS leaves it; false if it cannot start
bool nds_run_frame();                   // runs to the next VBlank; false once stopped
void nds_boot_tcm();                    // the ARM9's DTCM as the BIOS leaves it (machine.cpp)
[[noreturn]] void nds_finish();         // the report, the memories, the save; exits

// ---- the BIOS (bios.cpp) ----------------------------------------------------------------
void bios_direct_boot();                // memory and registers as melonDS's direct boot leaves them
void bios_swi(ArmContext& c, uint32_t num);
void bios_irq(ArmContext& c);           // take an interrupt (IRQ mode, the user's handler, return)

// ---- the I/O and memory map (mmio.cpp) --------------------------------------------------
void mmio_reset();
extern uint8_t g_io[2][0x2000];                         // the ARM9's, the ARM7's
inline uint16_t io_reg16(int cpu, uint32_t addr) {      // raw storage
    uint16_t v;
    std::memcpy(&v, &g_io[cpu == 9 ? 0 : 1][(addr - 0x04000000u) & 0x1FFE], 2);
    return v;
}
inline uint32_t io_reg(int cpu, uint32_t addr) {        // ... 32-bit, aligned
    uint32_t v;
    std::memcpy(&v, &g_io[cpu == 9 ? 0 : 1][(addr - 0x04000000u) & 0x1FFC], 4);
    return v;
}
void     io_set(int cpu, uint32_t addr, uint32_t v);    // raw storage
void     io_set16(int cpu, uint32_t addr, uint16_t v);
void     mmio_set_keys(uint16_t keys, uint16_t ext);    // active low, as KEYINPUT and EXTKEYIN

// ---- timers, DMA, IPC, the maths unit (system.cpp) -------------------------------------
void system_reset();
void timer_write(int cpu, int n, int half, uint16_t v); // half 0: reload, 1: control
uint16_t timer_read(int cpu, int n);
void dma_write(int cpu, int ch);        // its control word changed
void dma_event(int cpu, int mode);      // start mode: 1 VBlank, 2 HBlank (both CPUs' numbering)
void dma_line(int y);                   // the ARM9's DMA kept in step with the display (3, 4), as line y begins
void dma_card(int cpu);                 // a word of the card is ready
void ipc_write(int cpu, uint32_t addr, uint32_t v, int size);
uint32_t ipc_read(int cpu, uint32_t addr, int size);
void gx_fifo(uint32_t v);               // a word into GXFIFO (a DMA's: 0x04000400-0x0400043F)
void gx_fifo_block(const uint32_t* w, uint32_t n);      // ... and several (an stm's)
void math_write(uint32_t addr);         // the ARM9's DIV and SQRT registers: written (the results wait for a read)
void math_read(uint32_t addr);          // ... about to be read: the results of what was written, worked out now

// ---- the display (video.cpp) -----------------------------------------------------------
void video_reset();
uint16_t video_vcount();
void video_vcount_write(uint16_t v, uint16_t mask);    // VCOUNT written: the line number from the next line on (melonDS)
uint16_t video_dispstat(int cpu);
void video_dispstat_write(int cpu, uint16_t v);
void vram_cnt_write(int bank, uint8_t v);               // VRAMCNT_A..I (0..8)
uint8_t* vram_page(int cpu, uint32_t addr, int which);  // the banks under a VRAM address, nullptr past the last
extern uint8_t g_vram[0xA4000];                          // the banks A-I, one after another
extern uint8_t g_palette[0x800], g_oam[0x800];
extern uint32_t g_palette_writes;            // a count of them: the renderer's colours are made again

// VRAM as its users see it: areas of 16 KiB pages, each page up to four
// banks' pages (where banks overlap a read ORs them).
enum {
    VRAM_BGA, VRAM_BGB, VRAM_OBJA, VRAM_OBJB, VRAM_LCDC, VRAM_ARM7, VRAM_TEX, VRAM_TEXPAL,
    VRAM_BGEXTA, VRAM_BGEXTB, VRAM_OBJEXTA, VRAM_OBJEXTB,   // the extended palettes
    VRAM_NAREAS
};
struct VramPage { uint8_t* p[4]; int n; };
extern VramPage g_vram_map[VRAM_NAREAS][41];
extern const int g_vram_pages[VRAM_NAREAS];
// The page of the ARM9's address a: BG A, BG B, OBJ A, OBJ B (2 MB each, repeated in it), then the LCDC's (1 MB, its end not there).
static inline const VramPage& vram_page9(uint32_t a) {
    static const VramPage none{};
    if (a & 0x00800000u) {
        const uint32_t pg = a >> 14 & 63;
        return pg < 41 ? g_vram_map[VRAM_LCDC][pg] : none;
    }
    const uint32_t area = a >> 21 & 3;
    return g_vram_map[area][a >> 14 & (0x070F071Fu >> 8 * area & 0xFF)];
}
static inline uint32_t vram_pg(int area, uint32_t off) {     // the page, the area repeated past its end
    uint32_t pg = off >> 14, n = (uint32_t)g_vram_pages[area];
    return pg < n ? pg : pg % n;
}
// (`map`: the area's pages as they are now, or as a line was handed them: gpu2d.cpp, Version)
static inline uint16_t vram_r16(const VramPage* map, int area, uint32_t off) {
    const VramPage& P = map[vram_pg(area, off)];
    uint32_t o = off & 0x3FFEu;
    uint16_t v = 0, w;
    if (__builtin_expect(P.n == 1, 1)) { std::memcpy(&w, P.p[0] + o, 2); return w; }
    for (int k = 0; k < P.n; ++k) { std::memcpy(&w, P.p[k] + o, 2); v |= w; }
    return v;
}
static inline uint8_t vram_r8(const VramPage* map, int area, uint32_t off) {
    const VramPage& P = map[vram_pg(area, off)];
    uint32_t o = off & 0x3FFFu;
    uint8_t v = 0;
    if (__builtin_expect(P.n == 1, 1)) return P.p[0][o];
    for (int k = 0; k < P.n; ++k) v |= P.p[k][o];
    return v;
}
void vram_copy(int area, uint8_t* dst, uint32_t size);   // an area's first `size` bytes, as read
extern uint32_t g_vram_writes[0xA4000 >> 14];            // of each page of the banks: another number once it is written
// the same, written only where it differs; true if it did. One dst an area: a page neither written nor mapped otherwise since
// the last time is not looked at (all: every page is)
bool    vram_sync(int area, uint8_t* dst, uint32_t size, bool all);

// ---- the 2D engines (gpu2d.cpp) ----------------------------------------------------------
// Each engine draws a line at a time as the line starts, into words the
// compositor (display.cpp) turns into pixels with the 3D picture:
//   word 0: the colour, RGB666 (r bits 0-5, g 6-11, b 12-17); bits 24-25 how
//           it meets the 3D layer: 0 not at all, 1 the 3D is on top (bit 26:
//           blended with this colour, the one under it, by the 3D's alpha),
//           2 this colour is on top, blended with the 3D under it, 3 this colour
//           alone, a captured pixel the host has at its own scale (gpu2d_keep)
//   word 1: EVA (bits 0-4) and EVB (8-12) of a blend with the 3D; EVY (16-20)
//           and the 3D's brightness effect (21-22: 2 up, 3 down); the master
//           brightness (24-25: 1 up, 2 down; 26-30 its factor). With 3 in word 0,
//           bits 0-18 are which: x (0-7) and y (8-15) in the captured picture, the
//           host's slot (16-17), and whether it was of the 3D alone (18)
struct Gpu2dFrame { uint32_t px[2][192][256][2]; };   // engine A, engine B
extern Gpu2dFrame g_2d;
void gpu2d_reset();
void gpu2d_line(int y);                 // both engines draw line y (0-191)
void gpu2d_mmem_line(int y);            // main memory display: the FIFO fills line y from here on
void gpu2d_mmem_write(uint32_t v);      // DISP_MMEM_FIFO: two pixels
void gpu2d_threads(int n);                              // the engines on n threads of their own (0-2; 0: on the caller's)
extern uint64_t g_capture_ns;                          // a display capture's own work: its pixels made and written (the host reads and clears it)
extern uint64_t g_2d_wait_ns;                           // how long gpu2d_sync has waited (the host reads and clears it)
extern bool g_2d_lcdc;                                  // lines handed over that show a bank as it is may not be drawn yet
void gpu2d_sync();                                      // waits until every line started is drawn: before a write to what they read
// before such a write to engine e's VRAM, within a page: waits only where it must. false: not to be written, it is there already
bool gpu2d_vram(const uint8_t* p, const void* v, uint32_t n, int e);
void gpu2d_remapped();                                  // the banks are mapped otherwise (no line is being drawn)
// A host that reads the frame before while the next one runs (display_frame gone back before it was done): called before the
// 3D's job is changed (line 215, a reset), and before the 2D's pixels are (a frame's first line).
extern void (*g_job_hook)();
extern void (*g_lines_hook)();
extern void (*g_thread_hook)(int n);                    // called by each of them as it starts (1, 2): the host's choice of core
void gpu2d_vblank();
void gpu2d_written(uint32_t off);       // a write to the ARM9's registers 0x000-0x06F or 0x1000-0x106F
bool gpu2d_top_is_a();                  // POWCNT1 bit 15: engine A on the upper screen
extern bool g_2d_on;                    // the engines draw (headless runs: only for a picture's frame)
// the compositor in software: one pixel's words with the 3D's (RGB666 + alpha in bits 18-22)
uint32_t gpu2d_compose(const uint32_t* w, uint32_t px3d);   // -> 0xRRGGBB
// display capture (DISPCAPCNT): the frame after it is enabled, captured into a VRAM bank
// at the frame's end (line 192), the enable bit then cleared
void gpu2d_capture();
// A capture is at the DS's size, and so is what a game shows of it later; the host may draw the 3D larger, and one screen
// then goes from the one to the other. So a host that says so (gpu2d_keeps) keeps the picture a capture took at its own
// scale, in one of kKeeps slots; as long as VRAM holds what the capture wrote there, whichever way it is mapped and shown
// (a direct-colour background or sprite, or the bank as it is), those pixels say where in it they are (Gpu2dFrame, 3). VRAM
// itself, and what the game reads of it, are as without. What was written over, blended, turned or stretched is shown
// from VRAM.
// Three: a game may show both screens from captures, and capture a third picture meanwhile.
const int kKeeps = 3;
void gpu2d_keeps(bool on);
int gpu2d_keep();                       // after a frame: the slot for its captured picture, once (-1: none). Not one the frame shows
void gpu2d_kept(int slot);              // ... it is there: the lines from now on may name it
void gpu2d_keeps_lost();                // the host has none of them any more (another scale)
const uint32_t* gpu2d_keep_words();     // engine A's words of that picture [192][256][2]; nullptr: those it shows
extern bool g_keep_any;
void gpu2d_keep_written(const uint8_t* p, uint32_t n);  // VRAM written there (when g_keep_any)
bool vram_lcdc(int bank);               // whether a bank is the LCDC's now: a capture writes and reads no other
uint8_t* vram_bank(int bank);           // a bank's own memory (A-I: 0-8), whatever it is mapped to
// the 3D picture being shown at the DS's resolution (RGB666, alpha in bits 18-22), rows top
// first; false without OpenGL (a headless run with no picture: no window, hidden or not)
bool display_read3d(uint32_t* px);
// the coming frame's 3D will be read (a capture, at its line 192): the host may begin it now, the
// picture being known from this frame's line 215, and have it done by then (nothing, where it cannot).
// Told at each line 215; false: none is expected
void display_read3d_soon(bool soon);
bool gpu2d_capture_soon();
void gpu2d_more(bool on);               // its threads do the geometry's work too, when they have no line to draw
void gpu2d_wake();                      // there is some (gx_pending)
bool gpu2d_abandoned();
void gpu2d_relax(int n);                // the nth turn of a wait for them: short at first, then the processor is given away
void gpu2d_abandon();                   // a crash: the 2D threads' work is not waited for again
void gpu2d_gone();                      // on a thread about to be gone (nds_worker_dead): nothing if it is none of them              // a capture of the 3D is likely in the coming frame

// ---- the geometry engine (gx.cpp) -----------------------------------------------------
void gx_reset();
void gx_write(uint32_t addr, uint32_t v, int size);     // GXFIFO, the command ports, the 3D registers
uint32_t gx_read(uint32_t addr, int size);
void gx_vblank();                       // a SWAP_BUFFERS waiting: the lists go to the rendering engine
void gx_render_start();                 // the rendering engine starts a frame: its job is taken (render3d.h)
bool gx_takes_dma();                    // the geometry FIFO asks for its DMA (mode 7): it is below half full
void gx_line();                         // the geometry FIFO's interrupt, as each line passes
void gx_fifo_irq();                     // ... again now (IF acknowledged: its request is a level, back while its cause is)
// what the geometry engine was given, for the speed report (which reads and clears it): words to its FIFO and
// ports, matrix commands, vertices, polygons given, polygons kept (not culled or clipped away)
enum { GX_WORDS, GX_MATRIX, GX_VERTICES, GX_POLYS, GX_KEPT, GX_N };
extern uint64_t g_gx_count[GX_N];
void gx_disp3dcnt();                    // DISP3DCNT is about to be read or written: its overflow bit is brought up to date
// The part of the geometry that only the picture needs, on the 2D engines' threads (gpu2d_threads) while the game goes on:
// off at first. words: how much may wait for them (a power of two is taken). Between two frames at any time; the game sees no
// difference, on or off, with those threads or without.
void gx_deferred(bool on, uint32_t words = 1u << 15);
bool gx_is_deferred();
void gx_settle();                       // waits until all that was given is drawn
bool gx_pending();                      // there is work, and nobody at it
bool gx_work(bool own = false);         // some of it done here; false: none to take (own: by the game's thread)
void gx_counts();                       // g_gx_count and g_gx_work are brought up to date
// ... for the speed report, which reads and clears it: the other threads' time at it (perf_now's ticks, while g_perf), how
// often the game's thread had to wait, ... because no more words could wait, the most words that did
struct GxWork { uint64_t ticks; uint32_t waits, full, most; };
extern GxWork g_gx_work;

// ---- the cartridge (cart.cpp) ----------------------------------------------------------
bool cart_open(const std::string& path);
const std::vector<uint8_t>& cart_rom();
uint32_t cart_chip_id();
void cart_write(int cpu, uint32_t addr, uint32_t v, int size);
uint32_t cart_read(int cpu, uint32_t addr, int size);
uint32_t cart_data_word(int cpu);       // 0x04100010
bool cart_word_ready(int cpu);
size_t cart_words_left();               // the words of the read not yet taken              // words of the card's read waiting, for this CPU (the one that started it)
void cart_save();
bool cart_saving();                     // it is being written now
bool cart_saved();                      // nothing the game saved is left unwritten
void cart_autosave();                                     // each frame: ... once the game has finished writing it

// ---- the ARM7's serial devices: SPI (power, firmware, touch) and the RTC (spi.cpp) -------
void spi_reset();
void spi_write(uint32_t addr, uint32_t v, int size);
uint32_t spi_read(uint32_t addr, int size);
void rtc_write(uint16_t v);
uint16_t rtc_read();
const uint8_t* firmware_user_settings();                // 0x70 bytes, as the firmware holds them

// ---- input from a script (input.cpp) ----------------------------------------------------
void input_parse(const std::string& script);
void input_vblank(uint64_t vblank);     // sets the buttons and the stylus held at this VBlank
// A session's input, kept to be played again (a crash's run on the PC): the host sets what is held between frames
// with input_host, which notes each change in DIR/input.txt ("VBLANK KEYS EXTKEYS PEN X Y", KEYS and EXTKEYS as
// KEYINPUT and EXTKEYIN have them, in hex) once input_record(DIR) has started it; the one before is input.txt.prev.
// input_replay(FILE) plays such a file: input_replay_frame after each frame sets what was held from then on.
// A session's files are its log.txt, input.txt and session.sav (the save as it began). session_begin, before the log is
// opened, sets all three of the session before aside at once (.prev), so that a session that ends before the game
// starts leaves none behind of another; its number is in the log ("session id: ...") and in input.txt's second line,
// a comment. input_record, given the save the session starts with ("": none), says in the log what was recorded
// ("recording: ..."): session.sav's length and CRC only when it is that save, "not known" otherwise.
// The log that was .prev goes to DIR/logs, where the last 50 stay; false: it could not be kept, and is gone.
bool session_begin(const std::string& dir, uint64_t id);
void input_host(uint16_t keys, uint16_t ext, bool pen, int x, int y);
void input_record(const std::string& dir, const std::string& save);
void input_record_flush();
bool input_replay(const std::string& file);
void input_replay_frame();

// ---- sound (sound.cpp) -----------------------------------------------------------------
// The sound unit runs in virtual time: sound_sync mixes up to a time (each quantum, each register access).
static const uint64_t kSampleTicks = 2048;     // an output sample: 1 024 system cycles (32 728.5 Hz)
void sound_reset();
void sound_write(uint32_t addr, uint32_t v, int size);
uint32_t sound_read(uint32_t addr, int size);
void sound_sync(uint64_t t);
extern bool g_sound_keep;               // keep the output (someone listens): stereo, interleaved
std::vector<int16_t>& sound_samples();  // ... mixed since the listener last cleared it
void sound_dump(const std::string& path);   // the channels' places (a run's end)
