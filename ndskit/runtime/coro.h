// ndskit runtime — coroutines: host stacks that hand control to one another
// explicitly (Windows fibers; ucontext elsewhere). The machine runs each CPU,
// and each of a CPU's guest threads, on its own: recompiled code nests its
// calls on the host stack, so a guest thread that is switched out keeps its
// host frames where they are until it is switched back in.
#pragma once
#include <cstddef>

struct Coro;
typedef void (*CoroFunc)(void* arg);

Coro* coro_main();                                      // the calling thread, as a coroutine
size_t coro_stack(size_t most);                         // what to give the next one: `most`, or less where the host has little memory
Coro* coro_new(CoroFunc f, void* arg, size_t stack);    // starts on its first coro_switch; null: no memory for it
[[noreturn]] void coro_jump(Coro* to);                  // to it, nothing of the caller kept (its stack may be full)
bool coro_stack_ok(const Coro* c);                      // its stack has not run over its end (a mark at its bottom)
void  coro_switch(Coro* to);                            // from the running coroutine
Coro* coro_self();
