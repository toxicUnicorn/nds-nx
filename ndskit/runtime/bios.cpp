// ndskit runtime — the BIOS: the state a boot leaves, the SWIs, the
// interrupt entry.
//
// The boot is melonDS's direct boot (the oracle's): the programs copied from
// the cartridge to their load addresses, the header and the firmware's user
// settings in main RAM's shared area, the chip ID, the CPUs in system mode
// with the BIOS's stacks. The SWIs are the BIOS's functions done in C++, as
// GBATEK describes them. An interrupt is taken as the BIOS takes it: IRQ
// mode, r0-r3, r12 and the return address pushed on the IRQ stack, the
// handler the program put at the DTCM's end (ARM9) or 0x0380FFFC (ARM7)
// called, the frame popped, `subs pc, lr, #4` (a thread switch in the
// handler changes the frame: nds_irq_return).
#include "nds.h"
#include <algorithm>
#include <cmath>
#include <vector>
#include <cstring>

static uint32_t ld32(int cpu, uint32_t a) { return cpu == 9 ? nds9::ld32(a & ~3u) : nds7::ld32(a & ~3u); }
static uint32_t ld16(int cpu, uint32_t a) { return cpu == 9 ? nds9::ld16(a & ~1u) : nds7::ld16(a & ~1u); }
static uint32_t ld8(int cpu, uint32_t a) { return cpu == 9 ? nds9::ld8(a) : nds7::ld8(a); }
static void st32(int cpu, uint32_t a, uint32_t v) { cpu == 9 ? nds9::st32(a & ~3u, v) : nds7::st32(a & ~3u, v); }
static void st16(int cpu, uint32_t a, uint32_t v) { cpu == 9 ? nds9::st16(a & ~1u, v) : nds7::st16(a & ~1u, v); }
static void st8(int cpu, uint32_t a, uint32_t v) { cpu == 9 ? nds9::st8(a, v) : nds7::st8(a, v); }

static uint16_t rd16(const std::vector<uint8_t>& b, size_t o) { return (uint16_t)(b[o] | b[o + 1] << 8); }
static uint32_t rd32(const std::vector<uint8_t>& b, size_t o) { return rd16(b, o) | (uint32_t)rd16(b, o + 2) << 16; }

// ---- the boot -------------------------------------------------------------------------------
static void put32(uint32_t a, uint32_t v) { nds9::st32(a, v); }
static void put16(uint32_t a, uint32_t v) { nds9::st16(a, v); }

void bios_direct_boot() {
    const std::vector<uint8_t>& rom = cart_rom();
    for (uint32_t i = 0; i < 0x170; i += 4) put32(0x027FFE00u + i, rd32(rom, i));
    uint32_t id = cart_chip_id();
    for (uint32_t base : {0x027FF800u, 0x027FFC00u}) {
        put32(base, id);
        put32(base + 4, id);
        put16(base + 8, rd16(rom, 0x15E));          // the header's CRC
        put16(base + 10, rd16(rom, 0x6C));          // the secure area's
    }
    put16(0x027FF850u, 0x5835);                     // the ARM7 BIOS's CRC
    put16(0x027FFC10u, 0x5835);
    put16(0x027FFC30u, 0xFFFF);
    put16(0x027FFC40u, 0x0001);                     // booted from a cartridge
    put32(0x027FF864u, 0);
    put32(0x027FF868u, 0x3FC0u << 3);               // where the firmware keeps the user settings
    const uint8_t* us = firmware_user_settings();
    nds_mem_write(9, 0x027FFC80u, us, 0x70);

    // the programs
    for (int cpu : {9, 7}) {
        uint32_t h = cpu == 9 ? 0x20 : 0x30;
        uint32_t off = rd32(rom, h), ram = rd32(rom, h + 8), size = rd32(rom, h + 12);
        if ((size_t)off + size > rom.size()) nds_fatal("the ARM%d program lies past the cartridge's end", cpu);
        for (uint32_t i = 0; i < size; ++i) st8(cpu, ram + i, rom[off + i]);
        // the CPU: system mode, interrupts masked, the BIOS's stacks
        ArmContext& c = nds_cpu(cpu).c;
        uint32_t entry = rd32(rom, h + 4);
        c.mode = 0x1F;
        c.i = c.f = 1;
        c.r[12] = c.r[14] = entry;
        if (cpu == 9) nds_boot_tcm();
        c.r[13] = cpu == 9 ? 0x03002F7Cu : 0x0380FD80u;
        c.bank[ARM_BANK_IRQ][0] = cpu == 9 ? 0x03003F80u : 0x0380FF80u;
        c.bank[ARM_BANK_SVC][0] = cpu == 9 ? 0x03003FC0u : 0x0380FFC0u;
    }
}

