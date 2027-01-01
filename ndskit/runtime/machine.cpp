// ndskit runtime — the machine: the two CPUs in time, events, interrupts,
// and the guest's threads.
//
// Time. The recompiled code has no cycle counts; it has safe points (loop
// back-edges, calls, msr). A safe point stands for a fixed number of ticks
// (g_cfg.ticks9, ticks7). The machine runs in quanta (a quarter of a line,
// or up to the next event): the ARM9 runs until its clock passes the
// quantum's end, then the ARM7, then the events due are fired (lines,
// timers, the card) and raise interrupts. A run is the same run every time.
// A CPU that halts (CP15's wait for interrupt, HALTCNT, a BIOS wait) skips
// its quanta until IE & IF.
//
// Threads. Recompiled code nests its calls on the host stack, so each
// guest thread runs on its own coroutine (coro.h), and a CPU runs one at a
// time. A thread is switched out where the guest switches contexts:
//   * an exception return in recompiled code (the SDK's OS_LoadContext:
//     `ldm r0, {r0-r14}^; subs pc, lr, #4`), whose target is where the loaded
//     context goes;
//   * the BIOS's return from an interrupt (bios_irq), when the SDK's handler
//     has put another thread's context in the IRQ stack's frame.
// The target names the thread: an interrupt taken at a safe point pushes a
// marker as the return address (0x0F000000 + 16 x the thread's number),
// which the SDK saves in the thread's context and gives back when it loads
// it; a context saved by OS_SaveContext (a function that returns twice,
// recomp.discover) is found by its sp, which the runtime noted when the save
// returned (arm_context_saved); a function's entry is a new thread. A thread
// switched back in at its save point returns there through `bx lr`, and the
// recompiled caller of the save unwinds to it (ArmUnwind).
//
// All that is the SDK's shape. A program with a switch or an exception return of its own goes on as well, slower: a
// target that names no thread is run where it is, by the interpreter, on the host stack of the thread that went there
// (arm_bad_return), and on a new one once too many lie in each other.
#include "nds.h"
#include "coro.h"
#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <new>
#include <set>
#include <string>
#include <thread>
#include <unordered_set>
#include <utility>

NdsConfig g_cfg;

NdsCpu g_cpus[2];
static int g_running;
static uint64_t g_now, g_qend, g_vblanks;
static const char* g_stop;
static const uint64_t kQuantum = kLineTicks / 4;
static const int32_t kBudget = 32;
static int32_t g_budget_start[2];

int nds_running() { return g_running; }
// While a CPU runs: its clock and the safe points it has passed since it was last brought up to date (a timer's
// counter, a clock read twice, move on between them, as melonDS's do).
static int32_t g_set_aside[2];                      // (a budget set aside by arm_code_changed: not spent)
uint64_t nds_now() {
    if (!g_running) return g_now;
    const NdsCpu& cpu = nds_cpu(g_running);
    const int i = g_running == 9 ? 0 : 1;
    int32_t spent = g_budget_start[i] - cpu.c.budget - g_set_aside[i];
    return cpu.time + (spent > 0 ? (uint64_t)spent * (g_running == 9 ? g_cfg.ticks9 : g_cfg.ticks7) : 0);
}
uint64_t nds_vblanks() { return g_vblanks; }
void nds_count_vblank() { input_vblank(++g_vblanks); }

// ---- logging -----------------------------------------------------------------------------
bool (*g_log_hook)(const char*, size_t);
void (*g_log_end)();
void nds_log_end() {
    static std::atomic<bool> in;
    if (g_log_end && !in.exchange(true)) g_log_end();
}
void nds_line(const std::string& line) {
    const std::string s = line + "\n";
    if (!g_log_hook || !g_log_hook(s.data(), s.size())) std::fwrite(s.data(), 1, s.size(), stderr);
}
static void vlog(const char* tag, const char* fmt, va_list ap) {
    uint64_t t = nds_now();
    if (g_log_hook) {
        char line[1024];
        int n = std::snprintf(line, sizeof line, "[%5llu:%03llu %s] ", (unsigned long long)(t / kFrameTicks), (unsigned long long)(t % kFrameTicks / kLineTicks), tag);
        va_list again; va_copy(again, ap);
        const int more = std::vsnprintf(line + n, sizeof line - n - 1, fmt, again);
        va_end(again);
        // (a longer one goes the same way: to stderr it would meet the host's thread in the file, and they write over one another)
        const size_t all = (size_t)n + (size_t)std::max(more, 0) + 1;
        char* const room = all < sizeof line ? line : (char*)std::malloc(all + 1);
        if (room && room != line) {
            std::memcpy(room, line, (size_t)n);
            va_copy(again, ap);
            std::vsnprintf(room + n, all + 1 - (size_t)n, fmt, again);
            va_end(again);
        }
        char* const whole = room ? room : line;     // (no memory: its beginning)
        const size_t size = room ? all : sizeof line - 1;
        whole[size - 1] = '\n';
        const bool taken = more >= 0 && g_log_hook(whole, size);
        if (whole != line) std::free(whole);
        if (taken) return;
    }
    // (a line whole, whichever thread it is of)
    static std::mutex m;
    // (a thread that broke down in the middle of a line never gives it back: a second is waited, no more)
    std::unique_lock<std::mutex> l(m, std::try_to_lock);
    for (int n = 0; !l && n < 1000 && !l.try_lock(); ++n) std::this_thread::sleep_for(std::chrono::milliseconds(1));
    std::fprintf(stderr, "[%5llu:%03llu %s] ", (unsigned long long)(t / kFrameTicks),
                 (unsigned long long)(t % kFrameTicks / kLineTicks), tag);
    std::vfprintf(stderr, fmt, ap);
    std::fputc('\n', stderr);
}

static const char* tag() { return g_running == 9 ? "9" : g_running == 7 ? "7" : "-"; }

void nds_note(const char* fmt, ...) {
    va_list ap; va_start(ap, fmt); vlog(tag(), fmt, ap); va_end(ap);
}

void nds_trace(const char* fmt, ...) {
    if (!g_cfg.trace) return;
    va_list ap; va_start(ap, fmt); vlog(tag(), fmt, ap); va_end(ap);
}

void nds_once(const char* what, uint32_t key, const char* fmt, ...) {
    // (a game that clears all of the VRAM with half of its banks away comes here a hundred thousand times in a frame: the
    // last ones said are known without the set. `what` is a literal, its address its name: the low half, as the literals of one program are within 4 GB)
    static std::atomic<uint64_t> lately[64];
    const uint64_t mine = (uint64_t)key << 32 | (uint32_t)(uintptr_t)what;
    std::atomic<uint64_t>& said = lately[(key ^ key >> 6 ^ mine >> 3) & 63];
    if (said.load(std::memory_order_relaxed) == mine) return;
    said.store(mine, std::memory_order_relaxed);
    static std::set<std::pair<std::string, uint32_t>> seen;
    static std::mutex m;                        // the 2D engines' threads ask too
    std::lock_guard<std::mutex> l(m);
    if (!seen.insert({what, key}).second) return;
    va_list ap; va_start(ap, fmt); vlog(tag(), fmt, ap); va_end(ap);
}

static void report();

// ---- the last events of the game's code (rt.h), for the report ----------------------------
struct Trail { uint64_t vblank; int cpu; const char* what; uint32_t a, b, times; };
static Trail g_trail[64];
static uint64_t g_trail_n;

void nds_trail(int cpu, const char* what, uint32_t a, uint32_t b) {
    // (the same again, at once: counted, not another line)
    Trail* last = g_trail_n ? &g_trail[(g_trail_n - 1) % 64] : nullptr;
    if (last && last->cpu == cpu && last->what == what && last->a == a && last->b == b) { ++last->times; last->vblank = nds_vblanks(); return; }
    g_trail[g_trail_n % 64] = {nds_vblanks(), cpu, what, a, b, 1};
    ++g_trail_n;                                    // (counted once it is whole: a crash meanwhile reports the rest)
}

// the first time a place is interpreted (each time after says nothing new)
static void trail_interpreted(int cpu, const char* what, uint32_t key, uint32_t lr) {
    static std::unordered_set<uint32_t> seen;
    if (seen.size() < 4096 && seen.insert(key | (uint32_t)(cpu == 7) << 31).second) nds_trail(cpu, what, key, lr);
}

void (*g_exit_hook)();
void (*g_told_hook)(const char* kind, bool saved);
void (*g_session_hook)();

// How the run ended, in the log's last line (`exit: KIND`): a log with none was cut short (INCOMPLETE_LOG).
static const char* g_exit_kind = "GUEST_FATAL";
static std::atomic<const char*> g_worker_kind{"HOST_EXCEPTION"};        // ... for the fault of another thread
static const std::thread::id g_home = std::this_thread::get_id();       // the game's thread (where the program starts)
bool nds_at_home() { return std::this_thread::get_id() == g_home; }
void nds_exit_kind(const char* kind) { if (nds_at_home()) g_exit_kind = kind; else g_worker_kind = kind; }

