// ndskit runtime — the ARM9 and the ARM7 as seen by recompiled code.
//
// Recompiled functions have the signature `void f_XXXXXXXX(ArmContext& c)`
// (ARM code) or `t_XXXXXXXX` (Thumb), one namespace per program. They touch
// guest state only through this header: registers and flags in ArmContext,
// memory through ld*/st* (little-endian, as the host: main RAM, the TCMs and
// the ARM7's WRAM as host arrays, everything else through nds_io_*), and a
// few out-of-line services (calls through registers, safe points, modes,
// CP15, SWI).
//
// Semantics are ndskit/armemu.py's, instruction for instruction: the
// self-test (runtime/selftest.cpp) holds the two together.
//
// This header is the recompiled code's whole view of the runtime: its ABI. Every game's code is
// compiled against it, so a change here, even a comment, compiles every game again. What only the
// runtime itself needs lives in rt.h.
#pragma once
#include <cstddef>
#include <cstdint>
#include <cstring>

#define ARM_UNLIKELY(x) __builtin_expect(!!(x), 0)
#define ARM_LIKELY(x) __builtin_expect(!!(x), 1)
#define ARM_INLINE static inline __attribute__((always_inline))
#define ARM_APART __attribute__((noinline))
// Hardly ever called: the compiler may put the way there apart from the code around it (-freorder-blocks-and-partition).
#define ARM_COLD __attribute__((cold))

// Banks of r13/r14 and the SPSR: user/system, FIQ, IRQ, supervisor, abort, undefined.
enum { ARM_BANK_USR, ARM_BANK_FIQ, ARM_BANK_IRQ, ARM_BANK_SVC, ARM_BANK_ABT, ARM_BANK_UND, ARM_NBANKS };

struct ArmContext {
    uint32_t r[16];                     // r[15] unused: recompiled code knows its pc
    uint32_t n, z, c, v, q;             // the CPSR's flags, one field each
    uint32_t i, f, mode;                // its control bits (T is the function's own)
    uint32_t pc;                        // where the last return or jump went (bit 0: Thumb)
    int32_t  budget;                    // safe points left before arm_poll
    int      cpu;                       // 9 or 7
    uint32_t bank[ARM_NBANKS][2];       // r13, r14 of the banks not in use
    uint32_t fiq_other[5];              // r8-r12 of the other side of FIQ
    uint32_t spsr[ARM_NBANKS];
    uint32_t irq;                       // an interrupt is pending (IME, IE & IF): the runtime keeps it
};

typedef void (*ArmFunc)(ArmContext&);

// A program's recompiled code: its segments as they lie in memory where
// they run (to recognise them), and its entries sorted by key (the address,
// bit 0 set for Thumb).
struct ArmFuncEntry { uint32_t key; ArmFunc fn; };
enum { ARM_SEG_PROGRAM = 0, ARM_SEG_COPIED = 1, ARM_SEG_OVERLAY = 2, ARM_SEG_LOADED = 3 };
// kind: ARM_SEG_*; copied: put there at run time; loaded: the program as the cartridge
// loads it, compressed, before its crt0 decompresses it in place (not code)
struct ArmSegment { uint32_t base, size, crc, kind; };
struct ArmRange { uint32_t base, size; };
enum ArmValid : uint8_t { ARM_UNKNOWN, ARM_THERE, ARM_GONE };
struct ArmModule {
    const char* name;
    int cpu;
    const ArmSegment* segs;
    uint32_t nsegs;
    const ArmFuncEntry* funcs;
    uint32_t nfuncs;
    const uint32_t* landings;           // return addresses of calls to a context save or to setjmp (sorted keys)
    uint32_t nlandings;
    int overlay;                        // an overlay's module (its one segment is where it loads), or -1
    // What each function was built from: funcs[i] runs recompiled only while the bytes of
    // ranges[first[i]] to ranges[first[i + 1]] (its code, and the literals folded into it) have
    // the crc32 crcs[i]. valid[i] keeps the answer (ArmValid), from the first call until a store
    // into those bytes; every function asks it as it is entered (ARM_GUARD), however it is
    // reached. What does not match is another overlay's function, or is interpreted.
    const ArmRange* ranges;
    const uint32_t* first;
    const uint32_t* crcs;
    uint8_t* valid;
    // Code the program copies elsewhere before it runs it, to a place it chooses as it runs: how far that is from where
    // the code was looked at; its addresses above (segs, funcs, landings, ranges) are kept where it is now by the
    // runtime (core.cpp, move_to). Null: the code is where it was built for.
    uint32_t* moved;
    const uint32_t* saves = nullptr;    // the landings where a thread's context was saved (sorted keys)
    uint32_t nsaves = 0;
};
// In such code, what the guards below ask instead of `valid` and call instead of arm_resumed and arm_returned (they are
// names of each function's own there): a call that began before the code was found elsewhere is no longer where the
// module says, and goes on from what lies where it is.
struct ArmMoved {
    const uint8_t* valid;
    const uint32_t& moved;
    uint32_t began;
    uint8_t operator[](uint32_t i) const { return moved == began ? valid[i] : (uint8_t)ARM_UNKNOWN; }
};

