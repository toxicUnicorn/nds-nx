// ndskit runtime — timers, DMA, IPC and the ARM9's maths unit.
//
// Timers count on the system clock (2 ticks) through their prescaler; their
// counters are worked out from the time when read, and an event at the next
// overflow raises the interrupt and feeds a count-up timer. DMA copies a
// whole transfer at once, when started (immediate, and the geometry FIFO's,
// which never fills here), at VBlank or HBlank, at the start of display
// (lines 2-193), a line's pixels for main memory display, or for each word
// the card has ready; a GBA cartridge's and the wireless's never start. The IPC registers are the two CPUs' SYNC nibbles and two FIFOs
// of 16 words, with their interrupts. The maths unit answers at once, with
// the results melonDS gives (division by zero included).
#include "nds.h"
#include "gxtrace.h"
#include <cmath>
#include <cstdio>
#include <algorithm>
#include <cstring>
#include <deque>

static int ci(int cpu) { return cpu == 9 ? 0 : 1; }

// ---- timers ---------------------------------------------------------------------------------
struct Timer { uint16_t reload, ctl, counter; uint64_t base; };
static Timer g_tm[2][4];
static const int kShift[4] = {0, 6, 8, 10};

static uint64_t period(const Timer& t) { return 2ull << kShift[t.ctl & 3]; }
static bool free_running(int n, const Timer& t) { return (t.ctl & 0x80) && !(n > 0 && (t.ctl & 4)); }

static void schedule_timer(int cpu, int n);

// The counter moves on by `counts`; overflows raise the interrupt and feed the next timer.
static void advance(int cpu, int n, uint64_t counts) {
    Timer& t = g_tm[ci(cpu)][n];
    uint64_t v = t.counter + counts;
    if (v < 0x10000) { t.counter = (uint16_t)v; return; }
    uint64_t rest = v - 0x10000, span = 0x10000 - t.reload;
    uint64_t ov = 1 + rest / span;
    t.counter = (uint16_t)(t.reload + rest % span);
    if (t.ctl & 0x40) nds_irq_raise(cpu, 3 + n);
    if (n < 3) {
        Timer& u = g_tm[ci(cpu)][n + 1];
        if ((u.ctl & 0x84) == 0x84) advance(cpu, n + 1, ov);
    }
}

static void update(int cpu, int n, uint64_t now) {
    Timer& t = g_tm[ci(cpu)][n];
    if (!free_running(n, t) || now <= t.base) return;
    uint64_t p = period(t), counts = (now - t.base) / p;
    t.base += counts * p;
    if (counts) advance(cpu, n, counts);
}

// Whether anyone needs a timer's overflows as they come: its interrupt, or a count-up timer above that needs its
// own. The others are worked out when read (as melonDS does all): an event for each overflow of a fast timer nobody
// waits on would only cut the CPUs' time into slices of a few ticks.
static bool needed(int cpu, int n) {
    const Timer& t = g_tm[ci(cpu)][n];
    if (!(t.ctl & 0x80)) return false;
    if (t.ctl & 0x40) return true;
    return n < 3 && (g_tm[ci(cpu)][n + 1].ctl & 0x84) == 0x84 && needed(cpu, n + 1);
}

static void schedule_timer(int cpu, int n) {
    Timer& t = g_tm[ci(cpu)][n];
    int ev = (cpu == 9 ? EV_TIMER9 : EV_TIMER7) + n;
    if (!free_running(n, t) || !needed(cpu, n)) { nds_cancel(ev); return; }
    nds_schedule(ev, t.base + (0x10000ull - t.counter) * period(t));
}

template <int CPU, int N> static void timer_event(uint64_t when) {
    update(CPU, N, when);
    schedule_timer(CPU, N);
}

// A count-up timer moves with the ones below it: they come up to now first (their overflows land as events at
// a quantum's end, maybe after this read).
static void update_to(int cpu, int n, uint64_t now) {
    for (int k = 0; k <= n; ++k) update(cpu, k, now);
}

uint16_t timer_read(int cpu, int n) {
    update_to(cpu, n, nds_now());
    return g_tm[ci(cpu)][n].counter;
}

