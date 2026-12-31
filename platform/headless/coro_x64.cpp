// nds-nx — ndskit's coroutines for x86-64 Linux in a few lines of assembly: ucontext
// asks the kernel at every switch, which would hide what the game's own work costs.
#include "coro.h"
#include "coro_depth.h"
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <new>

struct Coro { void* sp; CoroFunc f; void* arg; void* base; size_t size; };
extern "C" void nds_coro_swap(void** save, void* to);
extern "C" void nds_coro_start();
extern "C" [[noreturn]] void nds_coro_load(void* sp);
extern "C" [[noreturn]] void nds_coro_entry(Coro* c) { c->f(c->arg); std::abort(); }
asm(R"(
    .text
    .global nds_coro_swap
nds_coro_swap:
    push %rbp; push %rbx; push %r12; push %r13; push %r14; push %r15
    mov %rsp, (%rdi)
    mov %rsi, %rsp
    pop %r15; pop %r14; pop %r13; pop %r12; pop %rbx; pop %rbp
    ret
    .global nds_coro_load
nds_coro_load:
    mov %rdi, %rsp
    pop %r15; pop %r14; pop %r13; pop %r12; pop %rbx; pop %rbp
    ret
    .global nds_coro_start
nds_coro_start:
    .cfi_startproc
    .cfi_undefined rip
    mov %rbx, %rdi
    call nds_coro_entry
    .cfi_endproc
)");
static Coro* g_self;

// The stack's lowest 64 bytes, a known pattern from its start: gone, the stack ran over its end (coro_stack_ok).
static void canary_set(void* base) { std::memset(base, 0xA5, 64); }
// (its top 16 bytes, the first a stack growing down runs into: a switch looks at no more than that)
static bool canary_ok(const void* base) {
    uint64_t w[2];
    std::memcpy(w, (const uint8_t*)base + 48, sizeof w);
    return (w[0] & w[1]) == 0xA5A5A5A5A5A5A5A5ull && (w[0] | w[1]) == 0xA5A5A5A5A5A5A5A5ull;
}
Coro* coro_main() { static Coro m; if (!g_self) g_self = &m; return &m; }
// (the system gives the pages as they are touched. NDS_STACK_KB: as little as the Switch gives when memory is short)
size_t coro_stack(size_t most) {
    const char* e = std::getenv("NDS_STACK_KB");
    const int kb = e ? std::atoi(e) : 0;
    return kb > 0 ? std::min(most, (size_t)std::max(kb, 32) << 10) : most;
}
Coro* coro_new(CoroFunc f, void* arg, size_t stack) {
    stack = (stack + 15) & ~(size_t)15;
    uint8_t* base = (uint8_t*)std::aligned_alloc(16, stack);
    if (!base) return nullptr;                  // (the caller says so: nds_fatal, OUT_OF_MEMORY)
    coro_depth_lay(base, stack, false);         // (the top MiB: the rest is not touched until it is used)
    uint64_t* top = (uint64_t*)(base + stack) - 9;  // (16-aligned at the call in nds_coro_start)
    for (int i = 0; i < 8; ++i) top[i] = 0;
    Coro* c = new (std::nothrow) Coro{top, f, arg, base, stack};
    if (!c) { std::free(base); return nullptr; }
    canary_set(base);
    top[4] = (uint64_t)c;                       // rbx
    top[6] = (uint64_t)&nds_coro_start;         // the return address
    return c;
}
char* g_coro_floor;
static void enter(Coro* to) { g_self = to; g_coro_floor = to->base ? coro_floor(to->base, to->size) : nullptr; }
void coro_switch(Coro* to) { Coro* from = g_self; enter(to); nds_coro_swap(&from->sp, to->sp); }
Coro* coro_self() { return g_self; }
size_t coro_depth(const Coro* c) { return c->base ? coro_depth_seen(c->base, c->size, false) : 0; }
bool coro_past_half(const Coro* c) { return c->base && c->size / 2 <= (1u << 20) && coro_depth_past(c->base, c->size, c->size / 2); }
bool coro_stack_ok(const Coro* c) { return !c->base || canary_ok(c->base); }
void coro_jump(Coro* to) { enter(to); nds_coro_load(to->sp); }