// A return that went to a landing of the active module, not to the call's
// own address: a saved context was loaded. The runtime throws it; the
// functions holding the landing catch it around their calls and go on there.
struct ArmUnwind { uint32_t pc; };
// Held by a call that waits for landings (its function's list), while it runs: an unwind goes only to one that waits.
struct ArmLanding {
    int cpu;
    ArmLanding(ArmContext& c, const uint32_t* list, uint32_t n);
    ~ArmLanding();
};

// ---- memory -------------------------------------------------------------------------
// One array, so that a store finds its page's watch by the host address alone, whichever CPU
// writes and through whichever repetition. (8 bytes and more after each: a word read at the
// last byte stays inside.)
enum : uint32_t { NDS_MAIN = 0, NDS_ITCM = 0x400100, NDS_DTCM = 0x408200, NDS_WRAM7 = 0x40C300, NDS_SWRAM = 0x41C400,
                  NDS_MEM = 0x424500 };
extern uint8_t g_mem[NDS_MEM];
static uint8_t* const g_main = g_mem + NDS_MAIN;    // 4 MiB at 0x02000000, repeated to 0x02FFFFFF
static uint8_t* const g_itcm = g_mem + NDS_ITCM;    // ARM9: 32 KiB, repeated from 0 to 0x01FFFFFF
static uint8_t* const g_dtcm = g_mem + NDS_DTCM;    // ARM9: 16 KiB at g_dtcm_base, over everything else
static uint8_t* const g_wram7 = g_mem + NDS_WRAM7;  // ARM7: 64 KiB at 0x03800000, repeated to 0x03FFFFFF
static uint8_t* const g_swram = g_mem + NDS_SWRAM;  // shared WRAM, 32 KiB: the ARM7's over 0x03000000-0x037FFFFF
                                                    // (WRAMCNT = 3, as the SDK's boot leaves it)
extern uint32_t g_dtcm_base;
extern uint32_t g_dtcm_size;            // 0x4000 while CP15 enables the DTCM, else 0
// How much of main RAM, from 0x02000000 on and before its first repetition, the ARM9 sees with no DTCM over any of it (the
// SDK's lies past it, in a repetition: all 4 MiB): in bytes, halfwords and words, for one comparison to answer (below).
// Set together with the DTCM's place, by nds_set_dtcm alone.
extern uint32_t g_main_plain[3];
void nds_set_dtcm(uint32_t base, uint32_t size);
// A store watch (a debugging aid): every store into [g_watch_lo, +g_watch_len) is reported.
extern uint32_t g_watch_lo, g_watch_len;
void nds_watch_hit(int cpu, uint32_t a, uint32_t v, int size);
// NDS_NO_DEBUG (a build for playing): without the store watch and the calls' trace,
// which are tested at every store and every function's entry.
#ifdef NDS_NO_DEBUG
#define NDS_WATCH(cond, cpu, a, v, size) do { } while (0)
#else
#define NDS_WATCH(cond, cpu, a, v, size) do { if (ARM_UNLIKELY(cond)) nds_watch_hit(cpu, a, v, size); } while (0)
#endif
// The pages of 256 bytes that hold bytes of a function whose state is known: a store there asks
// whether it changes one (core.cpp).
extern uint8_t g_code_page[NDS_MEM >> 8];
ARM_COLD void nds_code_written(uint32_t at, uint32_t n);          // offsets in g_mem
static inline void nds_stored(const uint8_t* p, uint32_t n) {
    const uint32_t at = (uint32_t)(p - g_mem);
    if (ARM_UNLIKELY(g_code_page[at >> 8])) nds_code_written(at, n);
}
uint32_t nds_io_read(int cpu, uint32_t a, int size);    // everything else (core.cpp)
void     nds_io_write(int cpu, uint32_t a, uint32_t v, int size);

