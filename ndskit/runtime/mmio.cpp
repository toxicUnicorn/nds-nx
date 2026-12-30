// ndskit runtime — the address map outside the host arrays of arm.h: the
// I/O registers of each CPU, the palettes, VRAM through its banks, OAM, the
// GBA slot (empty), the BIOS areas, the ARM7's wireless block.
//
// Each CPU's registers 0x04000000-0x04001FFF are kept as plain storage; the
// ones with an effect or a live value go to their device. Accesses are cut
// into halfwords (a word low half first) except the registers that are
// words to the hardware: the IPC and card FIFOs, the geometry engine's
// ports, the maths unit.
#include "nds.h"
#include <algorithm>
#include <cstdio>
#include <cstring>

alignas(64) uint8_t g_io[2][0x2000];
static uint8_t g_wifi[0x10000];
uint8_t g_palette[0x800], g_oam[0x800];
uint32_t g_palette_writes;
static uint16_t g_keys = 0x03FF, g_extkeys = 0x007F;

static int ci(int cpu) { return cpu == 9 ? 0 : 1; }

void io_set16(int cpu, uint32_t a, uint16_t v) { std::memcpy(&g_io[ci(cpu)][(a - 0x04000000u) & 0x1FFE], &v, 2); }
void io_set(int cpu, uint32_t a, uint32_t v) { io_set16(cpu, a, (uint16_t)v); io_set16(cpu, a + 2, (uint16_t)(v >> 16)); }

void mmio_set_keys(uint16_t keys, uint16_t ext) { g_keys = keys; g_extkeys = ext; }

void mmio_reset() {
    std::memset(g_io, 0, sizeof g_io);
    std::memset(g_wifi, 0, sizeof g_wifi);
    // what melonDS's direct boot leaves
    io_set16(9, 0x04000304u, 0x820F);              // POWCNT1: both screens, both 2D engines, 3D
    io_set16(9, 0x04000300u, 0x0001);              // POSTFLG
    io_set16(7, 0x04000300u, 0x0001);
    io_set16(7, 0x04000304u, 0x0001);              // POWCNT2: the speakers on (the SDK only adds the wireless)
    io_set16(9, 0x04000246u, 0x0300);              // WRAMCNT = 3 (byte 0x247): all the shared WRAM to the ARM7
    io_set16(7, 0x04000240u, 0x0300);              // WRAMSTAT (byte 0x241)
    io_set16(7, 0x04000504u, 0x0200);              // SOUNDBIAS
    io_set16(7, 0x04000206u, 0x0030);              // the wireless wait states
}

// ---- I/O registers ---------------------------------------------------------------------------
static uint16_t r16(int cpu, uint32_t a) {
    uint32_t off = a - 0x04000000u;
    NdsCpu& p = nds_cpu(cpu);
    switch (off) {
    case 0x004: return video_dispstat(cpu);
    case 0x006: return video_vcount();
    case 0x100: case 0x104: case 0x108: case 0x10C: return timer_read(cpu, (int)(off - 0x100) / 4);
    case 0x130: return g_keys;
    case 0x180: case 0x184: return (uint16_t)ipc_read(cpu, a, 2);
    case 0x208: return (uint16_t)p.ime;
    case 0x210: return (uint16_t)p.ie;
    case 0x212: return (uint16_t)(p.ie >> 16);
    case 0x214: return (uint16_t)p.iflags;
    case 0x216: return (uint16_t)(p.iflags >> 16);
    }
    if (off >= 0x1A0 && off < 0x1C0) return (uint16_t)cart_read(cpu, a, 2);
    if (cpu == 7) {
        switch (off) {
        case 0x136: return g_extkeys;
        case 0x138: return rtc_read();
        case 0x1C0: case 0x1C2: return (uint16_t)spi_read(a, 2);
        }
        if (off >= 0x400 && off < 0x520) return (uint16_t)sound_read(a, 2);
    } else {
        if (off >= 0x320 && off < 0x6A4) return (uint16_t)(gx_read(a & ~3u, 4) >> (a & 2) * 8);
        if (off == 0x060) gx_disp3dcnt();
    }
    return io_reg16(cpu, a);
}

