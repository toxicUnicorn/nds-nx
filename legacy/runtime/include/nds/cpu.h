/* Guest CPU state and the helpers the generated code calls. */
#ifndef NDS_CPU_H
#define NDS_CPU_H
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct Cpu {
    uint32_t r[16];
    uint32_t n, z, c, v;    /* flags as 0/1 words: cheap to set, cheap to test */
    uint32_t sc;            /* carry out of the last shifter operation */
    uint32_t t;             /* Thumb state of r[15] */
    uint32_t mode;          /* CPSR mode bits and I/F, see nds_get_cpsr */
    uint32_t spsr;
    uint32_t banked[8];     /* sp/lr of IRQ and SVC; enough for SDK code */
    int      id;            /* 9 = ARM9, 7 = ARM7 */
} Cpu;

static inline uint32_t nds_adds(Cpu *c, uint32_t a, uint32_t b) {
    uint32_t r = a + b;
    c->n = r >> 31; c->z = r == 0; c->c = r < a; c->v = ((~(a ^ b) & (a ^ r)) >> 31);
    return r;
}
static inline uint32_t nds_subs(Cpu *c, uint32_t a, uint32_t b) {
    uint32_t r = a - b;
    c->n = r >> 31; c->z = r == 0; c->c = a >= b; c->v = (((a ^ b) & (a ^ r)) >> 31);
    return r;
}
static inline uint32_t nds_adcs(Cpu *c, uint32_t a, uint32_t b) {
    uint64_t w = (uint64_t)a + b + c->c; uint32_t r = (uint32_t)w;
    c->n = r >> 31; c->z = r == 0; c->c = (uint32_t)(w >> 32); c->v = ((~(a ^ b) & (a ^ r)) >> 31);
    return r;
}
static inline uint32_t nds_sbcs(Cpu *c, uint32_t a, uint32_t b) {
    uint64_t w = (uint64_t)a - b - !c->c; uint32_t r = (uint32_t)w;
    c->n = r >> 31; c->z = r == 0; c->c = !(w >> 32); c->v = (((a ^ b) & (a ^ r)) >> 31);
    return r;
}
static inline uint32_t nds_add(Cpu *c, uint32_t a, uint32_t b) { (void)c; return a + b; }
static inline uint32_t nds_sub(Cpu *c, uint32_t a, uint32_t b) { (void)c; return a - b; }
static inline uint32_t nds_adc(Cpu *c, uint32_t a, uint32_t b) { return a + b + c->c; }
static inline uint32_t nds_sbc(Cpu *c, uint32_t a, uint32_t b) { return a - b - !c->c; }

static inline uint32_t nds_clz(uint32_t v) { return v ? (uint32_t)__builtin_clz(v) : 32; }

/* Immediate shifts: amount 0 means LSR/ASR #32 and RRX for ROR, as in the instruction encoding. */
static inline uint32_t nds_shift_imm_c(Cpu *c, uint32_t v, int type, int amt) {
    switch (type) {
    case 0: if (!amt) { c->sc = c->c; return v; } c->sc = (v >> (32 - amt)) & 1; return v << amt;
    case 1: if (!amt) { c->sc = v >> 31; return 0; } c->sc = (v >> (amt - 1)) & 1; return v >> amt;
    case 2: if (!amt) { c->sc = v >> 31; return (uint32_t)((int32_t)v >> 31); }
            c->sc = (v >> (amt - 1)) & 1; return (uint32_t)((int32_t)v >> amt);
    default: if (!amt) { c->sc = v & 1; return (c->c << 31) | (v >> 1); }
             c->sc = (v >> (amt - 1)) & 1; return (v >> amt) | (v << (32 - amt));
    }
}
static inline uint32_t nds_shift_imm(uint32_t v, int type, int amt) {
    Cpu tmp = {{0}}; return nds_shift_imm_c(&tmp, v, type, amt);  /* RRX needs carry: generated code uses _c then */
}
/* Register shifts: amount 0 leaves the value and the carry alone. */
static inline uint32_t nds_shift_reg_c(Cpu *c, uint32_t v, int type, uint32_t amt) {
    c->sc = c->c;
    if (!amt) return v;
    switch (type) {
    case 0: if (amt < 32) { c->sc = (v >> (32 - amt)) & 1; return v << amt; }
            c->sc = amt == 32 ? v & 1 : 0; return 0;
    case 1: if (amt < 32) { c->sc = (v >> (amt - 1)) & 1; return v >> amt; }
            c->sc = amt == 32 ? v >> 31 : 0; return 0;
    case 2: if (amt < 32) { c->sc = (v >> (amt - 1)) & 1; return (uint32_t)((int32_t)v >> amt); }
            c->sc = v >> 31; return (uint32_t)((int32_t)v >> 31);
    default: amt &= 31; if (!amt) { c->sc = v >> 31; return v; }
             c->sc = (v >> (amt - 1)) & 1; return (v >> amt) | (v << (32 - amt));
    }
}
static inline uint32_t nds_shift_reg(uint32_t v, int type, uint32_t amt) {
    Cpu tmp = {{0}}; return nds_shift_reg_c(&tmp, v, type, amt);
}

/* Control flow out of a generated function: set r15 (and the Thumb bit) and return to the caller or dispatcher. */
static inline void nds_jump(Cpu *c, uint32_t a) { c->t = a & 1; c->r[15] = a & ~1u; }
static inline void nds_bx(Cpu *c, uint32_t a) { c->t = a & 1; c->r[15] = a & ~(c->t ? 1u : 3u); }

uint32_t nds_get_cpsr(Cpu *c);
uint32_t nds_get_spsr(Cpu *c);
void nds_msr(Cpu *c, int spsr, uint32_t fields, uint32_t v);
void nds_restore_spsr(Cpu *c);
void nds_user_bank_hint(Cpu *c);
uint32_t nds_cp15_read(Cpu *c, uint32_t key);
void nds_cp15_write(Cpu *c, uint32_t key, uint32_t v);
void nds_swi(Cpu *c, uint32_t num, uint32_t ret);
void nds_call_indirect(Cpu *c, uint32_t target, uint32_t ret);
void nds_interp_arm(Cpu *c, uint32_t addr, uint32_t insn);
void nds_interp_thumb(Cpu *c, uint32_t addr, uint32_t insn);

#ifdef __cplusplus
}
#endif
#endif