template <int CPU> static inline uint8_t* nds_fast(uint32_t a) {
    if (CPU == 9) {
        if (a - g_dtcm_base < g_dtcm_size) return g_dtcm + (a - g_dtcm_base);
        if (a < 0x02000000u) return g_itcm + (a & 0x7FFFu);
    }
    if (a >> 24 == 0x02) return g_main + (a & 0x3FFFFFu);
    if (CPU == 7 && a >> 23 == 7) return g_wram7 + (a & 0xFFFFu);
    if (CPU == 7 && a >> 23 == 6) return g_swram + (a & 0x7FFFu);
    return nullptr;
}

// NDS_CHECKED (a build for tests): the first calls of each function run twice, interpreted and then
// recompiled, from the same state, and what they leave is compared (core.cpp, arm_checked). What
// cannot be taken back (the hardware, time) ends the trial: ArmTrial.
struct ArmTrial {};
#ifdef NDS_CHECKED
extern int g_arm_trial, g_arm_checking;       // in a trial now; trials wanted (1: of each function's 1st, 10th, 100th and 1000th call; 2: of every one)
extern uint64_t g_arm_interpreted;             // instructions the interpreter ran
void nds_journal(const uint8_t* p, uint32_t n);
#define NDS_JOURNAL(p, n) do { if (ARM_UNLIKELY(g_arm_trial)) nds_journal(p, n); } while (0)
#define ARM_NO_TRIAL() do { if (ARM_UNLIKELY(g_arm_trial)) throw ArmTrial{}; } while (0)
// Code made with nds-core's --blocks: in a trial each basic block's start tells its state, recompiled and interpreted, and
// the first block that leaves something else is named (core.cpp). `flags`: those something still reads (N 1, Z 2, C 4, V 8).
void arm_block(const ArmContext& c, uint32_t which, uint32_t key, uint32_t flags);
struct ArmBlocks {                            // where the blocks of a module's functions begin: of the i-th, at[first[i]] on
    const ArmModule* m;
    const uint32_t *at, *first;
    const ArmBlocks* next;
    ArmBlocks(const ArmModule* m, const uint32_t* at, const uint32_t* first, const ArmBlocks*);
};
#else
#define NDS_JOURNAL(p, n) do { } while (0)
#define ARM_NO_TRIAL() do { } while (0)
#endif

// Most of what a game reads and writes is main RAM: that is looked at first, in place, and all the rest is a call. Where in
// it, in units of 1 << UNIT bytes: an address below it, past its plain part or not aligned comes out too large.
template <int CPU, int UNIT> ARM_INLINE bool nds_plain(uint32_t a, uint32_t& at) {
    const uint32_t o = a - 0x02000000u;
    if (__builtin_constant_p(o) && o >= 0x400000u) return false;    // (an address known to be elsewhere: nothing to ask)
    at = UNIT ? o >> UNIT | o << (32 - UNIT) : o;
    return ARM_LIKELY(at < (CPU == 9 ? g_main_plain[UNIT] : 0x400000u >> UNIT));
}

// Aligned accesses (callers align: words to 4, halfwords to 2).
template <int CPU> ARM_APART uint32_t nds_ld8_far(uint32_t a) {
    if (uint8_t* p = nds_fast<CPU>(a)) return *p;
    return nds_io_read(CPU, a, 1) & 0xFFu;
}
template <int CPU> ARM_APART uint32_t nds_ld16_far(uint32_t a) {
    uint16_t v;
    if (uint8_t* p = nds_fast<CPU>(a)) { std::memcpy(&v, p, 2); return v; }
    return nds_io_read(CPU, a, 2) & 0xFFFFu;
}
template <int CPU> ARM_APART uint32_t nds_ld32_far(uint32_t a) {
    uint32_t v;
    if (uint8_t* p = nds_fast<CPU>(a)) { std::memcpy(&v, p, 4); return v; }
    return nds_io_read(CPU, a, 4);
}
template <int CPU> ARM_APART void nds_st8_far(uint32_t a, uint32_t v) {
    NDS_WATCH(a - g_watch_lo < g_watch_len, CPU, a, v & 0xFFu, 1);
    if (uint8_t* p = nds_fast<CPU>(a)) { NDS_JOURNAL(p, 1); *p = (uint8_t)v; nds_stored(p, 1); }
    else nds_io_write(CPU, a, v & 0xFFu, 1);
}
template <int CPU> ARM_APART void nds_st16_far(uint32_t a, uint32_t v) {
    NDS_WATCH(a - g_watch_lo < g_watch_len, CPU, a, v & 0xFFFFu, 2);
    uint16_t w = (uint16_t)v;
    if (uint8_t* p = nds_fast<CPU>(a)) { NDS_JOURNAL(p, 2); std::memcpy(p, &w, 2); nds_stored(p, 2); }
    else nds_io_write(CPU, a, v & 0xFFFFu, 2);
}
template <int CPU> ARM_APART void nds_st32_far(uint32_t a, uint32_t v) {
    NDS_WATCH(a - g_watch_lo + 3 < g_watch_len + 3, CPU, a, v, 4);
    if (uint8_t* p = nds_fast<CPU>(a)) { NDS_JOURNAL(p, 4); std::memcpy(p, &v, 4); nds_stored(p, 4); }
    else nds_io_write(CPU, a, v, 4);
}

