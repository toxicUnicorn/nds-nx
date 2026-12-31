// nds-nx — ndskit's coroutines (coro.h) for the Switch: newlib
// has no ucontext, so the switch is a few lines of AArch64 assembly. It
// saves what the AAPCS64 says a callee keeps (x19-x30, d8-d15) on the
// running stack, stores the stack pointer and loads the other's.
#include "coro.h"
#include "coro_depth.h"
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <new>
#include <unistd.h>
#include <algorithm>

struct Coro { void* sp; CoroFunc f; void* arg; void* stack; size_t size; };

extern "C" void nss_coro_swap(void** save_sp, void* new_sp);
extern "C" [[noreturn]] void nss_coro_load(void* new_sp);
extern "C" void nss_coro_trampoline();
extern "C" [[noreturn]] void nss_coro_entry(Coro* c) {
    c->f(c->arg);
    std::fprintf(stderr, "ndskit: a coroutine returned\n");
    std::exit(1);
}

asm(R"(
    .text
    .global nss_coro_swap
    .type nss_coro_swap, %function
nss_coro_swap:
    sub sp, sp, #176
    stp x19, x20, [sp, #0]
    stp x21, x22, [sp, #16]
    stp x23, x24, [sp, #32]
    stp x25, x26, [sp, #48]
    stp x27, x28, [sp, #64]
    stp x29, x30, [sp, #80]
    stp d8,  d9,  [sp, #96]
    stp d10, d11, [sp, #112]
    stp d12, d13, [sp, #128]
    stp d14, d15, [sp, #144]
    mov x2, sp
    str x2, [x0]
    mov sp, x1
nss_coro_resume:
    ldp x19, x20, [sp, #0]
    ldp x21, x22, [sp, #16]
    ldp x23, x24, [sp, #32]
    ldp x25, x26, [sp, #48]
    ldp x27, x28, [sp, #64]
    ldp x29, x30, [sp, #80]
    ldp d8,  d9,  [sp, #96]
    ldp d10, d11, [sp, #112]
    ldp d12, d13, [sp, #128]
    ldp d14, d15, [sp, #144]
    add sp, sp, #176
    ret
    .size nss_coro_swap, . - nss_coro_swap

    // to a coroutine with nothing saved of this one (coro_jump: its stack may have no room)
    .global nss_coro_load
    .type nss_coro_load, %function
nss_coro_load:
    mov sp, x0
    b nss_coro_resume
    .size nss_coro_load, . - nss_coro_load

    .global nss_coro_trampoline
    .type nss_coro_trampoline, %function
nss_coro_trampoline:
    .cfi_startproc
    .cfi_undefined x30
    mov x29, #0
    mov x0, x19
    bl nss_coro_entry
    brk #0
    .cfi_endproc
    .size nss_coro_trampoline, . - nss_coro_trampoline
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

Coro* coro_main() {
    static Coro m;
    if (!g_self) g_self = &m;
    return &m;
}

// All of a stack is memory taken here, touched or not, and the games tried have 9 to 117 threads. While there is
// plenty each gets what it is asked for. A program started from the Album has some 440 MB in all, and the cartridge is in
// it: there a stack is small, still many times what the deepest thread of the games tried has used (REVIEW.md).
static const size_t kPlenty = 512u << 20, kSmall = 1u << 20;
extern "C" char* fake_heap_end;
size_t coro_stack(size_t most) {
    const size_t left = (size_t)(fake_heap_end - (char*)sbrk(0));      // (what was given back below it is not counted)
    return left > kPlenty + most ? most : std::min(most, kSmall);
}

Coro* coro_new(CoroFunc f, void* arg, size_t stack) {
    stack = (stack + 15) & ~(size_t)15;
    void* mem = std::aligned_alloc(16, stack);
    Coro* c = mem ? new (std::nothrow) Coro{nullptr, f, arg, mem, stack} : nullptr;
    if (!c) { std::free(mem); return nullptr; }     // (the caller says so: nds_fatal, OUT_OF_MEMORY)
    canary_set(mem);
    coro_depth_lay(mem, stack, true);
    // the first swap into it "returns" to the trampoline with x19 = the coroutine
    uint64_t* frame = (uint64_t*)((uint8_t*)c->stack + stack - 176);
    for (int i = 0; i < 22; ++i) frame[i] = 0;
    frame[0] = (uint64_t)c;                              // x19
    frame[11] = (uint64_t)&nss_coro_trampoline;          // x30
    c->sp = frame;
    return c;
}

char* g_coro_floor;
static void enter(Coro* to) { g_self = to; g_coro_floor = to->stack ? coro_floor(to->stack, to->size) : nullptr; }

void coro_switch(Coro* to) {
    Coro* from = g_self;
    enter(to);
    nss_coro_swap(&from->sp, to->sp);
}

Coro* coro_self() { return g_self; }
void coro_jump(Coro* to) { enter(to); nss_coro_load(to->sp); }
size_t coro_depth(const Coro* c) { return c->stack ? coro_depth_seen(c->stack, c->size, true) : 0; }
bool coro_past_half(const Coro* c) { return c->stack && coro_depth_past(c->stack, c->size, c->size / 2); }
bool coro_stack_ok(const Coro* c) { return !c->stack || canary_ok(c->stack); }