// Kept from the start for a run out of memory: given back then, the report and the save can still be written.
static void* g_reserve = std::malloc(4u << 20);
void nds_out_of_memory() {
    if (!nds_at_home()) { g_worker_kind = "OUT_OF_MEMORY"; return; }    // (the reserve is given back where it is needed)
    g_exit_kind = "OUT_OF_MEMORY";
    std::free(g_reserve);
    g_reserve = nullptr;
}

// An exception that nobody takes: no memory for one more vector, or for the cartridge itself. The program would be gone with
// not a word in the log nor on the screen.
[[noreturn]] static void ended_by_exception() {
    if (!nds_at_home()) {
        try {
            if (auto e = std::current_exception()) std::rethrow_exception(e);
        } catch (...) { nds_guarded_fault(); }
        nds_worker_dead("HOST_EXCEPTION", "host: an exception nobody took");
    }
    static std::atomic<bool> in;
    if (in.exchange(true)) std::_Exit(1);
    try {
        if (auto e = std::current_exception()) std::rethrow_exception(e);
    } catch (const std::bad_alloc&) {
        nds_out_of_memory();
        nds_fatal("no memory was left for something the program asked for");
    } catch (...) {}
    nds_exit_kind("HOST_EXCEPTION");
    nds_fatal("host: an exception nobody took");
}
[[maybe_unused]] static const auto g_terminate = std::set_terminate(ended_by_exception);

// Who ends the program: the first to come here, and another thread then stands still, till the program is gone.
static std::atomic<std::thread::id> g_ender;
static bool ending() { return g_ender.load() != std::thread::id(); }
[[noreturn]] static void stand_still() { for (;;) std::this_thread::sleep_for(std::chrono::seconds(1)); }
static bool g_closing, g_in_end;                     // (the game's thread's: nds_closing, and end_program)
bool nds_ended_elsewhere() { return ending() && g_ender.load() != std::this_thread::get_id(); }
static void end_is_mine() {
    std::thread::id was;
    if (!g_ender.compare_exchange_strong(was, std::this_thread::get_id()) && was != std::this_thread::get_id()) stand_still();
}

// Step by step, each once: a fault in one of them comes here again, and goes on with the next.
[[noreturn]] static void end_program() {
    end_is_mine();
    g_in_end = true;
    static int step;
    static void (*told)(const char*, bool);
    for (;;)
        switch (step++) {
        case 0: nds_log_end(); break;
        case 1: cart_save(); break;                 // the player's save is not the fault's: keep it, before all that may go wrong
        case 2:                                     // (the report's tables need memory; and the game's own state, with its thread out of it)
            if (nds_at_home() && std::strcmp(g_exit_kind, "OUT_OF_MEMORY") != 0) report();
            else input_record_flush();              // (its buffer is its own: no memory asked for)
            break;
        case 3: if (g_session_hook && nds_at_home()) g_session_hook(); break;
        case 4:
            nds_note("exit: %s", g_exit_kind);      // (the log's last line)
            std::fflush(stderr);
            told = g_told_hook;
            break;
        case 5:                                     // (twice: what it could not finish for a fault of its own; else there is nothing left)
        case 6: if (g_exit_hook) g_exit_hook(); break;
        case 7: if (told) told(g_exit_kind, cart_saved()); break;
        default: std::_Exit(1);
        }
}

// ---- a fault on another thread (nds.h) ---------------------------------------------------
static struct { std::atomic<bool> claimed; const char* kind; char text[512]; } g_worker;
int g_worker_faulty;
void (*g_worker_gone)();

void nds_worker_fault(const char* kind, const char* text) {
    if (g_worker.claimed.exchange(true)) return;    // (the first is told: what comes after may well come of it)
    g_worker.kind = kind;
    std::snprintf(g_worker.text, sizeof g_worker.text, "%s", text);
    __atomic_store_n(&g_worker_faulty, 1, __ATOMIC_RELEASE);
}

void nds_guarded_fault() {
    try { throw; }
    catch (const NdsWorkerFault&) {}                // (kept already)
    catch (const std::bad_alloc&) { nds_worker_fault("OUT_OF_MEMORY", "no memory was left for something a thread of the program's own asked for"); }
    catch (const std::exception& e) { nds_worker_fault("HOST_EXCEPTION", e.what()); }
    catch (...) { nds_worker_fault("HOST_EXCEPTION", "host: an exception on a thread of the program's own"); }
}

void nds_worker_check_now() {
    if (!nds_at_home()) return;
    if (nds_ended_elsewhere()) stand_still();
    if (g_closing || g_in_end) { gpu2d_abandon(); return; }     // (it waits for them as it ends, too: for this one's work no more)
    end_is_mine();
    gpu2d_abandon();                                // (what it was at is never done)
    if (!std::strcmp(g_worker.kind, "OUT_OF_MEMORY")) nds_out_of_memory();
    g_exit_kind = g_worker.kind;
    nds_note("on another thread: %s", g_worker.text);
    end_program();
}