// ---- interrupts -----------------------------------------------------------------------------
static const uint32_t kBiosRet9 = 0xFFFF0290u, kBiosRet7 = 0x00000290u;   // where the BIOS's handler goes on

void bios_irq(ArmContext& c) {
    int cpu = c.cpu;
    uint32_t cpsr = arm_get_cpsr(c);
    uint32_t ret = nds_irq_marker(cpu) + 4;
    arm_set_mode(c, 0x12);
    c.spsr[ARM_BANK_IRQ] = cpsr;
    c.i = 1;
    c.r[14] = ret;
    uint32_t sp = c.r[13] - 24;
    c.r[13] = sp;
    const int saved[6] = {0, 1, 2, 3, 12, 14};
    for (int k = 0; k < 6; ++k) st32(cpu, sp + 4 * k, c.r[saved[k]]);
    c.r[0] = cpu == 9 ? g_dtcm_base + 0x4000u : 0x04000000u;
    uint32_t h = ld32(cpu, c.r[0] - 4);
    uint32_t back = cpu == 9 ? kBiosRet9 : kBiosRet7;
    c.r[14] = back;
    c.pc = 0;
    arm_call(c, cpu == 9 ? arm_iw(h) : h & ~3u);
    // (a handler that took a return address of its own on a condition and went to the game's by a jump: its return comes here,
    // and what is there goes on until the BIOS's, as after any call)
    if (c.pc != back) arm_bad_return(c, back);
    sp = c.r[13];
    for (int k = 0; k < 6; ++k) c.r[saved[k]] = ld32(cpu, sp + 4 * k);
    c.r[13] = sp + 24;
    arm_restore_cpsr(c, c.r[14] - 4);
    nds_irq_return(c);
}

// ---- the SWIs --------------------------------------------------------------------------------
static void intr_wait(ArmContext& c, bool discard, uint32_t mask) {
    int cpu = c.cpu;
    NdsCpu& p = nds_cpu(cpu);
    uint32_t flags = cpu == 9 ? g_dtcm_base + 0x3FF8u : 0x0380FFF8u;
    p.ime = 1;
    nds_irq_update(cpu);
    if (discard) st32(cpu, flags, ld32(cpu, flags) & ~mask);
    for (;;) {
        uint32_t f = ld32(cpu, flags);
        if (f & mask) {
            st32(cpu, flags, f & ~(f & mask));
            return;
        }
        nds_halt(c);
    }
}

static uint32_t isqrt64(uint64_t v) {
    uint64_t r = (uint64_t)std::sqrt((double)v);
    while (r * r > v) --r;
    while ((r + 1) * (r + 1) <= v) ++r;
    return (uint32_t)r;
}

static void cpu_set(ArmContext& c, bool fast) {
    int cpu = c.cpu;
    uint32_t src = c.r[0], dst = c.r[1], n = c.r[2] & 0x1FFFFF;
    bool fill = c.r[2] >> 24 & 1, words = fast || (c.r[2] >> 26 & 1);
    if (fast) n = (n + 7) & ~7u;
    if (words) {
        src &= ~3u; dst &= ~3u;
        uint32_t v = ld32(cpu, src);
        for (uint32_t i = 0; i < n; ++i) {
            if (!fill) v = ld32(cpu, src + 4 * i);
            st32(cpu, dst + 4 * i, v);
        }
    } else {
        src &= ~1u; dst &= ~1u;
        uint32_t v = ld16(cpu, src);
        for (uint32_t i = 0; i < n; ++i) {
            if (!fill) v = ld16(cpu, src + 2 * i);
            st16(cpu, dst + 2 * i, v);
        }
    }
    nds_spend(c, 8 * (uint64_t)n);
}

// Writes bytes to a destination one at a time, or (VRAM) halfwords.
struct Out {
    int cpu; uint32_t dst; bool half; uint32_t pend = 0; bool odd = false;
    void put(uint8_t b) {
        if (!half) { st8(cpu, dst++, b); return; }
        if (!odd) { pend = b; odd = true; return; }
        st16(cpu, dst, pend | (uint32_t)b << 8);
        dst += 2; odd = false;
    }
    uint8_t back(uint32_t disp, uint32_t written_base) {     // a byte already written, disp back
        uint32_t pos = dst + (odd ? 1 : 0) - disp;
        if (half && odd && pos == dst) return (uint8_t)pend;
        (void)written_base;
        return (uint8_t)ld8(cpu, pos);
    }
};

