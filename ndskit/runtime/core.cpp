// ndskit runtime — the part every build shares: the memories the CPUs reach
// directly, the processor modes and their banked registers, and the
// key -> function dispatch over the active modules (one per CPU).
#include "rt.h"
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

alignas(64) uint8_t g_mem[NDS_MEM];
uint8_t g_code_page[NDS_MEM >> 8];
uint32_t g_dtcm_base = 0x027E0000u;            // where the SDK's crt0 puts it (CP15 c9,c1,0)
uint32_t g_dtcm_size = 0x4000u;
uint32_t g_main_plain[3] = {0x400000u, 0x200000u, 0x100000u};
void nds_set_dtcm(uint32_t base, uint32_t size) {
    g_dtcm_base = base;
    g_dtcm_size = size;
    uint32_t n = 0x400000u;
    if (0x02000000u - base < size) n = 0;           // (it covers the first byte)
    else if (size && base - 0x02000000u < n) n = base - 0x02000000u;
    for (int k = 0; k < 3; ++k) g_main_plain[k] = n >> k;
}
uint32_t g_watch_lo, g_watch_len;              // no watch                // on (the runtime follows CP15's control register)

// ---- the address map outside the fast paths ------------------------------------------
uint32_t nds_io_read(int cpu, uint32_t a, int size) { ARM_NO_TRIAL(); return nds_mmio_read(cpu, a, size); }
void nds_io_write(int cpu, uint32_t a, uint32_t v, int size) { ARM_NO_TRIAL(); nds_mmio_write(cpu, a, v, size); }

static uint8_t* host(int cpu, uint32_t a) {
    return cpu == 9 ? nds_fast<9>(a) : nds_fast<7>(a);
}

bool nds_mem_write(int cpu, uint32_t addr, const void* src, size_t n) {
    const uint8_t* s = (const uint8_t*)src;
    for (size_t i = 0; i < n; ++i) {
        uint32_t a = addr + (uint32_t)i;
        uint8_t* p = host(cpu, a);
        if (!p) return false;
        *p = s[i];
        nds_stored(p, 1);
    }
    return true;
}

bool nds_mem_read(int cpu, uint32_t addr, void* dst, size_t n) {
    uint8_t* d = (uint8_t*)dst;
    for (size_t i = 0; i < n; ++i) {
        uint8_t* p = host(cpu, addr + (uint32_t)i);
        if (!p) return false;
        d[i] = *p;
    }
    return true;
}

// ---- modes ---------------------------------------------------------------------------
static int bank_of(uint32_t mode) {
    switch (mode) {
    case 0x11: return ARM_BANK_FIQ;
    case 0x12: return ARM_BANK_IRQ;
    case 0x13: return ARM_BANK_SVC;
    case 0x17: return ARM_BANK_ABT;
    case 0x1B: return ARM_BANK_UND;
    default: return ARM_BANK_USR;              // user, system (and the reserved modes)
    }
}

void arm_set_mode(ArmContext& c, uint32_t mode) {
    int ob = bank_of(c.mode), nb = bank_of(mode);
    if (ob != nb) {
        c.bank[ob][0] = c.r[13]; c.bank[ob][1] = c.r[14];
        if ((ob == ARM_BANK_FIQ) != (nb == ARM_BANK_FIQ))
            for (int i = 0; i < 5; ++i) { uint32_t t = c.r[8 + i]; c.r[8 + i] = c.fiq_other[i]; c.fiq_other[i] = t; }
        c.r[13] = c.bank[nb][0]; c.r[14] = c.bank[nb][1];
    }
    c.mode = mode;
}

uint32_t arm_get_spsr(const ArmContext& c) {
    int b = bank_of(c.mode);
    return b == ARM_BANK_USR ? arm_get_cpsr(c) : c.spsr[b];
}

void arm_set_spsr(ArmContext& c, uint32_t v, uint32_t mask) {
    int b = bank_of(c.mode);
    if (b == ARM_BANK_USR) return;
    uint32_t m = (mask & 1 ? 0xFFu : 0) | (mask & 2 ? 0xFF00u : 0) | (mask & 4 ? 0xFF0000u : 0) |
                 (mask & 8 ? 0xFF000000u : 0);
    c.spsr[b] = (c.spsr[b] & ~m) | (v & m);
}

void arm_restore_cpsr(ArmContext& c, uint32_t target) {
    uint32_t t = 0;
    if (bank_of(c.mode) != ARM_BANK_USR) {
        uint32_t s = c.spsr[bank_of(c.mode)];
        arm_set_cpsr(c, s, 0xF);
        t = s >> 5 & 1;
    }
    c.pc = t ? (target & ~1u) | 1u : target & ~3u;
}

uint32_t arm_user_reg(const ArmContext& c, int n) {
    int b = bank_of(c.mode);
    if (n >= 13 && b != ARM_BANK_USR) return c.bank[ARM_BANK_USR][n - 13];
    if (n >= 8 && n <= 12 && b == ARM_BANK_FIQ) return c.fiq_other[n - 8];
    return c.r[n];
}

void arm_set_user_reg(ArmContext& c, int n, uint32_t v) {
    int b = bank_of(c.mode);
    if (n >= 13 && b != ARM_BANK_USR) c.bank[ARM_BANK_USR][n - 13] = v;
    else if (n >= 8 && n <= 12 && b == ARM_BANK_FIQ) c.fiq_other[n - 8] = v;
    else c.r[n] = v;
}

// ---- modules ---------------------------------------------------------------------------
uint32_t nds_crc32(const uint8_t* p, size_t n, uint32_t crc) {
#ifdef __ARM_FEATURE_CRC32
    crc = ~crc;
    for (; n >= 8; p += 8, n -= 8) { uint64_t v; std::memcpy(&v, p, 8); crc = __builtin_aarch64_crc32x(crc, v); }
    for (; n; --n) crc = __builtin_aarch64_crc32b(crc, *p++);
    return ~crc;
#endif
    static uint32_t table[256];
    if (!table[1])
        for (uint32_t i = 0; i < 256; ++i) {
            uint32_t k = i;
            for (int j = 0; j < 8; ++j) k = k & 1 ? 0xEDB88320u ^ (k >> 1) : k >> 1;
            table[i] = k;
        }
    crc = ~crc;
    for (size_t i = 0; i < n; ++i) crc = table[(crc ^ p[i]) & 0xFF] ^ (crc >> 8);
    return ~crc;
}

const ArmModule* arm_module(const char* name) {
    for (int i = 0; i < g_arm_nmodules; ++i)
        if (!std::strcmp(g_arm_modules[i]->name, name)) return g_arm_modules[i];
    return nullptr;
}

bool arm_identify(const ArmModule* m) {
    for (uint32_t s = 0; s < m->nsegs; ++s) {
        const ArmSegment& g = m->segs[s];
        if (g.kind != ARM_SEG_PROGRAM) continue;   // not there until the program copies or loads it
        if (!host(m->cpu, g.base)) continue;       // not memory the core holds (VRAM): not checked
        std::vector<uint8_t> buf(g.size);          // a segment may span two memories (the ARM7's WRAMs)
        if (!nds_mem_read(m->cpu, g.base, buf.data(), g.size)) return false;
        if (nds_crc32(buf.data(), g.size) != g.crc) return false;
    }
    return true;
}

static const ArmModule* g_active[2];             // [0] the ARM9's, [1] the ARM7's