void nds_worker_dead(const char* kind, const char* text) {
    nds_worker_fault(kind, text);
    auto gone = [] {
        if (!g_worker_gone) stand_still();
        gpu2d_gone();
        g_worker_gone();
        stand_still();
    };
    // (a slow card is no reason: three seconds from when the save is written, half a minute at most)
    for (int all = 0, ms = 0; ms < 3000 && all < 30000; all += 5, ms = cart_saving() ? 0 : ms + 5) {
        if (ending()) gone();
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    end_is_mine();
    gpu2d_abandon();
    g_exit_kind = g_worker.kind;
    nds_note("on another thread, and the game's does not answer: %s", g_worker.text);
    end_program();
}

void nds_fatal(const char* fmt, ...) {
    va_list ap; va_start(ap, fmt);
    if (!nds_at_home()) {
        char text[sizeof g_worker.text];
        std::vsnprintf(text, sizeof text, fmt, ap);
        va_end(ap);
        nds_worker_fault(g_worker_kind, text);
        throw NdsWorkerFault{};
    }
    vlog(tag(), fmt, ap);
    va_end(ap);
    end_program();
}

// ---- events ------------------------------------------------------------------------------
struct Event { uint64_t when; NdsEventFn fn; bool on; };
static Event g_ev[EV_COUNT];

void nds_event_set(int ev, NdsEventFn fn) { g_ev[ev].fn = fn; }
static uint64_t g_soonest;
void nds_schedule(int ev, uint64_t when) { g_ev[ev].when = when; g_ev[ev].on = true; g_soonest = std::min(g_soonest, when); }
void nds_cancel(int ev) { g_ev[ev].on = false; }

// The first event before `by`, or a time not before it. (g_soonest: when the soonest is, or earlier, for one that is moved or
// taken away leaves it; the events are gone through only when it says that one may be near.)
static uint64_t next_event(uint64_t by) {
    if (g_soonest >= by) return by;
    uint64_t t = UINT64_MAX;
    for (auto& e : g_ev) if (e.on && e.when < t) t = e.when;
    return g_soonest = t;
}

static void fire_events() {
    if (g_now < g_soonest) return;
    for (;;) {
        int best = -1;
        for (int i = 0; i < EV_COUNT; ++i)
            if (g_ev[i].on && g_ev[i].when <= g_now && (best < 0 || g_ev[i].when < g_ev[best].when)) best = i;
        if (best < 0) return;
        g_ev[best].on = false;
        g_ev[best].fn(g_ev[best].when);
    }
}

// ---- threads -------------------------------------------------------------------------------
struct Thread {
    Coro* co;
    int cpu, num;
    uint32_t marker;                    // the return address an interrupt taken in it pushes
    uint32_t key;                       // where it was last switched in (its entry, first)
    bool saved;                         // a context save returned in it and it has not run on since
    uint32_t saved_sp;
    bool left;                          // switched away from by an exception return (arm_exception_return)
    bool restart;                       // taken again for a new thread: to its base, then to its key
    std::vector<std::pair<const uint32_t*, uint32_t>> landings;   // of the calls in it that wait for one (ArmLanding)
    // one of the game's own coroutines, left by arm_exchange and not gone back to since: its sp and lr, and where its sp lies
    bool own;
    uint32_t own_sp, own_lr, own_at;
    size_t stack;                       // the host's, in bytes
    int nested;                         // places the analysis did not know, run one within another (arm_bad_return)
};
static const int kNested = 32;
static std::vector<Thread*> g_threads[2];
static Thread* g_cur[2];
static Coro* g_main_co;
static const size_t kStack = 16u << 20;
static size_t g_stacks;                 // the bytes of all of them
static int g_restarts[2];

// The SDK's threads come and go (a loader made for each scene, ended by OS_ExitThread); each of ours holds a host
// stack. A thread left by an exception return with no context saved in it since it last ran can never be taken up
// again: thread_for goes to a thread by its saved context's sp, or by the marker of an interrupt taken in it (which
// leaves it in nds_irq_return, not here). Such a thread is taken for the next new one instead of another stack. A
// thread whose saved context's sp another thread has since saved at is one too (arm_context_saved).
struct ThreadRestart {};

static int ci(int cpu) { return cpu == 9 ? 0 : 1; }
static bool is_marker(uint32_t a) { return (a & 0xFFF0000Fu) == 0x0F000000u; }

// Whether there is code to interpret at pc: any memory of the CPU's (the ARM9's ITCM goes from 0 to 0x01FFFFFF).
static bool code_at(int cpu, uint32_t pc) {
    uint32_t insn;
    return nds_mem_read(cpu, pc & ~1u, &insn, (pc & 1) ? 2 : 4);
}

static void thread_main(void* p) {
    Thread* t = (Thread*)p;
    ArmContext& c = nds_cpu(t->cpu).c;
    uint32_t key = t->key;
    perf_to(t->cpu == 9 ? PERF_ARM9 : PERF_ARM7);
    for (;;) {
        try {
            arm_call(c, key);
        } catch (const ArmUnwind& u) {
            nds_fatal("thread %d: an unwind to %08X reached its base", t->num, u.pc);
        } catch (const ThreadRestart&) {
            key = t->key;                   // a new thread in this one's place: its context is loaded already
            perf_to(t->cpu == 9 ? PERF_ARM9 : PERF_ARM7);   // (its time to its CPU, as a new thread's)
            continue;
        }
        // (code nobody knew beforehand, such as a few instructions written on the stack, is interpreted)
        if (!arm_lookup(c.cpu, c.pc) && !code_at(c.cpu, c.pc))
            nds_fatal("thread %d (from %08X) returned to %08X", t->num, t->key, c.pc);
        key = c.pc;                     // returned to an entry: the SDK's OS_ExitThread
    }
}

// A thread interrupted and never gone back to, because the handler wrote another place into the frame it returns by:
// its marker lies in no memory and no register of the guest's, so nothing can name it any more. Looked for (over all
// the memory) when a new thread finds none to take and there are more than a game has of its own; then again only once
// kMoreThreads have come on top of those still named, so that a program with many live ones does not pay for a look at
// each new one.
static const size_t kManyThreads = 16, kMoreThreads = 8;
static struct { size_t at = kManyThreads; uint32_t looks = 0, found = 0; double ms = 0, longest = 0; } g_forget[2];
static void forget_threads(int cpu) {
    auto& ts = g_threads[ci(cpu)];
    auto& f = g_forget[ci(cpu)];
    if (ts.size() < f.at) return;
    const auto began = std::chrono::steady_clock::now();
    std::vector<bool> named(ts.size());
    auto look = [&](uint32_t v) {           // (the marker, or the marker + 4 that an interrupt leaves in lr)
        if (v - 0x0F000000u < 16u * (uint32_t)ts.size() && (v & 15u) <= 4) named[(v - 0x0F000000u) / 16] = true;
    };
    // (a handler may keep it by halfwords; a marker's upper one is 0F00-0F0F, rare: 64 at once are asked for it first)
    static_assert(sizeof g_mem % 128 == 0);
    for (size_t at = 0; at < sizeof g_mem; at += 128) {
        uint16_t h[64];
        std::memcpy(h, g_mem + at, sizeof h);
        unsigned any = 0;
        for (uint16_t x : h) any |= (x & 0xFFF0u) == 0x0F00u;
        if (!any) continue;
        for (size_t k = at ? 0 : 2; k < sizeof h; k += 2) {
            uint32_t v;
            std::memcpy(&v, g_mem + at + k - 2, 4);
            look(v);
        }
    }
    const ArmContext& c = nds_cpu(cpu).c;
    for (uint32_t v : c.r) look(v);
    for (auto& bank : c.bank) for (uint32_t v : bank) look(v);
    uint32_t found = 0;
    for (Thread* t : ts)
        if (t != g_cur[ci(cpu)] && !t->saved && !t->left && !named[t->num]) { t->left = true; ++found; }
    f.at = std::max(kManyThreads, ts.size() - found + kMoreThreads);
    f.found += found;
    const double ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - began).count();
    ++f.looks;
    f.ms += ms;
    f.longest = std::max(f.longest, ms);
}

static Thread* new_thread(int cpu, uint32_t key) {
    // (a coroutine whose sp is no longer where it was put is gone: its block is another's now)
    for (Thread* t : g_threads[ci(cpu)])
        if (uint32_t sp; t->own && !(nds_mem_read(cpu, t->own_at, &sp, 4) && sp == t->own_sp)) t->own = false;
    for (int k = 0; k < 2; ++k) {
        for (Thread* t : g_threads[ci(cpu)])
            if (t->left && !t->saved && !t->own && !t->restart && t != g_cur[ci(cpu)]) {
                t->restart = true;
                t->key = key;
                ++g_restarts[ci(cpu)];
                nds_trace("ARM%d: thread %d starts again, at %08X", cpu, t->num, key);
                return t;
            }
        if (!k) forget_threads(cpu);
    }
    int num = (int)g_threads[ci(cpu)].size();
    Thread* t = new (std::nothrow) Thread{};
    if (t) {
        t->cpu = cpu;
        t->num = num;
        t->marker = 0x0F000000u + 16u * (uint32_t)num;
        t->key = key;
        t->stack = coro_stack(kStack);
        t->co = coro_new(thread_main, t, t->stack);
    }
    bool listed = false;
    if (t && t->co) {
        try { g_threads[ci(cpu)].push_back(t); listed = true; } catch (const std::bad_alloc&) {}
    }
    if (!listed) {                      // (nothing thrown on the way here: no memory may be left even for that)
        nds_out_of_memory();
        nds_fatal("no memory for thread %d's stack (ARM%d, %d threads, %d MiB of stacks before it; %d taken again)", num, cpu,
                  num + 1, (int)(g_stacks >> 20), g_restarts[ci(cpu)]);
    }
    g_stacks += t->stack;
    if (t->stack < kStack)
        nds_once("small stack", 0, "threads: little memory is left, so from here each new one has a stack of %d KiB", (int)(t->stack >> 10));
    nds_trace("ARM%d: thread %d starts at %08X", cpu, t->num, key);
    if (t->num >= 8)                    // (a game's own threads are few: a count past them is worth a line in the log)
        nds_note("ARM%d: thread %d starts at %08X (%d MiB of stacks; %d threads taken again)", cpu, t->num, key,
                 (int)(g_stacks >> 20), g_restarts[ci(cpu)]);
    return t;
}

static uint32_t ld_insn(int cpu, uint32_t a) {
    uint32_t v = 0;
    nds_mem_read(cpu, a & ~1u, &v, (a & 1) ? 2 : 4);
    return v;
}

// Where a context save's context goes back to: its `bx lr` (ARM or Thumb).
static bool at_return(int cpu, uint32_t k) {
    uint32_t ins = ld_insn(cpu, k);
    return (k & 1) ? (ins & 0xFFFF) == 0x4770u : ins == 0xE12FFF1Eu;
}

// The thread a context goes to, from its target and its sp; null: no thread is known for it, and it is no function's
// entry (a switch, or an exception return, of the program's own).
static Thread* thread_for(ArmContext& c, uint32_t key) {
    auto& ts = g_threads[ci(c.cpu)];
    if (is_marker(key)) {
        uint32_t n = (key - 0x0F000000u) / 16;
        if (n < ts.size()) return ts[n];
        nds_fatal("a context goes to the marker %08X of no thread", key);
    }
    // (a saved context goes back to its save's return, a `bx lr` that is no function's entry; a new thread may start
    // on the sp an old one saved at, even with a function that is only a `bx lr`)
    for (Thread* t : ts)
        if (t->saved && t->saved_sp == c.r[13] && at_return(c.cpu, key) && !arm_lookup(c.cpu, key)) return t;
    if (arm_lookup(c.cpu, key)) return new_thread(c.cpu, key);
    if (!code_at(c.cpu, key))
        nds_fatal("a context goes to %08X (sp %08X): no thread saved there, nor memory", key, c.r[13]);
    nds_once("context", key | (uint32_t)(c.cpu == 7) << 31, "ARM%d: a context goes to %08X (sp %08X), saved by nothing known: interpreted",
             c.cpu, key, c.r[13]);
    return nullptr;
}

static void yield();
static void stack_check();

// Switch the running CPU to thread t, which goes to `key`; returns when the
// calling thread is switched back in (its own key is then t->key).
//
// A switch takes the rest of the CPU's quantum: the other CPU runs before
// the new thread does. On the DS the SDK's reschedule, its context's save
// and load (the CP's with them) and the way back from the interrupt are a
// long path, and what the other CPU's interrupt handler writes at the same
// event is there by the time the woken thread reads it (a frame's start
// reading the VBlank count the ARM7 keeps, 0x027FFC3C, checked on a 2008
// cartridge against melonDS).
static void switch_to(int cpu, Thread* t, uint32_t key) {
    NdsCpu& p = nds_cpu(cpu);
    if (p.time < g_qend) p.time = g_qend;
    yield();
    t->key = key;
    t->saved = false;
    stack_check();
    g_cur[ci(cpu)] = t;
    nds_trace("ARM%d: to thread %d at %08X", cpu, t->num, key);
    coro_switch(t->co);
}

