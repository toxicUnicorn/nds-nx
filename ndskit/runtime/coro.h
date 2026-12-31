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
size_t coro_depth(const Coro* c);                       // how much of its stack was ever used (0: not known here)
bool coro_past_half(const Coro* c);                     // ... more than half of it (quick: asked as the game runs)
bool coro_stack_ok(const Coro* c);                      // its stack has not run over its end (a mark at its bottom)
// The last room of the running coroutine's stack: a call that goes on into it is stopped (machine.cpp, arm_poll: every 32 calls or
// turns of a loop, so the room is what those may take) while what lies below the stack is still whole.
extern char* g_coro_floor;                              // null: not watched
inline bool coro_low() { return (char*)__builtin_frame_address(0) < g_coro_floor; }
inline char* coro_floor(void* base, size_t size) { const size_t room = size / 4 < (64u << 10) ? size / 4 : 64u << 10; return (char*)base + room; }
void  coro_switch(Coro* to);                            // from the running coroutine
Coro* coro_self();