static void w16(int cpu, uint32_t a, uint16_t v, uint16_t mask) {
    uint32_t off = a - 0x04000000u;
    NdsCpu& p = nds_cpu(cpu);
    uint16_t old = mask == 0xFFFF ? 0 : r16(cpu, a);   // a byte write keeps the other byte as the device has it
    uint16_t m = (uint16_t)((old & ~mask) | (v & mask));
    switch (off) {
    case 0x004: video_dispstat_write(cpu, m); return;
    case 0x006: video_vcount_write(v, mask); return;
    case 0x130: return;
    case 0x180: case 0x184: ipc_write(cpu, a, m, 2); return;
    case 0x208: p.ime = m & 1; io_set16(cpu, a, m); nds_irq_update(cpu); return;
    case 0x210: p.ie = (p.ie & 0xFFFF0000u) | m; nds_irq_update(cpu); return;
    case 0x212: p.ie = (p.ie & 0xFFFFu) | (uint32_t)m << 16; nds_irq_update(cpu); return;
    case 0x214: case 0x216:                        // acknowledged; the ARM9's GXFIFO request back if its cause is (melonDS)
        p.iflags &= ~((uint32_t)(v & mask) << (off == 0x216 ? 16 : 0));
        if (cpu == 9) gx_fifo_irq();
        nds_irq_update(cpu);
        return;
    }
    if (off >= 0x0B0 && off < 0x0E0) {             // DMA: the control half starts it
        io_set16(cpu, a, m);
        if ((off - 0x0B0) % 12 == 10) dma_write(cpu, (int)(off - 0x0B0) / 12);
        return;
    }
    if (off >= 0x100 && off < 0x110) { timer_write(cpu, (int)(off - 0x100) / 4, (off >> 1) & 1, m); return; }
    if (off >= 0x1A0 && off < 0x1C0) { cart_write(cpu, a, m, 2); return; }
    if (cpu == 7) {
        switch (off) {
        case 0x138: rtc_write(m); return;
        case 0x1C0: case 0x1C2: spi_write(a, m, 2); return;
        case 0x300:
            io_set16(cpu, a, m);
            if (mask & 0xFF00) {                    // HALTCNT
                uint8_t h = (uint8_t)(v >> 8);
                if (h & 0x80) nds_halt(p.c);        // 0x80 halt; 0xC0 sleep (waits the same way)
            }
            return;
        }
        if (off >= 0x400 && off < 0x520) { sound_write(a, m, 2); return; }
    } else {
        if (off >= 0x240 && off < 0x24A) {          // VRAMCNT_A-G, WRAMCNT, VRAMCNT_H-I
            io_set16(cpu, a, m);
            for (int b = 0; b < 2; ++b) {
                if (!(mask >> (8 * b) & 0xFF)) continue;
                uint32_t r = off + b;
                uint8_t x = (uint8_t)(m >> (8 * b));
                if (r == 0x247) {
                    if ((x & 3) != 3) nds_fatal("WRAMCNT = %u: the runtime keeps the shared WRAM with the ARM7", x & 3);
                } else {
                    vram_cnt_write(r < 0x247 ? (int)(r - 0x240) : (int)(r - 0x241), x);
                }
            }
            return;
        }
        if (off >= 0x320 && off < 0x6A4) { gx_write(a, m, 2); return; }
        if (off == 0x060) gx_disp3dcnt();           // (what ran over before this is overwritten by it, what does after is not)
    }
    io_set16(cpu, a, m);
    if (cpu == 9 && (off & ~0x1000u) < 0x70) {
        gpu2d_written(off);
    }
}

// How often each I/O register was read and written, by each CPU (coverage: nds_coverage).
static uint32_t g_io_count[2][2][0x2000];
bool g_count_io;                                    // counted only for a coverage report (a cost on every access)

void mmio_coverage(FILE* f) {
    for (int c = 0; c < 2; ++c)
        for (int w = 0; w < 2; ++w)
            for (uint32_t o = 0; o < 0x2000; ++o)
                if (g_io_count[c][w][o]) std::fprintf(f, "%u io ARM%d %s %08X\n", g_io_count[c][w][o], c ? 7 : 9, w ? "write" : "read", 0x04000000u + o);
}