// A game's own change of coroutines: each has a host stack, as the SDK's threads have, but the CPU's time goes on with no break
// (it is a call and a return, no rescheduling).
void arm_exchange(ArmContext& c, uint32_t sp, uint32_t lr, uint32_t at) {
    ARM_NO_TRIAL();
    const int cpu = c.cpu;
    Thread* self = g_cur[ci(cpu)];
    if (!self) return;
    Thread* t = nullptr;
    for (Thread* o : g_threads[ci(cpu)])
        if (o != self && o->own && o->own_sp == c.r[13] && o->own_lr == c.r[14]) t = o;
    if (!t) {
        if (!at) return;                                // (a longjmp, or a way back of a kind not known here)
        if (c.r[13] == sp && c.r[14] == lr) {           // (to itself)
            if (c.pc != arm_iw(lr) && at_return(cpu, c.pc)) c.pc = arm_iw(lr);
            return;
        }
        // (neither left here before nor the beginning of one: found as any return that goes elsewhere, arm_bad_return)
        if (!arm_lookup(cpu, c.pc)) return;
    }
    for (Thread* o : g_threads[ci(cpu)])                // (one that was left at this very place is gone)
        if (o != self && o != t && o->own && o->own_sp == sp) o->own = false;
    self->own = at != 0;
    self->left = true;
    self->own_sp = sp;
    self->own_lr = lr;
    self->own_at = at;
    if (!t) t = new_thread(cpu, c.pc);
    t->own = false;
    if (!t->restart) t->left = false;
    t->key = c.pc;
    stack_check();
    g_cur[ci(cpu)] = t;
    const int mine = perf_to(cpu == 9 ? PERF_ARM9 : PERF_ARM7);
    coro_switch(t->co);
    perf_to(mine);
    self->left = false;
    if (self->restart) {                                // (gone, and taken for a new one)
        self->restart = false;
        throw ThreadRestart{};
    }
    if (c.pc != arm_iw(lr) && at_return(cpu, c.pc)) c.pc = arm_iw(lr);      // (to its place in the change itself, a `bx lr`)
}

void arm_context_saved(ArmContext& c) {
    ARM_NO_TRIAL();
    Thread* t = g_cur[ci(c.cpu)];
    t->saved = true;
    t->saved_sp = c.r[13];
    // another thread saved at this sp before is gone: the guest's stack there is this one's now (a thread made again
    // on the same stack), so nothing can go back to it; it is taken for the next new thread (new_thread)
    for (Thread* o : g_threads[ci(c.cpu)])
        if (o != t && o->saved && o->saved_sp == t->saved_sp) o->saved = false;
}


// An exception return in recompiled code: CPSR = SPSR, then to the target.
void arm_exception_return(ArmContext& c, uint32_t target) {
    ARM_NO_TRIAL();
    arm_restore_cpsr(c, target);
    Thread* self = g_cur[ci(c.cpu)];
    Thread* t = thread_for(c, c.pc);
    if (!t) {
        if (self->nested < kNested) return;     // (whoever waits for this code to return sees where it went: arm_bad_return)
        t = new_thread(c.cpu, c.pc);
    }
    if (t == self) {
        if (c.pc == self->marker) nds_fatal("an exception return to the marker %08X of its own thread", c.pc);
        self->saved = false;            // the context this thread saved, loaded with no other between
        c.pc = arm_iw(c.r[14]);
        return;
    }
    self->left = true;
    switch_to(c.cpu, t, c.pc);
    self->left = false;
    if (self->restart) {                // taken for a new thread: what it was doing is over
        self->restart = false;
        throw ThreadRestart{};
    }
    // switched back in: at the return of a context save (`bx lr` there)
    uint32_t k = self->key;
    if (at_return(c.cpu, k)) {
        c.pc = arm_iw(c.r[14]);
        return;
    }
    nds_fatal("thread %d switched back in at %08X, not a return", self->num, k);
}

// The BIOS's return from an interrupt (bios_irq): the frame popped, CPSR =
// SPSR_irq, c.pc the target. Back to the interrupted code, or to another thread.
void nds_irq_return(ArmContext& c) {
    Thread* self = g_cur[ci(c.cpu)];
    if (c.pc == self->marker) return;
    Thread* t = thread_for(c, c.pc);
    if (!t) t = new_thread(c.cpu, c.pc);        // (its handler wrote another place into the frame)
    if (t == self) nds_fatal("the interrupt returned to %08X in its own thread", c.pc);
    switch_to(c.cpu, t, c.pc);
    self->left = false;
    if (self->restart) {                // (forget_threads)
        self->restart = false;
        throw ThreadRestart{};
    }
    if (self->key != self->marker)
        nds_fatal("thread %d (interrupted) switched back in at %08X", self->num, self->key);
}

uint32_t nds_irq_marker(int cpu) {
    Thread* t = g_cur[ci(cpu)];
    t->saved = false;
    return t->marker;
}

// ---- interrupts and time on a CPU ----------------------------------------------------------
// A safe point brought forward by arm_code_changed: what was left of the budget, given back at
// that safe point, so that the CPU's time goes as if nothing had been.

static void give_back(NdsCpu& cpu) {
    int32_t& left = g_set_aside[ci(cpu.id)];
    cpu.c.budget += left;
    left = 0;
}

static void force_poll(NdsCpu& cpu) {
    give_back(cpu);
    int i = ci(cpu.id);
    if (cpu.c.budget > 0) { g_budget_start[i] -= cpu.c.budget; cpu.c.budget = 0; }
}

void nds_irq_update(int cpu) {
    NdsCpu& p = nds_cpu(cpu);
    p.c.irq = (p.ime & 1) && (p.ie & p.iflags);
    if (p.c.irq && !p.c.i) force_poll(p);
}

static uint64_t g_irq_count[2][32];

void mmio_coverage(FILE* f);
void dma_coverage(FILE* f);
void nds_coverage(const char* path) {
    FILE* f = std::fopen(path, "w");
    if (!f) return;
    mmio_coverage(f);
    dma_coverage(f);
    for (int c = 0; c < 2; ++c)
        for (int b = 0; b < 32; ++b)
            if (g_irq_count[c][b]) std::fprintf(f, "%llu irq ARM%d %d\n", (unsigned long long)g_irq_count[c][b], c ? 7 : 9, b);
    std::fclose(f);
}

void nds_irq_raise(int cpu, int bit) {
    NdsCpu& p = nds_cpu(cpu);
    p.iflags |= 1u << bit;
    ++g_irq_count[ci(cpu)][bit];
    nds_irq_update(cpu);
}

// A thread's host stack run over its end corrupts whatever lies below it, silently: seen at each switch, and
// reported from the main stack (the thread's own has no room left), where the CPUs are run.
static int g_overflow;                  // the CPU whose thread's stack ran over (0: none)
static void stack_check() {
    Coro* self = coro_self();
    if (self != g_main_co && (coro_low() || !coro_stack_ok(self))) {
        g_overflow = g_running ? g_running : 9;
        coro_jump(g_main_co);           // never back, nothing written on this stack
    }
}

static void yield() {
    stack_check();
    int mine = perf_to(PERF_OTHER);                 // (the part it was in, again when it is switched in)
    coro_switch(g_main_co);
    perf_to(mine);
}

static void take_irqs(ArmContext& c) {
    for (int n = 0; c.irq && !c.i && n < 8; ++n) bios_irq(c);
}

static uint32_t guest_of(int cpu, const void* p);

// The calls traced (--calls): the last entries of each CPU, with lr and the thread.
int g_arm_trace;
struct Call { uint32_t key, lr; int thread; uint64_t vbl; };
static const unsigned kCalls = 1u << 16;
static Call g_calls[2][kCalls];
static unsigned g_calls_pos[2];

void arm_trace_enter(ArmContext& c, uint32_t key) {
    int i = ci(c.cpu);
    Thread* t = g_cur[i];
    g_calls[i][g_calls_pos[i]++ % kCalls] = {key, c.r[14], t ? t->num : -1, g_vblanks};
    if (key == g_cfg.break_at && c.cpu == g_cfg.break_cpu) nds_fatal("break at %08X (lr %08X)", key, c.r[14]);
}