template <int CPU> ARM_INLINE uint32_t nds_ld8(uint32_t a) {
    uint32_t k;
    return nds_plain<CPU, 0>(a, k) ? g_main[k] : nds_ld8_far<CPU>(a);
}
template <int CPU> ARM_INLINE uint32_t nds_ld16(uint32_t a) {
    uint32_t k;
    uint16_t v;
    if (nds_plain<CPU, 1>(a, k)) { std::memcpy(&v, g_main + 2 * (size_t)k, 2); return v; }
    return nds_ld16_far<CPU>(a);
}
template <int CPU> ARM_INLINE uint32_t nds_ld32(uint32_t a) {
    uint32_t k, v;
    if (nds_plain<CPU, 2>(a, k)) { std::memcpy(&v, g_main + 4 * (size_t)k, 4); return v; }
    return nds_ld32_far<CPU>(a);
}
// (the store watch, and the journal of a trial, are the far ones' work)
#if defined(NDS_NO_DEBUG) && !defined(NDS_CHECKED)
template <int CPU> ARM_INLINE void nds_st8(uint32_t a, uint32_t v) {
    uint32_t k;
    if (nds_plain<CPU, 0>(a, k)) { g_main[k] = (uint8_t)v; nds_stored(g_main + k, 1); }
    else nds_st8_far<CPU>(a, v);
}
template <int CPU> ARM_INLINE void nds_st16(uint32_t a, uint32_t v) {
    uint32_t k;
    const uint16_t w = (uint16_t)v;
    if (nds_plain<CPU, 1>(a, k)) { std::memcpy(g_main + 2 * (size_t)k, &w, 2); nds_stored(g_main + 2 * (size_t)k, 2); }
    else nds_st16_far<CPU>(a, v);
}
template <int CPU> ARM_INLINE void nds_st32(uint32_t a, uint32_t v) {
    uint32_t k;
    if (nds_plain<CPU, 2>(a, k)) { std::memcpy(g_main + 4 * (size_t)k, &v, 4); nds_stored(g_main + 4 * (size_t)k, 4); }
    else nds_st32_far<CPU>(a, v);
}
#else
template <int CPU> ARM_INLINE void nds_st8(uint32_t a, uint32_t v) { nds_st8_far<CPU>(a, v); }
template <int CPU> ARM_INLINE void nds_st16(uint32_t a, uint32_t v) { nds_st16_far<CPU>(a, v); }
template <int CPU> ARM_INLINE void nds_st32(uint32_t a, uint32_t v) { nds_st32_far<CPU>(a, v); }
#endif