static uint32_t io_read(int cpu, uint32_t a, int size) {
    uint32_t off = a - 0x04000000u;
    if (g_count_io && off < 0x2000) ++g_io_count[cpu == 7][0][off];
    if (off == 0x100000) return ipc_read(cpu, a, 4);
    if (off == 0x100010) return cart_data_word(cpu);
    if (cpu == 7 && off >= 0x800000) {
        uint32_t o = a & 0xFFFF & ~(uint32_t)(size - 1), v = 0;
        std::memcpy(&v, &g_wifi[o], size);
        return v;
    }
    if (off >= 0x2000) {
        nds_once("io read", a, "ARM%d: %d-byte read of %08X, outside the I/O registers", cpu, size, a);
        return 0;
    }
    if (cpu == 9 && off >= 0x320 && off < 0x6A4 && size == 4) return gx_read(a, 4);
    if (cpu == 9 && off >= 0x280 && off < 0x2C0) {               // DIV and SQRT: the results of what was written
        math_read(a);
        if (size == 4) return io_reg(9, a);
    }
    if (size == 4) return r16(cpu, a) | (uint32_t)r16(cpu, a + 2) << 16;
    uint16_t h = r16(cpu, a & ~1u);
    return size == 2 ? h : (uint32_t)(h >> (a & 1) * 8) & 0xFF;
}

static void io_write(int cpu, uint32_t a, uint32_t v, int size) {
    uint32_t off = a - 0x04000000u;
    if (g_count_io && off < 0x2000) ++g_io_count[cpu == 7][1][off];
    if (cpu == 7 && off >= 0x800000) {
        uint32_t o = a & 0xFFFF & ~(uint32_t)(size - 1);
        std::memcpy(&g_wifi[o], &v, size);
        return;
    }
    if (off >= 0x2000) {
        nds_once("io write", a, "ARM%d: %d-byte write of %08X to %08X, outside the I/O registers", cpu, size, v, a);
        return;
    }
    if (off == 0x188) { ipc_write(cpu, a, v, size); return; }
    if (off >= 0x1A4 && off < 0x1B0 && size == 4) { cart_write(cpu, a, v, 4); return; }
    if (cpu == 9) {
        if (off >= 0x400 && off < 0x600) { gx_write(a, v, size); return; }   // GXFIFO and the command ports
        if (off == 0x68 && size == 4) { gpu2d_mmem_write(v); return; }       // DISP_MMEM_FIFO
        if (off >= 0x280 && off < 0x2C0) {           // DIV and SQRT
            uint32_t w = a & ~3u, o = (a & 3) * 8, mk = size == 4 ? ~0u : ((1u << size * 8) - 1) << o;
            io_set(cpu, w, (io_reg(cpu, w) & ~mk) | (v << o & mk));
            math_write(w);
            return;
        }
    }
    if (size == 4) {
        w16(cpu, a, (uint16_t)v, 0xFFFF);
        w16(cpu, a + 2, (uint16_t)(v >> 16), 0xFFFF);
    } else if (size == 2) {
        w16(cpu, a, (uint16_t)v, 0xFFFF);
    } else {
        int sh = (a & 1) * 8;
        w16(cpu, a & ~1u, (uint16_t)(v << sh), (uint16_t)(0xFF << sh));
    }
}

// ---- the rest of the map ----------------------------------------------------------------------
// (each size its own: a memcpy of a size not known here is a call)
static inline uint32_t rd(const uint8_t* p, int size) {
    if (size == 4) { uint32_t v; std::memcpy(&v, p, 4); return v; }
    if (size == 2) { uint16_t v; std::memcpy(&v, p, 2); return v; }
    return *p;
}
static inline void put(uint8_t* p, uint32_t v, int size) {
    if (size == 4) std::memcpy(p, &v, 4);
    else if (size == 2) std::memcpy(p, &v, 2);
    else *p = (uint8_t)v;
}

static uint32_t vram_read(int cpu, uint32_t a, int size) {
    if (cpu == 9)
        if (const VramPage& P = vram_page9(a); P.n == 1) return rd(P.p[0] + (a & 0x3FFF), size);
    uint32_t v = 0;
    for (int k = 0;; ++k) {
        uint8_t* p = vram_page(cpu, a, k);
        if (!p) break;
        v |= rd(p, size);
    }
    return v;
}