// What arm_lookup answered last, by the address asked: right again while that function is still known to be in memory (its
// module's `valid`), and forgotten when a module is moved or another one is the active one: its functions' addresses are
// others then. A function of an overlay is kept only where the program has none of that address, which would come first.
struct Quick { uint32_t key; const uint8_t* there; ArmFunc fn; };
static const uint32_t kQuick = 1024;
static const uint8_t kGone = ARM_GONE;
static Quick g_quick[2][kQuick];
static void forget_quick() { for (auto& c : g_quick) for (Quick& q : c) q = {0, &kGone, nullptr}; }

void arm_activate(const ArmModule* m) {
    forget_quick();
    if (g_active[m->cpu == 9 ? 0 : 1] != m) nds_trail(m->cpu, "module", m->nsegs ? m->segs[0].base : 0, (uint32_t)m->overlay);
    g_active[m->cpu == 9 ? 0 : 1] = m;
}

static int find_func(const ArmModule* m, uint32_t key) {
    uint32_t lo = 0, hi = m->nfuncs;
    while (lo < hi) {
        uint32_t mid = (lo + hi) / 2;
        if (m->funcs[mid].key < key) lo = mid + 1; else hi = mid;
    }
    return lo < m->nfuncs && m->funcs[lo].key == key ? (int)lo : -1;
}

// The contract between the generated code and this runtime (arm.h), by its version: modules.cpp points at the
// symbol of the one it was made for (core/src/recompile.rs ABI). Code made for another does not link here. Raise the
// number in both, and in ndskit/recomp/__main__.py, with every change of arm.h older code cannot live with: tests/abi.py
// holds the three together, and fails when ArmModule changes and the number does not.
extern const int nds_runtime_abi_3 = 3;
extern const int* const g_arm_abi;
int g_arm_abi_seen = *g_arm_abi;        // (read here, in every build of the runtime: code without it does not link)
// ---- which functions are in memory as built ----------------------------------------------
// A function's state is unknown until a call reaches it; then its bytes are checked against the
// crc32 of those it was built from, and the pages they lie in are watched. A store into those
// very bytes makes it unknown again. All of it by the place in g_mem: either CPU's store counts,
// and through any repetition of a memory.
namespace {
struct Watched { uint32_t lo, hi; const ArmModule* m; uint32_t i; };       // bytes of g_mem, within a page
std::vector<Watched> g_watched[NDS_MEM >> 8];

// Where the CPU fetches an instruction from (it does not see the DTCM), or null: not memory held here.
const uint8_t* fetched(int cpu, uint32_t a) {
    if (a >> 24 == 2) return g_main + (a & 0x3FFFFFu);
    if (cpu == 9) return a < 0x02000000u ? g_itcm + (a & 0x7FFFu) : nullptr;
    return a >> 23 == 7 ? g_wram7 + (a & 0xFFFFu) : a >> 23 == 6 ? g_swram + (a & 0x7FFFu) : nullptr;
}

// f(place in g_mem, size) for the function's bytes, page by page and in order; false when some are not there.
template <class F> bool each_part(const ArmModule* m, uint32_t i, F f) {
    for (uint32_t r = m->first[i]; r < m->first[i + 1]; ++r)
        for (uint32_t a = m->ranges[r].base, end = a + m->ranges[r].size; a < end;) {
            uint32_t n = std::min(end - a, 0x100u - (a & 0xFFu));
            const uint8_t* p = fetched(m->cpu, a);
            if (!p) return false;
            f((uint32_t)(p - g_mem), n);
            a += n;
        }
    return true;
}

// Whether all of a function lies in g_mem. One that does not (in VRAM) has no stores that could be
// watched: its state stays unknown, and its bytes are read again each time it is asked.
bool held(const ArmModule* m, uint32_t i) { return each_part(m, i, [](uint32_t, uint32_t) {}); }

bool bytes_there(const ArmModule* m, uint32_t i) {
    uint32_t crc = 0;
    if (each_part(m, i, [&](uint32_t at, uint32_t n) { crc = nds_crc32(g_mem + at, n, crc); })) return crc == m->crcs[i];
    crc = 0;
    for (uint32_t r = m->first[i]; r < m->first[i + 1]; ++r)
        for (uint32_t a = m->ranges[r].base, end = a + m->ranges[r].size; a < end; ++a) {
            const uint8_t* p = fetched(m->cpu, a);
            const uint8_t b = p ? *p : (uint8_t)nds_mmio_read(m->cpu, a, 1);
            crc = nds_crc32(&b, 1, crc);
        }
    return crc == m->crcs[i];
}

void set_state(const ArmModule* m, uint32_t i, uint8_t to) {
    if (g_arm_interp_only && to != ARM_UNKNOWN) return;      // stays unknown: its guard never lets it run
    uint8_t& v = m->valid[i];
    if (v == to || !held(m, i)) return;
    if (v == ARM_UNKNOWN)
        each_part(m, i, [&](uint32_t at, uint32_t n) {
            g_watched[at >> 8].push_back({at, at + n, m, i});
            g_code_page[at >> 8] = 1;
        });
    else if (to == ARM_UNKNOWN)
        each_part(m, i, [&](uint32_t at, uint32_t) {
            auto& w = g_watched[at >> 8];
            for (size_t k = 0; k < w.size();)
                if (w[k].m == m && w[k].i == i) { w[k] = w.back(); w.pop_back(); } else ++k;
            if (w.empty()) g_code_page[at >> 8] = 0;
        });
    v = to;
}
}  // namespace

// where the host's time goes (arm.h; the reports: machine.cpp)
bool g_perf;
int g_perf_part = PERF_HOST;
uint64_t g_perf_at, g_perf_ticks[PERF_N], g_perf_count[6];

uint32_t g_code_written_at;

// stm/push into anything but the fast memories (arm.h): word by word, as single stores
void nds_stm_slow(int cpu, uint32_t a, const uint32_t* w, uint32_t n) {
#ifndef NDS_NO_DEBUG
    if (!g_watch_len)
#endif
    // the I/O registers, the palettes, VRAM, OAM; none of it in the DTCM, which may begin among them
    if (a - 0x04000000u < 0x04000000u && !(cpu == 9 && g_dtcm_size && g_dtcm_base - a < 4 * n)) {
        ARM_NO_TRIAL();
        if (nds_mmio_block(cpu, a, w, n)) return;
    }
    PerfIn perf(cpu == 9 && (a & 0x0FFFFE00u) == 0x04000400u ? PERF_3D : g_perf_part);   // (to the geometry engine)
    if (cpu == 9) for (uint32_t k = 0; k < n; ++k) nds_st32<9>(a + 4 * k, w[k]);
    else for (uint32_t k = 0; k < n; ++k) nds_st32<7>(a + 4 * k, w[k]);
}

void nds_code_written(uint32_t at, uint32_t n) {
    ++g_perf_count[2];
    auto& w = g_watched[at >> 8];
    for (size_t k = 0; k < w.size();)
        if (at < w[k].hi && at + n > w[k].lo) {
            if (w[k].m->valid[w[k].i] == ARM_THERE) {
                g_code_written_at = at;
                nds_trail(w[k].m->cpu, "built code written", at, n);
                arm_code_changed();
            }
            set_state(w[k].m, w[k].i, ARM_UNKNOWN);             // (takes it out of w)
        } else ++k;
}