// Blocks of n words at a (aligned: ldm, stm, push, pop). All in one memory held here: one copy, and one look at
// whether code lies there; otherwise word by word, as single transfers.
template <int CPU> ARM_INLINE uint8_t* nds_fast_block(uint32_t a, uint32_t n) {
    // (the ARM9's stack is in its DTCM, most else in main RAM: all of it in the one or in the other, with one look)
    if (CPU == 9) {
        const uint32_t d = a - g_dtcm_base, k = a - 0x02000000u;
        if (d < g_dtcm_size && d + 4 * n <= g_dtcm_size) return g_dtcm + d;
        if (k < g_main_plain[0] && k + 4 * n <= g_main_plain[0]) return g_main + k;
    }
    uint8_t* p = nds_fast<CPU>(a);
    return p && nds_fast<CPU>(a + 4 * n - 4) == p + 4 * n - 4 ? p : nullptr;
}
static inline void nds_stored_block(const uint8_t* p, uint32_t n) {
    const uint32_t at = (uint32_t)(p - g_mem), end = at + n - 1;
    if (ARM_UNLIKELY(g_code_page[at >> 8])) nds_code_written(at, (end >> 8 == at >> 8 ? end + 1 : (at | 0xFFu) + 1) - at);
    if (ARM_UNLIKELY(end >> 8 != at >> 8 && g_code_page[end >> 8])) nds_code_written(end & ~0xFFu, (end & 0xFFu) + 1);
}
void nds_stm_slow(int cpu, uint32_t a, const uint32_t* w, uint32_t n);
template <int CPU> ARM_INLINE void nds_ldm_words(uint32_t a, uint32_t* w, uint32_t n) {
    if (const uint8_t* p = nds_fast_block<CPU>(a, n)) { std::memcpy(w, p, 4 * n); return; }
    for (uint32_t k = 0; k < n; ++k) w[k] = nds_ld32<CPU>(a + 4 * k);
}
template <int CPU> ARM_INLINE void nds_stm_words(uint32_t a, const uint32_t* w, uint32_t n) {
#ifndef NDS_NO_DEBUG
    if (!g_watch_len)
#endif
    if (uint8_t* p = nds_fast_block<CPU>(a, n)) {
        for (uint32_t k = 0; k < n; ++k) NDS_JOURNAL(p + 4 * k, 4);
        std::memcpy(p, w, 4 * n);
        nds_stored_block(p, 4 * n);
        return;
    }
    nds_stm_slow(CPU, a, w, n);                     // word by word (core.cpp)
}
// One function for each number of words, the same one for all the program's files: not a copy of it in each of them.
template <int CPU, uint32_t N> ARM_APART void nds_ldm_n(uint32_t a, uint32_t* w) { nds_ldm_words<CPU>(a, w, N); }
template <int CPU, uint32_t N> ARM_APART void nds_stm_n(uint32_t a, const uint32_t* w) { nds_stm_words<CPU>(a, w, N); }
template <int CPU> ARM_APART void nds_ldm_any(uint32_t a, uint32_t* w, uint32_t n) { nds_ldm_words<CPU>(a, w, n); }
template <int CPU> ARM_APART void nds_stm_any(uint32_t a, const uint32_t* w, uint32_t n) { nds_stm_words<CPU>(a, w, n); }
#define NDS_EACH_COUNT(X) X(1) X(2) X(3) X(4) X(5) X(6) X(7) X(8) X(9) X(10) X(11) X(12) X(13) X(14) X(15) X(16)
template <int CPU> ARM_INLINE void nds_ldm(uint32_t a, uint32_t* w, uint32_t n) {
#define X(N) if (__builtin_constant_p(n) && n == N) return nds_ldm_n<CPU, N>(a, w);
    NDS_EACH_COUNT(X)
#undef X
    nds_ldm_any<CPU>(a, w, n);
}
template <int CPU> ARM_INLINE void nds_stm(uint32_t a, const uint32_t* w, uint32_t n) {
#define X(N) if (__builtin_constant_p(n) && n == N) return nds_stm_n<CPU, N>(a, w);
    NDS_EACH_COUNT(X)
#undef X
    nds_stm_any<CPU>(a, w, n);
}

static inline uint32_t arm_ror(uint32_t v, uint32_t n) {
    n &= 31;
    return n ? v >> n | v << (32 - n) : v;
}

// What the generated code of each CPU calls: `using namespace nds9;` (or 7).
// ldr32 is a word load at any address (the aligned word, rotated); ldrh and
// ldrsh at an odd address read the aligned halfword on the ARM9, and on the
// ARM7 rotate it (ldrh) or read the signed byte (ldrsh).
// (At -O1 the compiler leaves each a function of its own that is called, main RAM looked at first in it. In place, a game's
// code is half as large again and slower for it: it does not fit the console's instruction cache as it is.)
template <int CPU> ARM_APART uint32_t nds_ldr32_far(uint32_t a) {
    if (ARM_LIKELY(!(a & 3u))) return nds_ld32_far<CPU>(a);
    return arm_ror(nds_ld32_far<CPU>(a & ~3u), (a & 3u) * 8);
}
#define NDS_CPU_ACCESSORS(CPU)                                                                       \
    namespace nds##CPU {                                                                             \
    static inline uint32_t ld8(uint32_t a) { return nds_ld8<CPU>(a); }                               \
    static inline uint32_t ld16(uint32_t a) { return nds_ld16<CPU>(a); }                             \
    static inline uint32_t ld32(uint32_t a) { return nds_ld32<CPU>(a); }                             \
    static inline void st8(uint32_t a, uint32_t v) { nds_st8<CPU>(a, v); }                           \
    static inline void st16(uint32_t a, uint32_t v) { nds_st16<CPU>(a, v); }                         \
    static inline void st32(uint32_t a, uint32_t v) { nds_st32<CPU>(a, v); }                         \
    static inline uint32_t ldr32(uint32_t a) {                                                       \
        uint32_t k, v;                                                                               \
        if (nds_plain<CPU, 2>(a, k)) { std::memcpy(&v, g_main + 4 * (size_t)k, 4); return v; }       \
        return nds_ldr32_far<CPU>(a);                                                                \
    }                                                                                                \
    static inline uint32_t ldrh(uint32_t a) {                                                        \
        if (CPU == 9 || !(a & 1)) return nds_ld16<CPU>(a & ~1u);                                     \
        return arm_ror(nds_ld16<CPU>(a & ~1u), 8);                                                   \
    }                                                                                                \
    static inline uint32_t ldrsh(uint32_t a) {                                                       \
        if (CPU == 9 || !(a & 1)) return (uint32_t)(int16_t)nds_ld16<CPU>(a & ~1u);                  \
        return (uint32_t)(int8_t)nds_ld8<CPU>(a);                                                    \
    }                                                                                                \
    ARM_INLINE void ldm(uint32_t a, uint32_t* w, uint32_t n) { nds_ldm<CPU>(a, w, n); }              \
    ARM_INLINE void stm(uint32_t a, const uint32_t* w, uint32_t n) { nds_stm<CPU>(a, w, n); }        \
    }