void timer_write(int cpu, int n, int half, uint16_t v) {
    Timer& t = g_tm[ci(cpu)][n];
    uint64_t now = nds_now();
    update_to(cpu, n, now);
    io_set16(cpu, 0x04000100u + 4 * n + 2 * half, v);
    if (half == 0) { t.reload = v; return; }
    bool was = t.ctl & 0x80;
    t.ctl = v & 0xC7;
    if (!was && (t.ctl & 0x80)) { t.counter = t.reload; t.base = now; }
    else if (free_running(n, t)) t.base = std::max(t.base, now - (now - t.base) % period(t));
    for (int k = n; k >= 0; --k) schedule_timer(cpu, k);   // (the ones below may now be needed, or no longer)
}

// ---- DMA ------------------------------------------------------------------------------------
struct Dma { uint32_t src, dst, count; bool on; };
static Dma g_dma[2][4];

static uint32_t dma_mode(int cpu, uint16_t ctl) { return cpu == 9 ? (ctl >> 11) & 7 : (ctl >> 12) & 3; }

// The word count: the ARM9's 21 bits (the control's low 5 above the 16), the ARM7's 14 (channel 3: 16); 0 the most.
static uint32_t dma_count(int cpu, int ch, uint16_t ctl) {
    uint32_t n = io_reg16(cpu, 0x040000B0u + 12 * ch + 8);
    if (cpu == 9) n |= (uint32_t)(ctl & 0x1F) << 16;
    uint32_t maxn = cpu == 9 ? 0x200000u : ch == 3 ? 0x10000u : 0x4000u;
    n &= maxn - 1;
    return n ? n : maxn;
}

// The ARM9's memory as its bus has it, where the DMA is: the ITCM and the DTCM are the CPU core's own, and not there
// (GBATEK, "DS Memory Control - Cache and TCM"). Main RAM goes on under the DTCM; below it nothing answers: a read gives
// 0, a write is lost. (A game that hands a null pointer to its copy routine would else lose the interrupt handler, which
// lies where the ITCM begins.)
static uint8_t* bus9_main(uint32_t a) { return a >> 24 == 0x02 ? g_main + (a & 0x3FFFFFu) : nullptr; }
template <class T> static T bus9_ld(uint32_t a) {
    T v = 0;
    if (const uint8_t* p = bus9_main(a)) std::memcpy(&v, p, sizeof v);
    else if (a >= 0x02000000u) v = (T)nds_io_read(9, a, sizeof v);
    return v;
}
template <class T> static void bus9_st(uint32_t a, T v) {
    [[maybe_unused]] const uint32_t more = sizeof v - 1;     // (a watch on any byte of it; 32 bits, as the addresses are)
    NDS_WATCH(a - g_watch_lo + more < g_watch_len + more, 9, a, v, (int)sizeof v);
    if (uint8_t* p = bus9_main(a)) { NDS_JOURNAL(p, sizeof v); std::memcpy(p, &v, sizeof v); nds_stored(p, sizeof v); }
    else if (a >= 0x02000000u) nds_io_write(9, a, v, sizeof v);
}