void arm_all_unknown() {
    for (int k = 0; k < g_arm_nmodules; ++k)
        for (uint32_t i = 0; i < g_arm_modules[k]->nfuncs; ++i) set_state(g_arm_modules[k], i, ARM_UNKNOWN);
}

// ---- overlays ---------------------------------------------------------------------------
// Every overlay function of the build, by key: overlays of one address may each have one there.
namespace {
struct OvFn { uint32_t key; const ArmModule* m; uint32_t i; };
struct List {
    std::vector<OvFn> fns;                       // sorted by key
    std::vector<uint32_t> twins;                 // the fns that share their key with another
    std::vector<const ArmModule*> found;         // modules with a function found since their last miss
};
List g_list[2];
bool g_lists_made;

void make_lists() {
    g_lists_made = true;
    for (int ci = 0; ci < 2; ++ci) {
        List& A = g_list[ci];
        A.fns.clear();
        A.twins.clear();
        for (int k = 0; k < g_arm_nmodules; ++k) {
            const ArmModule* m = g_arm_modules[k];
            if (m->cpu != (ci ? 7 : 9) || m->overlay < 0) continue;
            for (uint32_t i = 0; i < m->nfuncs; ++i) A.fns.push_back({m->funcs[i].key, m, i});
        }
        std::stable_sort(A.fns.begin(), A.fns.end(), [](const OvFn& a, const OvFn& b) { return a.key < b.key; });
        for (uint32_t j = 0; j < A.fns.size(); ++j)
            if ((j && A.fns[j - 1].key == A.fns[j].key) || (j + 1 < A.fns.size() && A.fns[j + 1].key == A.fns[j].key)) A.twins.push_back(j);
    }
}

// How much of an overlay is in memory: of up to 48 of its functions, spread over it.
uint32_t how_much_there(const ArmModule* m) {
    uint32_t n = std::min<uint32_t>(48, m->nfuncs), hits = 0;
    for (uint32_t k = 0; k < n; ++k) hits += bytes_there(m, (uint32_t)((uint64_t)k * m->nfuncs / n));
    return n ? hits * 1024 / n : 0;
}

// The overlay function at key whose bytes are in memory, or null.
const OvFn* overlay_fn(int cpu, uint32_t key) {
    if (!g_lists_made) make_lists();
    List& A = g_list[cpu == 9 ? 0 : 1];
    auto first = std::lower_bound(A.fns.begin(), A.fns.end(), key, [](const OvFn& f, uint32_t k) { return f.key < k; });
    auto last = first;
    bool fresh = false;
    for (; last != A.fns.end() && last->key == key; ++last) {
        if (last->m->valid[last->i] == ARM_THERE) return &*last;
        fresh |= last->m->valid[last->i] == ARM_UNKNOWN;
    }
    if (!fresh) return nullptr;
    // Overlays of one address may hold the very same function there, but what it calls differs:
    // the one that is in memory as a whole is meant.
    const OvFn* best = nullptr;
    uint32_t most = 0;
    bool only = true;
    for (auto k = first; k != last; ++k) {
        if (!bytes_there(k->m, k->i)) {
            if (k->m->valid[k->i] == ARM_UNKNOWN) A.found.erase(std::remove(A.found.begin(), A.found.end(), k->m), A.found.end());
        } else if (!best) {
            best = &*k;
        } else {
            if (only) { only = false; most = how_much_there(best->m); }
            uint32_t s = how_much_there(k->m);
            if (s > most) { most = s; best = &*k; }
        }
    }
    for (auto k = first; k != last; ++k) set_state(k->m, k->i, &*k == best ? ARM_THERE : ARM_GONE);
    if (best && std::find(A.found.begin(), A.found.end(), best->m) == A.found.end()) {
        // the overlays whose area meets its area are taken for gone (found again
        // when one of their functions is): each change of hands is told
        const ArmSegment& s = best->m->segs[0];
        A.found.erase(std::remove_if(A.found.begin(), A.found.end(), [&](const ArmModule* o) {
            return s.base < o->segs[0].base + o->segs[0].size && o->segs[0].base < s.base + s.size;
        }), A.found.end());
        A.found.push_back(best->m);
        arm_overlay_found(cpu, best->m);
        // which of two overlays' equal functions is meant may have changed with it
        for (uint32_t k : A.twins) if (A.fns[k].key != key) set_state(A.fns[k].m, A.fns[k].i, ARM_UNKNOWN);
    }
    return best;
}

// Whether the function i of m is in memory as built (and the one meant, of two overlays' equal ones).
bool is_there(const ArmModule* m, uint32_t i) {
    if (m->valid[i] == ARM_UNKNOWN) {
        if (m->overlay >= 0) { const OvFn* f = overlay_fn(m->cpu, m->funcs[i].key); return f && f->m == m; }
        bool there = bytes_there(m, i);
        set_state(m, i, there ? ARM_THERE : ARM_GONE);
        return there;
    }
    return m->valid[i] == ARM_THERE;
}
}  // namespace

// ---- code that is copied elsewhere before it runs (ArmModule::moved) -------------------------
// Looked for when nothing else holds an address that is called: is one of its functions there, byte for byte? Then the
// module is told so, and from there on it is an overlay like the others, its functions checked before each runs.
namespace {
// the bytes of function i, were the module `by` further on; false when some are not memory held here
bool bytes_moved(const ArmModule* m, uint32_t i, uint32_t by) {
    uint32_t crc = 0;
    for (uint32_t r = m->first[i]; r < m->first[i + 1]; ++r)
        for (uint32_t a = m->ranges[r].base + by, end = a + m->ranges[r].size; a != end;) {
            const uint32_t n = std::min(end - a, 0x100u - (a & 0xFFu));
            const uint8_t* p = fetched(m->cpu, a);
            if (!p) return false;
            crc = nds_crc32(p, n, crc);
            a += n;
        }
    return crc == m->crcs[i];
}

void move_to(const ArmModule* m, uint32_t by) {
    for (uint32_t i = 0; i < m->nfuncs; ++i) set_state(m, i, ARM_UNKNOWN);      // (watched no more where it was)
    *m->moved += by;
    // (the arrays of moving code are no constants: core/src/recompile.rs, table)
    for (uint32_t k = 0; k < m->nsegs; ++k) const_cast<ArmSegment&>(m->segs[k]).base += by;
    for (uint32_t k = 0; k < m->nfuncs; ++k) const_cast<ArmFuncEntry&>(m->funcs[k]).key += by;
    for (uint32_t k = 0; k < m->nlandings; ++k) const_cast<uint32_t&>(m->landings[k]) += by;
    for (uint32_t k = 0; k < m->first[m->nfuncs]; ++k) const_cast<ArmRange&>(m->ranges[k]).base += by;
    List& A = g_list[m->cpu == 9 ? 0 : 1];
    A.found.erase(std::remove(A.found.begin(), A.found.end(), m), A.found.end());
    make_lists();
    forget_quick();
}

const OvFn* moved_fn(int cpu, uint32_t key) {
    static std::vector<const ArmModule*> all[2];
    // a key looked for in vain: what lay there, and how many calls until it is looked for again (what comes after those
    // bytes may have been written since), twice as many each time: code the game writes itself is called for ever
    struct Miss { uint32_t there, left, wait; };
    static std::unordered_map<uint32_t, Miss> not_there[2];
    static bool made;
    if (!made) {
        made = true;
        for (int k = 0; k < g_arm_nmodules; ++k)
            if (g_arm_modules[k]->moved) all[g_arm_modules[k]->cpu == 9 ? 0 : 1].push_back(g_arm_modules[k]);
    }
    const int ci = cpu == 9 ? 0 : 1;
    if (all[ci].empty() || g_arm_interp_only) return nullptr;
    const uint32_t at = key & ~1u;
    const uint8_t *p = fetched(cpu, at), *q = fetched(cpu, at + 15);
    if (!p || q != p + 15) return nullptr;
    const uint32_t there = nds_crc32(p, 16);
    const auto old = not_there[ci].find(key);
    const bool again = old != not_there[ci].end() && old->second.there == there;
    if (again && old->second.left) { --old->second.left; return nullptr; }
    const uint32_t wait = again ? std::min(old->second.wait * 2, 8192u) : 64;
    const ArmModule* best = nullptr;
    uint32_t by = 0, most = 0;
    for (const ArmModule* m : all[ci])
        for (uint32_t i = 0; i < m->nfuncs; ++i) {
            const uint32_t d = key - m->funcs[i].key;
            if (d & 3u || !d || !bytes_moved(m, i, d)) continue;
            // (small functions are alike: the place where most of the module is)
            uint32_t n = std::min<uint32_t>(48, m->nfuncs), hits = 0;
            for (uint32_t k = 0; k < n; ++k) hits += bytes_moved(m, (uint32_t)((uint64_t)k * m->nfuncs / n), d);
            if (hits * 2 < n) continue;             // (one function that is alike is not the module)
            hits = hits * 1024 / n;
            if (!best || hits > most) { best = m; by = d; most = hits; }
        }
    if (!best) {
        if (not_there[ci].size() > 4096) not_there[ci].clear();
        not_there[ci][key] = {there, wait - 1, wait};
        return nullptr;
    }
    move_to(best, by);
    return overlay_fn(cpu, key);
}
}  // namespace