NDS_CPU_ACCESSORS(9)
NDS_CPU_ACCESSORS(7)


// ---- the shifter -------------------------------------------------------------------
// By a register: the amount is the bottom byte of Rs (0-255).
static inline uint32_t arm_lsl(uint32_t v, uint32_t n) { return n < 32 ? v << n : 0; }
static inline uint32_t arm_lsr(uint32_t v, uint32_t n) { return n < 32 ? v >> n : 0; }
static inline uint32_t arm_asr(uint32_t v, uint32_t n) { return (uint32_t)((int32_t)v >> (n < 32 ? n : 31)); }
// ... and the carry out, into cy (left alone for an amount of 0)
static inline uint32_t arm_lsl_c(uint32_t v, uint32_t n, uint32_t& cy) {
    if (n == 0) return v;
    if (n < 32) { cy = v >> (32 - n) & 1; return v << n; }
    cy = n == 32 ? v & 1 : 0;
    return 0;
}
static inline uint32_t arm_lsr_c(uint32_t v, uint32_t n, uint32_t& cy) {
    if (n == 0) return v;
    if (n < 32) { cy = v >> (n - 1) & 1; return v >> n; }
    cy = n == 32 ? v >> 31 : 0;
    return 0;
}
static inline uint32_t arm_asr_c(uint32_t v, uint32_t n, uint32_t& cy) {
    if (n == 0) return v;
    if (n < 32) { cy = v >> (n - 1) & 1; return (uint32_t)((int32_t)v >> n); }
    cy = v >> 31;
    return (uint32_t)((int32_t)v >> 31);
}
static inline uint32_t arm_ror_c(uint32_t v, uint32_t n, uint32_t& cy) {
    if (n == 0) return v;
    v = arm_ror(v, n);
    cy = v >> 31;
    return v;
}

// ---- saturating arithmetic (ARMv5TE) -------------------------------------------------
static inline uint32_t arm_sat(ArmContext& c, int64_t x) {
    if (x > INT32_MAX) { c.q = 1; return (uint32_t)INT32_MAX; }
    if (x < INT32_MIN) { c.q = 1; return (uint32_t)INT32_MIN; }
    return (uint32_t)x;
}
static inline uint32_t arm_qadd(ArmContext& c, uint32_t m, uint32_t n) {
    return arm_sat(c, (int64_t)(int32_t)m + (int32_t)n);
}
static inline uint32_t arm_qsub(ArmContext& c, uint32_t m, uint32_t n) {
    return arm_sat(c, (int64_t)(int32_t)m - (int32_t)n);
}
static inline uint32_t arm_qdadd(ArmContext& c, uint32_t m, uint32_t n) {
    return arm_sat(c, (int64_t)(int32_t)m + (int32_t)arm_sat(c, 2 * (int64_t)(int32_t)n));
}
static inline uint32_t arm_qdsub(ArmContext& c, uint32_t m, uint32_t n) {
    return arm_sat(c, (int64_t)(int32_t)m - (int32_t)arm_sat(c, 2 * (int64_t)(int32_t)n));
}