static void dma_run(int cpu, int ch) {
    Dma& d = g_dma[ci(cpu)][ch];
    // to the geometry engine: all of it the 3D's time, not one look at the clock a word
    PerfIn perf(cpu == 9 && (d.dst & 0x0FFFFE00u) == 0x04000400u ? PERF_3D : g_perf_part);
    uint32_t base = 0x040000B0u + 12 * ch;
    uint16_t ctl = io_reg16(cpu, base + 10);
    uint32_t unit = (ctl & 0x400) ? 4 : 2;
    int dctl = (ctl >> 5) & 3, sctl = (ctl >> 7) & 3;
    int32_t ds = dctl == 1 ? -(int32_t)unit : dctl == 2 ? 0 : (int32_t)unit;
    int32_t ss = sctl == 1 ? -(int32_t)unit : sctl == 2 ? 0 : (int32_t)unit;
    uint32_t s = d.src, t = d.dst;
    // the geometry FIFO's mode: 112 words at a time, as long as it is below half full; the rest when it is again
    // (gx_vblank), and the CPU goes on meanwhile
    const bool by_fifo = cpu == 9 && dma_mode(cpu, ctl) == 7;
    uint32_t i = 0;
    // (only where the slow path would reach gx_write: GXFIFO itself, nothing counting or watching)
    bool watched = false;
#ifndef NDS_NO_DEBUG
    watched = g_watch_lo != 0 || g_watch_len != 0;   // any watch at all (a 32-bit store looks 3 bytes ahead)
#endif
    if (cpu == 9 && unit == 4 && (t & 0xFFFFFFC0u) == 0x04000400u && (ds == 0 || (ds > 0 && (t & 0x3Fu) + 4 * d.count <= 0x40)) &&
        !g_count_io && !watched) {
        // to GXFIFO (most of a 3D game's DMA): each word straight to the geometry engine
#ifndef NDS_GX_TRACE
        if (ss == 4)                                // out of main RAM, one word after another: many at once
            for (uint32_t w[256]; i < d.count && (!by_fifo || gx_takes_dma());) {
                const uint32_t a = s & ~3u, n = std::min({d.count - i, by_fifo ? 112u : 256u, (0x400000u - (a & 0x3FFFFCu)) / 4});
                const uint8_t* p = bus9_main(a);
                if (!p) break;
                std::memcpy(w, p, n * 4);
                gx_fifo_block(w, n);
                i += n;
                s += n * 4;
            }
#endif
        for (; i < d.count; ++i, s += ss) {
            if (by_fifo && i % 112 == 0 && !gx_takes_dma()) break;
            GXT(gxt_dma_at(cpu, ch, s);)
            gx_fifo(bus9_ld<uint32_t>(s & ~3u));
        }
        t += (uint32_t)(ds * (int32_t)i);
    } else {
#ifndef NDS_GX_TRACE
    // out of main RAM or VRAM, or one value of it again and again, to main RAM, the palettes, VRAM or OAM: many at once
    if (cpu == 9 && ds == (int32_t)unit && (ss == ds || ss == 0) && (t - 0x05000000u < 0x03000000u || t >> 24 == 0x02) && !watched)
        for (alignas(4) uint8_t same[1024]; i < d.count;) {
            const uint32_t a = s & ~(unit - 1), to = t & ~(unit - 1);
            uint32_t n = std::min((d.count - i) * unit, 0x4000 - (to & 0x3FFF));
            const uint8_t* p = bus9_main(a);
            if (p) n = ss ? std::min(n, 0x400000u - (a & 0x3FFFFFu)) : n;
            else if (a >> 24 == 0x06 && !g_count_io && vram_page9(a).n == 1) {
                p = vram_page9(a).p[0] + (a & 0x3FFF);
                n = ss ? std::min(n, 0x4000 - (a & 0x3FFF)) : n;
            } else break;
            uint8_t* const main = bus9_main(to);
            if (main) n = std::min(n, 0x100 - (to & 0xFF));     // (code is looked for in 256 bytes at a time)
            if (ss) {
                // what it writes ahead of itself is read again: no further at once than the two are apart
                const uint8_t* const q = main ? main : to >> 24 == 0x06 && vram_page9(to).n == 1 ? vram_page9(to).p[0] + (to & 0x3FFF) : nullptr;
                if (q == p) break;
                if (q) n = std::min(n, (uint32_t)std::min<uintptr_t>(0x4000, (uintptr_t)q > (uintptr_t)p ? (uintptr_t)q - (uintptr_t)p : (uintptr_t)p - (uintptr_t)q));
            } else {
                n = std::min(n, (uint32_t)sizeof same);
                for (uint32_t k = 0; k < n; k += unit) std::memcpy(same + k, p, unit);
                p = same;
            }
            if (main) {
                for (uint32_t k = 0; k < n; k += unit) NDS_JOURNAL(main + k, unit);
                std::memcpy(main, p, n);
                nds_stored(main, n);
            } else if (!nds_mmio_bytes(to, p, n)) break;
            i += n / unit;
            t += n;
            if (ss) s += n;
        }
#endif
    for (; i < d.count; ++i) {
        if (by_fifo && i % 112 == 0 && !gx_takes_dma()) break;
        GXT(gxt_dma_at(cpu, ch, s);)
        if (unit == 4) {
            uint32_t v = cpu == 9 ? bus9_ld<uint32_t>(s & ~3u) : nds7::ld32(s & ~3u);
            cpu == 9 ? bus9_st<uint32_t>(t & ~3u, v) : nds7::st32(t & ~3u, v);
        } else {
            uint32_t v = cpu == 9 ? bus9_ld<uint16_t>(s & ~1u) : nds7::ld16(s & ~1u);
            cpu == 9 ? bus9_st<uint16_t>(t & ~1u, (uint16_t)v) : nds7::st16(t & ~1u, v);
        }
        s += ss; t += ds;
    }
    }
    GXT(gxt_dma_end();)
    d.src = s;
    if (i < d.count) { d.dst = t; d.count -= i; return; }
    d.dst = dctl == 3 ? io_reg(cpu, base + 4) : t;
    uint32_t mode = dma_mode(cpu, ctl);
    if ((ctl & 0x200) && mode != 0) {
        d.count = dma_count(cpu, ch, ctl);           // repeat: the count again
    } else {
        d.on = false;
        io_set16(cpu, base + 10, ctl & 0x7FFF);
    }
    if (ctl & 0x4000) nds_irq_raise(cpu, 8 + ch);
}