static void lz77(ArmContext& c, bool half) {
    int cpu = c.cpu;
    uint32_t src = c.r[0];
    uint32_t hdr = ld32(cpu, src);
    uint32_t size = hdr >> 8;
    src += 4;
    Out o{cpu, c.r[1], half};
    uint32_t done = 0;
    while (done < size) {
        uint8_t flags = (uint8_t)ld8(cpu, src++);
        for (int k = 0; k < 8 && done < size; ++k, flags <<= 1) {
            if (flags & 0x80) {
                uint8_t b0 = (uint8_t)ld8(cpu, src), b1 = (uint8_t)ld8(cpu, src + 1);
                src += 2;
                uint32_t disp = ((b0 & 0xFu) << 8 | b1) + 1, len = (b0 >> 4) + 3u;
                for (uint32_t i = 0; i < len && done < size; ++i, ++done) o.put(o.back(disp, c.r[1]));
            } else {
                o.put((uint8_t)ld8(cpu, src++));
                ++done;
            }
        }
    }
    nds_spend(c, 4 * (uint64_t)size);
}

static void rl(ArmContext& c, bool half) {
    int cpu = c.cpu;
    uint32_t src = c.r[0];
    uint32_t size = ld32(cpu, src) >> 8;
    src += 4;
    Out o{cpu, c.r[1], half};
    uint32_t done = 0;
    while (done < size) {
        uint8_t f = (uint8_t)ld8(cpu, src++);
        if (f & 0x80) {
            uint8_t b = (uint8_t)ld8(cpu, src++);
            for (uint32_t i = 0; i < (f & 0x7Fu) + 3 && done < size; ++i, ++done) o.put(b);
        } else {
            for (uint32_t i = 0; i < (f & 0x7Fu) + 1 && done < size; ++i, ++done) o.put((uint8_t)ld8(cpu, src++));
        }
    }
    nds_spend(c, 4 * (uint64_t)size);
}

// The ARM9's decompressors that read through the game's own functions (r3: open, close, get8, get16, get32;
// each takes the source address in r0, r2 the game's own word): a call of guest code, as the BIOS makes it.
static uint32_t guest(ArmContext& c, uint32_t fn, uint32_t r0, uint32_t r1, uint32_t r2) {
    const ArmContext s = c;
    const uint32_t back = c.cpu == 9 ? kBiosRet9 : kBiosRet7;
    c.r[0] = r0; c.r[1] = r1; c.r[2] = r2; c.r[14] = back;
    arm_call(c, c.cpu == 9 ? arm_iw(fn) : fn & ~3u);
    if (c.pc != back) nds_fatal("ARM%d: the decompressor's function %08X returned to %08X", c.cpu, fn, c.pc);
    const uint32_t v = c.r[0];
    const int32_t budget = c.budget;
    c = s;
    c.budget = budget;
    return v;
}

struct Reader {
    ArmContext& c;
    uint32_t src, dst, param, fns;
    uint32_t fn(int k) { return ld32(c.cpu, fns + 4 * k); }
    uint32_t open() { const uint32_t h = guest(c, fn(0), src, dst, param); src += 4; return h; }
    uint8_t get8() { return (uint8_t)guest(c, fn(2), src++, dst, param); }
    uint32_t get32() { const uint32_t v = guest(c, fn(4), src, dst, param); src += 4; return v; }
    // the close function's answer when it has one and it is an error, else what was written
    uint32_t close(uint32_t size) {
        if (const uint32_t f = fn(1)) { const uint32_t e = guest(c, f, src, dst, param); if ((int32_t)e < 0) return e; }
        return size;
    }
};