// ---- the status registers ----------------------------------------------------------
static inline uint32_t arm_get_cpsr(const ArmContext& c) {
    return c.n << 31 | c.z << 30 | c.c << 29 | c.v << 28 | c.q << 27 | c.i << 7 | c.f << 6 | c.mode;
}
void arm_set_mode(ArmContext& c, uint32_t mode);         // switches the banked registers (core.cpp)
// msr cpsr_<fields>: mask c=1, x=2, s=4, f=8; in user mode only the flags change.
static inline void arm_set_cpsr(ArmContext& c, uint32_t v, uint32_t mask) {
    if (mask & 8) {
        c.n = v >> 31; c.z = v >> 30 & 1; c.c = v >> 29 & 1; c.v = v >> 28 & 1;
        if (c.cpu == 9) c.q = v >> 27 & 1;
    }
    if (mask & 1 && c.mode != 0x10) {
        c.i = v >> 7 & 1; c.f = v >> 6 & 1;
        arm_set_mode(c, (v & 0x1F) | 0x10);
        if (c.irq && !c.i) c.budget = 0;    // unmasked with one pending: taken at the next safe point
    }
}
static inline void arm_set_nzcv(ArmContext& c, uint32_t v) {
    c.n = v >> 31; c.z = v >> 30 & 1; c.c = v >> 29 & 1; c.v = v >> 28 & 1;
}
uint32_t arm_get_spsr(const ArmContext& c);              // the CPSR in user and system mode
void     arm_set_spsr(ArmContext& c, uint32_t v, uint32_t mask);
// subs pc, lr, #n / ldm ..., {..., pc}^: CPSR = SPSR, then c.pc = target in the restored state
// (arm_restore_cpsr); the services decide where that goes (another thread's context)
void     arm_restore_cpsr(ArmContext& c, uint32_t target);
void     arm_exception_return(ArmContext& c, uint32_t target);
uint32_t arm_user_reg(const ArmContext& c, int n);       // ldm/stm with ^
void     arm_set_user_reg(ArmContext& c, int n, uint32_t v);

// The address a bx/blx (or, on the ARMv5, a load into pc) goes to: bit 0 the mode.
static inline uint32_t arm_iw(uint32_t x) { return x & 1u ? x : x & ~3u; }

// ---- services provided by the runtime ------------------------------------------------
void     arm_call(ArmContext& c, uint32_t key);          // a call through a register: an entry, or not
void     arm_jump(ArmContext& c, uint32_t key);          // a jump: an entry is called; elsewhere is a return
void     arm_poll(ArmContext& c);                        // the budget is spent: time, interrupts
void     arm_swi(ArmContext& c, uint32_t num, uint32_t ret);
void     arm_undefined(ArmContext& c, uint32_t pc);
uint32_t arm_cp15_read(ArmContext& c, int op1, int crn, int crm, int op2);
void     arm_cp15_write(ArmContext& c, int op1, int crn, int crm, int op2, uint32_t v);
ARM_COLD void arm_bad_return(ArmContext& c, uint32_t expected);   // a return went elsewhere
void     arm_call_unknown(ArmContext& c, uint32_t key);  // services: a call to a non-entry
void     arm_context_saved(ArmContext& c);               // a context save returned (its caller's sp)
// A change of the game's own from one of its coroutines to another (recomp's discover::exchange), all done but its return to
// c.pc: the one left had this sp and lr, and `at` is where its sp was put (0: nowhere, it is over). Comes back when that one is
// gone back to.
void     arm_exchange(ArmContext& c, uint32_t sp, uint32_t lr, uint32_t at);
// Run the guest code at `key` (bit 0: Thumb) from memory as it is now, until it
// returns to lr as it was at the call (c.pc then holds where it went): code no
// module holds (decrypted or copied at run time) or the emitter could not take.
void     arm_interpret(ArmContext& c, uint32_t key);   // (interp.cpp)
void     arm_interpret_to(ArmContext& c, uint32_t key, uint32_t exit);  // from key until control comes to exit
// The same for code in the place [lo, hi) of a function: a jump through a register out of there to
// no entry is its return, wherever lr points by then (c.pc says where; the caller's ARM_RET decides).
void     arm_interpret_in(ArmContext& c, uint32_t key, uint32_t lo, uint32_t hi);
#ifdef NDS_CHECKED
extern bool g_arm_own_return, g_arm_unwound;                            // where the interpreter ended, the code itself had set lr to
bool     arm_check_replay(const char* path);             // a call kept because it differed (in NDS_OUT), run and compared again
#endif