ArmFunc arm_lookup(int cpu, uint32_t key) {
    const ArmModule* m = g_active[cpu == 9 ? 0 : 1];
    if (!m) return nullptr;                         // (before any is active g_quick is not filled either)
    Quick& q = g_quick[cpu == 9 ? 0 : 1][(key >> 1) % kQuick];
    if (q.key == key && *q.there == ARM_THERE) return q.fn;
    int i = find_func(m, key);
    if (i >= 0 && is_there(m, (uint32_t)i)) {
        q = {key, &m->valid[i], m->funcs[i].fn};
        return q.fn;
    }
    const OvFn* f = overlay_fn(cpu, key);
    if (!f) f = moved_fn(cpu, key);
    if (!f) return nullptr;
    if (i < 0) q = {key, &f->m->valid[f->i], f->m->funcs[f->i].fn};
    return f->m->funcs[f->i].fn;
}

// The function a module's code means by `here | i`: its CPU's overlay (0: the program), and its place there.
enum : uint32_t { kPlace = (1u << 20) - 1 };
static const ArmModule& module_of(const ArmContext& c, uint32_t which) {
    const int ci = c.cpu == 9 ? 0 : 1;
    if (which >> 20 == 0) return *g_active[ci];
    static const ArmModule* of[2][4096];
    const ArmModule*& m = of[ci][which >> 20];
    for (int k = 0; !m; ++k)
        if (g_arm_modules[k]->cpu == c.cpu && g_arm_modules[k]->overlay == (int)(which >> 20) - 1) m = g_arm_modules[k];
    return *m;
}

// What lies in function i's place, from `key` on. by: how far that is from where the module is now.
static void interpret_there(ArmContext& c, const ArmModule& m, uint32_t i, uint32_t key, uint32_t by = 0) {
    arm_stale(c, key);
    uint32_t lo = ~0u, hi = 0;
    for (uint32_t r = m.first[i]; r < m.first[i + 1]; ++r) {
        lo = std::min(lo, m.ranges[r].base);
        hi = std::max(hi, m.ranges[r].base + m.ranges[r].size);
    }
    arm_interpret_in(c, key, lo + by, hi + by);
}

// The guard of a function: other code took its place, or its bytes changed.
bool arm_replaced(ArmContext& c, uint32_t which) {
    const ArmModule& m = module_of(c, which);
    const uint32_t i = which & kPlace;
    const uint32_t key = m.funcs[i].key;
    if (g_arm_interp_only) { arm_interpret(c, key); return true; }
    if (is_there(&m, i)) return false;
    ArmFunc f = arm_lookup(c.cpu, key);
    if (f && f != m.funcs[i].fn) { f(c); return true; }
    interpret_there(c, m, i, key);
    return true;
}

// The same in the middle of it: on from `key`, one of its addresses.
bool arm_resumed(ArmContext& c, uint32_t which, uint32_t key) {
    const ArmModule& m = module_of(c, which);
    const uint32_t i = which & kPlace;
    if (g_arm_interp_only || is_there(&m, i)) return false;
    if (m.valid[i] == ARM_GONE && bytes_there(&m, i)) return false;     // an equal function of another overlay
    interpret_there(c, m, i, key);
    return true;
}

bool arm_returned(ArmContext& c, uint32_t which) { return arm_resumed(c, which, c.pc); }

bool arm_moved_on(ArmContext& c, uint32_t which, uint32_t key, uint32_t began) {
    const ArmModule& m = module_of(c, which);
    interpret_there(c, m, which & kPlace, key, began - *m.moved);
    return true;
}

// ---- recompiled against interpreted (NDS_CHECKED) -----------------------------------------
#ifdef NDS_CHECKED
int g_arm_trial, g_arm_checking;
bool g_arm_own_return, g_arm_unwound;
namespace {
struct Old { uint32_t at; uint8_t n, b[4]; };
std::vector<Old> g_journal;
struct { long functions, calls, alike, left, differ; } g_check;
// A call that differed, kept to be run again (arm_check_replay): the state before it and all of g_mem.
struct Case { char magic[8]; uint32_t context, mem, which, key, nth, dtcm_base, dtcm_size; ArmContext c; };
const char kCase[9] = "NDSCASE1";
std::unordered_map<const ArmModule*, std::vector<uint32_t>> g_calls_of;
const int32_t kTrial = 4096;                     // safe points a trial may take

// Block by block (code made with --blocks). Both runs of a trial write down their state where a basic block begins; the
// interpreter at every address where some function has one, as it does not know whose it runs. Then the recompiled run's
// list is looked for in the interpreter's, in its order.
struct Seen { uint32_t key, which, flags, journal; uint32_t r[15], cpsr; };
struct Trail {
    std::vector<Seen> seen;
    std::vector<Old> wrote;                      // the journal up to the last of them, each with what it was then
    bool cut;                                    // more than it may hold
    void clear() { seen.clear(); wrote.clear(); cut = false; }
};
const ArmBlocks* g_blocks;
Trail g_trail[2];                                // the interpreter's, the recompiled code's
Trail* g_trailing;
const size_t kTrail = 1u << 16;
const uint32_t kInterpreted = ~0u;               // `which` of a block the recompiled run left to the interpreter
const uint32_t kMoving = ~1u;                    // ... and in the place of the blocks of code that moves
struct { long blocks, runs, part, cut, differ; } g_trails;
std::unordered_map<const ArmModule*, std::vector<bool>> g_blocks_seen;

const ArmBlocks* blocks_of(const ArmModule* m) {
    for (const ArmBlocks* b = g_blocks; b; b = b->next) if (b->m == m) return b;
    return nullptr;
}
// Its place in the module's list, or -1.
int64_t block_in(const ArmContext& c, uint32_t which, uint32_t key);

void look(const ArmContext& c, uint32_t which, uint32_t key, uint32_t flags) {
    Trail& t = *g_trailing;
    if (t.seen.size() == kTrail) { t.cut = true; return; }
    for (size_t k = t.wrote.size(); k < g_journal.size(); ++k) {
        Old o = g_journal[k];
        std::memcpy(o.b, g_mem + o.at, o.n);
        t.wrote.push_back(o);
    }
    Seen s{key, which, flags, (uint32_t)t.wrote.size(), {}, arm_get_cpsr(c)};
    std::memcpy(s.r, c.r, sizeof s.r);
    t.seen.push_back(s);
}

void undo() {
    for (size_t k = g_journal.size(); k--;) {
        const Old& o = g_journal[k];
        std::memcpy(g_mem + o.at, o.b, o.n);
        nds_stored(g_mem + o.at, o.n);
    }
    g_journal.clear();
}
}  // namespace

