/* System side of the CPU: CPSR/SPSR, CP15, BIOS calls (HLE), and the interpreter fallback.
 * The fallback is where a full ARMv5TE interpreter goes. For now it stops with the address, so missed code is
 * visible from the first run instead of silently misbehaving. */
#include <stdio.h>
#include <stdlib.h>
#include "nds/recomp.h"

uint32_t nds_get_cpsr(Cpu *c) {
    return (c->n << 31) | (c->z << 30) | (c->c << 29) | (c->v << 28) | (c->t << 5) | (c->mode & 0xDF);
}
uint32_t nds_get_spsr(Cpu *c) { return c->spsr; }

void nds_msr(Cpu *c, int spsr, uint32_t fields, uint32_t v) {
    uint32_t mask = 0;
    if (fields & 1) mask |= 0x000000FF;
    if (fields & 8) mask |= 0xFF000000;
    if (spsr) { c->spsr = (c->spsr & ~mask) | (v & mask); return; }
    uint32_t cpsr = (nds_get_cpsr(c) & ~mask) | (v & mask);
    c->n = cpsr >> 31 & 1; c->z = cpsr >> 30 & 1; c->c = cpsr >> 29 & 1; c->v = cpsr >> 28 & 1;
    c->mode = cpsr & 0xDF;  /* TODO: bank sp/lr when the mode bits change */
}
void nds_restore_spsr(Cpu *c) { nds_msr(c, 0, 9, c->spsr); c->t = c->spsr >> 5 & 1; }
void nds_user_bank_hint(Cpu *c) { (void)c; }

/* CP15 (ARM9 only): cache maintenance is a no-op; DTCM/ITCM placement will drive the memory map. */
static uint32_t cp15_control = 0x00012078, cp15_dtcm = 0x0300000A, cp15_itcm = 0x00000020;
uint32_t nds_cp15_read(Cpu *c, uint32_t key) {
    (void)c;
    switch (key) {
    case 0x0000: return 0x41059461;      /* main ID: ARM946E-S */
    case 0x1000: return cp15_control;
    case 0x9100: return cp15_dtcm;
    case 0x9101: return cp15_itcm;
    default: return 0;
    }
}
void nds_cp15_write(Cpu *c, uint32_t key, uint32_t v) {
    (void)c;
    switch (key) {
    case 0x1000: cp15_control = v; break;
    case 0x9100: cp15_dtcm = v; break;   /* TODO: move DTCM in the memory map */
    case 0x9101: cp15_itcm = v; break;
    case 0x7004: case 0x7082: break;     /* wait for interrupt: the frontend's vblank wait goes here */
    default: break;
    }
}

/* BIOS calls, high-level: the recompiled game never enters the real BIOS. GBATEK "BIOS Functions". */
void nds_swi(Cpu *c, uint32_t num, uint32_t ret) {
    (void)ret;
    if (num > 0xFF) num >>= 16;          /* ARM-state SWI carries the number in bits 16-23 */
    switch (num) {
    case 0x03: /* WaitByLoop */ break;
    case 0x06: /* HALT */ break;
    case 0x09: { /* Div */
        int32_t n = (int32_t)c->r[0], d = (int32_t)c->r[1];
        if (d) { c->r[0] = (uint32_t)(n / d); c->r[1] = (uint32_t)(n % d); c->r[3] = (uint32_t)abs(n / d); }
        break;
    }
    case 0x0B: case 0x0C: { /* CpuSet / CpuFastSet */
        uint32_t src = c->r[0], dst = c->r[1], cnt = c->r[2] & 0x1FFFFF, fill = c->r[2] >> 24 & 1;
        int word = num == 0x0C || (c->r[2] >> 26 & 1);
        for (uint32_t i = 0; i < cnt; i++) {
            if (word) { WR32(dst + i * 4, RD32(src + (fill ? 0 : i * 4))); }
            else { WR16(dst + i * 2, RD16(src + (fill ? 0 : i * 2))); }
        }
        break;
    }
    case 0x0D: { /* Sqrt */
        uint32_t v = c->r[0], r = 0, b = 1u << 30;
        while (b > v) b >>= 2;
        while (b) { if (v >= r + b) { v -= r + b; r = (r >> 1) + b; } else r >>= 1; b >>= 2; }
        c->r[0] = r;
        break;
    }
    case 0xFF: /* not a DS BIOS call: the test programs' "exit with r0" */
        exit((int)(c->r[0] & 0xFF));
    default:
        fprintf(stderr, "[swi] %02X not implemented (ARM%d)\n", num, c->id);
    }
}

void nds_interp_arm(Cpu *c, uint32_t addr, uint32_t insn) {
    fprintf(stderr, "[interp] ARM%d: ARM code at %08X (%08X) is not recompiled and the interpreter is not written yet\n",
            c->id, addr, insn);
    exit(1);
}
void nds_interp_thumb(Cpu *c, uint32_t addr, uint32_t insn) {
    fprintf(stderr, "[interp] ARM%d: Thumb code at %08X (%04X) is not recompiled and the interpreter is not written yet\n",
            c->id, addr, insn);
    exit(1);
}