// The last n calls, a run of the same call and caller printed once with its count.
static void print_calls(int cpu, unsigned n) {
    int i = ci(cpu);
    unsigned end = g_calls_pos[i], start = end > kCalls ? end - kCalls : 0;
    std::vector<std::pair<Call, unsigned>> runs;
    for (unsigned k = start; k < end; ++k) {
        const Call& e = g_calls[i][k % kCalls];
        if (!runs.empty() && runs.back().first.key == e.key && runs.back().first.lr == e.lr) ++runs.back().second;
        else runs.push_back({e, 1});
    }
    std::fprintf(stderr, "    last calls:\n");
    for (size_t k = runs.size() > n ? runs.size() - n : 0; k < runs.size(); ++k) {
        const Call& e = runs[k].first;
        std::fprintf(stderr, "      [v%llu t%d] %08X  lr %08X", (unsigned long long)e.vbl, e.thread, e.key, e.lr);
        if (runs[k].second > 1) std::fprintf(stderr, "  x%u", runs[k].second);
        std::fprintf(stderr, "\n");
    }
}

// A store into the watched range: the value, and where from (the recompiled
// function that stored, by its host return address; the thread; lr).
void nds_watch_hit(int cpu, uint32_t a, uint32_t v, int size) {
    uint32_t fn = guest_of(cpu, __builtin_return_address(0));
    const ArmContext& c = nds_cpu(cpu).c;
    Thread* t = g_cur[ci(cpu)];
    nds_note("watch: ARM%d %d-byte store of %08X to %08X in %08X (thread %d, lr %08X, sp %08X)", cpu, size, v, a, fn,
             t ? t->num : -1, c.r[14], c.r[13]);
}

// Where each CPU has been polling: the host return address of its last
// polls lies in the recompiled function that polled; the modules' tables map
// it back to that function's guest entry (the nearest entry below it in the
// host's code, as the compiler lays out a file's functions in order).
static void* g_ring[2][256];
static unsigned g_ring_pos[2];

struct HostFn { uintptr_t host; uint32_t key; };
static std::vector<HostFn> g_hostfns[2];

static uint32_t guest_of(int cpu, const void* p) {
    auto& v = g_hostfns[ci(cpu)];
    if (v.empty()) {
        for (int m = 0; m < g_arm_nmodules; ++m)
            if (g_arm_modules[m]->cpu == cpu)
                for (uint32_t k = 0; k < g_arm_modules[m]->nfuncs; ++k)
                    v.push_back({(uintptr_t)g_arm_modules[m]->funcs[k].fn, g_arm_modules[m]->funcs[k].key});
        std::sort(v.begin(), v.end(), [](const HostFn& a, const HostFn& b) { return a.host < b.host; });
    }
    auto it = std::upper_bound(v.begin(), v.end(), (uintptr_t)p,
                               [](uintptr_t x, const HostFn& f) { return x < f.host; });
    return it == v.begin() ? 0 : (it - 1)->key;
}

static void hot_spots(int cpu) {
    std::vector<std::pair<uint32_t, int>> n;
    for (void* p : g_ring[ci(cpu)]) {
        if (!p) continue;
        uint32_t k = guest_of(cpu, p);
        auto it = std::find_if(n.begin(), n.end(), [&](auto& e) { return e.first == k; });
        if (it == n.end()) n.push_back({k, 1}); else ++it->second;
    }
    std::sort(n.begin(), n.end(), [](auto& a, auto& b) { return a.second > b.second; });
    std::fprintf(stderr, "    polling in:");
    for (size_t i = 0; i < n.size() && i < 8; ++i) std::fprintf(stderr, " %08X (%d)", n[i].first, n[i].second);
    std::fprintf(stderr, "\n");
}

void arm_poll(ArmContext& c) {
    ARM_NO_TRIAL();
    NdsCpu& cpu = nds_cpu(c.cpu);
    int i = ci(c.cpu);
    if (g_set_aside[i]) {
        if (c.irq && !c.i) g_set_aside[i] = 0;       // (unmasked meanwhile: taken now, as arm_set_cpsr means it)
        give_back(cpu);
        if (c.budget >= 0) return;
    }
    g_ring[i][g_ring_pos[i]++ % 256] = __builtin_return_address(0);
#ifdef NDS_PROFILE
    nds_prof_sample(c.cpu, (uint32_t)(g_budget_start[i] - c.budget));
#endif
    cpu.time += (uint64_t)(g_budget_start[i] - c.budget) * (c.cpu == 9 ? g_cfg.ticks9 : g_cfg.ticks7);
    c.budget = g_budget_start[i] = kBudget;
    if (cpu.time >= g_qend || __builtin_expect(coro_low(), 0)) yield();     // (low: the run ends there)
    if (c.irq && !c.i) take_irqs(c);
}

void nds_halt(ArmContext& c) {
    NdsCpu& cpu = nds_cpu(c.cpu);
    give_back(cpu);
    cpu.time += (uint64_t)(g_budget_start[ci(c.cpu)] - c.budget) * (c.cpu == 9 ? g_cfg.ticks9 : g_cfg.ticks7);
    c.budget = g_budget_start[ci(c.cpu)] = kBudget;
    cpu.halted = true;
    while (cpu.halted) yield();
    if (c.irq && !c.i) take_irqs(c);
}

// Time a BIOS call takes: past the quantum's end, the other CPU runs first
// (a wait by loop is how one CPU gives the other time to answer).
void nds_spend(ArmContext& c, uint64_t ticks) {
    NdsCpu& cpu = nds_cpu(c.cpu);
    cpu.time += ticks;
    if (cpu.time >= g_qend) yield();
}

void nds_stall(bool (*held)()) {
    if (!g_running) return;
    NdsCpu& cpu = nds_cpu(g_running);
    const int i = ci(cpu.id);
    give_back(cpu);
    cpu.time += (uint64_t)(g_budget_start[i] - cpu.c.budget) * (cpu.id == 9 ? g_cfg.ticks9 : g_cfg.ticks7);
    cpu.c.budget = g_budget_start[i] = kBudget;
    while (held()) {
        cpu.time = std::max(cpu.time, g_qend);      // (an interrupt asked for meanwhile is taken at the next safe point)
        yield();
    }
}

void nds_stop(const char* why) { if (!g_stop) g_stop = why; }

// ---- services the recompiled code calls ---------------------------------------------------
void arm_swi(ArmContext& c, uint32_t num, uint32_t ret) {
    ARM_NO_TRIAL();
    (void)ret;
    bios_swi(c, num);
}

void arm_undefined(ArmContext& c, uint32_t pc) { ARM_NO_TRIAL(); nds_fatal("undefined instruction at %08X (ARM%d)", pc, c.cpu); }

ArmLanding::ArmLanding(ArmContext& c, const uint32_t* list, uint32_t n) : cpu(c.cpu) {
    if (Thread* t = g_cur[ci(cpu)]) t->landings.emplace_back(list, n);
}
ArmLanding::~ArmLanding() {
    if (Thread* t = g_cur[ci(cpu)]; t && !t->landings.empty()) t->landings.pop_back();
}

// Whether a call that waits for `pc` is on this thread's stack: only then is it unwound to; otherwise the
// context loaded was saved by code no longer running (a coroutine's), and what is there is interpreted.
static bool landing_waits(int cpu, uint32_t pc) {
    Thread* t = g_cur[ci(cpu)];
    if (!t) return true;
    for (auto& [list, n] : t->landings)
        for (uint32_t k = 0; k < n; ++k)
            if (list[k] == pc) return true;
    return false;
}

void arm_bad_return(ArmContext& c, uint32_t expected) {
#ifdef NDS_PROFILE
    nds_prof_bad_return(c.cpu, c.pc, expected);
#endif
    if (arm_is_landing(c.cpu, c.pc) && landing_waits(c.cpu, c.pc)) {
#ifdef NDS_CHECKED
        g_arm_unwound = g_arm_trial != 0;           // (a saved context loaded: one call cannot be compared)
#endif
        ARM_NO_TRIAL();
        throw ArmUnwind{c.pc};
    }
    // A jump whose target the analysis did not know (arm_jump left it in pc): the code there is
    // interpreted until it returns to where this call does.
    if (code_at(c.cpu, c.pc)) {
        nds_once("jump", c.pc | (uint32_t)(c.cpu == 7) << 31, "ARM%d: a jump to %08X, not known beforehand (for %08X): interpreted",
                 c.cpu, c.pc, expected);
        struct Nested {
            Thread* t;
            explicit Nested(Thread* t) : t(t) { if (t) ++t->nested; }
            ~Nested() { if (t) --t->nested; }
        };
        {
            Nested in(g_cur[ci(c.cpu)]);
            arm_interpret_to(c, c.pc, expected);
        }
        if (c.pc == expected) return;
        if (arm_is_landing(c.cpu, c.pc) && landing_waits(c.cpu, c.pc)) throw ArmUnwind{c.pc};
    }
    ARM_NO_TRIAL();
    nds_fatal("ARM%d returned to %08X, expected %08X", c.cpu, c.pc, expected);
}

void arm_overlay_found(int cpu, const ArmModule* m) {
    nds_note("ARM%d: %s found in memory (overlay %d at %08X)", cpu, m->name, m->overlay, m->segs[0].base);
}