std::string g_arm_cases;                        // the folder they go to; none kept without it
static void keep_case(const ArmContext& before, uint32_t which, uint32_t key, uint32_t nth) {
    static int kept;
    if (g_arm_cases.empty() || kept == 16) return;
    std::vector<uint8_t> mem(g_mem, g_mem + NDS_MEM);
    for (size_t k = g_journal.size(); k--;) std::memcpy(&mem[g_journal[k].at], g_journal[k].b, g_journal[k].n);
    Case s{{}, sizeof(ArmContext), NDS_MEM, which, key, nth, g_dtcm_base, g_dtcm_size, before};
    std::memcpy(s.magic, kCase, 8);
    char name[48];
    std::snprintf(name, sizeof name, "/case-arm%d-%08X-%u.bin", before.cpu, key, nth);
    FILE* f = std::fopen((g_arm_cases + name).c_str(), "wb");
    if (!f) return;
    const bool ok = std::fwrite(&s, sizeof s, 1, f) == 1 && std::fwrite(mem.data(), mem.size(), 1, f) == 1;
    if (std::fclose(f) || !ok) std::fprintf(stderr, "[check] %s: not written\n", name + 1);
    else ++kept;
}

void nds_journal(const uint8_t* p, uint32_t n) {
    Old o{(uint32_t)(p - g_mem), (uint8_t)n, {}};
    std::memcpy(o.b, p, n);
    g_journal.push_back(o);
}

ArmBlocks::ArmBlocks(const ArmModule* m, const uint32_t* at, const uint32_t* first, const ArmBlocks*) : m(m), at(at), first(first), next(g_blocks) { g_blocks = this; }

void arm_block(const ArmContext& c, uint32_t which, uint32_t key, uint32_t flags) {
    if (!g_trailing) return;
    // (code that moves is looked for as it is called: where it lies now, the interpreter's run did not know yet)
    const bool moving = module_of(c, which).moved != nullptr;
    if (!moving || g_trailing->seen.empty() || g_trailing->seen.back().which != kMoving) look(c, moving ? kMoving : which, key, flags);
}

// (the interpreter, before each instruction of a trial: also where the recompiled run leaves something to it)
void arm_block_interpreted(const ArmContext& c, uint32_t key) {
    if (!g_trailing) return;
    static std::unordered_set<uint32_t> starts[2];
    static bool made;
    if (!made) {
        made = true;
        for (const ArmBlocks* b = g_blocks; b; b = b->next) {
            starts[b->m->cpu == 9 ? 0 : 1].insert(b->at, b->at + b->first[b->m->nfuncs]);
        }
    }
    if (starts[c.cpu == 9 ? 0 : 1].count(key)) look(c, kInterpreted, key, 15);
}

namespace {
int64_t block_in(const ArmContext& c, uint32_t which, uint32_t key) {
    const ArmModule& m = module_of(c, which);
    const ArmBlocks* b = blocks_of(&m);
    if (!b) return -1;
    const uint32_t i = which & kPlace;
    for (uint32_t k = b->first[i]; k < b->first[i + 1]; ++k) if (b->at[k] == key) return k;
    return -1;
}

// The bytes written from one entry of the journal to another, each as it was at the end.
void written(const Trail& t, size_t from, size_t to, std::map<uint32_t, uint8_t>& out) {
    for (; from < to; ++from) for (uint32_t b = 0; b < t.wrote[from].n; ++b) out[t.wrote[from].at + b] = t.wrote[from].b[b];
}

// The first block of the recompiled run that leaves something else than the interpreter did, in words; "" when there is none.
// interpreted, recompiled: whether that run came to the function's return, to lr.
std::string compare_trails(const ArmContext& c, bool interpreted, bool recompiled) {
    const Trail &want = g_trail[0], &got = g_trail[1];
    if (!g_blocks || got.seen.empty()) return "";
    ++g_trails.runs;
    size_t j = 0, from_i = 0, from_r = 0;
    const Seen* last = nullptr;                     // the block now running (none yet, or code that moves)
    char s[160];
    auto of = [&](const char* what) {
        char t[200];
        if (!last) std::snprintf(t, sizeof t, "code that moves %s", what);
        else std::snprintf(t, sizeof t, "block %08X %s%s", last->key, last->which == kInterpreted ? "(interpreted) " : "", what);
        return std::string(t);
    };
    for (const Seen& r : got.seen) {
        if (r.which == kMoving) { last = nullptr; continue; }
        // (what the interpreter met on the way and this function has not: a callee's that was built otherwise, or a
        // place where only another function has a block. One of this function's own: it went another way)
        for (; j < want.seen.size() && want.seen[j].key != r.key; ++j)
            if (last && last->which != kInterpreted && block_in(c, last->which, want.seen[j].key) >= 0) {
                std::snprintf(s, sizeof s, "goes to %08X (want %08X)", r.key, want.seen[j].key);
                return of(s);
            }
        if (j == want.seen.size()) {
            if (!interpreted || want.cut) break;
            std::snprintf(s, sizeof s, "goes on to %08X (want the return)", r.key);
            return of(s);
        }
        const Seen& w = want.seen[j++];
        for (int k = 0; k < 15; ++k)
            if (r.r[k] != w.r[k]) {
                std::snprintf(s, sizeof s, "leaves r%d=%08X (want %08X) at %08X", k, r.r[k], w.r[k], r.key);
                return of(s);
            }
        const uint32_t m = 0x0FFFFFFFu | (r.flags & 1) << 31 | (r.flags >> 1 & 1) << 30 | (r.flags >> 2 & 1) << 29 | (r.flags >> 3 & 1) << 28;
        if ((r.cpsr ^ w.cpsr) & m) {
            std::snprintf(s, sizeof s, "leaves cpsr=%08X (want %08X, of it %08X is read) at %08X", r.cpsr, w.cpsr, m, r.key);
            return of(s);
        }
        const size_t ni = w.journal - from_i, nr = r.journal - from_r;
        if (ni != nr || (ni && std::memcmp(&want.wrote[from_i], &got.wrote[from_r], ni * sizeof(Old)))) {
            std::map<uint32_t, uint8_t> a, b;
            written(want, from_i, w.journal, a);
            written(got, from_r, r.journal, b);
            if (a != b) {
                auto x = a.begin(), y = b.begin();
                while (x != a.end() && y != b.end() && *x == *y) ++x, ++y;
                const bool only = y == b.end() || (x != a.end() && x->first < y->first), both = x != a.end() && y != b.end() && x->first == y->first;
                const uint32_t at = only ? x->first : y->first;
                if (both) std::snprintf(s, sizeof s, "writes g_mem[%X]=%02X (want %02X)", at, y->second, x->second);
                else std::snprintf(s, sizeof s, only ? "does not write g_mem[%X] (want %02X)" : "writes g_mem[%X]=%02X (want nothing there)", at, only ? x->second : y->second);
                return of(s);
            }
        }
        from_i = w.journal, from_r = r.journal;
        last = &r;
        if (r.which == kInterpreted) continue;
        ++g_trails.blocks;
        if (const int64_t k = block_in(c, r.which, r.key); k >= 0) {
            const ArmModule& mod = module_of(c, r.which);
            auto& seen = g_blocks_seen[&mod];
            if (seen.empty()) seen.resize(blocks_of(&mod)->first[mod.nfuncs]);
            seen[(size_t)k] = true;
        }
    }
    for (; recompiled && !got.cut && last && last->which != kInterpreted && j < want.seen.size(); ++j)
        if (block_in(c, last->which, want.seen[j].key) >= 0) {
            std::snprintf(s, sizeof s, "returns (want it to go to %08X)", want.seen[j].key);
            return of(s);
        }
    g_trails.part += !interpreted;
    g_trails.cut += want.cut || got.cut;
    return "";
}
}  // namespace