static void lz77_by(ArmContext& c) {
    Reader in{c, c.r[0], c.r[1], c.r[2], c.r[3]};
    const uint32_t hdr = in.open();
    if ((int32_t)hdr < 0) { c.r[0] = hdr; return; }
    const uint32_t size = hdr >> 8;
    Out o{c.cpu, c.r[1], true};
    for (uint32_t done = 0; done < size;) {
        uint8_t flags = in.get8();
        for (int k = 0; k < 8 && done < size; ++k, flags <<= 1) {
            if (flags & 0x80) {
                const uint8_t b0 = in.get8(), b1 = in.get8();
                const uint32_t disp = ((b0 & 0xFu) << 8 | b1) + 1, len = (b0 >> 4) + 3u;
                for (uint32_t i = 0; i < len && done < size; ++i, ++done) o.put(o.back(disp, 0));
            } else {
                o.put(in.get8());
                ++done;
            }
        }
    }
    nds_spend(c, 8 * (uint64_t)size);
    c.r[0] = in.close(size);
}

static void rl_by(ArmContext& c) {
    Reader in{c, c.r[0], c.r[1], c.r[2], c.r[3]};
    const uint32_t hdr = in.open();
    if ((int32_t)hdr < 0) { c.r[0] = hdr; return; }
    const uint32_t size = hdr >> 8;
    Out o{c.cpu, c.r[1], true};
    for (uint32_t done = 0; done < size;) {
        const uint8_t f = in.get8();
        if (f & 0x80) {
            const uint8_t b = in.get8();
            for (uint32_t i = 0; i < (f & 0x7Fu) + 3 && done < size; ++i, ++done) o.put(b);
        } else {
            for (uint32_t i = 0; i < (f & 0x7Fu) + 1 && done < size; ++i, ++done) o.put(in.get8());
        }
    }
    nds_spend(c, 8 * (uint64_t)size);
    c.r[0] = in.close(size);
}

// Huffman: the tree's size, the tree (bytes), then the bits in words, the highest first; the output in words.
static void huffman_by(ArmContext& c) {
    Reader in{c, c.r[0], c.r[1], c.r[2], c.r[3]};
    const uint32_t hdr = in.open();
    if ((int32_t)hdr < 0) { c.r[0] = hdr; return; }
    const uint32_t size = hdr >> 8, bits = hdr & 15;
    std::vector<uint8_t> tree(2u * (in.get8() + 1u));
    tree[0] = 0;
    for (size_t i = 1; i < tree.size(); ++i) tree[i] = in.get8();
    uint32_t out = 0, have = 0, dst = c.r[1], done = 0;
    size_t node = 1;                                           // (tree[1] is the root)
    while (done < size) {
        uint32_t w = in.get32();
        for (int k = 0; k < 32 && done < size; ++k, w <<= 1) {
            const uint8_t n = tree[node];
            const size_t next = (node & ~(size_t)1) + (n & 0x3Fu) * 2 + 2;
            const bool one = w >> 31, end = n & (one ? 0x40 : 0x80);
            node = next + one;
            if (node >= tree.size()) { c.r[0] = (uint32_t)-1; return; }
            if (!end) continue;
            out |= (uint32_t)tree[node] << have;
            node = 1;
            if ((have += bits) == 32) {
                st32(c.cpu, dst, out);
                dst += 4; done += 4; out = 0; have = 0;
            }
        }
    }
    nds_spend(c, 8 * (uint64_t)size);
    c.r[0] = in.close(size);
}

// BitUnPack: r2 points at {length in bytes (16 bits), source width, destination width, offset (bit 31: to zeros too)}.
static void bit_unpack(ArmContext& c) {
    const int cpu = c.cpu;
    uint32_t src = c.r[0], dst = c.r[1] & ~3u;
    const uint32_t len = ld16(cpu, c.r[2]), sw = ld8(cpu, c.r[2] + 2), dw = ld8(cpu, c.r[2] + 3), info = ld32(cpu, c.r[2] + 4);
    if (!sw || !dw || sw > 8 || dw > 32 || 8 % sw || 32 % dw) return;
    uint32_t out = 0, have = 0;
    for (uint32_t i = 0; i < len; ++i) {
        const uint8_t b = (uint8_t)ld8(cpu, src++);
        for (uint32_t k = 0; k < 8; k += sw) {
            uint32_t v = b >> k & ((1u << sw) - 1);
            if (v || info >> 31) v += info & 0x7FFFFFFFu;
            out |= (dw == 32 ? v : v & ((1u << dw) - 1)) << have;
            if ((have += dw) == 32) { st32(cpu, dst, out); dst += 4; out = 0; have = 0; }
        }
    }
    nds_spend(c, 4 * (uint64_t)len);
}

