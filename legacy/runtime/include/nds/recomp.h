/* Included by every generated C file. */
#ifndef NDS_RECOMP_H
#define NDS_RECOMP_H
#include "cpu.h"
#include "memory.h"

typedef struct NdsFunc {
    uint32_t addr;          /* bit 0 set: Thumb */
    void (*fn)(Cpu *c);
} NdsFunc;

typedef struct NdsModule {
    const char *name;       /* "arm9", "ov9_0003", ... */
    const NdsFunc *funcs;
    unsigned count;
    uint32_t ram, size;     /* where it lives; overlays are only active while loaded */
    int active;
} NdsModule;

void nds_register_module(NdsModule *m);
void nds_set_overlay_active(const char *name, int active);
void (*nds_lookup(uint32_t addr_with_thumb_bit))(Cpu *c);
void nds_run(Cpu *c);   /* the dispatcher loop */

#endif
