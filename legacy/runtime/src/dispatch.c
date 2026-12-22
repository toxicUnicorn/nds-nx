/* Address -> recompiled function, and the loop that runs the guest. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "nds/recomp.h"

#define MAX_MODULES 512
static NdsModule *modules[MAX_MODULES];
static int module_count;
static FILE *missing_log;

void nds_register_module(NdsModule *m) {
    if (module_count < MAX_MODULES) modules[module_count++] = m;
}

void nds_set_overlay_active(const char *name, int active) {
    for (int i = 0; i < module_count; i++)
        if (!strcmp(modules[i]->name, name)) modules[i]->active = active;
}

static void (*find(const NdsModule *m, uint32_t key))(Cpu *) {
    unsigned lo = 0, hi = m->count;
    while (lo < hi) {
        unsigned mid = (lo + hi) / 2;
        if (m->funcs[mid].addr < key) lo = mid + 1; else hi = mid;
    }
    return lo < m->count && m->funcs[lo].addr == key ? m->funcs[lo].fn : NULL;
}

void (*nds_lookup(uint32_t key))(Cpu *c) {
    /* overlays first: they are loaded over each other, only the active one counts */
    for (int i = module_count - 1; i >= 0; i--) {
        NdsModule *m = modules[i];
        if (!m->active || (key & ~1u) < m->ram || (key & ~1u) >= m->ram + m->size) continue;
        void (*f)(Cpu *) = find(m, key);
        if (f) return f;
    }
    return NULL;
}

static void note_missing(uint32_t key) {
    if (!missing_log) missing_log = fopen("missing_functions.txt", "a");
    if (missing_log) { fprintf(missing_log, "%08X %s\n", key & ~1u, key & 1 ? "thumb" : "arm"); fflush(missing_log); }
}

void nds_call_indirect(Cpu *c, uint32_t target, uint32_t ret) {
    nds_jump(c, target);
    void (*f)(Cpu *) = nds_lookup(target);
    if (f) { f(c); return; }
    note_missing(target);
    /* run the interpreter until the callee returns to ret */
    while (c->r[15] != ret) {
        void (*g)(Cpu *) = nds_lookup(c->r[15] | c->t);
        if (g) { g(c); continue; }
        if (c->t) nds_interp_thumb(c, c->r[15], RD16(c->r[15]));
        else nds_interp_arm(c, c->r[15], RD32(c->r[15]));
    }
}

void nds_run(Cpu *c) {
    for (;;) {
        uint32_t key = c->r[15] | c->t;
        void (*f)(Cpu *) = nds_lookup(key);
        if (f) { f(c); continue; }
        note_missing(key);
        if (c->t) nds_interp_thumb(c, c->r[15], RD16(c->r[15]));
        else nds_interp_arm(c, c->r[15], RD32(c->r[15]));
    }
}