static uint32_t g_dma_modes[2][8];

void dma_coverage(FILE* f) {
    for (int c = 0; c < 2; ++c)
        for (int m = 0; m < 8; ++m)
            if (g_dma_modes[c][m]) std::fprintf(f, "%u dma ARM%d mode %d\n", g_dma_modes[c][m], c ? 7 : 9, m);
}

void dma_write(int cpu, int ch) {
    Dma& d = g_dma[ci(cpu)][ch];
    uint32_t base = 0x040000B0u + 12 * ch;
    uint16_t ctl = io_reg16(cpu, base + 10);
    if (!(ctl & 0x8000)) { d.on = false; return; }
    if (d.on) return;
    d.on = true;
    GXT(gxt_dma_set(cpu, ch);)
    d.src = io_reg(cpu, base) & (cpu == 9 ? 0x0FFFFFFFu : 0x07FFFFFFu);
    d.dst = io_reg(cpu, base + 4) & (cpu == 9 ? 0x0FFFFFFFu : 0x07FFFFFFu);
    d.count = dma_count(cpu, ch, ctl);
    uint32_t mode = dma_mode(cpu, ctl);
    ++g_dma_modes[cpu == 7][mode & 7];
    nds_trace("DMA%d.%d: %08X -> %08X, %u x %u, mode %u", cpu, ch, d.src, d.dst, d.count, (ctl & 0x400) ? 4 : 2, mode);
    // the rest wait: for VBlank (1), HBlank (ARM9 2), the display (ARM9 3, 4: dma_line), or for a GBA
    // cartridge or the wireless (ARM9 6, ARM7 3), which are not there: those never start
    if (mode == 0 || (cpu == 9 && mode == 7)) dma_run(cpu, ch);
    else if ((cpu == 9 && mode == 5) || (cpu == 7 && mode == 2)) { if (cart_word_ready(cpu)) dma_card(cpu); }
}

static void dma_stop(int cpu, int ch) {
    g_dma[ci(cpu)][ch].on = false;
    uint32_t at = 0x040000B0u + 12 * ch + 10;
    io_set16(cpu, at, io_reg16(cpu, at) & 0x7FFF);
}

void dma_line(int y) {
    for (int ch = 0; ch < 4; ++ch) {
        Dma& d = g_dma[0][ch];
        if (!d.on || dma_mode(9, io_reg16(9, 0x040000B0u + 12 * ch + 10)) != 3) continue;
        // start of display: lines 2-193, then it stops (as the GBA's video capture DMA, lines 2-161)
        if (y >= 2 && y < 194) dma_run(9, ch);
        else if (y == 194) dma_stop(9, ch);
    }
    if (y == 192)                                   // main memory display's DMA stops at VBlank (melonDS)
        for (int ch = 0; ch < 4; ++ch)
            if (g_dma[0][ch].on && dma_mode(9, io_reg16(9, 0x040000B0u + 12 * ch + 10)) == 4) dma_stop(9, ch);
    if (y >= 192) return;
    // main memory display: while the display reads the FIFO (engine A in that mode, or a capture
    // from it), the line's 256 pixels, 8 a transfer
    uint32_t disp = io_reg(9, 0x04000000u), cap = io_reg(9, 0x04000064u);
    if ((disp >> 16 & 3) != 3 && !(cap >> 31 && (cap >> 29 & 3) && (cap >> 25 & 1))) return;
    gpu2d_mmem_line(y);
    for (int ch = 0; ch < 4; ++ch) {
        Dma& d = g_dma[0][ch];
        for (int k = 0; k < 32 && d.on && dma_mode(9, io_reg16(9, 0x040000B0u + 12 * ch + 10)) == 4; ++k) dma_run(9, ch);
    }
}