// n bytes to one bank's page.
static inline void vram_put(uint8_t* p, uint32_t a, const void* v, uint32_t n, bool engines) {
    if (engines && !gpu2d_vram(p, v, n, a >> 21 & 1)) return;
    ++g_vram_writes[(p - g_vram) >> 14];
    if (n == 4) std::memcpy(p, v, 4);
    else if (n == 2) std::memcpy(p, v, 2);
    else std::memcpy(p, v, n);
    if (g_keep_any) gpu2d_keep_written(p, n);
}

// A write where no bank is: nothing takes it. (Said once for each 128 KB: a line in the log is a write to the card.)
static void vram_away(int cpu, uint32_t a) { nds_once("vram", a >> 17, "ARM%d: write to unmapped VRAM %08X", cpu, a); }

static void vram_write(int cpu, uint32_t a, uint32_t v, int size) {
    // the 2D engines read the BG and OBJ areas (A's and B's by turns, 2 MB each), and a bank in the LCDC area only when it is
    // shown as it is (by the lines handed over: DISPCNT may say another thing by now)
    const bool engines = cpu == 9 && (a & 0x00800000u) == 0;
    if (cpu == 9 && !engines && g_2d_lcdc) gpu2d_sync();
    if (cpu == 9)
        if (const VramPage& P = vram_page9(a); P.n == 1) { vram_put(P.p[0] + (a & 0x3FFF), a, &v, (uint32_t)size, engines); return; }
    bool any = false;
    for (int k = 0;; ++k) {
        uint8_t* p = vram_page(cpu, a, k);
        if (!p) break;
        vram_put(p, a, &v, (uint32_t)size, engines);
        any = true;
    }
    if (!any) vram_away(cpu, a);
}

// IME, IE and IF, not by way of all the others. The SDK turns the interrupts off and on around next to everything, and a
// game that waits in a loop does nothing else: up to a hundred thousand of these in a frame.
static inline bool irq_reg(uint32_t a, int size) { return a - 0x04000208u <= 0xCu && !(a & 3) && size > 1; }
static inline uint32_t irq_read(int cpu, uint32_t a, int size) {
    if (g_count_io) ++g_io_count[cpu == 7][0][a - 0x04000000u];
    const NdsCpu& p = nds_cpu(cpu);
    const uint32_t v = a == 0x04000208u ? p.ime | (uint32_t)io_reg16(cpu, a + 2) << 16 : a == 0x04000210u ? p.ie : a == 0x04000214u ? p.iflags : io_reg(cpu, a);
    return size == 2 ? v & 0xFFFF : v;
}
static inline bool irq_write(int cpu, uint32_t a, uint32_t v, int size) {
    NdsCpu& p = nds_cpu(cpu);
    if (a == 0x04000208u) {
        p.ime = v & 1;
        io_set16(cpu, a, (uint16_t)v);
        if (size == 4) io_set16(cpu, a + 2, (uint16_t)(v >> 16));
    } else if (a == 0x04000210u) {
        p.ie = size == 4 ? v : (p.ie & 0xFFFF0000u) | (v & 0xFFFF);
    } else {
        return false;                                  // (IF: an acknowledgement, which the GXFIFO has a say in)
    }
    if (g_count_io) ++g_io_count[cpu == 7][1][a - 0x04000000u];
    p.c.irq = (p.ime & 1) && (p.ie & p.iflags);
    if (p.c.irq) nds_irq_update(cpu);
    return true;
}