// A call to code the modules do not have: interpreted. If it is code the
// program copied there from its own image, say where from: the recompiler
// takes it with --copy, and it runs recompiled.
void arm_call_unknown(ArmContext& c, uint32_t key) {
    uint8_t here[32];
    uint32_t a = key & ~1u;
    const bool held = nds_mem_read(c.cpu, a, here, sizeof here);
    if (!held) ARM_NO_TRIAL();
    if (!held)
        nds_fatal("ARM%d: call to %08X, not an entry nor memory (lr %08X)", c.cpu, key, c.r[14]);
    static std::set<uint32_t> told;
    if (told.insert(key).second) {
        for (int m = 0; m < g_arm_nmodules; ++m) {
            const ArmModule* mod = g_arm_modules[m];
            if (mod->cpu != c.cpu) continue;
            for (uint32_t s = 0; s < mod->nsegs; ++s) {
                const ArmSegment& g = mod->segs[s];
                if (g.kind != ARM_SEG_PROGRAM || (a - g.base) < g.size) continue;
                std::vector<uint8_t> img(g.size);
                if (!nds_mem_read(c.cpu, g.base, img.data(), g.size)) continue;
                for (uint32_t o = 0; o + sizeof here <= g.size; o += 2)
                    if (!std::memcmp(&img[o], here, sizeof here)) {
                        // how far the copy runs
                        uint32_t n = 0;
                        uint8_t b;
                        while (o + n < g.size && nds_mem_read(c.cpu, a + n, &b, 1) && b == img[o + n]) ++n;
                        nds_note("the code at %08X is the program's %08X, copied there (at least %X bytes): "
                                 "recompile with --copy %d:%08X=%08X:%X", a, g.base + o, n, c.cpu, a, g.base + o, n);
                        s = mod->nsegs;
                        m = g_arm_nmodules;
                        break;
                    }
            }
        }
    }
    arm_interpret(c, key);
}

void arm_interpreting(ArmContext& c, uint32_t key) {
    trail_interpreted(c.cpu, "interpreted (no module)", key, c.r[14]);
    nds_once("interpret", key | (uint32_t)(c.cpu == 7) << 31, "ARM%d: %08X interpreted (lr %08X): no module holds it",
             c.cpu, key, c.r[14]);
}

void arm_code_changed() {
#ifdef NDS_CHECKED
    if (g_arm_trial) return;            // its budget is the trial's
#endif
    if (!g_running) return;
    NdsCpu& cpu = nds_cpu(g_running);
    // the ITCM's code (an interrupt handler, most often) is written once at the start: a store over it
    // later is worth a line, with who made it (a stray pointer: 0x01FF8058 is also 0x00000058)
    extern uint32_t g_code_written_at;
    if (g_code_written_at - NDS_ITCM < 0x8000u)
        nds_once("itcm", (g_code_written_at - NDS_ITCM) >> 8, "ARM%d: built code in the ITCM written over at %08X (lr %08X, r0-r3 %08X %08X %08X %08X)",
                 g_running, 0x01FF8000u + (g_code_written_at - NDS_ITCM), cpu.c.r[14], cpu.c.r[0], cpu.c.r[1], cpu.c.r[2], cpu.c.r[3]);
    if (cpu.c.budget > 0) { g_set_aside[ci(g_running)] += cpu.c.budget; cpu.c.budget = 0; }
}

void arm_interp_vram7(uint32_t pc, uint32_t lr) {
    if (!vram_page(7, pc, 0))           // (a bank taken from the ARM7 while it still runs there)
        nds_once("vram7 run", pc >> 14, "ARM7: runs %08X, with no VRAM bank there (lr %08X)", pc, lr);   // (once a page)
}

void arm_stale(ArmContext& c, uint32_t key) {
    ++g_perf_count[3];
    trail_interpreted(c.cpu, "interpreted (changed)", key, c.r[14]);
#ifdef NDS_PROFILE
    nds_prof_stale(c.cpu, key);
#endif
    nds_once("stale", key | (uint32_t)(c.cpu == 7) << 31, "ARM%d: %08X is not as it was built: interpreted (lr %08X)", c.cpu, key, c.r[14]);
}

// CP15 (the ARM9): the TCMs' places, the waits for an interrupt; the rest kept.
static uint32_t g_cp15[8][16][16][8];
static uint32_t g_cp15_control = 0x00052078u;

// The DTCM where the BIOS leaves it, with the stacks it gives in it: until the program moves it.
void nds_boot_tcm() { g_cp15[0][9][1][0] = 0x0300000Au; nds_set_dtcm(0x03000000u, 0x4000u); }

static void tcm_update() {
    uint32_t r = g_cp15[0][9][1][0];
    nds_set_dtcm(r & 0xFFFFF000u, (g_cp15_control >> 16 & 1) ? 0x4000u : 0);
}

uint32_t arm_cp15_read(ArmContext& c, int op1, int crn, int crm, int op2) {
    if (c.cpu != 9) arm_undefined(c, 0);
    if (op1 == 0 && crn == 0 && crm == 0) return op2 == 1 ? 0x0F0D2112u : op2 == 2 ? 0x00140180u : 0x41059461u;
    if (op1 == 0 && crn == 1 && crm == 0 && op2 == 0) return g_cp15_control;
    return g_cp15[op1 & 7][crn & 15][crm & 15][op2 & 7];
}

void arm_cp15_write(ArmContext& c, int op1, int crn, int crm, int op2, uint32_t v) {
    ARM_NO_TRIAL();
    if (c.cpu != 9) arm_undefined(c, 0);
    if (op1 == 0 && crn == 1 && crm == 0 && op2 == 0) {
        g_cp15_control = (v & 0x000FF085u) | 0x78u;
        tcm_update();
        return;
    }
    g_cp15[op1 & 7][crn & 15][crm & 15][op2 & 7] = v;
    if (crn == 9 && crm == 1) tcm_update();
    if ((crn == 7 && crm == 0 && op2 == 4) || (crn == 7 && crm == 8 && op2 == 2)) nds_halt(c);
}

void nds_cp15_boot() {
    g_cp15[0][9][1][0] = 0x0300000Au;   // DTCM at 0x03000000, 16 KiB (melonDS's direct boot)
    g_cp15[0][9][1][1] = 0x00000020u;   // ITCM: 32 MiB at 0
    tcm_update();
}

// ---- the run -------------------------------------------------------------------------------
static void run_cpu(int cpu) {
    NdsCpu& p = nds_cpu(cpu);
    if (p.time >= g_qend) return;
    if (p.halted) {
        if (!(p.ie & p.iflags)) { p.time = g_qend; return; }
        p.halted = false;
        if (p.time < g_now) p.time = g_now;
    }
    g_running = cpu;
    perf_to(cpu == 9 ? PERF_ARM9 : PERF_ARM7);
    coro_switch(g_cur[ci(cpu)]->co);
    if (g_overflow) {
        nds_exit_kind("STACK_OVERFLOW");
        nds_fatal("the host stack of an ARM%d thread ran over its end (%d KiB)", g_overflow, (int)(g_cur[ci(g_overflow)]->stack >> 10));
    }
    perf_to(PERF_OTHER);
    g_running = 0;
}

static const char* mode_name(uint32_t m) {
    switch (m) {
    case 0x10: return "usr"; case 0x11: return "fiq"; case 0x12: return "irq"; case 0x13: return "svc";
    case 0x17: return "abt"; case 0x1B: return "und"; case 0x1F: return "sys"; default: return "?";
    }
}

// The deepest that a guest thread's host stack ever was, of those there are now.
static void told_depths() {
    size_t most = 0, of = 0, n = 0;
    int cpu = 0, num = 0;
    for (int c : {9, 7})
        for (const Thread* t : g_threads[ci(c)]) {
            ++n;
            if (size_t d = t->co ? coro_depth(t->co) : 0; d > most) { most = d; of = t->stack; cpu = c; num = t->num; }
        }
    if (most) nds_note("stacks: %zu threads; the deepest was %zu KiB of %zu, ARM%d's thread %d", n, (most + 1023) >> 10, of >> 10, cpu, num);
}
// Once a second or so: a stack more than half used is worth a line while the game still runs.
static void watch_depths() {
    for (int c : {9, 7})
        for (const Thread* t : g_threads[ci(c)])
            if (t->co && coro_past_half(t->co))
                nds_once("deep stack", (uint32_t)c << 16 | (uint32_t)t->num, "ARM%d: thread %d has used more than half of its stack of %d KiB", c, t->num, (int)(t->stack >> 10));
}

