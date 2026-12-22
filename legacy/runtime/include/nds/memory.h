/* Guest memory. The DS address space is split into 16 MB regions by the top byte of the address.
 * Plain RAM regions (main RAM, WRAM, TCMs, VRAM banks once mapped) go through a pointer table, so a guest access is one
 * table load plus the access. I/O registers and unmapped regions (pointer NULL) take the slow path in io.c. */
#ifndef NDS_MEMORY_H
#define NDS_MEMORY_H
#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct NdsRegion {
    uint8_t *base;   /* NULL: slow path */
    uint32_t mask;   /* mirror mask inside the 16 MB region */
} NdsRegion;

extern NdsRegion nds_map[256];   /* the CPU that is running points at its own map (ARM9 and ARM7 differ) */

uint32_t nds_io_read(uint32_t a, int size);
void nds_io_write(uint32_t a, uint32_t v, int size);
uint8_t *nds_mem_init(void);

#define NDS_REGION(a) (&nds_map[(uint32_t)(a) >> 24])

static inline uint32_t RD32(uint32_t a) {
    NdsRegion *r = NDS_REGION(a); a &= ~3u;
    if (r->base) { uint32_t v; memcpy(&v, r->base + (a & r->mask), 4); return v; }
    return nds_io_read(a, 4);
}
/* LDR from an unaligned address rotates the word (ARM9 and ARM7 both do this). */
static inline uint32_t RD32R(uint32_t a) {
    uint32_t v = RD32(a), s = (a & 3) * 8;
    return s ? (v >> s) | (v << (32 - s)) : v;
}
static inline uint32_t RD16(uint32_t a) {
    NdsRegion *r = NDS_REGION(a); a &= ~1u;
    if (r->base) { uint16_t v; memcpy(&v, r->base + (a & r->mask), 2); return v; }
    return nds_io_read(a, 2);
}
static inline uint32_t RD8(uint32_t a) {
    NdsRegion *r = NDS_REGION(a);
    if (r->base) return r->base[a & r->mask];
    return nds_io_read(a, 1);
}
static inline void WR32(uint32_t a, uint32_t v) {
    NdsRegion *r = NDS_REGION(a); a &= ~3u;
    if (r->base) memcpy(r->base + (a & r->mask), &v, 4); else nds_io_write(a, v, 4);
}
static inline void WR16(uint32_t a, uint32_t v) {
    NdsRegion *r = NDS_REGION(a); a &= ~1u; uint16_t h = (uint16_t)v;
    if (r->base) memcpy(r->base + (a & r->mask), &h, 2); else nds_io_write(a, v & 0xFFFF, 2);
}
static inline void WR8(uint32_t a, uint32_t v) {
    NdsRegion *r = NDS_REGION(a);
    if (r->base) r->base[a & r->mask] = (uint8_t)v; else nds_io_write(a, v & 0xFF, 1);
}

#ifdef __cplusplus
}
#endif
#endif