static uint16_t crc16(int cpu, uint32_t crc, uint32_t addr, uint32_t len) {
    for (uint32_t i = 0; i < len; ++i) {
        crc ^= ld8(cpu, addr + i);
        for (int j = 0; j < 8; ++j) crc = crc & 1 ? (crc >> 1) ^ 0xA001u : crc >> 1;
    }
    return (uint16_t)crc;
}

void bios_swi(ArmContext& c, uint32_t num) {
    int cpu = c.cpu;
    nds_trace("swi %02X (r0 %08X r1 %08X r2 %08X, lr %08X)", num, c.r[0], c.r[1], c.r[2], c.r[14]);
    switch (num) {
    case 0x03:                                      // WaitByLoop
        nds_spend(c, 8 * (uint64_t)(int32_t)std::max<int32_t>((int32_t)c.r[0], 0));
        c.r[0] = 0;
        return;
    case 0x04: intr_wait(c, c.r[0] & 1, c.r[1]); return;    // IntrWait
    case 0x05: intr_wait(c, true, 1); return;               // VBlankIntrWait
    case 0x06: nds_halt(c); return;                         // Halt
    case 0x08:                                      // SoundBias (ARM7)
        if (cpu == 7) { sound_write(0x04000504u, c.r[0] ? 0x200 : 0, 2); return; }
        break;
    case 0x09: {                                    // Div
        int32_t n = (int32_t)c.r[0], d = (int32_t)c.r[1];
        if (d == 0) nds_fatal("swi Div by zero (lr %08X)", c.r[14]);
        int32_t q = (n == INT32_MIN && d == -1) ? n : n / d, r = (n == INT32_MIN && d == -1) ? 0 : n % d;
        c.r[0] = (uint32_t)q; c.r[1] = (uint32_t)r; c.r[3] = (uint32_t)(q < 0 ? -q : q);
        nds_spend(c, 80);
        return;
    }
    case 0x0B: cpu_set(c, false); return;           // CpuSet
    case 0x0C: cpu_set(c, true); return;            // CpuFastSet
    case 0x0D: c.r[0] = isqrt64(c.r[0]); nds_spend(c, 80); return;   // Sqrt
    case 0x0E: c.r[0] = crc16(cpu, c.r[0] & 0xFFFF, c.r[1], c.r[2]); return;  // GetCRC16
    case 0x0F: c.r[0] = 0; return;                  // IsDebugger
    case 0x10: bit_unpack(c); return;               // BitUnPack
    case 0x11: lz77(c, false); return;              // LZ77 to WRAM (bytes)
    case 0x12: if (cpu == 7) lz77(c, true); else lz77_by(c); return;    // LZ77 to VRAM; the ARM9's through callbacks
    case 0x13: if (cpu == 9) { huffman_by(c); return; } break;          // Huffman, through callbacks
    case 0x14: rl(c, false); return;                // RL to WRAM
    case 0x15: if (cpu == 7) rl(c, true); else rl_by(c); return;
    // The ARM7 BIOS's sound tables, worked out from their definitions; every
    // value checked against the BIOS's own tables (64, 768 and 724 of them)
    case 0x1A:                                      // GetSineTable: a quarter wave, 64 halfwords
        if (cpu == 7) { c.r[0] = (uint32_t)std::lround(std::sin((c.r[0] & 63) * 3.14159265358979323846 / 128) * 32767.0) & 0xFFFF; return; }
        break;
    case 0x1B:                                      // GetPitchTable: 2^(i/768) - 1 in 16.16, 768 halfwords
        if (cpu == 7) { c.r[0] = (uint32_t)std::lround((std::pow(2.0, (c.r[0] % 768) / 768.0) - 1) * 65536.0) & 0xFFFF; return; }
        break;
    case 0x1C: {                                    // GetVolumeTable: 724 bytes, -72.3 dB to 0 in tenths, out of
        if (cpu != 7) break;                        // 128, times the divider the SDK pairs with each range; as the
        int i = (int)(c.r[0] % 724), db = i - 723;  // channels read 127 as 128, 128 is kept as 127 and 127 as 126
        double mul = db < -240 ? 16 : db < -120 ? 4 : db < -60 ? 2 : 1;
        long v = std::lround(128.0 * std::pow(10.0, db / 200.0) * mul);
        c.r[0] = (uint32_t)(v >= 128 ? 127 : v == 127 ? 126 : v);
        return;
    }
    }
    nds_fatal("ARM%d: swi %02X not done (r0 %08X r1 %08X r2 %08X, lr %08X)", cpu, num, c.r[0], c.r[1], c.r[2], c.r[14]);
}