// A safe point: backward jumps, calls, and an msr that may unmask interrupts.
#define ARM_POLL(c) do { if (ARM_UNLIKELY(--(c).budget < 0)) arm_poll(c); } while (0)
// At each function's entry: when the runtime traces calls (a debugging aid), it
// is told; otherwise one predictable branch.
extern int g_arm_trace;
void arm_trace_enter(ArmContext& c, uint32_t key);
#ifdef NDS_NO_DEBUG
#define ARM_ENTER(c, k) do { } while (0)
#else
#define ARM_ENTER(c, k) do { if (ARM_UNLIKELY(g_arm_trace)) arm_trace_enter(c, k); } while (0)
#endif
// Each function's first act: is what it was built from in memory? When it is not, what is there runs instead.
// Which function that is goes as one number, the module's `here` and i: an address would be kept in a register
// all through the function, for a call that is hardly ever made.
ARM_COLD bool arm_replaced(ArmContext& c, uint32_t which);
#ifdef NDS_CHECKED
bool arm_checked(ArmContext& c, uint32_t which);    // run twice and compared: done
#define ARM_CHECKED(c, i) || arm_checked(c, here | (i))
#else
#define ARM_CHECKED(c, i)
#endif
// NDS_PROFILE (a build that measures the game): the function each CPU is in, sampled at its safe points, and how
// often each function is entered, each target of a call through a register reached, each place interpreted
// (core.cpp; written by nds_profile_write). `which` is a module's `here` and the function's place, bit 31 the ARM7.
#ifdef NDS_PROFILE
extern uint32_t g_prof_at[2];
extern int64_t g_prof_interp[2];                          // the place the interpreter runs, or -1
void nds_prof_call(uint32_t which);
void nds_prof_sample(int cpu, uint32_t weight);
void nds_prof_interpreted(int cpu, uint32_t key);
void nds_prof_stale(int cpu, uint32_t key);
void nds_prof_bad_return(int cpu, uint32_t pc, uint32_t expected);
#define ARM_PROF(c, i) do { const uint32_t w_ = here | (i) | (uint32_t)((c).cpu == 7) << 31; g_prof_at[(c).cpu == 7] = w_; nds_prof_call(w_); } while (0)
#define ARM_PROF_BACK(c, i) (g_prof_at[(c).cpu == 7] = here | (i) | (uint32_t)((c).cpu == 7) << 31)
#else
#define ARM_PROF(c, i) do { } while (0)
#define ARM_PROF_BACK(c, i) do { } while (0)
#endif
#define ARM_GUARD(c, i) do { ARM_PROF(c, i); if ((ARM_UNLIKELY(valid[i] != ARM_THERE) && arm_replaced(c, here | (i))) ARM_CHECKED(c, i)) return; } while (0)
// A call by hand (lr set, then a jump) whose callee returned for its caller: an interrupt handler
// that is called with the BIOS's return address on the stack and pops it (Phantom Hourglass).
#define ARM_LEFT(c) do { if (ARM_UNLIKELY(((c).pc & 0xFFFFu) == 0x0290u && ((c).pc == 0x290u || (c).pc == 0xFFFF0290u))) return; } while (0)
// After a call: the callee's return must have come back here, and here must still be this function.
ARM_COLD bool arm_resumed(ArmContext& c, uint32_t which, uint32_t key);
ARM_COLD bool arm_returned(ArmContext& c, uint32_t which);        // ... at c.pc
ARM_COLD bool arm_moved_on(ArmContext& c, uint32_t which, uint32_t key, uint32_t began);     // moving code, its call begun with `moved` so
struct ArmResumed {
    const uint32_t &moved, &began;
    bool operator()(ArmContext& c, uint32_t which, uint32_t key) const { return moved == began ? arm_resumed(c, which, key) : arm_moved_on(c, which, key, began); }
};
struct ArmReturned {
    const uint32_t &moved, &began;
    bool operator()(ArmContext& c, uint32_t which) const { return moved == began ? arm_returned(c, which) : arm_moved_on(c, which, c.pc, began); }
};
#define ARM_STILL(c, i, key) do { if (ARM_UNLIKELY(valid[i] != ARM_THERE) && arm_resumed(c, here | (i), key)) return; } while (0)
#define ARM_RET(c, a, i) do { ARM_PROF_BACK(c, i); if (ARM_UNLIKELY((c).pc != (a))) arm_bad_return(c, a); if (ARM_UNLIKELY(valid[i] != ARM_THERE) && arm_returned(c, here | (i))) return; } while (0)
// A jump back to `key`, a safe point: a loop may be written over while it runs.
#define ARM_LOOP(c, i, key) do { if (ARM_UNLIKELY(--(c).budget < 0)) { arm_poll(c); ARM_STILL(c, i, key); } } while (0)

// ---- the runtime's view of the modules (core.cpp) --------------------------------------
// The generated modules.cpp lists every module of the build; one module per
// CPU is active, the one whose segments arm_identify finds in memory (rt.h).
extern const ArmModule* const g_arm_modules[];
extern const int g_arm_nmodules;