uint32_t nds_mmio_read(int cpu, uint32_t a, int size) {
    if (irq_reg(a, size)) return irq_read(cpu, a, size);
    switch (a >> 24) {
    case 0x04: return io_read(cpu, a, size);
    case 0x05: if (cpu == 9) return rd(&g_palette[a & 0x7FF], size); break;
    case 0x06: return vram_read(cpu, a, size);
    case 0x07: if (cpu == 9) return rd(&g_oam[a & 0x7FF], size); break;
    case 0x08: case 0x09: return size == 4 ? 0xFFFFFFFFu : size == 2 ? 0xFFFFu : 0xFFu;   // no GBA cartridge
    case 0x0A: return size == 4 ? 0xFFFFFFFFu : size == 2 ? 0xFFFFu : 0xFFu;
    case 0x03: if (cpu == 9) return 0; break;      // the shared WRAM is all the ARM7's
    }
    if (cpu == 9 && a >= 0xFFFF0000u) {
        // the Nintendo logo, which the BIOS keeps at 0x20 as the cartridge's header does at 0xC0
        uint32_t o = a - 0xFFFF0020u;
        if (o + size <= 0x9C) {
            uint32_t v = 0;
            std::memcpy(&v, &cart_rom()[0xC0 + o], size);
            return v;
        }
        nds_once("bios", a, "ARM9: read of the BIOS at %08X", a);
        return 0;
    }
    if (cpu == 7 && a < 0x4000) {
        nds_once("bios", a, "ARM7: read of the BIOS at %08X", a);
        return 0;
    }
    nds_once("unmapped read", a, "ARM%d: %d-byte read of %08X (unmapped)", cpu, size, a);
    return 0;
}

bool nds_mmio_bytes(uint32_t a, const uint8_t* p, uint32_t n) {
    if (g_count_io || !n) return false;
    const uint32_t kind = a >> 24;
    if (kind == 0x06) {
        // (whole or not at all: each page it meets is one bank's, or none's)
        for (uint32_t at = a & ~0x3FFFu; at < a + n; at += 0x4000)
            if (at >> 24 != 0x06 || vram_page9(at).n > 1) return false;
        if ((a ^ (a + n - 1)) & 0x00800000u) return false;     // (from the engines' areas into the LCDC's: each has its own wait)
        const bool engines = (a & 0x00800000u) == 0;
        if (!engines && g_2d_lcdc) gpu2d_sync();
        while (n) {
            const uint32_t m = std::min(n, 0x4000 - (a & 0x3FFF));
            if (const VramPage& P = vram_page9(a); P.n) vram_put(P.p[0] + (a & 0x3FFF), a, p, m, engines);
            else vram_away(9, a);
            a += m; p += m; n -= m;
        }
        return true;
    }
    if ((kind != 0x05 && kind != 0x07) || (a & 0x7FF) + n > 0x800) return false;
    if (kind == 0x05) ++g_palette_writes;
    else gpu2d_sync();
    std::memcpy((kind == 0x05 ? g_palette : g_oam) + (a & 0x7FF), p, n);
    return true;
}

bool nds_mmio_block(int cpu, uint32_t a, const uint32_t* w, uint32_t n) {
    if (cpu == 9 && a - 0x05000000u < 0x03000000u && !(a & 3)) return nds_mmio_bytes(a, (const uint8_t*)w, 4 * n);
    if (cpu != 9 || a - 0x04000400u >= 0x40u || a + 4 * n > 0x04000440u || g_count_io) return false;
    gx_fifo_block(w, n);
    return true;
}

void nds_mmio_write(int cpu, uint32_t a, uint32_t v, int size) {
    // (a 3D game's most frequent store by far: GXFIFO and the command ports, not by way of all the others)
    if (a - 0x04000400u < 0x200u && cpu == 9 && !g_count_io) { gx_write(a, v, size); return; }
    if (irq_reg(a, size) && irq_write(cpu, a, v, size)) return;
    switch (a >> 24) {
    case 0x04: io_write(cpu, a, v, size); return;
    // (the lines being drawn keep the colours they were handed with: no wait for them)
    case 0x05: if (cpu == 9) { if (size > 1) { put(&g_palette[a & 0x7FF], v, size); ++g_palette_writes; } return; } break;
    case 0x06: vram_write(cpu, a, v, size); return;
    case 0x07: if (cpu == 9) { gpu2d_sync(); if (size > 1) put(&g_oam[a & 0x7FF], v, size); return; } break;
    case 0x08: case 0x09: case 0x0A: return;
    }
    nds_once("unmapped write", a, "ARM%d: %d-byte write of %08X to %08X (unmapped)", cpu, size, v, a);
}