void dma_event(int cpu, int mode) {
    for (int ch = 0; ch < 4; ++ch) {
        Dma& d = g_dma[ci(cpu)][ch];
        if (d.on && dma_mode(cpu, io_reg16(cpu, 0x040000B0u + 12 * ch + 10)) == (uint32_t)mode) dma_run(cpu, ch);
    }
}

void dma_card(int cpu) {
    uint32_t mode = cpu == 9 ? 5 : 2;
    for (int ch = 0; ch < 4; ++ch) {
        Dma& d = g_dma[ci(cpu)][ch];
        if (d.on && dma_mode(cpu, io_reg16(cpu, 0x040000B0u + 12 * ch + 10)) == mode) {
            // a transfer for each word the card has ready; one that takes no word from the card (its source is
            // not CARD_DATA_RD) leaves the word there and is not started again for it, as on the DS
            while (d.on && cart_word_ready(cpu)) {
                size_t left = cart_words_left();
                dma_run(cpu, ch);
                if (cart_words_left() == left) break;
            }
            return;
        }
    }
}

// ---- IPC ------------------------------------------------------------------------------------
static uint16_t g_sync[2];                          // each CPU's own bits: output nibble (8-11), IRQ enable (14)
static uint16_t g_fcnt[2];                          // each CPU's FIFO control: bits 2, 10, 14, 15
static std::deque<uint32_t> g_fifo[2];              // each CPU's send FIFO (the other's receive FIFO)
static uint32_t g_last[2];

static int other(int cpu) { return cpu == 9 ? 7 : 9; }

uint32_t ipc_read(int cpu, uint32_t addr, int size) {
    int me = ci(cpu), you = 1 - me;
    switch (addr & 0xFFFFFFu) {
    case 0x180: return (g_sync[you] >> 8 & 0xF) | (g_sync[me] & 0x4F00);
    case 0x184: {
        uint32_t v = g_fcnt[me] & 0xC404;
        if (g_fifo[me].empty()) v |= 1;
        if (g_fifo[me].size() >= 16) v |= 2;
        if (g_fifo[you].empty()) v |= 0x100;
        if (g_fifo[you].size() >= 16) v |= 0x200;
        return v;
    }
    case 0x100000: {
        (void)size;
        if (!(g_fcnt[me] & 0x8000)) return g_fifo[you].empty() ? g_last[me] : g_fifo[you].front();   // off: a look
        if (g_fifo[you].empty()) { g_fcnt[me] |= 0x4000; return g_last[me]; }
        uint32_t v = g_fifo[you].front();
        g_fifo[you].pop_front();
        g_last[me] = v;
        if (g_fifo[you].empty() && (g_fcnt[you] & 4)) nds_irq_raise(other(cpu), 17);
        return v;
    }
    }
    return 0;
}

void ipc_write(int cpu, uint32_t addr, uint32_t v, int size) {
    int me = ci(cpu), you = 1 - me;
    switch (addr & 0xFFFFFFu) {
    case 0x180:
        g_sync[me] = v & 0x4F00;
        if ((v & 0x2000) && (g_sync[you] & 0x4000)) nds_irq_raise(other(cpu), 16);
        return;
    case 0x184: {
        uint16_t old = g_fcnt[me];
        if (v & 8) g_fifo[me].clear();
        if (v & 0x4000) old &= ~0x4000;
        g_fcnt[me] = (old & 0x4000) | (v & 0x8404);
        if (!(old & 4) && (v & 4) && g_fifo[me].empty()) nds_irq_raise(cpu, 17);
        if (!(old & 0x400) && (v & 0x400) && !g_fifo[you].empty()) nds_irq_raise(cpu, 18);
        return;
    }
    case 0x188:
        if (size != 4) nds_once("ipc", size, "ARM%d: %d-byte write to IPCFIFOSEND", cpu, size);
        if (!(g_fcnt[me] & 0x8000)) return;
        if (g_fifo[me].size() >= 16) { g_fcnt[me] |= 0x4000; return; }
        g_fifo[me].push_back(v);
        if (g_fifo[me].size() == 1 && (g_fcnt[you] & 0x400)) nds_irq_raise(other(cpu), 18);
        return;
    }
}