static uint64_t g_native_entries;                   // entries into recompiled code that ran it (not replaced)
static bool check_call(ArmContext& c, uint32_t which);
// (false: the recompiled function runs on; a trial's own calls are not counted)
bool arm_checked(ArmContext& c, uint32_t which) {
    if (g_arm_trial) return false;
    ++g_native_entries;                         // (a call compared ran the recompiled code too, in its trial)
    return check_call(c, which);
}

static bool check_call(ArmContext& c, uint32_t which) {
    if (!g_arm_checking || g_arm_interp_only) return false;
    const ArmModule& m = module_of(c, which);
    const uint32_t i = which & kPlace;
    auto& calls = g_calls_of[&m];
    if (calls.empty()) calls.resize(m.nfuncs);
    const uint32_t nth = ++calls[i];
    if (g_arm_checking < 2 && nth > 1 && nth != 10 && nth != 100 && nth != 1000) return false;
    g_check.functions += nth == 1;
    ++g_check.calls;
    const ArmContext before = c;
    const uint32_t key = m.funcs[i].key;
    g_arm_trial = 1;
    g_arm_own_return = g_arm_unwound = false;
    c.budget = kTrial;
    bool done = false;
    g_arm_interp_only = 1;
    if (g_blocks) { g_trail[0].clear(); g_trail[1].clear(); g_trailing = &g_trail[0]; }
    try { arm_interpret_to(c, key, before.r[14]); done = true; } catch (const ArmTrial&) { }
    g_trailing = nullptr;
    g_arm_interp_only = 0;
    const ArmContext want = c;
    std::vector<Old> wrote;                      // what the interpreter left where it wrote
    if (done)
        for (const Old& j : g_journal) { Old o = j; std::memcpy(o.b, g_mem + o.at, o.n); wrote.push_back(o); }
    undo();
    c = before;
    // (more of the stack taken down than it put there, or lr set again by a loop's call to what it was: a part of
    // a function, jumped into; lr is not its return, and where the interpreter ended means nothing)
    const bool whole = done && want.r[13] <= before.r[13] && !g_arm_own_return;
    if (!whole && !g_blocks) { g_arm_trial = 0; ++g_check.left; return false; }
    c.budget = kTrial;
    if (g_blocks) g_trailing = &g_trail[1];
    bool back = true;                            // recompiled, it returned
    try { m.funcs[i].fn(c); } catch (const ArmTrial&) { done = back = false; }
    g_trailing = nullptr;
    g_arm_trial = 0;
    // (block by block, also up to where either run met the hardware)
    bool kept = false;
    if (const std::string bad = compare_trails(c, whole, back && c.pc == before.r[14]); !bad.empty()) {
        ++g_trails.differ;
        std::fprintf(stderr, "[blocks] ARM%d %s %08X, call %u: %s\n", c.cpu, m.name, key, nth, bad.c_str());
        keep_case(before, which, key, nth);
        kept = true;
    }
    if (!whole) { undo(); c = before; ++g_check.left; return false; }
    if (!done && g_arm_unwound) {                // a saved context loaded on the way: not comparable
        undo();
        c = before;
        ++g_check.left;
        return false;
    }
    if (!done) {                                 // recompiled, it went where the interpreter did not
        if (!kept) keep_case(before, which, key, nth);
        undo();
        c = before;
        ++g_check.differ;
        std::fprintf(stderr, "[check] ARM%d %s %08X: recompiled, it reaches the hardware or runs on\n", c.cpu, m.name, key);
        return false;
    }
    if (c.pc != before.r[14]) {                  // it returns elsewhere than to lr (a shared tail): not comparable
        ++g_check.left;
    } else {
        char what[256];
        int n = 0;
        auto say = [&](const char* name, uint32_t got, uint32_t w) {
            if (got != w && n < 200) n += std::snprintf(what + n, sizeof what - (size_t)n, " %s=%08X (want %08X)", name, got, w);
        };
        static const char* const names[15] = {"r0", "r1", "r2", "r3", "r4", "r5", "r6", "r7", "r8", "r9", "r10", "r11", "r12", "sp", "lr"};
        for (int r = 0; r < 15; ++r) say(names[r], c.r[r], want.r[r]);
        say("cpsr", arm_get_cpsr(c), arm_get_cpsr(want));
        char at_[24];
        auto say_mem = [&](uint32_t at, uint8_t w) { std::snprintf(at_, sizeof at_, "g_mem[%X]", at); say(at_, g_mem[at], w); };
        for (const Old& o : wrote)
            if (std::memcmp(g_mem + o.at, o.b, o.n)) {
                for (uint32_t b = 0; b < o.n; ++b) say_mem(o.at + b, o.b[b]);
                break;
            }
        std::unordered_map<uint32_t, uint8_t> first;                   // what it alone wrote must be as it was
        for (const Old& j : g_journal) for (uint32_t b = 0; b < j.n; ++b) first.emplace(j.at + b, j.b[b]);
        for (const Old& o : wrote) for (uint32_t b = 0; b < o.n; ++b) first.erase(o.at + b);
        for (auto& [at, b] : first) if (g_mem[at] != b) { say_mem(at, b); break; }
        if (n) {
            ++g_check.differ;
            char after[40] = "";                 // (every block left what it should: then it was the last one, which returned)
            if (const auto& s = g_trail[1].seen; !s.empty() && s.back().which != kMoving) std::snprintf(after, sizeof after, " after block %08X", s.back().key);
            std::fprintf(stderr, "[check] ARM%d %s %08X, call %u:%s%s\n", c.cpu, m.name, key, nth, what, after);
            if (!kept) keep_case(before, which, key, nth);
        } else {
            ++g_check.alike;
        }
    }
    g_journal.clear();
    c.budget = before.budget - (kTrial - c.budget);
    return true;
}