static void report() {
    static bool once;
    if (once) return;
    once = true;
    input_record_flush();                           // (this session's input, to play it again)
    std::fprintf(stderr, "  %llu VBlanks, %.3f s of DS time\n", (unsigned long long)g_vblanks,
                 nds_now() / 67027964.0);
    // what changed in the game's code before it (oldest first): an overlay's module, built code written over,
    // code run by the interpreter
    if (g_trail_n) {
        std::fprintf(stderr, "  the last events:\n");
        for (uint64_t k = g_trail_n > 64 ? g_trail_n - 64 : 0; k < g_trail_n; ++k) {
            const Trail& t = g_trail[k % 64];
            std::fprintf(stderr, "    VBlank %llu ARM%d %s %08X %08X", (unsigned long long)t.vblank, t.cpu, t.what ? t.what : "?", t.a, t.b);
            if (t.times > 1) std::fprintf(stderr, " (%u times)", t.times);
            std::fprintf(stderr, "\n");
        }
    }
    told_depths();
    for (int cpu : {9, 7}) {
        NdsCpu& p = nds_cpu(cpu);
        const ArmContext& c = p.c;
        std::fprintf(stderr, "  ARM%d %s%s, thread %d of %zu, sp %08X lr %08X, IME %u IE %08X IF %08X\n", cpu,
                     mode_name(c.mode), p.halted ? " halted" : "", g_cur[ci(cpu)] ? g_cur[ci(cpu)]->num : -1,
                     g_threads[ci(cpu)].size(), c.r[13], c.r[14], p.ime, p.ie, p.iflags);
        if (const auto& f = g_forget[ci(cpu)]; f.looks)
            std::fprintf(stderr, "    threads left for good: looked for %u times, %.2f ms in all, %.2f ms the longest; %u found, %d taken again\n",
                         f.looks, f.ms, f.longest, f.found, g_restarts[ci(cpu)]);
        std::fprintf(stderr, "    r0-r12:");
        for (int i = 0; i < 13; ++i) std::fprintf(stderr, " %08X", c.r[i]);
        std::fprintf(stderr, "\n    interrupts:");
        for (int b = 0; b < 32; ++b)
            if (g_irq_count[ci(cpu)][b]) std::fprintf(stderr, " %d:%llu", b, (unsigned long long)g_irq_count[ci(cpu)][b]);
        std::fprintf(stderr, "\n");
        hot_spots(cpu);
        if (g_arm_trace) print_calls(cpu, (unsigned)g_cfg.calls);
        // the words on its stack that point into a module's segments: return addresses, mostly
        std::fprintf(stderr, "    stack:");
        int n = 0;
        for (uint32_t a = c.r[13] & ~3u; a < (c.r[13] & ~3u) + 0x400 && n < 20; a += 4) {
            uint32_t v;
            if (!nds_mem_read(cpu, a, &v, 4)) break;
            for (int m = 0; m < g_arm_nmodules; ++m) {
                const ArmModule* mod = g_arm_modules[m];
                if (mod->cpu != cpu) continue;
                for (uint32_t s = 0; s < mod->nsegs; ++s)
                    if (v - mod->segs[s].base < mod->segs[s].size && !arm_lookup(cpu, v)) {
                        std::fprintf(stderr, " %08X", v);
                        ++n;
                        s = mod->nsegs;
                        m = g_arm_nmodules;
                    }
            }
        }
        std::fprintf(stderr, "\n");
    }
}

static void write_file(const std::string& path, const void* p, size_t n) {
    FILE* f = std::fopen(path.c_str(), "wb");
    if (!f) { nds_note("cannot write %s", path.c_str()); return; }
    std::fwrite(p, 1, n, f);
    std::fclose(f);
}

static void dump() {
    gx_disp3dcnt();
    write_file(g_cfg.out + "/main.bin", g_main, 0x400000);
    write_file(g_cfg.out + "/itcm.bin", g_itcm, 0x8000);
    write_file(g_cfg.out + "/dtcm.bin", g_dtcm, 0x4000);
    write_file(g_cfg.out + "/wram7.bin", g_wram7, 0x10000);
    write_file(g_cfg.out + "/swram.bin", g_swram, 0x8000);
    write_file(g_cfg.out + "/vram.bin", vram_bank(0), 0xA4000);     // banks A-I, in order
    std::vector<uint16_t> io(0x1000);
    for (uint32_t i = 0; i < 0x1000; ++i) io[i] = io_reg16(9, 0x04000000u + 2 * i);
    write_file(g_cfg.out + "/io9.bin", io.data(), 0x2000);
    for (uint32_t i = 0; i < 0x1000; ++i) io[i] = io_reg16(7, 0x04000000u + 2 * i);
    write_file(g_cfg.out + "/io7.bin", io.data(), 0x2000);
    sound_dump(g_cfg.out + "/sound.txt");
    FILE* f = std::fopen((g_cfg.out + "/cpus.txt").c_str(), "w");
    if (f) {
        for (int cpu : {9, 7}) {
            const ArmContext& c = nds_cpu(cpu).c;
            std::fprintf(f, "ARM%d cpsr %08X", cpu, arm_get_cpsr(c));
            for (int i = 0; i < 15; ++i) std::fprintf(f, " r%d %08X", i, c.r[i]);
            std::fprintf(f, "\n");
        }
        std::fprintf(f, "dtcm %08X\nvblanks %llu\n", g_dtcm_base, (unsigned long long)g_vblanks);
        std::fclose(f);
    }
}

extern const int* const g_arm_abi;      // (core.cpp)

static const ArmModule* find_module(int cpu) {
    for (int i = 0; i < g_arm_nmodules; ++i) {
        const ArmModule* m = g_arm_modules[i];
        if (m->cpu != cpu || !m->nsegs || m->overlay >= 0) continue;
        // the block at its load address (the autoloads are not in place yet), or
        // the whole program as loaded when it is stored compressed
        for (uint32_t k = 0; k < m->nsegs; ++k) {
            const ArmSegment& s = m->segs[k];
            if (k > 0 && s.kind != ARM_SEG_LOADED) continue;
            std::vector<uint8_t> buf(s.size);
            if (nds_mem_read(cpu, s.base, buf.data(), s.size) && nds_crc32(buf.data(), s.size) == s.crc) return m;
        }
    }
    return nullptr;
}

bool nds_boot(const NdsConfig& cfg) {
    g_cfg = cfg;
    g_arm_trace = cfg.calls > 0 || cfg.break_at;
    g_watch_lo = cfg.watch_lo;
    g_watch_len = cfg.watch_len;
    if (!cart_open(cfg.rom)) { std::fprintf(stderr, "cannot open %s\n", cfg.rom.c_str()); return false; }
    for (int cpu : {9, 7}) {
        NdsCpu& p = nds_cpu(cpu);
        std::memset(&p, 0, sizeof p);
        p.id = cpu;
        p.c.cpu = cpu;
        p.c.mode = 0x1F;
        p.c.budget = g_budget_start[ci(cpu)] = kBudget;
    }
    mmio_reset();
    sound_reset();
    input_parse(cfg.input);
    system_reset();
    video_reset();
    spi_reset();
    nds_cp15_boot();
    bios_direct_boot();
    const std::vector<uint8_t>& rom = cart_rom();
    uint32_t entry9, entry7;
    std::memcpy(&entry9, &rom[0x24], 4);
    std::memcpy(&entry7, &rom[0x34], 4);
    g_main_co = coro_main();
    if (nds_build_info) nds_note("build: %s", nds_build_info);    // (which build this is: diagnostics/builds/<id>)
    for (int cpu : {9, 7}) {
        const ArmModule* m = find_module(cpu);
        if (!m) { std::fprintf(stderr, "no module of this build matches the ARM%d program\n", cpu); return false; }
        arm_activate(m);
        nds_note("ARM%d: module %s, entry %08X (runtime contract %d)", cpu, m->name, cpu == 9 ? entry9 : entry7, *g_arm_abi);
        g_cur[ci(cpu)] = new_thread(cpu, cpu == 9 ? entry9 : entry7);
    }
    return true;
}

// ---- where the host's time goes (arm.h) ------------------------------------------------------
static std::vector<std::array<uint64_t, PERF_N>> g_perf_frames;   // each frame's ticks, by part, since the last report
static std::vector<std::array<uint64_t, 3>> g_perf_frame_counts;  // ... and its code writes, interpreter entries, stale functions
static uint64_t g_perf_last[PERF_N], g_perf_count_last[6], g_perf_count_frame[3];
static uint64_t g_perf_frame_no;                                  // the frames measured so far (a slow one's number)
static std::chrono::steady_clock::time_point g_perf_since;

static void perf_frame() {
    if (!g_perf) {
        // (the counts go on while nothing is measured: the first measured frame starts from here)
        g_perf_count_frame[0] = g_perf_count[2];
        g_perf_count_frame[1] = g_perf_count[0];
        g_perf_count_frame[2] = g_perf_count[3];
        return;
    }
    perf_to(PERF_HOST);
    std::array<uint64_t, PERF_N> f;
    for (int k = 0; k < PERF_N; ++k) {
        f[k] = g_perf_ticks[k] - g_perf_last[k];
        g_perf_last[k] = g_perf_ticks[k];
    }
    if (g_perf_frames.empty()) g_perf_frames.reserve(1024);
    g_perf_frames.push_back(f);
    std::array<uint64_t, 3> c{g_perf_count[2] - g_perf_count_frame[0], g_perf_count[0] - g_perf_count_frame[1], g_perf_count[3] - g_perf_count_frame[2]};
    g_perf_count_frame[0] = g_perf_count[2];
    g_perf_count_frame[1] = g_perf_count[0];
    g_perf_count_frame[2] = g_perf_count[3];
    g_perf_frame_counts.push_back(c);
    ++g_perf_frame_no;
}

