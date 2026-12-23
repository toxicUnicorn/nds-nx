// nds-nx — ndskit's coroutines for x86-64 Linux in a few lines of assembly: ucontext
// asks the kernel at every switch, which would hide what the game's own work costs.
#include "coro.h"
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <new>

struct Coro { void* sp; CoroFunc f; void* arg; };
extern "C" void nds_coro_swap(void** save, void* to);
extern "C" void nds_coro_start();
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
    .global nds_coro_start
nds_coro_start:
    .cfi_startproc
    .cfi_undefined rip
    mov %rbx, %rdi
    call nds_coro_entry
    .cfi_endproc
)");
static Coro* g_self;
Coro* coro_main() { static Coro m; if (!g_self) g_self = &m; return &m; }
Coro* coro_new(CoroFunc f, void* arg, size_t stack) {
    stack = (stack + 15) & ~(size_t)15;
    uint8_t* base = (uint8_t*)std::aligned_alloc(16, stack);
    if (!base) return nullptr;                  // (the caller says so: nds_fatal, OUT_OF_MEMORY)
    uint64_t* top = (uint64_t*)(base + stack) - 9;  // (16-aligned at the call in nds_coro_start)
    for (int i = 0; i < 8; ++i) top[i] = 0;
    Coro* c = new (std::nothrow) Coro{top, f, arg};
    if (!c) { std::free(base); return nullptr; }
    top[4] = (uint64_t)c;                       // rbx
    top[6] = (uint64_t)&nds_coro_start;         // the return address
    return c;
}
void coro_switch(Coro* to) { Coro* from = g_self; g_self = to; nds_coro_swap(&from->sp, to->sp); }
Coro* coro_self() { return g_self; }