bool arm_check_replay(const char* path) {
    Case s;
    std::vector<uint8_t> mem(NDS_MEM);
    FILE* f = std::fopen(path, "rb");
    const bool ok = f && std::fread(&s, sizeof s, 1, f) == 1 && !std::memcmp(s.magic, kCase, 8) &&
                    s.context == sizeof(ArmContext) && s.mem == NDS_MEM && std::fread(mem.data(), NDS_MEM, 1, f) == 1 &&
                    (s.c.cpu == 9 || s.c.cpu == 7);
    if (f) std::fclose(f);
    if (!ok) { std::fprintf(stderr, "%s: not a case of this version\n", path); return false; }
    arm_all_unknown();
    std::memcpy(g_mem, mem.data(), NDS_MEM);
    nds_set_dtcm(s.dtcm_base, s.dtcm_size);
    // (looked for by its address: another build of the game may count its functions otherwise)
    const ArmModule* m = nullptr;
    if (s.which >> 20 == 0) m = g_active[s.c.cpu == 9 ? 0 : 1];
    else for (int k = 0; k < g_arm_nmodules; ++k)
        if (g_arm_modules[k]->cpu == s.c.cpu && g_arm_modules[k]->overlay == (int)(s.which >> 20) - 1) m = g_arm_modules[k];
    const int i = m ? find_func(m, s.key) : -1;
    if (i < 0) { std::fprintf(stderr, "%08X: no function of this build\n", s.key); return false; }
    g_calls_of.clear();
    g_check = {};
    g_arm_checking = 1;
    std::fprintf(stderr, "ARM%d %s %08X, call %u\n", s.c.cpu, m->name, s.key, s.nth);
    ArmContext c = s.c;
    arm_checked(c, (s.which & ~kPlace) | (uint32_t)i);
    return true;
}

// What ran, for a test to know (tests/roms.py): the mode, the entries into recompiled code, the instructions
// interpreted, and the calls compared.
int arm_check_report() {
    std::printf("mode: %s\n", g_arm_interp_only ? "interpreted" : g_arm_checking ? "checked" : "recompiled");
    std::printf("native entries: %llu\n", (unsigned long long)g_native_entries);
    std::printf("interpreted: %llu instructions\n", (unsigned long long)g_arm_interpreted);
    if (!g_arm_checking) return 0;
    std::printf("checked: %ld functions, %ld calls: %ld alike, %ld different, %ld not comparable (hardware, waits)\n",
                g_check.functions, g_check.calls, g_check.alike, g_check.differ, g_check.left);
    if (g_blocks) {
        long all = 0, met = 0;
        for (const ArmBlocks* b = g_blocks; b; b = b->next) all += b->first[b->m->nfuncs];
        for (const auto& [m, seen] : g_blocks_seen) met += std::count(seen.begin(), seen.end(), true);
        std::printf("blocks: %ld compared in %ld calls, %ld of the build's %ld at least once: %ld different; %ld calls only up to the hardware, "
                    "a wait or a return that is not theirs, %ld up to the list's end\n",
                    g_trails.blocks, g_trails.runs, met, all, g_trails.differ, g_trails.part, g_trails.cut);
    }
    return g_check.differ != 0 || g_trails.differ != 0;
}
#else
int arm_check_report() { return 0; }
#endif

static bool has_landing(const ArmModule* m, uint32_t key, bool saved) {
    if (!m) return false;
    const uint32_t* b = saved ? m->saves : m->landings;
    const uint32_t* e = b + (saved ? m->nsaves : m->nlandings);
    const uint32_t* p = std::lower_bound(b, e, key);
    return p != e && *p == key;
}

static bool landing_in(int cpu, uint32_t key, bool saved) {
    if (has_landing(g_active[cpu == 9 ? 0 : 1], key, saved)) return true;
    if (!g_lists_made) make_lists();
    for (const ArmModule* m : g_list[cpu == 9 ? 0 : 1].found)     // a landing in an overlay found in memory
        if ((key & ~1u) - m->segs[0].base < m->segs[0].size && has_landing(m, key, saved)) return true;
    return false;
}

bool arm_is_landing(int cpu, uint32_t key) { return landing_in(cpu, key, false); }
bool arm_is_saved(int cpu, uint32_t key) { return landing_in(cpu, key, true); }

// ---- the profile (NDS_PROFILE) ---------------------------------------------------------------
#ifdef NDS_PROFILE
uint32_t g_prof_at[2];
int64_t g_prof_interp[2] = {-1, -1};
namespace {
std::unordered_map<uint32_t, uint64_t> g_prof_calls, g_prof_samples;
std::unordered_map<uint64_t, uint64_t> g_prof_interp_samples, g_prof_interp_calls, g_prof_stale;   // (CPU, key)
std::unordered_map<uint64_t, uint64_t> g_prof_interp_targets;     // (CPU, key) the interpreter called, no module there
std::unordered_map<uint64_t, uint64_t> g_prof_indirect;            // (site, target)
std::unordered_map<uint64_t, uint64_t> g_prof_bad[2];              // (where it went, where it was expected), by CPU
}  // namespace