// ---- the maths unit ---------------------------------------------------------------------------
static uint64_t rd64(uint32_t a) { return io_reg(9, a) | (uint64_t)io_reg(9, a + 4) << 32; }
static void wr64(uint32_t a, uint64_t v) { io_set(9, a, (uint32_t)v); io_set(9, a + 4, (uint32_t)(v >> 32)); }

static uint64_t isqrt(uint64_t v) {
    // (the double's own root is at most one off, for v itself is rounded to 53 bits: put right)
    uint64_t r = (uint64_t)std::sqrt((double)v);
    if (r > 0xFFFFFFFFull) r = 0xFFFFFFFFull;
    while (r * r > v) --r;
    while (r < 0xFFFFFFFFull && (r + 1) * (r + 1) <= v) ++r;
    return r;
}

// The results are worked out when one of the unit's registers is read, from what its registers hold then: a
// game writes a division's operands in up to four words, and only the last of the four divisions counted.
static bool g_div_due, g_sqrt_due;

void math_write(uint32_t addr) {
    uint32_t off = addr - 0x04000000u;
    if (off >= 0x280 && off < 0x2B0) g_div_due = true;
    else if (off >= 0x2B0 && off < 0x2C0) g_sqrt_due = true;
}

static void math_now(uint32_t off) {
    if (off >= 0x280 && off < 0x2B0) {
        uint32_t cnt = io_reg16(9, 0x04000280u);
        int mode = cnt & 3;
        int64_t num = (int64_t)rd64(0x04000290u), den = (int64_t)rd64(0x04000298u);
        int64_t q, r;
        if (mode == 0) {
            int32_t n = (int32_t)num, d = (int32_t)den;
            if (d == 0) { q = (int64_t)(uint32_t)(n < 0 ? 1 : -1) | (int64_t)(n < 0 ? 0xFFFFFFFF00000000ull : 0); r = n; }
            else if (n == INT32_MIN && d == -1) { q = 0x80000000ll; r = 0; }
            else { q = n / d; r = n % d; }
        } else {
            int64_t d = mode == 2 ? den : (int32_t)den;
            if (d == 0) { q = num < 0 ? 1 : -1; r = num; }
            else if (num == INT64_MIN && d == -1) { q = INT64_MIN; r = 0; }
            else { q = num / d; r = num % d; }
        }
        wr64(0x040002A0u, (uint64_t)q);
        wr64(0x040002A8u, (uint64_t)r);
        cnt = (cnt & 0x3) | (den == 0 ? 0x4000 : 0);
        io_set16(9, 0x04000280u, (uint16_t)cnt);
        return;
    }
    if (off >= 0x2B0 && off < 0x2C0) {
        uint32_t cnt = io_reg16(9, 0x040002B0u) & 1;
        uint64_t p = rd64(0x040002B8u);
        io_set(9, 0x040002B4u, (uint32_t)isqrt(cnt ? p : (uint32_t)p));
        io_set16(9, 0x040002B0u, (uint16_t)cnt);
    }
}

void math_read(uint32_t addr) {
    uint32_t off = addr - 0x04000000u;
    if (g_div_due && off >= 0x280 && off < 0x2B0) { g_div_due = false; math_now(0x280); }
    if (g_sqrt_due && off >= 0x2B0 && off < 0x2C0) { g_sqrt_due = false; math_now(0x2B0); }
}

void system_reset() {
    g_div_due = g_sqrt_due = false;
    std::memset(g_tm, 0, sizeof g_tm);
    std::memset(g_dma, 0, sizeof g_dma);
    nds_event_set(EV_TIMER9 + 0, timer_event<9, 0>);
    nds_event_set(EV_TIMER9 + 1, timer_event<9, 1>);
    nds_event_set(EV_TIMER9 + 2, timer_event<9, 2>);
    nds_event_set(EV_TIMER9 + 3, timer_event<9, 3>);
    nds_event_set(EV_TIMER7 + 0, timer_event<7, 0>);
    nds_event_set(EV_TIMER7 + 1, timer_event<7, 1>);
    nds_event_set(EV_TIMER7 + 2, timer_event<7, 2>);
    nds_event_set(EV_TIMER7 + 3, timer_event<7, 3>);
}
