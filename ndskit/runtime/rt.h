// ndskit runtime — what the runtime's own files share beyond arm.h, the recompiled code's view.
// Nothing here is seen by a game's code: changing it compiles the runtime again, not the games.
#pragma once
#include "arm.h"

uint32_t nds_mmio_read(int cpu, uint32_t a, int size);  // what nds_io_* does not hold: the hardware
void     nds_mmio_write(int cpu, uint32_t a, uint32_t v, int size);
// n bytes out of p at once to the ARM9's VRAM, OAM or palettes, as n / 2 or n / 4 stores one after another; false: not there
bool     nds_mmio_bytes(uint32_t a, const uint8_t* p, uint32_t n);
bool     nds_mmio_block(int cpu, uint32_t a, const uint32_t* w, uint32_t n);   // n words at once, where the hardware takes them so (GXFIFO); false: not there

// Guest memory as bytes, for loaders and tests (main RAM, the TCMs, the ARM7's WRAMs).
bool nds_mem_write(int cpu, uint32_t addr, const void* src, size_t n);
bool nds_mem_read(int cpu, uint32_t addr, void* dst, size_t n);

void     arm_interpreting(ArmContext& c, uint32_t key);  // services: the interpreter starts at key
void     arm_code_changed();                             // services: a function in use was written over: the running CPU's next
                                                         // safe point is to be taken (ARM_LOOP), it may be the one that runs
void     arm_stale(ArmContext& c, uint32_t key);         // services: that is about to happen
int      arm_check_report();                             // NDS_CHECKED: how the comparisons went (0: all alike)
extern int g_arm_interp_only;                            // no recompiled code runs: all is interpreted
#ifdef NDS_PROFILE
void     nds_prof_interp_target(int cpu, uint32_t key);  // the interpreter calls code there that no module holds
#endif

// ---- the runtime's view of the modules (core.cpp) --------------------------------------
const ArmModule* arm_module(const char* name);
bool    arm_identify(const ArmModule* m);                // its segments are in memory, as built
void    arm_activate(const ArmModule* m);                // the one module of its CPU
// what changed in the game's code, the last 64 of it, for a crash's report: a short text (a literal: kept as a
// pointer) and two numbers
void    nds_trail(int cpu, const char* what, uint32_t a, uint32_t b);
ArmFunc arm_lookup(int cpu, uint32_t key);               // nullptr if not an entry
bool    arm_is_landing(int cpu, uint32_t key);           // a landing of the active module
bool    arm_is_saved(int cpu, uint32_t key);             // ... where a thread's context was saved
uint32_t nds_crc32(const uint8_t* p, size_t n, uint32_t crc = 0);
// An address is looked up in the active module, then among the overlay modules with an entry
// there; found only when the function's bytes are in memory as built.
void    arm_overlay_found(int cpu, const ArmModule* m);  // services: a function of m found in memory, after none or a miss
void    arm_all_unknown();                               // memory written other than by stores: check them all again

// Where the host's time goes, when g_perf is on: each moment of the emulation's thread belongs to one part, the
// one entered last (a part entered inside another stops that one's clock until it is left: exclusive times).
// The clock is the CPU's counter; nds_perf_report turns its ticks into time.
// (PERF_2D_WAIT: for the 2D engines' threads to catch up; PERF_3D_WAIT: for the geometry left to them (gx_deferred); PERF_CAPTURE: a display capture, its 3D read back with it)
enum { PERF_OTHER, PERF_ARM9, PERF_ARM7, PERF_INTERP, PERF_2D, PERF_3D, PERF_SOUND, PERF_2D_WAIT, PERF_CAPTURE, PERF_3D_WAIT, PERF_HOST, PERF_N };
extern bool g_perf;
extern int g_perf_part;
extern uint64_t g_perf_at, g_perf_ticks[PERF_N];
extern uint64_t g_perf_count[6];    // interpreter entries, its calls into recompiled code, code written over, stale functions,
                                    // the 2D asked to catch up (gpu2d_sync), ... when it had lines left to draw
static inline uint64_t perf_now() {
#if defined(__aarch64__)
    uint64_t t;
#ifdef __linux__
    __asm__ volatile("mrs %0, cntvct_el0" : "=r"(t));       // (Linux lets a program read this one alone)
#else
    __asm__ volatile("mrs %0, cntpct_el0" : "=r"(t));
#endif
    return t;
#elif defined(__x86_64__)
    return __builtin_ia32_rdtsc();
#else
    return 0;
#endif
}
static inline int perf_to(int part) {
    int was = g_perf_part;
    if (was == part) return was;                    // (inside the same part: no look at the clock)
    if (g_perf) {
        uint64_t t = perf_now();
        g_perf_ticks[was] += t - g_perf_at;
        g_perf_at = t;
    }
    g_perf_part = part;
    return was;
}
// The interpreter's work by the place it was entered at, while g_perf: calls, and the instructions it ran itself
// (not those of a call into the interpreter from there); a small table, read and emptied by the perf report.
struct InterpSpot { uint32_t key; uint32_t calls; uint64_t steps; };
constexpr int kInterpSpots = 512;
extern InterpSpot g_interp_spots[kInterpSpots];
extern uint64_t g_interp_lost;          // instructions of places the table had no room for
InterpSpot* interp_spot(uint32_t key);  // its slot (key: the place, bit 31 for the ARM7), or null when the table is full

struct PerfIn {
    int was;
    explicit PerfIn(int part) : was(perf_to(part)) {}
    ~PerfIn() { perf_to(was); }
};