void nds_prof_call(uint32_t which) { ++g_prof_calls[which]; }
void nds_prof_sample(int cpu, uint32_t weight) {
    const int k = cpu == 7;
    if (g_prof_interp[k] >= 0) g_prof_interp_samples[(uint64_t)cpu << 32 | (uint64_t)g_prof_interp[k]] += weight;
    else g_prof_samples[g_prof_at[k]] += weight;
}
// The code the interpreter ran, as it was the first time it ran there: from KEY's 256-byte page on, 4 KiB, and on
// to where its ARM branches forward go (a jump to a body further on, a branch past a table), 32 KiB at most, while
// the memory goes on (not past an area's end or into a mirror) and up to the next one taken. The recompiler builds such bytes ahead of time as
// code of their own (code a game copies or unpacks at run time); a place inside one taken earlier is taken again
// only if its bytes there are not the same now (other code copied over it).
namespace {
struct ProfCode { int cpu; uint32_t base; std::vector<uint8_t> bytes; std::vector<uint32_t> keys; };   // (keys: run in it)
std::vector<ProfCode> g_prof_code;
void prof_code(int cpu, uint32_t key) {
    key &= ~1u;
    const uint8_t* here = fetched(cpu, key);
    if (!here) return;
    size_t taken = 0;
    for (ProfCode& c : g_prof_code) {
        if (c.cpu != cpu) continue;
        taken += c.bytes.size();
        const uint32_t at = key - c.base;
        if (at < c.bytes.size() && !std::memcmp(&c.bytes[at], here, std::min<size_t>(4, c.bytes.size() - at))) {
            if (std::find(c.keys.begin(), c.keys.end(), key) == c.keys.end()) c.keys.push_back(key);
            return;
        }
    }
    if (taken + 0x8000 > 0x80000) return;                       // (the profile stays small: 512 KiB a CPU)
    const uint32_t lo = key & ~0xFFu;
    const uint8_t* start = fetched(cpu, lo);
    uint32_t hi = lo, end = lo + 0x8000;
    for (const ProfCode& c : g_prof_code)                       // not over another one taken (two modules of the
        if (c.cpu == cpu && c.base > lo) end = std::min(end, c.base);   // same place would each take the other's for gone)
    auto grow = [&](uint32_t to) {                              // the pages up to `to`, while the memory goes on
        for (to = std::min(to, end); hi < to; hi += 0x100)
            if (fetched(cpu, hi) != start + (hi - lo)) return;
    };
    grow(lo + 0x1000);
    for (uint32_t a = lo; a + 4 <= hi; a += 4) {
        uint32_t w;
        std::memcpy(&w, start + (a - lo), 4);
        if ((w & 0x0E000000u) != 0x0A000000u) continue;        // B, BL, BLX (immediate)
        const uint32_t to = a + 8 + (uint32_t)((int32_t)(w << 8) >> 6);
        if (to >= hi && to < end) grow((to & ~0xFFu) + 0x200);
    }
    // one block of what meets or touches it and agrees with it where they meet (a place just before one taken
    // earlier), 64 KiB at most
    ProfCode c{cpu, lo, std::vector<uint8_t>(start, start + (hi - lo)), {key}};
    for (bool merged = true; merged;) {
        merged = false;
        for (size_t k = 0; k < g_prof_code.size(); ++k) {
            ProfCode& o = g_prof_code[k];
            const uint32_t a = std::max(o.base, c.base), b = std::min(o.base + (uint32_t)o.bytes.size(), c.base + (uint32_t)c.bytes.size());
            const uint32_t from = std::min(o.base, c.base);
            const uint32_t to = std::max(o.base + (uint32_t)o.bytes.size(), c.base + (uint32_t)c.bytes.size());
            if (o.cpu != cpu || a > b || to - from > 0x10000) continue;
            if (a < b && std::memcmp(o.bytes.data() + (a - o.base), c.bytes.data() + (a - c.base), b - a)) continue;
            std::vector<uint8_t> all(to - from);
            std::memcpy(&all[o.base - from], o.bytes.data(), o.bytes.size());
            std::memcpy(&all[c.base - from], c.bytes.data(), c.bytes.size());
            for (uint32_t k2 : o.keys)
                if (std::find(c.keys.begin(), c.keys.end(), k2) == c.keys.end()) c.keys.push_back(k2);
            c = {cpu, from, std::move(all), std::move(c.keys)};
            g_prof_code.erase(g_prof_code.begin() + (ptrdiff_t)k);
            merged = true;
            break;
        }
    }
    g_prof_code.push_back(std::move(c));
}
}  // namespace

void nds_prof_interpreted(int cpu, uint32_t key) {
    if (++g_prof_interp_calls[(uint64_t)cpu << 32 | key] == 1) prof_code(cpu, key);
}
void nds_prof_interp_target(int cpu, uint32_t key) {
    if (++g_prof_interp_targets[(uint64_t)cpu << 32 | key] == 1) prof_code(cpu, key);
}
void nds_prof_bad_return(int cpu, uint32_t pc, uint32_t expected) { ++g_prof_bad[cpu == 7][(uint64_t)pc << 32 | expected]; }
void nds_prof_stale(int cpu, uint32_t key) { ++g_prof_stale[(uint64_t)cpu << 32 | key]; }

// Lines of "what CPU MODULE KEY COUNT" (MODULE: -1 the program, else the overlay), the most first in each kind.
void nds_profile_write(const char* path) {
    FILE* f = std::fopen(path, "w");
    if (!f) return;
    auto key_of = [](uint32_t which, int& cpu, int& ov) -> uint32_t {
        cpu = which >> 31 ? 7 : 9;
        ov = (int)((which >> 20) & 0x7FF) - 1;
        for (int k = 0; k < g_arm_nmodules; ++k) {
            const ArmModule* m = g_arm_modules[k];
            if (m->cpu == cpu && m->overlay == ov && (which & kPlace) < m->nfuncs) return m->funcs[which & kPlace].key;
        }
        return 0;
    };
    auto sorted = [](const auto& map) {
        std::vector<std::pair<uint64_t, uint64_t>> v(map.begin(), map.end());
        std::sort(v.begin(), v.end(), [](auto& a, auto& b) { return a.second > b.second; });
        return v;
    };
    for (const char* what : {"sample", "call"})
        for (auto& [w, n] : sorted(what[0] == 's' ? g_prof_samples : g_prof_calls)) {
            int cpu, ov;
            const uint32_t key = key_of((uint32_t)w, cpu, ov);
            if (key || w) std::fprintf(f, "%s %d %d %08X %llu\n", what, cpu, ov, key, (unsigned long long)n);
        }
    const std::pair<const char*, const std::unordered_map<uint64_t, uint64_t>*> places[] = {
        {"interp-sample", &g_prof_interp_samples}, {"interp-call", &g_prof_interp_calls},
        {"interp-target", &g_prof_interp_targets}, {"stale", &g_prof_stale}};
    for (auto& [what, map] : places)
        for (auto& [k, n] : sorted(*map))
            std::fprintf(f, "%s %d %08X %llu\n", what, (int)(k >> 32), (uint32_t)k, (unsigned long long)n);
    for (int k = 0; k < 2; ++k)
        for (auto& [w, n] : sorted(g_prof_bad[k]))
            std::fprintf(f, "bad-return %d %08X %08X %llu\n", k ? 7 : 9, (uint32_t)(w >> 32), (uint32_t)w, (unsigned long long)n);
    for (auto& [k, n] : sorted(g_prof_indirect))
        std::fprintf(f, "indirect %d %08X %08X %llu\n", (int)(k >> 63) ? 7 : 9, (uint32_t)(k >> 32) & 0x7FFFFFFFu, (uint32_t)k, (unsigned long long)n);
    // the code run 8 times or more (once is mostly a start's own work, not worth a module)
    for (const ProfCode& c : g_prof_code) {
        uint64_t runs = 0;
        for (uint32_t k : c.keys) {
            const uint64_t at = (uint64_t)c.cpu << 32 | k;
            for (auto* map : {&g_prof_interp_calls, &g_prof_interp_targets}) {
                auto it = map->find(at);
                if (it != map->end()) runs += it->second;
                it = map->find(at | 1);
                if (it != map->end()) runs += it->second;
            }
        }
        if (runs < 8) continue;
        std::fprintf(f, "code %d %08X ", c.cpu, c.base);
        for (uint8_t b : c.bytes) std::fprintf(f, "%02X", b);
        std::fputc('\n', f);
    }
    std::fclose(f);
}
#define NDS_PROF_INDIRECT(c, site, key) (++g_prof_indirect[(uint64_t)((c).cpu == 7) << 63 | (uint64_t)((site) & 0x7FFFFFFFu) << 32 | (key)])
#else
void nds_profile_write(const char*) {}
#define NDS_PROF_INDIRECT(c, site, key) ((void)0)
#endif

void arm_call(ArmContext& c, uint32_t key) {
    NDS_PROF_INDIRECT(c, c.r[14], key);
    if (ArmFunc f = arm_lookup(c.cpu, key)) f(c);
    else arm_call_unknown(c, key);
}

// A jump through a register whose target analysis did not know: an entry is
// a tail call; anything else is taken for a return (a copy of lr, a saved
// return address) and checked by the caller's ARM_RET.
void arm_jump(ArmContext& c, uint32_t key) {
    NDS_PROF_INDIRECT(c, 0, key);
    if (ArmFunc f = arm_lookup(c.cpu, key)) f(c);
    else c.pc = key;
}