std::string nds_perf_report() {
    gx_counts();
    const GxWork work = std::exchange(g_gx_work, GxWork{});
    auto now = std::chrono::steady_clock::now();
    std::vector<std::array<uint64_t, PERF_N>> fr;
    fr.swap(g_perf_frames);
    std::vector<std::array<uint64_t, 3>> fc;
    fc.swap(g_perf_frame_counts);
    double wall = std::chrono::duration<double, std::milli>(now - g_perf_since).count();
    bool first = g_perf_since.time_since_epoch().count() == 0;
    g_perf_since = now;
    uint64_t counts[6];
    for (int k = 0; k < 6; ++k) {
        counts[k] = g_perf_count[k] - g_perf_count_last[k];
        g_perf_count_last[k] = g_perf_count[k];
    }
    if (fr.empty() || first) { std::memset(g_gx_count, 0, sizeof g_gx_count); return ""; }
    uint64_t all = 0;
    for (auto& f : fr)
        for (int k = 0; k < PERF_N; ++k) all += f[k];
    double ms = all ? wall / (double)all : 0;      // a tick, in ms: the window's time over its ticks
    size_t n = fr.size();
    std::vector<double> frame(n), interp(n);
    double sum[PERF_N] = {};
    for (size_t i = 0; i < n; ++i) {
        for (int k = 0; k < PERF_N; ++k) sum[k] += fr[i][k] * ms;
        for (int k = 0; k < PERF_N; ++k) if (k != PERF_HOST) frame[i] += fr[i][k] * ms;
        interp[i] = fr[i][PERF_INTERP] * ms;
    }
    double imax = *std::max_element(interp.begin(), interp.end());
    // the slowest frames, each part by part: what a short drop is made of (a new area's loading, its code written)
    std::vector<size_t> order(n);
    for (size_t i = 0; i < n; ++i) order[i] = i;
    std::partial_sort(order.begin(), order.begin() + (long)std::min<size_t>(3, n), order.end(),
                      [&](size_t a, size_t b) { return frame[a] > frame[b]; });
    std::string slow = "; the slowest frames:";
    for (size_t k = 0; k < std::min<size_t>(3, n); ++k) {
        const auto& f = fr[order[k]];
        const auto c = order[k] < fc.size() ? fc[order[k]] : std::array<uint64_t, 3>{};
        char one[256];
        std::snprintf(one, sizeof one, "%s frame %llu: %.1f ms (ARM9 %.1f, ARM7 %.1f, interpreter %.1f, 2D %.1f + %.1f, captures %.1f, 3D %.1f, sound %.1f, "
                      "other %.1f; code writes %llu, interpreted %llu, stale %llu)", k ? "," : "",
                      (unsigned long long)(g_perf_frame_no - n + order[k]), frame[order[k]], f[PERF_ARM9] * ms,
                      f[PERF_ARM7] * ms, f[PERF_INTERP] * ms, f[PERF_2D] * ms, f[PERF_2D_WAIT] * ms, f[PERF_CAPTURE] * ms, f[PERF_3D] * ms,
                      f[PERF_SOUND] * ms, f[PERF_OTHER] * ms, (unsigned long long)c[0], (unsigned long long)c[1], (unsigned long long)c[2]);
        slow += one;
    }
    std::sort(frame.begin(), frame.end());
    auto at = [&](double q) { return frame[std::min(n - 1, (size_t)(q * (double)(n - 1) + 0.5))]; };
    double mean = 0;
    for (double v : frame) mean += v;
    mean /= (double)n;
    char t[768];
    std::snprintf(t, sizeof t,
                  "perf, %zu frames: emulation %.2f ms a frame (P95 %.2f, P99 %.2f, max %.2f): ARM9 %.2f, ARM7 %.2f, "
                  "interpreter %.3f (%.1f%%; max %.3f in a frame), 2D %.2f (and waiting for its threads %.2f, %.0f times a frame of %.0f), "
                  "captures %.2f, 3D %.2f, sound %.2f, other %.2f; outside it %.2f; "
                  "interpreter entries %llu (calls back into recompiled code %llu), code writes %llu, stale %llu",
                  n, mean, at(0.95), at(0.99), frame[n - 1], sum[PERF_ARM9] / n, sum[PERF_ARM7] / n, sum[PERF_INTERP] / n,
                  mean > 0 ? 100.0 * sum[PERF_INTERP] / n / mean : 0.0, imax, sum[PERF_2D] / n, sum[PERF_2D_WAIT] / n,
                  (double)counts[5] / (double)n, (double)counts[4] / (double)n, sum[PERF_CAPTURE] / n, sum[PERF_3D] / n,
                  sum[PERF_SOUND] / n, sum[PERF_OTHER] / n, sum[PERF_HOST] / n, (unsigned long long)counts[0],
                  (unsigned long long)counts[1], (unsigned long long)counts[2], (unsigned long long)counts[3]);
    // where the interpreter's time went: its 5 dearest places, by the instructions each ran itself (its share of the
    // interpreter's time in the window, in ms) and its calls
    std::vector<const InterpSpot*> spots;
    uint64_t steps = g_interp_lost;
    for (const InterpSpot& s : g_interp_spots) if (s.calls) { spots.push_back(&s); steps += s.steps; }
    std::sort(spots.begin(), spots.end(), [](const InterpSpot* a, const InterpSpot* b) { return a->steps > b->steps; });
    std::string dear;
    for (size_t k = 0; k < std::min<size_t>(5, spots.size()); ++k) {
        char one[160];
        std::snprintf(one, sizeof one, "%s ARM%d %08X %.1f ms (%llu instructions) in %u calls", k ? "," : "; interpreted the most:",
                      spots[k]->key >> 31 ? 7 : 9, spots[k]->key & 0x7FFFFFFFu, sum[PERF_INTERP] * spots[k]->steps / (double)steps,
                      (unsigned long long)spots[k]->steps, spots[k]->calls);
        dear += one;
    }
    std::memset(g_interp_spots, 0, sizeof g_interp_spots);
    g_interp_lost = 0;
    // what the geometry engine was given, a frame
    std::string gx;
    if (g_gx_count[GX_WORDS]) {
        char one[200];
        const double f = (double)n;
        std::snprintf(one, sizeof one, "; 3D a frame: %.0f words, %.0f matrix commands, %.0f vertices, %.0f polygons (%.0f kept)",
                      g_gx_count[GX_WORDS] / f, g_gx_count[GX_MATRIX] / f, g_gx_count[GX_VERTICES] / f, g_gx_count[GX_POLYS] / f,
                      g_gx_count[GX_KEPT] / f);
        gx = one;
        if (gx_is_deferred()) {
            std::snprintf(one, sizeof one, "; the geometry on the 2D's threads: %.2f ms a frame there, %.2f waited for, %.1f times a frame; "
                          "%.1f with no room left, at most %u words behind", (double)work.ticks * ms / f, sum[PERF_3D_WAIT] / n, work.waits / f, work.full / f, work.most);
            gx += one;
        }
    }
    std::memset(g_gx_count, 0, sizeof g_gx_count);
    return t + dear + gx + slow;
}

bool nds_run_frame() {
    if (g_perf && g_perf_since.time_since_epoch().count() == 0) {   // the first window starts: from here on
        nds_perf_report();
        g_perf_at = perf_now();
        std::memcpy(g_perf_last, g_perf_ticks, sizeof g_perf_last);
    }
    perf_to(PERF_OTHER);
    nds_worker_check();
    uint64_t vbl = g_vblanks;
    while (!g_stop && g_vblanks == vbl) {
        g_qend = std::min(next_event(g_now + kQuantum), g_now + kQuantum);
        run_cpu(9);
        run_cpu(7);
        g_now = g_qend;
        fire_events();
        sound_sync(g_now);                          // the sound in step with the memory the CPUs write
        if (g_cfg.stop_vblanks && g_vblanks >= g_cfg.stop_vblanks) nds_stop("VBlank limit");
    }
    perf_frame();
    if (g_vblanks % 64 == 0) watch_depths();
    return g_vblanks != vbl;
}

void nds_closing() {
    end_is_mine();
    g_closing = true;
    cart_save();
}

void nds_finish() {
    end_is_mine();
    g_closing = false;
    nds_worker_check();                         // (the last picture's thread may have broken down since)
    nds_note("stopped: %s", g_stop ? g_stop : "by the host");
    nds_log_end();
    report();
    if (g_cfg.dump) dump();
    cart_save();
    if (g_session_hook) g_session_hook();
    nds_note("exit: NORMAL_EXIT");              // (the log's last line)
    std::fflush(stderr);
    std::fflush(stdout);
    std::_Exit(0);                      // the threads' coroutines are parked: do not unwind them
}
