// nds-nx — the screens on the Switch with deko3d, in place of
// ndskit's display.cpp (SDL3 + OpenGL 4.5) and render_gl.cpp.
//
// The work is split as ndskit splits it, and the shaders are ndskit's with
// their uniforms in blocks (shaders/*.glsl, compiled by uam at build time):
//   1. the 3D frame (render3d.h) is drawn on the GPU into a target of
//      256x192 times the scale: colour, the fog flags, depth and stencil;
//      the fog pass follows when DISP3DCNT asks for it;
//   2. the 2D engines' words (nds.h) go up as a 256x384 RG32UI image;
//   3. the compositor draws both screens into the swapchain's image
//      (1280x720, or 1920x1080 in the dock), each screen in its own
//      rectangle (the layout).
// The device is made with OpenGL's conventions (depth -1..1, origin lower
// left), so the shaders' maths stay exactly as in ndskit.
//
// Two frames can be in flight: each has its own memory for the vertices,
// the texture slots, the words and the uniforms, and a fence.
//
// A picture that is made from the same things as the last one (render3d.h's serial) is not
// drawn again: a game whose 3D runs at 30 frames a second costs the GPU half.
//
// Input: the Joy-Con or Pro Controller as the DS's buttons (A B X Y L R,
// + START, - SELECT, the D-pad or the left stick), the touch screen over the
// lower screen as the stylus (or the right stick moving a pointer, ZR to
// touch); the left stick pressed, or ZL, changes the layout (ZL can swap the screens instead); + and - together
// open the menu (menu.cpp), which pauses the game: its picture is laid over
// the screen by one more pass. The start screen is the same menu, before the game.
#include "display.h"
#include "aside.h"
#include "menu.h"
#include "render3d.h"
#include "depth.h"
#include "edges.h"
#include "frames.h"
#include "gpu_fault.h"
#include "gpu_time.h"
#include "pace.h"
#ifdef NDS_REPLAY
#include "replay.h"
extern Replay g_replay;                             // main_switch.cpp
#endif
#include "texels.h"
#include "decoded.h"
#include <deko3d.h>
#include <switch.h>
#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <new>
#include <string>
#include <utility>
#include <vector>

void spi_set_pen(bool down, int x, int y);

namespace {

const uint32_t kW = 1280, kH = 720;                 // the layouts', the menu's and the touch screen's pixels
uint32_t out_w = kW, out_h = kH;                     // the picture's: 1920x1080 in the dock
const int kSlots = 2;
const uint32_t kVtxBytes = 4u << 20, kTexBytes = 0x80000, kPalBytes = 0x18000, kWordBytes = 256 * 384 * 8, kKeepBytes = kWordBytes / 2;
const uint32_t kDecodedBytes = 16u << 20;           // the decoded textures (decoded.h): 4 bytes a texel
// (the command memory: a scene's runs of alternating polygon IDs and shadows cost a few draws each; see kMaxRuns)
const uint32_t kUboBytes = 0x2000, kCmdBytes = 0x100000;
const size_t kMaxRuns = 3000;                        // past it, runs no longer split by polygon ID (~300 bytes a run)

struct Vtx {
    float pos[4];
    float col[3];
    float tc[2];
    float wraw;
    uint32_t poly[4];
};
struct Side { float d[kEdgeSides]; };                 // a vertex's distances to its polygon's sides, in a frame that marks edges

// ---- memory: bump allocators over a few blocks --------------------------------------------
// Every block there is, whoever made it: display_close gives them all back, with no list of their names to forget one in.
// A block's pages are uncached for the CPU until it is destroyed, and the console keeps them so when the program ends:
// one left behind, and the loader that reads the next .nro into the whole heap is refused it (2001-0106).
// (An array: when memory has run out a block is still noted.)
struct Held { DkMemBlock mem = nullptr; void* room = nullptr; } blocks[16];
void let_go(Held& h) { dkMemBlockDestroy(h.mem); std::free(h.room); h = {}; }
struct Block {
    DkMemBlock mem = nullptr;
    uint32_t size = 0, used = 0;
    void create(DkDevice dev, uint32_t bytes, uint32_t flags) {
        Held* at = std::find_if(std::begin(blocks), std::end(blocks), [](const Held& h) { return !h.mem; });
        if (at == std::end(blocks)) nds_fatal("display: more memory blocks than are kept count of");
        size = (bytes + DK_MEMBLOCK_ALIGNMENT - 1) & ~(DK_MEMBLOCK_ALIGNMENT - 1);
        // (its memory is taken here and lent to deko3d, which ends the program itself where it finds none. For what little
        // it keeps of its own: deko_alloc)
        void* room = std::aligned_alloc(DK_MEMBLOCK_ALIGNMENT, size);
        if (!room) {
            nds_note("display: no memory for a block of %u KiB of the GPU's", size >> 10);
            throw std::bad_alloc();                 // (on the picture's thread too: settle tells it; else ndskit's own end)
        }
        DkMemBlockMaker mk;
        dkMemBlockMakerDefaults(&mk, dev, size);
        mk.flags = flags;
        mk.storage = room;
        mem = dkMemBlockCreate(&mk);
        *at = {mem, room};
    }
    void give_back() {                              // (the queue is idle)
        if (mem) let_go(*std::find_if(std::begin(blocks), std::end(blocks), [&](const Held& h) { return h.mem == mem; }));
        *this = Block{};
    }
    uint32_t take(uint32_t bytes, uint32_t align) {
        uint32_t o = (used + align - 1) & ~(align - 1);
        if (o + bytes > size) nds_fatal("display: a memory block is full (%u of %u)", o + bytes, size);
        used = o + bytes;
        return o;
    }
    void* cpu(uint32_t off) { return (uint8_t*)dkMemBlockGetCpuAddr(mem) + off; }
    DkGpuAddr gpu(uint32_t off) { return dkMemBlockGetGpuAddr(mem) + off; }
};

DkDevice dev;
DkQueue queue;
Block b_data, b_img, b_code, b_read, b_time, b_tex;

GpuFault gpu_fault;                                  // what the console said of it (gpu_fault.h), written by the two below

struct Shader { DkShader sh; };
Shader s_full, s_render_v, s_render_f, s_render_w, s_render_s, s_clear, s_fog, s_edge, s_edge_fog, s_comp, s_ovl;
// the 3D's for most polygons (render_fsh.glsl, KIND), by their files' names
struct KindShader { const char* path; Shader s; };
KindShader s_kinds[] = {{"romfs:/shaders/render_sn_fsh.dksh", {}}, {"romfs:/shaders/render_st_fsh.dksh", {}}, {"romfs:/shaders/render_stt_fsh.dksh", {}},
                        {"romfs:/shaders/render_t_fsh.dksh", {}}, {"romfs:/shaders/render_tt_fsh.dksh", {}}, {"romfs:/shaders/render_a_fsh.dksh", {}},
                        {"romfs:/shaders/render_at_fsh.dksh", {}}, {"romfs:/shaders/render_wa_fsh.dksh", {}}, {"romfs:/shaders/render_wat_fsh.dksh", {}},
                        // the same again with toon shading
                        {"romfs:/shaders/render_osn_fsh.dksh", {}}, {"romfs:/shaders/render_ost_fsh.dksh", {}}, {"romfs:/shaders/render_ostt_fsh.dksh", {}},
                        {"romfs:/shaders/render_ot_fsh.dksh", {}}, {"romfs:/shaders/render_ott_fsh.dksh", {}}, {"romfs:/shaders/render_oa_fsh.dksh", {}},
                        {"romfs:/shaders/render_oat_fsh.dksh", {}}, {"romfs:/shaders/render_owa_fsh.dksh", {}}, {"romfs:/shaders/render_owat_fsh.dksh", {}}};

// the descriptors: images and samplers
enum { IMG_WORDS, IMG_WIN_COL, IMG_WIN_ATTR, IMG_WIN_DEPTH, IMG_WIN_OUT,
       IMG_ONE_COL, IMG_ONE_ATTR, IMG_ONE_DEPTH, IMG_ONE_OUT, IMG_OVL, IMG_KEPT_WORDS, IMG_KEPT, IMG_COUNT = IMG_KEPT + kKeeps };
uint32_t desc_img_off, desc_smp_off;

struct Target {
    int scale = 0;
    Block mem;                                      // its own: given back when another scale is chosen
    DkImage color, attr, depth, out;
    int id_col, id_attr, id_depth, id_out;
    uint64_t serial = ~0ull;                        // the job whose picture it holds,
    int pic = 0;                                    // and the descriptor of the image it is in
};
Target t_view, t_one;                               // the 3D at the chosen scale, and at 1x for reading
Target* t_win;
DkImage words_img;
bool desc_dirty;
// The pictures captures took, at the 3D's scale (nds.h, gpu2d_keep): made with the first one of a scale over 1
struct Kept {
    Block mem;
    DkImage pic[kKeeps], words;                     // words: engine A's of each, one under the other
    int id[kKeeps] = {IMG_KEPT, IMG_KEPT + 1, IMG_KEPT + 2};    // the pictures' descriptors: each goes with its image (keep_captured)
    int have = 0;                                   // the slots that hold one (a bit each)
} kept3d;
const int kImages = 3;                              // three, so that a frame a little late does not wait a whole VBlank
DkImage fb[2][kImages];                             // 1280x720, and 1920x1080 for the dock
DkSwapchain swapchain;

struct Slot {
    DkCmdBuf cmd;
    DkFence fence;
    bool busy = false;
    uint32_t vtx, tex, pal, words, keep, ubo, ovl; // offsets in b_data
    uint64_t tex_serial = 0;                       // the textures its copy holds
    uint32_t marks = 0;                            // where the GPU writes this list's times (b_time)
    GpuList list;                                  // ... and what they are of ("Measure the GPU")
    uint64_t number = 0;                           // of the list it holds, in the order they are written (0: none yet)
    bool given = false;                            // ... given to the GPU: list.sent says when
    DkFence shown{};                               // when the screen gives its image back (deko3d keeps the address alone: it is read as the list is given)
};
Slot slots[kSlots + 1];                             // the frames' (taken in turn: cur), then the 3D read-back's own
int cur;
// The lists of the one queue are done in the order they were given. What the CPU knows to be done: all up to the last one
// whose fence it waited for.
uint64_t gpu_sent, gpu_done;                        // (GpuList::sent)
uint64_t lists;                                     // written, or begun (Slot::number)
void list_new(Slot& S) { S.number = ++lists; S.given = false; }
// The least number of a list that the GPU may still have to do: given and not known to be done, held back, or being written.
// A capture's list is written after a frame's that is held back and given before it, so the last fence alone does not say it.
uint64_t oldest_list() {
    uint64_t n = lists + 1;
    for (const Slot& S : slots) if (S.number && !(S.given && S.list.sent <= gpu_done)) n = std::min(n, S.number);
    return n;
}

uint32_t read_off;                                  // the read-back buffer, 256x192 RGBA8

// layouts: each DS screen's rectangle on the 1280x720 screen (x, y top, w, h)
// (in the order of kLayoutNames; a screen of width 0 is not shown)
const float kLayouts[][2][4] = {
    {{0, 120, 640, 480}, {640, 120, 640, 480}},     // side by side
    {{400, 0, 480, 360}, {400, 360, 480, 360}},     // stacked
    {{0, 0, 960, 720}, {960, 480, 320, 240}},       // upper large: the small one in the corner below
    {{0, 0, 320, 240}, {320, 0, 960, 720}},         // lower large: the small one in the corner above, beside it
    {{160, 0, 960, 720}, {0, 0, 0, 0}},             // upper only
    {{0, 0, 0, 0}, {160, 0, 960, 720}},             // lower only
};
// the upper and the lower DS screen's rectangles, as the settings say
void screen_rects(float out[2][4]) {
    const float(*r)[4] = kLayouts[g_set.layout];
    std::memcpy(out[0], r[g_set.swap ? 1 : 0], sizeof out[0]);
    std::memcpy(out[1], r[g_set.swap ? 0 : 1], sizeof out[1]);
}
PadState pad;
float cursor_x = 128, cursor_y = 96;
u64 cursor_seen;                                    // when the right stick last moved the pointer (ticks)
bool mask_keys;                                     // after the menu: no buttons to the game until all are up

// the menu's picture: on the CPU, its copy on the GPU, and the memory between
Canvas canvas;
DkImage ovl_img;
bool menu_on;
int fps_shown = -1, fps_count;
// Of the game's frames, how many showed a new picture (its 2D or its 3D changed): a game that draws at 30 shows 60
// frames a second, half of them new. And the longest time from one frame to the next: an uneven pace shows there.
int new_shown = -1, new_count;
uint64_t new_2d_hash, new_3d_serial = ~0ull;
#ifdef NDS_REPLAY
int last_image;                                     // the screen's image drawn last, and the shot made last (log_shot)
uint64_t shot_at;
#endif
Aside& aside = *new Aside;                          // the thread that makes the frames' pictures, when there is one (draw_frame); never destroyed: one left behind may still be in it
std::vector<std::string> told;                      // what it has for the log
u64 worst_gap, worst_shown;
double fps_exact = -1;                                // the last second's frames over its own length (it runs a little over)
int fps_frames = 1;                                   // ... and its frames, for the times a frame

FrameTimes frame_times;                               // the run's (frames.h), for the log's last line
FrameClock frame_clock;
SceneWindow scene_window;                             // the ten seconds' (frames.h), for the "window:" line
GpuWindows gpu_windows;                               // ... and the GPU's (gpu_time.h), when it is measured

void session_report() {
    char line[512];
    if (frame_times.report(line, sizeof line)) nds_note("%s", line);
}
u64 fps_since;
u64 shown_wait;                                     // ... and for the screen to take a picture
u64 emu_time, draw_time;                            // the game's frames, and drawing them (waits included)
std::string load_text;                              // what the last second said of all this
u64 read_conv;                                      // ... the 3D read back turned into the DS's colours (ticks)
u64 read_wait;                                      // ... of it, for a 3D read back (a capture) (ticks)
u64 settle_wait;                                    // the game's waits, before it, for the last picture: for the screen to take it
u64 gpu_wait;                                       // the time since fps_since spent waiting for the GPU (ticks)
int res_cap = 6;                                    // the scale "Lower it when slow" came down to
ScaleWatch scale_watch;

// ---- small helpers ------------------------------------------------------------------------
bool load_shader(Shader& s, const char* path) {
    FILE* f = std::fopen(path, "rb");
    if (!f) { nds_note("display: no %s", path); return false; }
    std::fseek(f, 0, SEEK_END);
    long n = std::ftell(f);
    std::fseek(f, 0, SEEK_SET);
    uint32_t off = b_code.take((uint32_t)n, DK_SHADER_CODE_ALIGNMENT);
    bool ok = std::fread(b_code.cpu(off), 1, (size_t)n, f) == (size_t)n;
    std::fclose(f);
    if (!ok) return false;
    DkShaderMaker mk;
    dkShaderMakerDefaults(&mk, b_code.mem, off);
    dkShaderInitialize(&s.sh, &mk);
    return dkShaderIsValid(&s.sh);
}

void image(DkImage& img, DkImageFormat fmt, uint32_t w, uint32_t h, uint32_t flags, Block& mem = b_img) {
    DkImageLayoutMaker mk;
    dkImageLayoutMakerDefaults(&mk, dev);
    mk.flags = flags;
    mk.format = fmt;
    mk.dimensions[0] = w;
    mk.dimensions[1] = h;
    DkImageLayout lay;
    dkImageLayoutInitialize(&lay, &mk);
    uint32_t off = mem.take((uint32_t)dkImageLayoutGetSize(&lay), dkImageLayoutGetAlignment(&lay));
    dkImageInitialize(&img, &lay, mem.mem, off);
}

void describe(int id, DkImage& img) {
    DkImageView v;
    dkImageViewDefaults(&v, &img);
    dkImageDescriptorInitialize((DkImageDescriptor*)b_data.cpu(desc_img_off + id * sizeof(DkImageDescriptor)), &v, false, false);
}

DkImageView view(DkImage& img) {
    DkImageView v;
    dkImageViewDefaults(&v, &img);
    return v;
}

void describe_target(Target& t) {
    describe(t.id_col, t.color);
    describe(t.id_attr, t.attr);
    describe(t.id_depth, t.depth);
    describe(t.id_out, t.out);
}

// The 3D's images in the GPU's own compression (nothing is lost): what a layer of the 3D waits for is the memory far more than
// its shader. Not at the DS's own size, which the CPU reads.
uint32_t squeezed(int scale) {
#ifdef NDS_REPLAY
    if (!g_set.squeezed) return 0;
#endif
    return scale > 1 ? DkImageFlags_HwCompression : 0;
}

void make_target(Target& t, int scale, int first_id) {
    t.mem.give_back();
    t = Target{};
    t.scale = scale;
    uint32_t w = 256 * scale, h = 192 * scale;
    t.mem.create(dev, w * h * 24 + (4u << 20), DkMemBlockFlags_GpuCached | DkMemBlockFlags_Image);
    uint32_t rt = DkImageFlags_UsageRender | DkImageFlags_Usage2DEngine | squeezed(scale);
    image(t.color, DkImageFormat_RGBA8_Unorm, w, h, rt, t.mem);
    image(t.attr, DkImageFormat_RGBA8_Unorm, w, h, rt, t.mem);
    image(t.depth, DkImageFormat_ZF32_X24S8, w, h, DkImageFlags_UsageRender | squeezed(scale), t.mem);
    image(t.out, DkImageFormat_RGBA8_Unorm, w, h, rt, t.mem);
    t.id_col = first_id; t.id_attr = first_id + 1; t.id_depth = first_id + 2; t.id_out = first_id + 3;
    describe_target(t);
}

DkResHandle tex(int id, uint32_t sampler = 0) { return dkMakeTextureHandle((uint32_t)id, sampler); }   // 0 nearest, 1 linear

struct Entry { uint32_t x, pad[3]; };              // of a table in a uniform block (shaders/fog_fsh.glsl)

void ubo(DkCmdBuf cmd, Slot& S, uint32_t at, const void* data, uint32_t size, DkStage stage) {
    uint32_t off = S.ubo + at;
    std::memcpy(b_data.cpu(off), data, size);
    dkCmdBufBindUniformBuffer(cmd, stage, 0, b_data.gpu(off), (size + 0xFF) & ~0xFFu);
}

// near -1, far 1: the depth buffer gets a position's own z / w (of -1..1, the device's), not half of it and a half
void viewport(DkCmdBuf cmd, uint32_t w, uint32_t h, float near = 0.0f) {
    DkViewport vp{0, 0, (float)w, (float)h, near, 1.0f};
    DkScissor sc{0, 0, w, h};
    dkCmdBufSetViewports(cmd, 0, &vp, 1);
    dkCmdBufSetScissors(cmd, 0, &sc, 1);
}

// ---- the GPU's own time ("Measure the GPU") -----------------------------------------------
// The GPU writes the time as each pass ends into memory neither side caches, which is read once its fence has been
// waited for anyway: nothing more is waited for. Off, not one command more is recorded.
GpuMark* marks_of(Slot& S) { return (GpuMark*)b_time.cpu(S.marks); }
void report(Slot& S, DkCounter what, int at) { dkCmdBufReportCounter(S.cmd, what, b_time.gpu(S.marks) + (uint32_t)at * sizeof(GpuMark)); }

void list_begin(Slot& S, bool capture, int scale) {
    S.list = GpuList{};
    S.list.capture = capture;                         // (whose it is: told when the GPU stops, measured or not)
    S.list.scale = scale;
    S.list.frame = nds_vblanks();
    if (!g_set.gpu_time || menu_on) return;          // (a picture under the menu is no part of the game's)
    S.list.on = true;
    S.list.window = gpu_windows.number;
    std::memset((void*)marks_of(S), 0, GpuList::kMarks * sizeof(GpuMark));
    report(S, DkCounter_Timestamp, 0);
}
void pass_end(Slot& S, GpuPass p) {
    if (!S.list.on || S.list.n == GpuList::kPasses) return;
    S.list.pass[S.list.n++] = p;
    report(S, DkCounter_Timestamp, S.list.n);
}
// before the 3D's draws (0) and after them (1)
void fragments(Slot& S, int k) {
    if (!S.list.on) return;
    report(S, DkCounter_FragmentShaderInvocations, GpuList::kShaded + k);
    report(S, DkCounter_SamplesPassed, GpuList::kPassed + k);
}
// A line for the log. The thread that makes the pictures leaves it to the game's (settle): a line has the game's time on it.
void tell(const std::string& s) {
    if (aside.mine()) told.push_back(s);
    else nds_note("%s", s.c_str());
}
// the list's fence has been waited for: its times into the window, once
void list_done(Slot& S) {
    // (a capture begun and never read is done too when a list sent after it is: one queue)
    if (Slot& c = slots[kSlots]; &c != &S && S.list.on && c.list.on && c.list.sent < S.list.sent) {
        gpu_windows.list(c.list, marks_of(c));
        c.list.on = false;
    }
    gpu_windows.list(S.list, marks_of(S));
    S.list.on = false;
    bool some = false;
    for (const Slot& o : slots) some = some || gpu_windows.wants(o.list);
    for (const std::string& s : gpu_windows.settle(some)) tell(s);
}

// ---- the 3D frame (render_gl.cpp's render_draw and draw_polys) ----------------------------
Decoded g_decoded;

// Which of the shaders for most polygons (render_fsh.glsl, KIND) draws this one: 1 no texture, 2 one with no alpha but 0 and
// 31, 4 one with an alpha of its own, and 1 more where it is turned over at each other repeat; 5 more with toon shading; 0: none
// of them. place: the decoded texture's first word.
int kind_of(const Render3dJob& J, const GxPoly& p, uint32_t disp3dcnt, uint32_t& place) {
    const uint32_t mode = p.attr >> 4 & 3, fmt = disp3dcnt & 1 ? p.tex >> 26 & 7 : 0;
    auto older = [](OlderWay why) { ++g_decoded.count.older[why]; return 0; };
    if (g_set.gpu_test == TEST_NO_SHORT) return older(OLDER_OFF);
    if (!(p.attr >> 16 & 31)) return older(OLDER_LINES);
    const int toon = mode == 2 ? 5 : 0;
    if (!fmt) return 1 + toon;
    if (mode & 1) return older(OLDER_DECAL);
    OlderWay why;
    if ((place = g_decoded.at(J, p.tex, p.pal, &why)) == Decoded::kNone) return older(why);
    const bool turned = (p.tex & 0x50000) == 0x50000 || (p.tex & 0xA0000) == 0xA0000;
    return (fmt == 1 || fmt == 6 ? 4 : 2) + turned + toon;
}
// The shader by that number less 1. Where some pixels may be thrown away (without a texture: only a shadow that the alpha
// test leaves out whole); where all are seen (an alpha of the texture's own is 31 everywhere then); and where the shader
// gives the depth.
const Shader* const kKinds[3][10] = {
    {&s_render_f, &s_kinds[3].s, &s_kinds[4].s, &s_kinds[5].s, &s_kinds[6].s,
     &s_render_f, &s_kinds[12].s, &s_kinds[13].s, &s_kinds[14].s, &s_kinds[15].s},
    {&s_kinds[0].s, &s_kinds[1].s, &s_kinds[2].s, &s_kinds[1].s, &s_kinds[2].s,
     &s_kinds[9].s, &s_kinds[10].s, &s_kinds[11].s, &s_kinds[10].s, &s_kinds[11].s},
    {&s_render_w, &s_kinds[7].s, &s_kinds[8].s, &s_kinds[7].s, &s_kinds[8].s,
     &s_render_w, &s_kinds[16].s, &s_kinds[17].s, &s_kinds[16].s, &s_kinds[17].s}};

float zdepth(int32_t z, int32_t w) { return w ? (float)((double)z / w * 0.5 + 0.5) : 0.5f; }

// after: what the pass over the picture is for (texels.h, seen_after)
void draw_polys(DkCmdBuf cmd, Slot& S, const Render3dJob& J, Target& T, uint32_t after) {
    static std::vector<Vtx> vs;
    static std::vector<Side> sides;                 // beside vs, only when the frame marks edges (DISP3DCNT bit 5)
    const bool marks_edges = (after & 0x20) != 0;
    // kind: 0 opaque, 1 translucent, 2 translucent + depth, 3 lines, 4 shadow mask (ID 0), 5 shadow (ID 1-63),
    // 6 shadow + depth; id: the polygon ID, for the kinds that write it (0, 3), look at it (5, 6) or keep to it (1, 2)
    // eq: the depth test "equal" (attr bit 14): less or equal, with the room the DS gives it (depth.h)
    // 7: the opaque pixels of a translucent polygon of alpha 31 (a texture with alpha of its own), drawn as opaque
    // just before its translucent ones; each such polygon alone, as melonDS does
    // solid: all it covers is seen (texels.h). The shader then throws nothing away, and the GPU looks first which of its
    // pixels are hidden: the others alone are worked out
    struct Box {                                    // what a shadow's mask covers, in the DS's pixels
        float x0 = 256, y0 = 192, x1 = 0, y1 = 0;
        void add(float x, float y) { x0 = std::min(x0, x); y0 = std::min(y0, y); x1 = std::max(x1, x); y1 = std::max(y1, y); }
        void add(const Box& b) { if (b.x0 <= b.x1) { add(b.x0, b.y0); add(b.x1, b.y1); } }
    };
    struct Run { uint32_t first, n; int kind, id; bool eq, solid; int by = 0; bool foggy = true; Box box = {}; bool cut = false; };  // by: kind_of; foggy: all have the fog flag; cut: nothing of it is seen outside its box
    static std::vector<Run> runs;
    static PixelKinds pixels;
    g_decoded.job(S.number, oldest_list());
    vs.clear();
    sides.clear();
    runs.clear();
    // (a measurement's: "Leave out of the 3D", of the picture alone, never of what a game captures)
    const uint32_t disp = &T != &t_one && g_set.gpu_test == TEST_NO_TEXTURES ? J.disp3dcnt & ~1u : J.disp3dcnt;
    bool snap = T.scale == 1;                       // the DS's own size: positions on whole pixels
    for (size_t pi = 0; pi < J.polys.size(); ++pi) {
        const GxPoly& p = J.polys[pi];
        uint32_t mode = p.attr >> 4 & 3, alpha = p.attr >> 16 & 31;
        int kind = alpha == 0 ? 3 : !p.translucent ? 0 : (p.attr & 0x800) ? 2 : 1;
        if (mode == 3 && alpha) kind = (p.attr >> 24 & 63) == 0 ? 4 : (p.attr & 0x800) ? 6 : 5;
        if (p.n < 3 || p.n > 10) continue;          // (never: gx.cpp clips a quad by six planes into 10 corners at most)
        // what none of its pixels can be is not drawn (texels.h)
        bool solid = false;
        // (a shadow is always drawn, for what it marks and leaves; its texture, were there one, is not looked at)
        uint8_t seen = TEXEL_ANY;
        if (kind <= 2) seen = pixels.of(J, p, disp, solid);
        else if (kind != 3 && !((disp & 1) && (p.tex >> 26 & 7))) pixels.of(J, p, disp, solid);
        if (!(seen & (TEXEL_PART | TEXEL_FULL))) {
            // (after a shadow's mask an empty run stands for it: the next mask starts from no marks)
            if (!runs.empty() && runs.back().kind == 4 && runs.size() < kMaxRuns) runs.push_back({(uint32_t)vs.size(), 0, kind, (int)(p.attr >> 24 & 63), (p.attr & 0x4000) != 0, false});
            continue;
        }
        uint32_t place = 0;                         // of its decoded texture
        const int by = kind_of(J, p, disp, place);
        // where its texels of alpha 31 are on the screen, and the others that are seen, if that leaves out a good part of it (cut.h)
        const bool own_alpha = T.scale > 1 && kind <= 2 && !solid && place != Decoded::kNone && ((p.tex >> 26 & 7) == 1 || (p.tex >> 26 & 7) == 6) && by;
        const TexelBox full = own_alpha ? g_decoded.opaque_texels() : TexelBox{}, others = own_alpha ? g_decoded.other_texels() : TexelBox{};
        auto cut = [&](const TexelBox& texels, Box& to) {
            Box all;
            for (uint32_t i = 0; i < p.n; ++i) all.add(J.verts[p.first + i].sx, J.verts[p.first + i].sy);
            const float area = (all.x1 - all.x0) * (all.y1 - all.y0);
            Cut c;
            if (!own_alpha || area < 256 || !cut_of(&J.verts[p.first], p.n, p.tex, texels, 0.5f / (float)T.scale, c)) return false;
            if (c.none()) { to = Box{0, 0, 0, 0}; return true; }
            to = Box{std::max(c.x0, 0.0f), std::max(c.y0, 0.0f), std::min(c.x1, 256.0f), std::min(c.y1, 192.0f)};
            return std::max(to.x1 - to.x0, 0.0f) * std::max(to.y1 - to.y0, 0.0f) < area * 0.9f;
        };
        bool split = (kind == 1 || kind == 2) && alpha == 31 && runs.size() + 2 + (J.polys.size() - pi - 1) < kMaxRuns;
        // (each polygon after it may need a run of its own: they are kept room for)
        uint32_t first = (uint32_t)vs.size();
        uint32_t part = 0;
        auto put = [&](const GxVertex& g) {
            Vtx v;
            v.pos[0] = snap ? (float)g.ix : g.sx;
            v.pos[1] = snap ? (float)g.iy : g.sy;
            v.pos[2] = zdepth(g.z, g.w);
            v.pos[3] = std::max(g.w, 1) / 4096.0f;
            v.col[0] = g.r; v.col[1] = g.g; v.col[2] = g.b;
            v.tc[0] = g.s; v.tc[1] = g.t;
            v.wraw = (float)g.w;
            if (p.attr & 0x4000) equal_depth(v.pos[2], v.wraw);
            if (J.wbuffer) v.pos[2] = w_depth(v.wraw);
            v.poly[0] = p.attr; v.poly[1] = p.tex; v.poly[2] = p.pal; v.poly[3] = part | place << 2;
            vs.push_back(v);
        };
        const GxVertex* g = &J.verts[p.first];
        const int corners = (int)p.n;
        float px[10], py[10];
        if (marks_edges)
            for (int i = 0; i < corners; ++i) { px[i] = snap ? (float)g[i].ix : g[i].sx; py[i] = snap ? (float)g[i].iy : g[i].sy; }
        auto fan = [&] {
            for (uint32_t i = 1; i + 1 < p.n; ++i) {
                put(g[0]); put(g[i]); put(g[i + 1]);
                if (!marks_edges) continue;
                float d[3][kEdgeSides];
                edge_distances(px, py, corners, (int)i, d);
                for (auto& c : d) { Side s; std::copy(c, c + kEdgeSides, s.d); sides.push_back(s); }
            }
        };
        int id = kind == 4 ? -1 : (int)(p.attr >> 24 & 63);
        bool eq = (p.attr & 0x4000) != 0;
        if (split) {
            part = 1;
            if (seen & TEXEL_FULL) {
                fan();
                runs.push_back({first, (uint32_t)vs.size() - first, 7, id, eq, solid, by});
                runs.back().cut = cut(full, runs.back().box);
                first = (uint32_t)vs.size();
            }
            if (!(seen & TEXEL_PART)) continue;
            part = 2;
        }
        if (kind == 3) {
            for (uint32_t i = 0; i < p.n; ++i) { put(g[i]); put(g[(i + 1) % p.n]); }
            if (marks_edges) sides.resize(vs.size());   // (a wireframe is all sides: distance 0)
        } else fan();
        uint32_t n = (uint32_t)vs.size() - first;
        // (a scene of very many runs keeps its IDs no longer: the command memory would not hold their draws)
        // (a shadow is drawn polygon by polygon, as melonDS does: the next one of its ID then finds this one's ID and
        // does not blend over it)
        bool alone = ((kind == 5 || kind == 6) && runs.size() < kMaxRuns) || split;
        // (a solid one and another make two runs only where each polygon still to come could have two of its own)
        const bool foggy = p.attr >> 15 & 1;
        const bool room = runs.size() + 1 + 2 * (J.polys.size() - pi - 1) < kMaxRuns;
        TexelBox seen_texels = others;
        if (!split) seen_texels.add(full);
        Box box;
        const bool is_cut = room && cut(seen_texels, box);
        alone = alone || is_cut || (!runs.empty() && runs.back().cut && room);
        if (!runs.empty() && !alone && runs.back().kind == kind && runs.back().eq == eq && ((runs.back().id == id && ((runs.back().solid == solid && runs.back().by == by) || !room)) || runs.size() >= kMaxRuns)) {
            runs.back().n += n;
            runs.back().solid = runs.back().solid && solid;
            if (runs.back().by != by) runs.back().by = 0;
            runs.back().foggy = runs.back().foggy && foggy;
            runs.back().cut = false;
        } else runs.push_back({first, n, kind, id, eq, solid, by, foggy, is_cut ? box : Box{}, is_cut});
        if (kind == 4)
            for (uint32_t i = first; i < first + n; ++i) runs.back().box.add(vs[i].pos[0], vs[i].pos[1]);
    }
    // a triangle over the whole picture, for the stencil's shadow marks to be taken away all at once
    const uint32_t whole = (uint32_t)vs.size();
    for (auto [x, y] : {std::pair{0.0f, 0.0f}, {512.0f, 0.0f}, {0.0f, 384.0f}}) {
        Vtx v{};
        v.pos[0] = x; v.pos[1] = y; v.pos[2] = 0.5f; v.pos[3] = 1.0f;
        v.poly[0] = 31u << 16;                      // opaque, untextured: no fragment discarded
        vs.push_back(v);
    }
    if (marks_edges) sides.resize(vs.size());
    // The depth alone first, of the opaque polygons all of which is seen, a little farther than it is: then the GPU works
    // out next to nothing that one of them hides, in whatever order the game gave them. The picture is the same. At each
    // pixel, of all drawn, the first that is as near as the nearest of these passes the test with this depth there as
    // without it, and it is opaque: colour, depth, ID and the rest are its own, whatever was there. What is drawn after it
    // finds all as it would have been; what was drawn before it, or not drawn, is not seen. So no further than the first
    // translucent polygon (the opaque ones come before), and not those of the test "equal", brought nearer as they are.
    // Not where they cover less than the picture: they can hide little. Nor at the DS's own size, where it is all quick.
    static std::vector<std::pair<uint32_t, uint32_t>> ahead;    // first, how many
    ahead.clear();
    if (T.scale > 1 && g_set.gpu_test != TEST_NO_AHEAD) {
        double area = 0;                            // (twice the triangles')
        for (const Run& r : runs) {
            if (r.kind != 0 && r.kind != 3) break;
            if (r.kind != 0 || r.eq) continue;
            for (uint32_t i = r.first; i + 2 < r.first + r.n; i += 3) {
                const float *a = vs[i].pos, *b = vs[i + 1].pos, *c = vs[i + 2].pos;
                area += std::fabs((b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1]));
                // (none that cannot be a little farther, and would hide itself: on the near plane that is a last place of 0,
                // and past the far one, where a map or a sky may lie, the GPU takes it back to 1)
                const float far = std::max({a[2], b[2], c[2]});
                if (!r.solid || !(J.wbuffer || (far > 1e-6f && far < 1 - 1e-6f))) continue;
                if (!ahead.empty() && ahead.back().first + ahead.back().second == i) ahead.back().second += 3;
                else ahead.push_back({i, 3});
            }
        }
        // (nor in very many pieces: the command memory is for the scene's own runs)
        if (area <= 2 * 256 * 192 || ahead.size() > 500) ahead.clear();
    }
    // (the vertices, then their sides in the same buffer)
    const size_t each = sizeof(Vtx) + (marks_edges ? sizeof(Side) : 0);
    size_t held = vs.size();
    if (held * each > kVtxBytes) {
        static bool once;
        if (!std::exchange(once, true)) tell("display: a frame's 3D is larger than its vertex buffer, cut");
        held = kVtxBytes / each;
    }
    const size_t bytes = held * sizeof(Vtx);
    std::memcpy(b_data.cpu(S.vtx), vs.data(), bytes);
    if (marks_edges) std::memcpy((uint8_t*)b_data.cpu(S.vtx) + bytes, sides.data(), held * sizeof(Side));
    if (S.tex_serial != J.tex_serial) {
        std::memcpy(b_data.cpu(S.tex), J.tex.data(), std::min<size_t>(J.tex.size(), kTexBytes));
        std::memcpy(b_data.cpu(S.pal), J.texpal.data(), std::min<size_t>(J.texpal.size(), kPalBytes));
        S.tex_serial = J.tex_serial;
    }

    const uint32_t fixed = marks_edges ? 0 : 1;      // (no edges marked: a constant, nothing read)
    const DkVtxAttribState attribs[] = {
        {0, 0, offsetof(Vtx, pos), DkVtxAttribSize_4x32, DkVtxAttribType_Float, 0},
        {0, 0, offsetof(Vtx, col), DkVtxAttribSize_3x32, DkVtxAttribType_Float, 0},
        {0, 0, offsetof(Vtx, tc), DkVtxAttribSize_2x32, DkVtxAttribType_Float, 0},
        {0, 0, offsetof(Vtx, wraw), DkVtxAttribSize_1x32, DkVtxAttribType_Float, 0},
        {0, 0, offsetof(Vtx, poly), DkVtxAttribSize_4x32, DkVtxAttribType_Uint, 0},
        {1, fixed, 0, DkVtxAttribSize_4x32, DkVtxAttribType_Float, 0},
        {1, fixed, 16, DkVtxAttribSize_1x32, DkVtxAttribType_Float, 0},
    };
    static const DkVtxBufferState vbuf[2] = {{sizeof(Vtx), 0}, {sizeof(Side), 0}};
    // (the shader that gives the depth itself: for the test "equal" in a frame whose depth is W alone, depth.h)
    const Shader* bound = nullptr;
    auto shaders = [&](const Shader& f) {
        if (bound == &f) return;
        bound = &f;
        ++g_decoded.count.switches;
        const DkShader* sh[] = {&s_render_v.sh, &f.sh};
        dkCmdBufBindShaders(cmd, DkStageFlag_GraphicsMask, sh, 2);
    };
    dkCmdBufBindVtxAttribState(cmd, attribs, 7);
    dkCmdBufBindVtxBufferState(cmd, vbuf, marks_edges ? 2 : 1);
    dkCmdBufBindVtxBuffer(cmd, 0, b_data.gpu(S.vtx), (uint32_t)bytes);
    if (marks_edges) dkCmdBufBindVtxBuffer(cmd, 1, b_data.gpu(S.vtx) + bytes, (uint32_t)(held * sizeof(Side)));
    dkCmdBufBindStorageBuffer(cmd, DkStage_Fragment, 0, b_data.gpu(S.tex), kTexBytes);
    dkCmdBufBindStorageBuffer(cmd, DkStage_Fragment, 1, b_data.gpu(S.pal), kPalBytes);
    dkCmdBufBindStorageBuffer(cmd, DkStage_Fragment, 2, b_tex.gpu(0), kDecodedBytes);
    struct { uint32_t disp, alpharef, wbuf; float least; Entry toon[32]; } u{};
    u.disp = (disp & ~0xA0u) | (after & 0xA0); u.alpharef = J.alpha_ref; u.wbuf = J.wbuffer ? 1 : 0; u.least = disp & 4 ? J.alpha_ref : 0;
    for (int i = 0; i < 32; ++i) {
        u.toon[i].x = J.toon[i];
        for (int k = 0; k < 3; ++k) {               // (6 bits each: 0 is 0, c is 2 c + 1)
            const uint32_t c = J.toon[i] >> 5 * k & 31;
            const float f = c ? (float)(2 * c + 1) : 0.0f;
            std::memcpy(&u.toon[i].pad[k], &f, 4);
        }
    }
    ubo(cmd, S, &T == &t_one ? 0x400 : 0, &u, sizeof u, DkStage_Fragment);

    DkRasterizerState rs;
    dkRasterizerStateDefaults(&rs);
    rs.cullMode = DkFace_None;
    rs.depthClampEnable = 1;                         // the lists are clipped already: nothing more is cut near or far
    if (!ahead.empty()) {
        const DkShader* sh[] = {&s_render_v.sh};     // (no fragment shader: nothing but the depth)
        dkCmdBufBindShaders(cmd, DkStageFlag_GraphicsMask, sh, 1);
        // (the GPU's own bias, in last places of the triangle's nearest depth: the polygon itself, its depth worked out in
        // the same way, is then nearer everywhere, however far it goes away from the eye)
        rs.depthBiasEnableMask = DkPolygonFlag_Fill;
        dkCmdBufBindRasterizerState(cmd, &rs);
        rs.depthBiasEnableMask = 0;
        dkCmdBufSetDepthBias(cmd, J.wbuffer ? -8.0f : 8.0f, 0, 0);
        DkDepthStencilState ds;
        dkDepthStencilStateDefaults(&ds);
        ds.depthTestEnable = 1;
        ds.depthWriteEnable = 1;
        ds.depthCompareOp = J.wbuffer ? DkCompareOp_Greater : DkCompareOp_Less;
        dkCmdBufBindDepthStencilState(cmd, &ds);
        DkColorState cs;
        dkColorStateDefaults(&cs);
        dkCmdBufBindColorState(cmd, &cs);
        DkColorWriteState cw;
        dkColorWriteStateDefaults(&cw);
        dkColorWriteStateSetMask(&cw, 0, 0);
        dkColorWriteStateSetMask(&cw, 1, 0);
        dkCmdBufBindColorWriteState(cmd, &cw);
        for (auto [first, n] : ahead)
            if (first < bytes / sizeof(Vtx)) dkCmdBufDraw(cmd, DkPrimitive_Triangles, (uint32_t)std::min<size_t>(n, bytes / sizeof(Vtx) - first), 1, first, 0);
    }
    dkCmdBufBindRasterizerState(cmd, &rs);
    fragments(S, 0);
    shaders(s_render_f);
    // The stencil, as the DS keeps beside each pixel (and melonDS's OpenGL renderer lays it out): the ID of the
    // polygon last drawn there (bits 0-5), whether that one was translucent (bit 6), and the shadow mark a mask
    // leaves (bit 7). A translucent polygon is not blended into a pixel a translucent polygon of its own ID drew (a
    // mesh's overlapping parts do not darken); a shadow is not drawn on a pixel of its own ID (a figure's shadow falls
    // round it, not on it), and both leave their ID there. The clear: the clear colour's ID, opaque, no mark.
    dkCmdBufClearDepthStencil(cmd, false, 0, 0xFF, J.clear_color >> 24 & 63);   // (the depth was cleared before)
    size_t limit = bytes / sizeof(Vtx);
    bool whole_ok = whole + 3 <= limit;
    auto stencil = [](DkDepthStencilState& ds, DkCompareOp cmp, DkStencilOp pass, DkStencilOp zfail) {
        ds.stencilTestEnable = 1;
        ds.stencilFrontCompareOp = ds.stencilBackCompareOp = cmp;
        ds.stencilFrontFailOp = ds.stencilBackFailOp = DkStencilOp_Keep;
        ds.stencilFrontDepthFailOp = ds.stencilBackDepthFailOp = zfail;
        ds.stencilFrontPassOp = ds.stencilBackPassOp = pass;
    };
    DkColorWriteState none;
    dkColorWriteStateDefaults(&none);
    dkColorWriteStateSetMask(&none, 0, 0);
    dkColorWriteStateSetMask(&none, 1, 0);
    // only what lies in the box is drawn from here on, until all is again; false: nothing would be
    const DkScissor all{0, 0, 256 * (uint32_t)T.scale, 192 * (uint32_t)T.scale};
    auto within = [&](const Box& b) {
        const float s = (float)T.scale;             // (a pixel more all round; the picture's origin is its lower left)
        auto at = [&](float v, float most) { return (uint32_t)std::clamp(v, 0.0f, most); };
        const float w = 256 * s, h = 192 * s;
        const uint32_t x0 = at(std::floor(b.x0 * s) - 1, w), x1 = at(std::ceil(b.x1 * s) + 1, w);
        const uint32_t y0 = at(std::floor(h - b.y1 * s) - 1, h), y1 = at(std::ceil(h - b.y0 * s) + 1, h);
        if (b.x0 >= b.x1 || b.y0 >= b.y1 || x0 >= x1 || y0 >= y1) return false;
        const DkScissor some{x0, y0, x1 - x0, y1 - y0};
        dkCmdBufSetScissors(cmd, 0, &some, 1);
        return true;
    };
    // The marks taken away where masks may have left some, `marked`: no depth test, no colour. (Not over the whole
    // picture: with a shadow under each of a scene's figures that is a layer more for every one of them.)
    Box marked;
    auto unmark = [&] {
        if (!within(std::exchange(marked, Box{}))) return;
        DkDepthStencilState ds;
        dkDepthStencilStateDefaults(&ds);
        ds.depthTestEnable = 0;
        ds.depthWriteEnable = 0;
        stencil(ds, DkCompareOp_Always, DkStencilOp_Replace, DkStencilOp_Replace);
        dkCmdBufSetStencil(cmd, DkFace_FrontAndBack, 0x80, 0, 0);
        DkColorState cs;
        dkColorStateDefaults(&cs);
        dkCmdBufBindDepthStencilState(cmd, &ds);
        dkCmdBufBindColorState(cmd, &cs);
        dkCmdBufBindColorWriteState(cmd, &none);
        shaders(s_render_s);
        dkCmdBufDraw(cmd, DkPrimitive_Triangles, 3, 1, whole, 0);
        dkCmdBufSetScissors(cmd, 0, &all, 1);
    };
    // (a measurement's: "Leave out of the 3D", of the picture alone, never of what a game captures)
    const bool no_translucent = &T != &t_one && g_set.gpu_test == TEST_NO_TRANSLUCENT;
    // a mask that follows anything but a mask starts from no marks (melonDS: PrevIsShadowMask); none were set before
    // the first one
    bool marks = false;
    int last_kind = -1;
    // what is bound for the run before, where this one wants the same but for its shader (0, 1, 2, 3 and 7 alone)
    const Run* like = nullptr;
    bool cut_now = false;

    for (const Run& r : runs) {
        if (r.first >= limit) break;
        if (no_translucent && r.kind != 0 && r.kind != 3) continue;
        if (!r.n) { last_kind = r.kind; continue; }  // (nothing to be seen, after a shadow's mask)
        uint32_t count = (uint32_t)std::min<size_t>(r.n, limit - r.first);

        DkDepthStencilState ds;
        dkDepthStencilStateDefaults(&ds);
        ds.depthTestEnable = 1;
        ds.depthCompareOp = J.wbuffer ? (r.eq ? DkCompareOp_Gequal : DkCompareOp_Greater) : r.eq ? DkCompareOp_Lequal : DkCompareOp_Less;
        const bool gives = J.wbuffer && r.eq;       // (its depth, by the shader)
        const Shader& shader = r.by ? *kKinds[gives ? 2 : r.solid][r.by - 1] : gives ? s_render_w : r.solid ? s_render_s : s_render_f;
        shaders(shader);
        if (cut_now && !r.cut) { dkCmdBufSetScissors(cmd, 0, &all, 1); cut_now = false; }
        if (r.cut) {
            cut_now = true;
            if (!within(r.box)) { cut_now = false; last_kind = r.kind; dkCmdBufSetScissors(cmd, 0, &all, 1); continue; }
        }
        if (like && like->kind == r.kind && like->id == r.id && like->eq == r.eq && like->foggy == r.foggy) {
            dkCmdBufDraw(cmd, r.kind == 3 ? DkPrimitive_Lines : DkPrimitive_Triangles, count, 1, r.first, 0);
            continue;
        }
        like = r.kind == 4 || r.kind == 5 || r.kind == 6 ? nullptr : &r;
        DkColorState cs;
        dkColorStateDefaults(&cs);
        DkColorWriteState cw;
        dkColorWriteStateDefaults(&cw);
        if (r.kind == 4) {
            // a shadow's mask (polygon ID 0): the mark set where it fails the depth test, nothing drawn; a mask after
            // shadows starts again from no marks (the IDs kept)
            if (marks && last_kind != 4 && whole_ok) { unmark(); shaders(shader); }
            marked.add(r.box);
            marks = true;
            last_kind = 4;
            ds.depthWriteEnable = 0;
            stencil(ds, DkCompareOp_Always, DkStencilOp_Keep, DkStencilOp_Replace);
            dkCmdBufSetStencil(cmd, DkFace_FrontAndBack, 0x80, 0x80, 0xFF);
            dkCmdBufBindDepthStencilState(cmd, &ds);
            dkCmdBufBindColorState(cmd, &cs);
            dkCmdBufBindColorWriteState(cmd, &none);
            dkCmdBufDraw(cmd, DkPrimitive_Triangles, count, 1, r.first, 0);
            continue;
        }
        bool shadow = r.kind == 5 || r.kind == 6;
        if (shadow) {
            // first the marks taken from the pixels of its own ID, where it passes the depth test (no colour); then
            // the shadow drawn where marks are left, its ID left there, as translucent. (A later shadow of another
            // ID no longer finds those marks, as in melonDS's OpenGL renderer.)
            DkDepthStencilState d1 = ds;
            d1.depthWriteEnable = 0;
            stencil(d1, DkCompareOp_Equal, DkStencilOp_Zero, DkStencilOp_Keep);
            dkCmdBufSetStencil(cmd, DkFace_FrontAndBack, 0x80, (uint32_t)r.id, 0x3F);
            dkCmdBufBindDepthStencilState(cmd, &d1);
            dkCmdBufBindColorState(cmd, &cs);
            dkCmdBufBindColorWriteState(cmd, &none);
            dkCmdBufDraw(cmd, DkPrimitive_Triangles, count, 1, r.first, 0);
            stencil(ds, DkCompareOp_Equal, DkStencilOp_Replace, DkStencilOp_Keep);
            dkCmdBufSetStencil(cmd, DkFace_FrontAndBack, 0x7F, 0xC0 | (uint32_t)r.id, 0x80);
        } else if (r.kind == 0 || r.kind == 3 || r.kind == 7) {
            // an opaque pixel drawn: its polygon's ID kept beside it, as opaque
            stencil(ds, DkCompareOp_Always, DkStencilOp_Replace, DkStencilOp_Keep);
            dkCmdBufSetStencil(cmd, DkFace_FrontAndBack, 0x7F, (uint32_t)r.id, 0xFF);
        } else {
            // translucent: drawn where the pixel is not a translucent one of its own ID, and left so; where it fails
            // the depth or the alpha test, nothing changes
            stencil(ds, DkCompareOp_NotEqual, DkStencilOp_Replace, DkStencilOp_Keep);
            dkCmdBufSetStencil(cmd, DkFace_FrontAndBack, 0x7F, 0x40 | (uint32_t)r.id, 0x7F);
        }
        last_kind = r.kind;
        if (r.kind == 1 || r.kind == 2 || shadow)
            dkColorWriteStateSetMask(&cw, 1, DkColorMask_R);   // the opaque polygon's ID and mark stay under it
        // (a polygon of alpha 31 left whole when the runs ran out: its opaque pixels then mark no edges either)
        bool blend = (r.kind == 1 || r.kind == 2 || shadow) && (J.disp3dcnt & 8);
        // The second picture is for the fog and the edges alone: with neither nothing goes there, nor where a translucent
        // polygon would leave what is there: blended, the flag stays only where both have it, and without fog none is asked for
        if (!(after & 0xA0) || ((r.kind == 1 || r.kind == 2 || shadow) && (!(after & 0x80) || (blend && r.foggy)))) dkColorWriteStateSetMask(&cw, 1, 0);
        if (blend) {
            // the colour blended, its alpha the greater; the fog flag kept only where both have it
            DkBlendState bs[2];
            dkBlendStateDefaults(&bs[0]);
            dkBlendStateSetOps(&bs[0], DkBlendOp_Add, DkBlendOp_Max);
            dkBlendStateSetFactors(&bs[0], DkBlendFactor_SrcAlpha, DkBlendFactor_InvSrcAlpha, DkBlendFactor_One, DkBlendFactor_One);
            dkBlendStateDefaults(&bs[1]);
            dkBlendStateSetOps(&bs[1], DkBlendOp_Min, DkBlendOp_Min);
            dkBlendStateSetFactors(&bs[1], DkBlendFactor_One, DkBlendFactor_One, DkBlendFactor_One, DkBlendFactor_One);
            dkCmdBufBindBlendStates(cmd, 0, bs, 2);
            dkColorStateSetBlendEnable(&cs, 0, true);
            dkColorStateSetBlendEnable(&cs, 1, true);
        }
        ds.depthWriteEnable = (r.kind == 1 || r.kind == 5) ? 0 : 1;
        dkCmdBufBindDepthStencilState(cmd, &ds);
        dkCmdBufBindColorState(cmd, &cs);
        dkCmdBufBindColorWriteState(cmd, &cw);
        dkCmdBufDraw(cmd, r.kind == 3 ? DkPrimitive_Lines : DkPrimitive_Triangles, count, 1, r.first, 0);
    }
    if (cut_now) dkCmdBufSetScissors(cmd, 0, &all, 1);
    DkDepthStencilState off;
    dkDepthStencilStateDefaults(&off);
    off.depthTestEnable = 0;
    off.depthWriteEnable = 0;
    dkCmdBufBindDepthStencilState(cmd, &off);
    DkColorState cs;
    dkColorStateDefaults(&cs);
    dkCmdBufBindColorState(cmd, &cs);
    DkColorWriteState cw;
    dkColorWriteStateDefaults(&cw);
    dkCmdBufBindColorWriteState(cmd, &cw);
}

// Records the job's picture into T; returns the descriptor id of the image that holds it.
int render_draw(DkCmdBuf cmd, Slot& S, const Render3dJob& J, Target& T) {
    if (T.serial == J.serial) return T.pic;         // it is there already
    T.serial = J.serial;
    const uint32_t after = seen_after(J);
    const bool post = (after & 0xA0) && !(&T != &t_one && g_set.gpu_test == TEST_NO_FOG);
    T.pic = post ? T.id_out : T.id_col;
    dkCmdBufBarrier(cmd, DkBarrier_Fragments, 0);   // the last frame may still be reading the target
    uint32_t w = 256 * T.scale, h = 192 * T.scale;
    DkImageView vc = view(T.color), va = view(T.attr), vd = view(T.depth);
    const DkImageView* cts[] = {&vc, &va};
    dkCmdBufBindRenderTargets(cmd, cts, 2, &vd);
    viewport(cmd, w, h, -1.0f);
    uint32_t cc = J.clear_color;
    auto c5 = [](uint32_t c) { return c == 0 ? 0.0f : (float)(c * 2 + 1) / 63.0f; };
    double z24 = J.clear_depth * 512.0 + 511.0;
    float depth = clear_depth(z24, J.wbuffer);
    dkCmdBufClearColorFloat(cmd, 0, DkColorMask_RGBA, c5(cc & 31), c5(cc >> 5 & 31), c5(cc >> 10 & 31), (float)(cc >> 16 & 31) / 31.0f);
    // the clear plane's fog flag and polygon ID (no opaque polygon drawn there)
    dkCmdBufClearColorFloat(cmd, 1, DkColorMask_RGBA, (cc & 0x8000) ? 1.0f : 0.0f, (float)(cc >> 24 & 63) / 63.0f, 0, 1);
    dkCmdBufClearDepthStencil(cmd, true, depth, 0xFF, 0);
    // the fog_fsh pass's uniforms; the clear image's offsets ride in fogoff's top half
    struct { uint32_t disp, wbuf, fogcol, fogoff; Entry table[32]; Entry edge[8]; uint32_t clear_id; float clear_depth; int32_t scale; uint32_t from; float fog[4]; } u{};
    u.disp = J.disp3dcnt; u.wbuf = J.wbuffer ? 1 : 0; u.fogcol = J.fog_color;
    u.fogoff = (J.fog_offset & 0x7FFFu) | (uint32_t)J.clrimage_offset << 16;
    for (int i = 0; i < 32; ++i) {
        const float f = (float)(J.fog_table[i] & 0x7F);
        std::memcpy(&u.table[i].x, &f, 4);
    }
    u.from = (J.fog_offset & 0x7FFFu) * 0x200u;
    for (int i = 0; i < 3; ++i) { const uint32_t c = J.fog_color >> 5 * i & 31; u.fog[i] = c ? (float)(2 * c + 1) : 0.0f; }
    u.fog[3] = (float)(J.fog_color >> 16 & 31);
    for (int i = 0; i < 8; ++i) u.edge[i].x = J.edge[i];
    u.clear_id = cc >> 24 & 63;
    u.clear_depth = depth;
    u.scale = (int32_t)T.scale;
    if (J.disp3dcnt & 0x4000) {
        // the clear image instead of the clear colour: drawn over the cleared targets, its depth written
        if (S.tex_serial != J.tex_serial) {
            std::memcpy(b_data.cpu(S.tex), J.tex.data(), std::min<size_t>(J.tex.size(), kTexBytes));
            std::memcpy(b_data.cpu(S.pal), J.texpal.data(), std::min<size_t>(J.texpal.size(), kPalBytes));
            S.tex_serial = J.tex_serial;
        }
        const DkShader* shc[] = {&s_full.sh, &s_clear.sh};
        dkCmdBufBindShaders(cmd, DkStageFlag_GraphicsMask, shc, 2);
        ubo(cmd, S, &T == &t_one ? 0x1C00 : 0x1800, &u, sizeof u, DkStage_Fragment);
        dkCmdBufBindStorageBuffer(cmd, DkStage_Fragment, 0, b_data.gpu(S.tex), kTexBytes);
        DkDepthStencilState ds;
        dkDepthStencilStateDefaults(&ds);
        ds.depthTestEnable = 1;
        ds.depthCompareOp = DkCompareOp_Always;
        ds.depthWriteEnable = 1;
        dkCmdBufBindDepthStencilState(cmd, &ds);
        DkColorState cs;
        dkColorStateDefaults(&cs);
        dkCmdBufBindColorState(cmd, &cs);
        DkColorWriteState cw;
        dkColorWriteStateDefaults(&cw);
        dkCmdBufBindColorWriteState(cmd, &cw);
        DkRasterizerState rs;
        dkRasterizerStateDefaults(&rs);
        rs.cullMode = DkFace_None;
        dkCmdBufBindRasterizerState(cmd, &rs);
        dkCmdBufBindVtxAttribState(cmd, nullptr, 0);
        dkCmdBufBindVtxBufferState(cmd, nullptr, 0);
        dkCmdBufDraw(cmd, DkPrimitive_Triangles, 3, 1, 0, 0);
        dkCmdBufBarrier(cmd, DkBarrier_Fragments, 0);
    }
    S.list.drew = J.valid && !J.polys.empty();
    if (S.list.drew) draw_polys(cmd, S, J, T, after);      // (what passes is counted from behind the depth drawn ahead)
    else fragments(S, 0);
    fragments(S, 1);
    pass_end(S, &T == &t_one ? PASS_1X : PASS_3D);
    if (!post) return T.id_col;

    // edge marking and fog: a pass over the picture into T.out
    dkCmdBufBarrier(cmd, DkBarrier_Fragments, DkInvalidateFlags_Image);
    DkImageView vo = view(T.out);
    const DkImageView* ot[] = {&vo};
    dkCmdBufBindRenderTargets(cmd, ot, 1, nullptr);
    const Shader& over = !(after & 0x20) ? s_fog : after & 0x80 ? s_edge_fog : s_edge;
    const DkShader* sh[] = {&s_full.sh, &over.sh};
    dkCmdBufBindShaders(cmd, DkStageFlag_GraphicsMask, sh, 2);
    ubo(cmd, S, &T == &t_one ? 0xC00 : 0x800, &u, sizeof u, DkStage_Fragment);
    DkResHandle hs[] = {tex(T.id_col), tex(T.id_attr), tex(T.id_depth)};
    dkCmdBufBindTextures(cmd, DkStage_Fragment, 0, hs, 3);
    dkCmdBufBindVtxAttribState(cmd, nullptr, 0);
    dkCmdBufBindVtxBufferState(cmd, nullptr, 0);
    dkCmdBufDraw(cmd, DkPrimitive_Triangles, 3, 1, 0, 0);
    pass_end(S, &T == &t_one ? PASS_1X_FOG : PASS_FOG);
    return T.id_out;
}

DkImage& image_of(Target& T, int id) { return id == T.id_out ? T.out : T.color; }

// What a frame's picture needs of the game's state, asked for by the game's thread: it goes on, and changes it.
struct Ask {
    int keep = -1;                                  // the slot for its captured picture (gpu2d_keep), and engine A's words of it
    const uint32_t* own = nullptr;
    bool atop = false;                              // engine A on the upper screen
    bool capturing = false;                         // it is held back (held)
    bool look = false;                              // whether it is a new one is to be found out, with this of the 3D:
    uint64_t serial = 0;
    bool kept = false;                              // the answer: the slot holds it
};
Ask asked;
bool rest;                                          // asked for is the end of the picture held back, no new one
struct GpuDead {};                                  // thrown there when the GPU was stopped: the game's thread tells it (settle)
u64 aside_wait;                                     // the game's waits for it, in the time since fps_since (ticks)

// The kept pictures given back: another scale (the queue is idle), and none is asked for again before a capture.
void kept_drop() {
    gpu2d_keeps_lost();
    kept3d.mem.give_back();
    kept3d = Kept{};
}

// The frame just drawn was captured: its 3D (in `pic`) and engine A's words are kept, after the screens were drawn (they may
// show what was kept before). The 3D is not copied: the image it was drawn into becomes the slot's, and the next picture is
// drawn into what the slot had. At the DS's own size VRAM has it all.
void keep_captured(Slot& S, int pic, const Ask& A) {
    const int k = A.keep;
    if (!A.kept) return;
    const uint32_t w = 256 * (uint32_t)t_win->scale, h = 192 * (uint32_t)t_win->scale;
    if (!kept3d.mem.mem) {
        kept3d.mem.create(dev, (w * h * 4 + 256 * 192 * 8) * kKeeps + (2u << 20), DkMemBlockFlags_GpuCached | DkMemBlockFlags_Image);
        for (int i = 0; i < kKeeps; ++i) {
            image(kept3d.pic[i], DkImageFormat_RGBA8_Unorm, w, h, DkImageFlags_UsageRender | DkImageFlags_Usage2DEngine | squeezed(t_win->scale), kept3d.mem);
            describe(kept3d.id[i], kept3d.pic[i]);
        }
        image(kept3d.words, DkImageFormat_RG32_Uint, 256, 192 * kKeeps, 0, kept3d.mem);
        describe(IMG_KEPT_WORDS, kept3d.words);
        desc_dirty = true;                            // (read from the next picture on)
    }
    dkCmdBufBarrier(S.cmd, DkBarrier_Full, 0);
    DkImageView words = view(kept3d.words);
    const DkImageRect half{0, (uint32_t)k * 192, 0, 256, 192, 1};
    Target& T = *t_win;
    if (pic == T.id_out || pic == T.id_col) {
        std::swap(pic == T.id_out ? T.out : T.color, kept3d.pic[k]);
        std::swap(pic == T.id_out ? T.id_out : T.id_col, kept3d.id[k]);
    } else if (pic != kept3d.id[k]) {                 // (the 3D of a frame before, still the same, is a slot's already: a copy)
        const int of = (int)(std::find(kept3d.id, kept3d.id + kKeeps, pic) - kept3d.id);
        DkImageView from = view(kept3d.pic[of]), to = view(kept3d.pic[k]);
        const DkImageRect all{0, 0, 0, w, h, 1};
        dkCmdBufCopyImage(S.cmd, &from, &all, &to, &all, 0);
    }
    if (A.own) {                                    // (engine A showed something else than it captured: in the slot since draw_frame)
        const DkCopyBuf src{b_data.gpu(S.keep), 0, 0};
        dkCmdBufCopyBufferToImage(S.cmd, &src, &words, &half, 0);
    } else {
        DkImageView shown = view(words_img);
        const DkImageRect a{0, A.atop ? 0u : 192u, 0, 256, 192, 1};
        dkCmdBufCopyImage(S.cmd, &shown, &a, &words, &half, 0);
    }
    dkCmdBufBarrier(S.cmd, DkBarrier_Full, DkInvalidateFlags_Image);
    pass_end(S, PASS_KEEP);
    kept3d.have |= 1 << k;
}

// ---- the frame's command buffer -----------------------------------------------------------
// The console stopped the GPU's work (a page fault, a timeout, ...): nothing more is done by this queue, and deko3d's next
// call with it ends the program at once, with nothing in the log and the save not written. So it is asked for before each
// such call, and after each wait (deko3d sees the fault while it waits, and then says that all is done): told, and the
// game ended as on any other fault.
// waited: the list just waited for: done with no fault, it and all sent before it.
void queue_check(const Slot* waited = nullptr) {
    static bool in;
    if (in) return;
    if (!dkQueueIsInErrorState(queue)) {
        if (waited) gpu_done = std::max(gpu_done, waited->list.sent);
        return;
    }
    if (aside.mine()) throw GpuDead{};
    in = true;
    std::vector<GpuLeft> left;
    for (Slot& S : slots) {
        if (!S.busy || S.list.sent <= gpu_done) continue;
        GpuLeft l{S.list, -1};
        if (S.list.on)
            for (l.ended = 0; l.ended < S.list.n && marks_of(S)[l.ended + 1].at; ++l.ended) {}
        left.push_back(l);
    }
    nds_exit_kind("GPU_FAULT");
    nds_fatal("display: the GPU was stopped: %s; %s", fault_words(gpu_fault).c_str(), left_words(left).c_str());
}

void send_held();
Slot& begin() {
    send_held();                                    // (its turn was not taken: the slot may be its own)
    Slot& S = slots[cur];
    if (S.busy) {
        u64 t = armGetSystemTick();
        const bool done = dkFenceWait(&S.fence, -1) == DkResult_Success;
        gpu_wait += armGetSystemTick() - t;
        queue_check(done ? &S : nullptr);
    }
    S.busy = false;
    list_done(S);
    list_new(S);
    return S;
}

// flush: the GPU's caches written out before the fence is signalled, for the CPU to read what it wrote (a 3D read
// back); without it, parts of the last read could still be found there
void submit(Slot& S, bool wait, bool flush = false) {
    queue_check();
    S.list.sent = ++gpu_sent;                           // (the queue's order, not the one they were written in)
    dkCmdBufSignalFence(S.cmd, &S.fence, flush);
    dkQueueSubmitCommands(queue, dkCmdBufFinishList(S.cmd));
    S.busy = S.given = true;
    if (wait) { dkQueueWaitIdle(queue); queue_check(&S); S.busy = false; }
}

// A frame's picture written and not sent yet. While a game captures its 3D, each frame's picture is sent only once the
// next frame's 3D is known, at line 215, 23 lines later: behind that 3D's own small picture for the capture, which is
// read at the next line 192. Sent at once, the large picture would be done first and the capture would wait for it: the
// GPU has one queue, and leaves nothing half done. The whole of the next frame is left for the large one. Its last pass is
// written then too: that one takes an image of the screen, for which it may have to wait up to a refresh.
struct { Slot* slot = nullptr; int pic = 0; Ask ask; } held;
bool capturing;                                     // the coming frame's 3D was asked for early, at the last line 215
void send(Slot& S, int image) {
    submit(S, false);
    queue_check();
    dkQueuePresentImage(queue, swapchain, image);
}
void screens(Slot& S, int pic, const Ask& A);
void send_held() {
    if (Slot* S = held.slot) { held.slot = nullptr; screens(*S, held.pic, held.ask); }
}
// All the GPU has been given, and what was still to be given, is done.
void wait_all() {
    if (dkQueueIsInErrorState(queue)) held.slot = nullptr;   // (display_close after a fault: nothing more can be given)
    send_held();
    dkQueueWaitIdle(queue);
    queue_check();
    gpu_done = gpu_sent;
    for (Slot& S : slots) S.busy = false;
}

// The 3D at the DS's size, read back: ndskit's 6-bit colour and 5-bit alpha words. A capture
// reads the frame's 3D at its line 192, the picture known since the frame before's line 215: begun
// then (read3d_start, in a slot of its own), the GPU has it done while the frame runs, where read
// at once it would wait for all the GPU has before it (the last frame's picture, at 4x).
// A 3D picture that is only its clear plane, which lets all through (alpha 0, no clear image, no fog on it): known
// without the GPU, its pixels each the clear colour (as the renderer turns it into 6 bits) with alpha 0.
bool plain_clear(const Render3dJob& J) {
    return (!J.valid || J.polys.empty()) && !(J.clear_color >> 16 & 31) && !(J.disp3dcnt & 0x4000) &&
           !((J.disp3dcnt & 0x80) && (J.clear_color & 0x8000));
}
uint32_t clear_px(const Render3dJob& J) {
    // (as the clear of the picture makes it, (c * 2 + 1) / 63 in 8 bits, and read3d turns 8 bits back into 6)
    auto u6 = [](uint32_t c5) {
        uint32_t v8 = c5 ? (uint32_t)std::lround((c5 * 2 + 1) / 63.0 * 255.0) : 0;
        return (v8 * 63 + 127) / 255;
    };
    uint32_t c = J.clear_color;
    return u6(c & 31) | u6(c >> 5 & 31) << 6 | u6(c >> 10 & 31) << 12;
}

std::vector<uint32_t> kept;                         // the last answer, for as long as the picture is the same
uint64_t kept_serial = ~0ull, read_serial = ~0ull;  // ... and the picture being read (~0: none)

// A capture's wait, split by what the GPU did in it. Its times and the CPU's are of two clocks: both are looked at once,
// as the capture is sent (sent_gpu, 0: not to be had; sent_cpu).
uint64_t sent_gpu;
u64 sent_cpu;
void capture_waited(Slot& S, u64 from, u64 to) {
    if (!S.list.on) return;
    const GpuList L = S.list;
    const GpuMark* m = marks_of(S);
    // the pictures before it: those of the lists done and looked at, and those not yet (sent before it, so done too;
    // one sent after it begins after its end, and is no part of the wait before it)
    std::vector<Span> before = gpu_windows.spans;
    for (int i = 0; i < kSlots; ++i)
        if (const GpuList& P = slots[i].list; P.on && P.n) {
            const GpuMark* pm = marks_of(slots[i]);
            if (pm[0].at && pm[P.n].at) before.push_back({gpu_ns(pm[0].at), gpu_ns(pm[P.n].at)});
        }
    const Span wait{gpu_ns(sent_gpu) + armTicksToNs(from - sent_cpu), gpu_ns(sent_gpu) + armTicksToNs(to - sent_cpu)};
    bool whole = sent_gpu && L.n >= 2;
    for (int i = 0; i <= L.n; ++i) whole = whole && m[i].at;
    if (GpuWindow* its = gpu_windows.of(L.window)) {
        const CaptureWait w = whole ? split_wait(wait, gpu_ns(m[0].at), gpu_ns(m[L.n - 1].at), gpu_ns(m[L.n].at), before) : CaptureWait{};
        its->wait(wait, whole ? &w : nullptr);
    }
    list_done(S);                                   // (last: it may be the one its window was waiting for)
}

void read3d_start() {
    const uint64_t serial = gx_job().serial;
    if (serial == read_serial || (serial == kept_serial && !kept.empty()) || plain_clear(gx_job())) return;
    Slot& S = slots[kSlots];
    if (S.busy) {
        u64 t = armGetSystemTick();
        const bool done = dkFenceWait(&S.fence, -1) == DkResult_Success;
        read_wait += armGetSystemTick() - t;
        queue_check(done ? &S : nullptr);
        S.busy = false;
    }
    list_done(S);                                   // (one begun and never read)
    list_new(S);
    dkCmdBufClear(S.cmd);
    dkCmdBufAddMemory(S.cmd, b_data.mem, S.ubo + kUboBytes, kCmdBytes);
    list_begin(S, true, 1);
    int id = render_draw(S.cmd, S, gx_job(), t_one);
    dkCmdBufBarrier(S.cmd, DkBarrier_Full, DkInvalidateFlags_Image);
    DkImageView v = view(image_of(t_one, id));
    DkImageRect rect{0, 0, 0, 256, 192, 1};
    DkCopyBuf dst{b_read.gpu(read_off), 0, 0};
    dkCmdBufCopyImageToBuffer(S.cmd, &v, &rect, &dst, 0);
    if (S.list.on) {
        dkCmdBufBarrier(S.cmd, DkBarrier_Full, 0);  // (the copy is not the 3D engine's: its end is seen only so)
        pass_end(S, PASS_COPY);
        sent_gpu = dkDeviceGetCurrentTimestamp(dev);
        sent_cpu = armGetSystemTick();
    }
    submit(S, false, true);
    queue_check();
    dkQueueFlush(queue);                            // sent now: its fence is waited for before anything else is sent
    read_serial = serial;
}

void read3d(uint32_t* out) {
    if (plain_clear(gx_job())) { std::fill(out, out + 256 * 192, clear_px(gx_job())); ++gpu_windows.now.plain; return; }   // (no GPU: read3d_start sent none)
    if (kept_serial == gx_job().serial && !kept.empty()) { std::memcpy(out, kept.data(), kept.size() * 4); ++gpu_windows.now.same; return; }
    read3d_start();
    Slot& S = slots[kSlots];
    if (S.busy) {
        u64 t = armGetSystemTick();
        const bool done = dkFenceWait(&S.fence, -1) == DkResult_Success;
        const u64 end = armGetSystemTick();
        read_wait += end - t;
        queue_check(done ? &S : nullptr);
        S.busy = false;
        capture_waited(S, t, end);
    }
    read_serial = ~0ull;
    u64 t0 = armGetSystemTick();
    const uint8_t* px = (const uint8_t*)b_read.cpu(read_off);
    dkMemBlockFlushCpuCache(b_read.mem, read_off, 256 * 192 * 4);    // (the GPU wrote behind the CPU's cache)
    capture_words(px, out);                         // (rows bottom first, as in OpenGL)
    kept.assign(out, out + 256 * 192);
    kept_serial = gx_job().serial;
    read_conv += armGetSystemTick() - t0;
}

// ---- input ------------------------------------------------------------------------------------
enum class In { Play, Menu };

In read_input() {
    padUpdate(&pad);
    u64 held = padGetButtons(&pad), down = padGetButtonsDown(&pad);
    const u64 both = HidNpadButton_Plus | HidNpadButton_Minus;
#ifdef NDS_REPLAY
    if (g_replay.on) {                               // a recorded run: its buttons only, but + and - together end it
        if ((held & both) == both) g_replay.stopped = true;
        input_replay_frame();
        return In::Play;
    }
#endif
    if ((held & both) == both && (down & both)) return In::Menu;
    if (mask_keys) {
        if (held & ~(u64)(HidNpadButton_StickL | HidNpadButton_StickR) & 0xFFFFFFFFull) held = 0, down = 0;
        else mask_keys = false;
    }
    if ((held & both) == both) held &= ~both;        // the combo is not START and SELECT for the game
    if (down & (HidNpadButton_ZL | HidNpadButton_StickL)) {
        bool stick = down & HidNpadButton_StickL;    // the left stick pressed: always the next layout
        if (stick || g_set.zl_action == 0) g_set.layout = (g_set.layout + 1) % kLayoutCount;
        else if (g_set.zl_action == 1) g_set.swap = !g_set.swap;
        if (stick || g_set.zl_action != 2) {
            nds_note("display: layout %s%s", kLayoutNames[g_set.layout], g_set.swap ? ", swapped" : "");
            settings_save();
        }
    }
    static const struct { u64 sw; uint32_t bit; } map[] = {
        {HidNpadButton_A, 1u << 0}, {HidNpadButton_B, 1u << 1}, {HidNpadButton_Minus, 1u << 2},
        {HidNpadButton_Plus, 1u << 3}, {HidNpadButton_Right | HidNpadButton_StickLRight, 1u << 4},
        {HidNpadButton_Left | HidNpadButton_StickLLeft, 1u << 5}, {HidNpadButton_Up | HidNpadButton_StickLUp, 1u << 6},
        {HidNpadButton_Down | HidNpadButton_StickLDown, 1u << 7}, {HidNpadButton_R, 1u << 8},
        {HidNpadButton_L, 1u << 9}, {HidNpadButton_X, 1u << 10}, {HidNpadButton_Y, 1u << 11}};
    uint32_t keys = 0;
    for (auto& m : map)
        if (held & m.sw) keys |= m.bit;

    // the stylus: a finger on the touch screen over the lower screen, else the right stick's pointer and ZR
    float rc[2][4];
    screen_rects(rc);
    const float* r = rc[1];
    bool pen = false;
    int dx = 0, dy = 0;
    HidTouchScreenState ts = {};
    if (r[2] > 0 && r[3] > 0 && hidGetTouchScreenStates(&ts, 1) && ts.count > 0 && !mask_keys) {
        float fx = ((float)ts.touches[0].x - r[0]) / r[2] * 256, fy = ((float)ts.touches[0].y - r[1]) / r[3] * 192;
        if (fx >= 0 && fx < 256 && fy >= 0 && fy < 192) { pen = true; dx = (int)fx; dy = (int)fy; }
    }
    if (!pen && g_set.stick_pointer) {
        HidAnalogStickState st = padGetStickPos(&pad, 1);
        if (std::abs(st.x) > 3000 || std::abs(st.y) > 3000) {
            cursor_x = std::clamp(cursor_x + st.x / 32767.0f * 4.0f, 0.0f, 255.0f);
            cursor_y = std::clamp(cursor_y - st.y / 32767.0f * 4.0f, 0.0f, 191.0f);
            cursor_seen = armGetSystemTick();
        }
        if (held & HidNpadButton_ZR) { pen = true; dx = (int)cursor_x; dy = (int)cursor_y; cursor_seen = armGetSystemTick(); }
    }
    uint16_t kin = (uint16_t)(~keys & 0x3FF);
    uint16_t ext = (uint16_t)(0x7F & ~((keys >> 10) & 3) & ~(pen ? 0x40 : 0));
    input_host(kin, ext, pen, dx, dy);               // (noted in input.txt: the session can be played again)
    return In::Play;
}

// ---- the settings that act on the GPU and the CPU -------------------------------------------

bool docked() { return appletGetOperationMode() == AppletOperationMode_Console; }

// The clocks, set one by one. (Not by appletSetCpuBoostMode: its FastLoad raises the CPU
// and brings the GPU down to its minimum, which is what a loading screen wants and a game
// drawn at 3x does not.)
struct Clock {
    PcvModuleId id;
    ClkrstSession session{};
    u32 first = 0;                                  // the console's own rate, given back at the end
    bool open = false;
    void start() {
        open = R_SUCCEEDED(clkrstOpenSession(&session, id, 3));
        if (open && R_FAILED(clkrstGetClockRate(&session, &first))) first = 0;
    }
    u32 rate() { u32 hz = 0; if (open) clkrstGetClockRate(&session, &hz); return hz; }
    void set(u32 hz) {
        if (!open || !hz || rate() == hz) return;
        Result rc = clkrstSetClockRate(&session, hz);
        u32 now = rate();
        // Horizon OC and sys-clk set their own again within a second: then theirs is what counts
        nds_once("clock", (uint32_t)id ^ hz / 1000, "clocks: %s asked for %u MHz: %u MHz, result %08X",
                 id == PcvModuleId_CpuBus ? "CPU" : id == PcvModuleId_GPU ? "GPU" : "memory", hz / 1000000, now / 1000000, rc);
    }
    void stop() { if (open) clkrstCloseSession(&session); open = false; }
};
Clock clk_cpu{PcvModuleId_CpuBus}, clk_gpu{PcvModuleId_GPU}, clk_mem{PcvModuleId_EMC};
bool clocks_ok, cpu_raised, gpu_raised, mem_raised;
int clocks_docked = -1;

void clocks_start() {
    appletSetCpuBoostMode(ApmCpuBoostMode_Normal);   // the loading's boost ends here
    clocks_ok = R_SUCCEEDED(clkrstInitialize());
    if (!clocks_ok) { nds_note("clocks: not to be had: the boosts do nothing"); return; }
    clk_cpu.start();
    clk_gpu.start();
    clk_mem.start();
    nds_note("clocks: CPU %u, GPU %u, memory %u MHz as found", clk_cpu.rate() / 1000000, clk_gpu.rate() / 1000000, clk_mem.rate() / 1000000);
}

// Now and then too: the console sets its own again after sleep and at the dock.
void clocks_apply() {
    if (!clocks_ok) return;
    if (clocks_docked != (int)docked()) {
        if (clocks_docked >= 0) { clk_cpu.first = clk_gpu.first = clk_mem.first = 0; cpu_raised = gpu_raised = mem_raised = false; }   // new rates of the console's
        clocks_docked = docked();
    }
    auto one = [](Clock& c, bool on, bool& raised, u32 hz) {
        if (on) {
            if (!raised && !c.first) c.first = c.rate();
            if (!c.first) return;                    // not known what to give back: left alone
            c.set(hz);
        } else if (raised) {
            c.set(c.first);
        }
        raised = on;
    };
    one(clk_cpu, g_set.cpu_boost, cpu_raised, 1785000000);
    one(clk_gpu, g_set.gpu_boost, gpu_raised, clocks_docked ? 768000000 : 460800000);
    one(clk_mem, g_set.gpu_boost, mem_raised, 1600000000);
}

void clocks_stop() {
    if (!clocks_ok) return;
    if (cpu_raised) clk_cpu.set(clk_cpu.first);
    if (gpu_raised) clk_gpu.set(clk_gpu.first);
    if (mem_raised) clk_mem.set(clk_mem.first);
    clk_cpu.stop();
    clk_gpu.stop();
    clk_mem.stop();
    clkrstExit();
    clocks_ok = false;
}

void aside_start();
void apply_settings() {
    static int chosen, cpu = -1, gpu = -1;
    // with the load shown, the time by part too, in log.txt every 10 s (load_tell); it costs up to some 6% of a
    // game's speed, so only then. Turned on, it starts a new window.
    if (g_perf != g_set.show_load) {
        g_perf = g_set.show_load;
        if (g_perf) {
            g_perf_at = perf_now();
            nds_perf_report();
        }
    }
    if (g_set.draw_aside && !aside.on()) aside_start();
    static bool measured;
    static int tested;
    if (gx_is_deferred() != g_set.gx_cores) {
        gx_deferred(g_set.gx_cores);
        if (gx_is_deferred() != g_set.gx_cores) g_set.gx_cores = false;       // (no memory for it)
        nds_note("display: the 3D's geometry %s", gx_is_deferred() ? "on the 2D's cores" : "on the game's core");
    }
    if (measured != g_set.gpu_time) {
        measured = g_set.gpu_time;
        gpu_windows.reset();
        g_decoded.told();
        g_decoded.clock = measured ? +[] { return (uint64_t)armGetSystemTick(); } : nullptr;
    }
    if (tested != g_set.gpu_test) {
        tested = g_set.gpu_test;
        t_view.serial = ~0ull;                        // drawn again, the same 3D or not
        nds_note("display: left out of the 3D's picture, for a measurement: %s", kGpuTests[tested]);
    }
    int want = docked() ? g_set.res_docked : g_set.res_handheld;
    if (want != chosen || !g_set.auto_res) { chosen = want; res_cap = 6; scale_watch.reset(); }
    int res = std::min(want, res_cap);
    if (!t_win || t_win->scale != res) {
        wait_all();                                   // the targets' descriptors change under the frames in flight
        make_target(t_view, res, IMG_WIN_COL);
        kept_drop();
        t_win = &t_view;
        desc_dirty = true;
        nds_note("display: 3D at %dx (%s)", res, docked() ? "docked" : "handheld");
    }
    if (!swapchain || out_h != (docked() ? 1080u : 720u)) {
        wait_all();
        if (swapchain) dkSwapchainDestroy(swapchain);
        bool tv = docked();
        out_w = tv ? 1920 : 1280;
        out_h = tv ? 1080 : 720;
        const DkImage* fbs[kImages] = {&fb[tv][0], &fb[tv][1], &fb[tv][2]};
        DkSwapchainMaker sm;
        dkSwapchainMakerDefaults(&sm, dev, nwindowGetDefault(), fbs, kImages);
        swapchain = dkSwapchainCreate(&sm);
        dkSwapchainSetSwapInterval(swapchain, 1);
        nds_note("display: the picture at %ux%u", out_w, out_h);
    }
    if (cpu != (int)g_set.cpu_boost || gpu != (int)g_set.gpu_boost || clocks_docked != (int)docked()) {
        cpu = g_set.cpu_boost;
        gpu = g_set.gpu_boost;
        clocks_apply();
    }
}

// Each second: the 3D a step down when the frames are late because of the GPU.
void watch_speed() {
    if (!g_set.auto_res) return;
    const double window = (double)armTicksToNs(gpu_wait) / 1e6, capture = (double)armTicksToNs(read_wait) / 1e6;
    const int to = scale_watch.look(fps_shown, window, capture, t_win->scale);
    if (to == t_win->scale) return;
    res_cap = to;
    nds_note("display: %d frames a second at %dx: the GPU is late%s, a step down", fps_shown, t_win->scale,
             window > 100 ? "" : " for the captures");
}

// ---- the overlay: the menu's picture and the FPS ---------------------------------------------
void fps_draw() {
    canvas.clear(0, 0, 820, 72);
    if (fps_shown < 0) return;
    int y = 8;
    auto line = [&](const std::string& t) {
        canvas.fill(8, y, text_width(t, 1) + 20, 28, 0xA0000000);
        text(canvas, 18, y + 6, t, 1, 0xFFFFFFFF);
        y += 28;
    };
    if (g_set.show_fps)
        line(std::to_string(fps_shown) + " FPS" + (new_shown >= 0 && new_shown < fps_shown - 1 ? " (" + std::to_string(new_shown) + " new)" : ""));
    if (g_set.show_load) line(load_text);
}

// The last second in words: how much of a frame's 16.7 ms each part took, and the clocks.
// CPU: the core the game runs on, its waits for the screen and the GPU left out; 2D: of that, waiting for the 2D engines'
// cores; GPU waited for: more than nothing means the GPU is what is slow.
void load_tell() {
    int n = fps_frames;                               // (the times a frame: over the frames the sample had)
    auto ms = [&](u64 ticks) { return (double)armTicksToNs(ticks) / 1e6 / n; };
    double game = ms(emu_time), draw = ms(draw_time > gpu_wait + shown_wait ? draw_time - gpu_wait - shown_wait : 0);
    double two = (double)g_2d_wait_ns / 1e6 / n, wait = ms(gpu_wait);
    char t[128];
    std::snprintf(t, sizeof t, "CPU %d%%  GPU +%.1fms  %u/%u/%u MHz", (int)((std::max(0.0, game - ms(settle_wait + read_wait)) + (aside.on() ? 0 : draw)) / 16.715 * 100 + 0.5), wait,
                  clk_cpu.rate() / 1000000, clk_gpu.rate() / 1000000, clk_mem.rate() / 1000000);
    load_text = t;
    static int second, slow;
    static TenSeconds ten;
    slow += fps_exact < 58;
    scene_window.look({clk_cpu.rate() / 1000000, clk_gpu.rate() / 1000000, clk_mem.rate() / 1000000, t_win->scale, docked(), g_set.gpu_test});
    ten.add(n, fps_exact, game, wait);
    if (++second % 10 == 0) {
        char fresh[32] = "", other[64] = "";
        if (aside.on()) std::snprintf(other, sizeof other, " on another core (waited for %.1f)", ms(aside_wait));
        char whole[96];
        ten.tell(whole, sizeof whole);
        if (new_shown >= 0) std::snprintf(fresh, sizeof fresh, "%d new pictures, ", new_shown);
        nds_note("speed: %.1f FPS, %sthe longest frame %.1f ms (%d of the last 10 s below 58); a frame: game %.1f ms "
                 "(2D waited for %.1f; captures: the last picture waited for %.1f, the GPU waited for %.1f, its 3D converted %.1f, composed %.1f), drawing %.1f%s, "
                 "GPU waited for %.1f; 3D %dx; CPU/GPU/memory %u/%u/%u MHz; %s, the 3D's scale %s%s",
                 fps_exact, fresh, (double)armTicksToNs(worst_shown) / 1e6, slow, game, two, ms(settle_wait), ms(read_wait), ms(read_conv),
                 (double)g_capture_ns / 1e6 / n, draw, other, wait, t_win->scale,
                 clk_cpu.rate() / 1000000, clk_gpu.rate() / 1000000, clk_mem.rate() / 1000000,
                 docked() ? "docked" : "handheld", g_set.auto_res ? "lowered when slow" : "fixed", whole);
        std::string perf = nds_perf_report();
        if (!perf.empty()) nds_note("%s", perf.c_str());
        const size_t shown = scene_window.ns.v.size();
        char window[384];
        if (scene_window.tell(window, sizeof window)) nds_note("%s", window);
        if (g_set.gpu_time) {
            gpu_windows.close(shown);                 // (told when its last lists are done: list_done)
            g_decoded.settle();
            if (const std::string t = g_decoded.tell((double)armTicksToNs(1000000) / 1e12); !t.empty()) nds_note("%s", t.c_str());
        } else gpu_windows.now = {};                  // (its counts of captures alone)
        g_decoded.told();
        slow = 0;
    }
    emu_time = draw_time = shown_wait = read_wait = read_conv = settle_wait = 0;
    g_2d_wait_ns = g_capture_ns = 0;
}

// Records the copy of what changed on the canvas into the GPU's image.
void ovl_upload(DkCmdBuf cmd, Slot& S) {
    if (canvas.x0 >= canvas.x1 || canvas.y0 >= canvas.y1) return;
    int w = canvas.x1 - canvas.x0, h = canvas.y1 - canvas.y0;
    uint8_t* dst = (uint8_t*)b_data.cpu(S.ovl);
    for (int y = 0; y < h; ++y)
        std::memcpy(dst + (size_t)y * w * 4, canvas.px + (size_t)(canvas.y0 + y) * Canvas::W + canvas.x0, (size_t)w * 4);
    DkImageView v = view(ovl_img);
    DkImageRect rect{(uint32_t)canvas.x0, (uint32_t)canvas.y0, 0, (uint32_t)w, (uint32_t)h, 1};
    DkCopyBuf src{b_data.gpu(S.ovl), 0, 0};
    dkCmdBufCopyBufferToImage(cmd, &src, &v, &rect, 0);
    canvas.x0 = Canvas::W; canvas.y0 = Canvas::H; canvas.x1 = canvas.y1 = 0;
}

Ask ask_frame() {
    Ask A;
    A.keep = menu_on ? -1 : gpu2d_keep();
    A.own = gpu2d_keep_words();
    A.atop = gpu2d_top_is_a();
    A.capturing = capturing;
    return A;
}

// One picture on the screen: the 3D, the 2D, the overlay when there is one. On the game's thread or on the other (aside).
void draw_frame(Ask& A) {
    Slot& S = begin();
    g_decoded.frame();
    dkCmdBufClear(S.cmd);
    dkCmdBufAddMemory(S.cmd, b_data.mem, S.ubo + kUboBytes, kCmdBytes);
    list_begin(S, false, t_win->scale);
    const bool described = desc_dirty;              // (the GPU is told in this list: nothing goes before it)
    if (desc_dirty) {
        dkCmdBufBarrier(S.cmd, DkBarrier_None, DkInvalidateFlags_Descriptors);
        desc_dirty = false;
    }

    // 1. the 3D
    int pic = render_draw(S.cmd, S, gx_job(), *t_win);
    if (aside.mine()) aside.reached(Aside::JOB);

    // 2. the 2D words, upper screen first; the overlay's changes
    const bool atop = A.atop;
    for (int s = 0; s < 2; ++s) {
        int e = (s == 0) == atop ? 0 : 1;
        std::memcpy((uint8_t*)b_data.cpu(S.words) + (size_t)s * 192 * 256 * 8, &g_2d.px[e][0][0][0], 192 * 256 * 8);
    }
    if (A.look) {                                     // (the two screens' pixels, as words of 32 bits: their own type)
        const uint64_t h = words_hash(&g_2d.px[0][0][0][0], sizeof g_2d.px / 4) ^ atop;
        if (h != new_2d_hash || A.serial != new_3d_serial) ++new_count;
        new_2d_hash = h;
        new_3d_serial = A.serial;
    }
    if (aside.mine()) aside.reached(Aside::PIXELS);
    dkCmdBufBarrier(S.cmd, DkBarrier_Fragments, 0);
    DkImageView wv = view(words_img);
    DkImageRect wr{0, 0, 0, 256, 384, 1};
    DkCopyBuf src{b_data.gpu(S.words), 0, 0};
    dkCmdBufCopyBufferToImage(S.cmd, &src, &wv, &wr, 0);
    ovl_upload(S.cmd, S);
    dkCmdBufBarrier(S.cmd, DkBarrier_Fragments, DkInvalidateFlags_Image);
    pass_end(S, PASS_2D);
    if (A.own) std::memcpy(b_data.cpu(S.keep), A.own, kKeepBytes);     // (the next capture writes them anew)
    A.kept = A.keep >= 0 && !menu_on && t_win->scale > 1;     // (gpu2d_kept: settle. Known before it is: the lines that show it are drawn behind it)
    cur = (cur + 1) % kSlots;
    if (A.capturing && !menu_on && !described) held = {&S, pic, A};
    else screens(S, pic, A);
}

// 3. both screens into the swapchain's image, the overlay over them; what the frame captured is kept; and all of it goes to the GPU.
void screens(Slot& S, int pic, const Ask& A) {
    const bool atop = A.atop;
    u64 t = armGetSystemTick();
    queue_check();
    // The screen may still show the image, up to its next refresh, and the GPU has to wait for that. Only what is drawn into
    // the image waits, in this list: dkQueueAcquireImage would hold back all that is sent from here on, this frame's 3D and
    // the small 3D of the next one's capture, which the game's thread waits for.
    int slot;
    dkSwapchainAcquireImage(swapchain, &slot, &S.shown);
    dkCmdBufWaitFence(S.cmd, &S.shown);
    pass_end(S, PASS_WAIT);
#ifdef NDS_REPLAY
    last_image = slot;
#endif
    shown_wait += armGetSystemTick() - t;
    DkImageView fv = view(fb[out_h == 1080][slot]);
    const DkImageView* ft[] = {&fv};
    dkCmdBufBindRenderTargets(S.cmd, ft, 1, nullptr);
    viewport(S.cmd, out_w, out_h);
    const DkShader* sh[] = {&s_full.sh, &s_comp.sh};
    dkCmdBufBindShaders(S.cmd, DkStageFlag_GraphicsMask, sh, 2);
    struct { float rect[2][4]; float height; int32_t atop, kept; float pad; float cursor[4]; } u{};
    screen_rects(u.rect);
    for (auto& rc : u.rect) for (float& v : rc) v *= (float)out_h / kH;
    u.height = (float)out_h;
    u.atop = atop ? 1 : 0;
    u.kept = kept3d.have;
    bool show_cursor = !menu_on && g_set.stick_pointer && cursor_seen && armTicksToNs(armGetSystemTick() - cursor_seen) < 2000000000ull;
    u.cursor[0] = cursor_x + 0.5f; u.cursor[1] = cursor_y + 0.5f; u.cursor[2] = show_cursor ? 1.0f : 0.0f;
    ubo(S.cmd, S, 0x1000, &u, sizeof u, DkStage_Fragment);
    // (a slot with nothing in it is not read: any image stands there)
    auto kept = [&](int i) { return tex(kept3d.have >> i & 1 ? kept3d.id[i] : pic); };
    DkResHandle hs[] = {tex(IMG_WORDS), tex(pic), tex(kept3d.have ? IMG_KEPT_WORDS : IMG_WORDS), kept(0), kept(1), kept(2)};
    static_assert(kKeeps == 3, "the shader's slots");
    dkCmdBufBindTextures(S.cmd, DkStage_Fragment, 0, hs, 6);
    dkCmdBufBindVtxAttribState(S.cmd, nullptr, 0);
    dkCmdBufBindVtxBufferState(S.cmd, nullptr, 0);
    dkCmdBufDraw(S.cmd, DkPrimitive_Triangles, 3, 1, 0, 0);

    // 4. the overlay, blended over
    if (menu_on || g_set.show_fps || g_set.show_load) {
        const DkShader* so[] = {&s_full.sh, &s_ovl.sh};
        dkCmdBufBindShaders(S.cmd, DkStageFlag_GraphicsMask, so, 2);
        float oh[4] = {(float)out_w, (float)out_h, 0, 0};
        ubo(S.cmd, S, 0x1400, oh, sizeof oh, DkStage_Fragment);
        DkResHandle ho[] = {tex(IMG_OVL, 1)};
        dkCmdBufBindTextures(S.cmd, DkStage_Fragment, 0, ho, 1);
        DkBlendState bs;
        dkBlendStateDefaults(&bs);
        dkBlendStateSetOps(&bs, DkBlendOp_Add, DkBlendOp_Add);
        dkBlendStateSetFactors(&bs, DkBlendFactor_SrcAlpha, DkBlendFactor_InvSrcAlpha, DkBlendFactor_Zero, DkBlendFactor_One);
        dkCmdBufBindBlendStates(S.cmd, 0, &bs, 1);
        DkColorState cs;
        dkColorStateDefaults(&cs);
        dkColorStateSetBlendEnable(&cs, 0, true);
        dkCmdBufBindColorState(S.cmd, &cs);
        dkCmdBufDraw(S.cmd, DkPrimitive_Triangles, 3, 1, 0, 0);
        dkColorStateDefaults(&cs);
        dkCmdBufBindColorState(S.cmd, &cs);
    }
    pass_end(S, PASS_SCREEN);
    keep_captured(S, pic, A);
    send(S, slot);
}
void draw_frame() {
    Ask A = ask_frame();
    draw_frame(A);
    if (A.kept) gpu2d_kept(A.keep);
}

// The game's thread waits for the picture being made, up to a stage of it.
void wait_aside(Aside::Stage s) {
    if (!aside.is(s)) {
        const u64 t = armGetSystemTick();
        aside.wait(s);
        aside_wait += armGetSystemTick() - t;
    }
    nds_worker_check();                             // (it broke down: its picture will not come)
}
// All of it is made: the display is the game's thread's again. (At the end of a frame: until the screen takes the last one.)
void settle() {
    aside.wait(Aside::DONE);
    nds_worker_check();
    if (asked.kept) gpu2d_kept(asked.keep);
    asked.kept = false;
    asked.keep = -1;                                  // (told: the lines need not wait for the rest of the picture)
    for (const std::string& s : std::exchange(told, {})) nds_note("%s", s.c_str());
    if (dev && aside.on()) queue_check();             // (what it found there is told here)
}
void aside_start() {
    const bool on = aside.start([] {
        const u64 t = armGetSystemTick();
        nds_guarded([] {                            // (told by the game's thread, which ends the run: settle, wait_aside)
            try {
                if (std::exchange(rest, false)) send_held();
                else draw_frame(asked);
            } catch (const GpuDead&) {}
        });
        draw_time += armGetSystemTick() - t;
    }, [] {
        // (the third core, before the 2D's thread there: that has no line to draw as this begins, after the last of a frame)
        svcSetThreadCoreMask(CUR_THREAD_HANDLE, 2, 1u << 2);
        svcSetThreadPriority(CUR_THREAD_HANDLE, 0x2D);
    });
    aside.between = nds_worker_check;
    if (!on) { g_set.draw_aside = false; nds_note("display: no thread for the pictures: made on the game's"); return; }
    g_job_hook = [] { wait_aside(Aside::JOB); };
    // (a captured picture is shown from the next line 0 on: whether it is kept has to be known)
    g_lines_hook = [] { if (asked.keep >= 0) { wait_aside(Aside::DONE); settle(); } else wait_aside(Aside::PIXELS); };
}

std::string mhz(const char* name, Clock& c) {
    u32 r = c.rate();
    return r ? std::string("   ") + name + " " + std::to_string(r / 1000000) + " MHz" : "";
}

// The menu, until it is left: the game stays paused under it; or (in_game false) the start
// screen. False: close the game.
bool run_menu(bool in_game) {
    menu_on = true;
    menu_begin(in_game);
    u64 repeat = 0, told = 0;                        // when a held direction counts again; when the head was made
    const u64 dirs = HidNpadButton_AnyUp | HidNpadButton_AnyDown | HidNpadButton_AnyLeft | HidNpadButton_AnyRight;
    bool was_touching = false;
    int tx = 0, ty = 0;
    bool keep = true;
    while (appletMainLoop()) {
        padUpdate(&pad);
        MenuInput in{padGetButtonsDown(&pad), false, 0, 0};
        u64 now = armTicksToNs(armGetSystemTick()) / 1000000;
        if (in.down & dirs) repeat = now + 400;
        else if (!(padGetButtons(&pad) & dirs)) repeat = 0;
        else if (repeat && now >= repeat) { in.down |= padGetButtons(&pad) & dirs; repeat = now + 90; }
        if (in_game && (!told || now >= told + 500)) {
            told = now;
            int k = t_win->scale;
            menu_status(fps_shown < 0 ? "" : std::to_string(fps_shown) + " FPS",
                        "3D " + std::to_string(k) + "x (" + std::to_string(256 * k) + "x" + std::to_string(192 * k) + ")" +
                        mhz("CPU", clk_cpu) + mhz("GPU", clk_gpu));
        }
        HidTouchScreenState ts = {};
        bool touching = hidGetTouchScreenStates(&ts, 1) && ts.count > 0;
        if (touching) { tx = (int)ts.touches[0].x; ty = (int)ts.touches[0].y; }
        if (was_touching && !touching) { in.tap = true; in.tx = tx; in.ty = ty; }
        was_touching = touching;
        MenuResult r = menu_step(in);
        if (r == MenuResult::CloseGame) { keep = false; break; }
        if (r == MenuResult::Leave) break;
        apply_settings();
        if (menu_dirty()) menu_draw(canvas);
        draw_frame();
    }
    if (!appletMainLoop()) keep = false;
    if (!in_game && keep) {                          // the game loads under this picture
        menu_loading(canvas);
        draw_frame();
        wait_all();
    }
    menu_on = false;
    canvas.clear(0, 0, Canvas::W, Canvas::H);
    fps_draw();
    gpu_wait = shown_wait = emu_time = draw_time = read_wait = read_conv = settle_wait = 0;
    g_2d_wait_ns = g_capture_ns = 0;
    mask_keys = true;
    // (the menu's time is no frame's: the counts start again)
    fps_count = new_count = 0;
    frame_clock.pause();
    if (in_game) scene_window.paused();
    worst_gap = 0;
    fps_since = armGetSystemTick();
    return keep;
}

// What deko3d keeps of its own (its objects, its queue's memory). Where there is none it ends the program; so some is held back
// for it, enough to go on with till the next block or picture finds that there is none, and that is told as it should be.
void* deko_spare = std::malloc(2u << 20);
DkResult deko_alloc(void*, size_t alignment, size_t size, void** out) {
    alignment = std::max(alignment, sizeof(void*));
    size = (size + alignment - 1) & ~(alignment - 1);
    *out = std::aligned_alloc(alignment, size);
    if (!*out && deko_spare) {
        std::free(std::exchange(deko_spare, nullptr));
        *out = std::aligned_alloc(alignment, size);
    }
    return *out ? DkResult_Success : DkResult_OutOfMemory;
}

}  // namespace

// deko3d's questions to the console about a fault pass through here (tools/build.py, --wrap): it drops the answers.
extern "C" {
Result __real_nvGpuChannelGetErrorNotification(NvGpuChannel* c, NvNotification* n);
Result __real_nvGpuChannelGetErrorInfo(NvGpuChannel* c, NvError* e);
Result __wrap_nvGpuChannelGetErrorNotification(NvGpuChannel* c, NvNotification* n) {
    const Result r = __real_nvGpuChannelGetErrorNotification(c, n);
    if (R_SUCCEEDED(r) && n->status) { gpu_fault.told = true; gpu_fault.notice = n->info32; }
    return r;
}
Result __wrap_nvGpuChannelGetErrorInfo(NvGpuChannel* c, NvError* e) {
    const Result r = __real_nvGpuChannelGetErrorInfo(c, e);
    if (R_SUCCEEDED(r)) {
        gpu_fault.known = true;
        gpu_fault.type = e->type;
        std::copy(e->info, e->info + 5, gpu_fault.info);
    }
    return r;
}
// deko3d finds something wrong that it cannot go on with, and ends the program with nothing told but a number on the
// screen: told as any other fault. On another thread than the game's there is no way back through its own calls.
void NX_NORETURN __real_diagAbortWithResult(Result r);
void NX_NORETURN __wrap_diagAbortWithResult(Result r) {
    static std::atomic<int> times;
    if (R_MODULE(r) != 359 || times++ > 1) __real_diagAbortWithResult(r);      // (not deko3d's; or again as the display closes)
    const bool full = R_DESCRIPTION(r) == DkResult_OutOfMemory;
    char t[128];
    std::snprintf(t, sizeof t, "display: deko3d cannot go on: result %u%s", (unsigned)R_DESCRIPTION(r), full ? ", no memory" : "");
    if (!nds_at_home()) nds_worker_dead(full ? "OUT_OF_MEMORY" : "GPU_FAULT", t);
    if (full) nds_out_of_memory(); else nds_exit_kind("GPU_FAULT");
    nds_fatal("%s", t);
}
}

bool display_open(bool vis) {
    (void)vis;                                       // the console always has a screen
    DkDeviceMaker dm;
    dkDeviceMakerDefaults(&dm);
    dm.flags = DkDeviceFlags_DepthMinusOneToOne | DkDeviceFlags_OriginLowerLeft;   // OpenGL's conventions
    dm.cbAlloc = deko_alloc;
    dm.cbFree = [](void*, void* p) { std::free(p); };
    dev = dkDeviceCreate(&dm);
    DkQueueMaker qm;
    dkQueueMakerDefaults(&qm, dev);
    qm.flags = DkQueueFlags_Graphics;
    queue = dkQueueCreate(&qm);

    b_code.create(dev, 256 * 1024, DkMemBlockFlags_CpuUncached | DkMemBlockFlags_GpuCached | DkMemBlockFlags_Code);
    b_img.create(dev, 72u << 20, DkMemBlockFlags_GpuCached | DkMemBlockFlags_Image);
    b_data.create(dev, (kSlots + 1) * (kVtxBytes + kTexBytes + kPalBytes + kWordBytes + kKeepBytes + kUboBytes + kCmdBytes + kW * kH * 4) + 0x20000,
                  DkMemBlockFlags_CpuUncached | DkMemBlockFlags_GpuCached);
    b_tex.create(dev, kDecodedBytes, DkMemBlockFlags_CpuUncached | DkMemBlockFlags_GpuCached);
    g_decoded.open((uint32_t*)b_tex.cpu(0), kDecodedBytes / 4);
    b_read.create(dev, 256 * 192 * 4, DkMemBlockFlags_CpuCached | DkMemBlockFlags_GpuCached);
    read_off = b_read.take(256 * 192 * 4, 0x100);
    b_time.create(dev, 4096, DkMemBlockFlags_CpuUncached | DkMemBlockFlags_GpuUncached);

    if (!load_shader(s_full, "romfs:/shaders/full_vsh.dksh") || !load_shader(s_render_v, "romfs:/shaders/render_vsh.dksh") ||
        !load_shader(s_render_f, "romfs:/shaders/render_fsh.dksh") || !load_shader(s_render_w, "romfs:/shaders/render_w_fsh.dksh") ||
        !load_shader(s_render_s, "romfs:/shaders/render_s_fsh.dksh") ||
        std::any_of(std::begin(s_kinds), std::end(s_kinds), [](KindShader& k) { return !load_shader(k.s, k.path); }) ||
        !load_shader(s_clear, "romfs:/shaders/clear_fsh.dksh") || !load_shader(s_fog, "romfs:/shaders/fog_only_fsh.dksh") ||
        !load_shader(s_edge, "romfs:/shaders/edge_fsh.dksh") || !load_shader(s_edge_fog, "romfs:/shaders/edge_fog_fsh.dksh") ||
        !load_shader(s_comp, "romfs:/shaders/comp_fsh.dksh") || !load_shader(s_ovl, "romfs:/shaders/ovl_fsh.dksh")) {
        nds_note("display: the shaders do not load");
        return false;
    }

    desc_img_off = b_data.take(IMG_COUNT * sizeof(DkImageDescriptor), DK_IMAGE_DESCRIPTOR_ALIGNMENT);
    desc_smp_off = b_data.take(2 * sizeof(DkSamplerDescriptor), DK_SAMPLER_DESCRIPTOR_ALIGNMENT);
    DkSampler smp;
    dkSamplerDefaults(&smp);
    smp.minFilter = smp.magFilter = DkFilter_Nearest;
    smp.wrapMode[0] = smp.wrapMode[1] = smp.wrapMode[2] = DkWrapMode_ClampToEdge;
    auto* smps = (DkSamplerDescriptor*)b_data.cpu(desc_smp_off);
    dkSamplerDescriptorInitialize(&smps[0], &smp);
    smp.minFilter = smp.magFilter = DkFilter_Linear;
    dkSamplerDescriptorInitialize(&smps[1], &smp);

    image(words_img, DkImageFormat_RG32_Uint, 256, 384, 0);
    describe(IMG_WORDS, words_img);
    clocks_start();
    make_target(t_one, 1, IMG_ONE_COL);
    image(ovl_img, DkImageFormat_RGBA8_Unorm, kW, kH, 0);
    describe(IMG_OVL, ovl_img);
    canvas.px = new uint32_t[(size_t)kW * kH]();
    canvas.touch(0, 0, kW, kH);                     // all clear on the GPU too
    gpu2d_keeps(true);
    if (!font_open()) nds_note("display: the console's font does not load: the menu has no text");

    uint32_t fbflags = DkImageFlags_UsageRender | DkImageFlags_UsagePresent | DkImageFlags_HwCompression;
    for (int tv = 0; tv < 2; ++tv)
        for (DkImage& f : fb[tv]) image(f, DkImageFormat_RGBA8_Unorm, tv ? 1920 : 1280, tv ? 1080 : 720, fbflags);
    apply_settings();                               // the 3D's target at the chosen scale, the swapchain, the clocks
    desc_dirty = false;                             // described before the first bind below

    for (Slot& S : slots) {
        S.vtx = b_data.take(kVtxBytes, 0x100);
        S.tex = b_data.take(kTexBytes, 0x100);
        S.pal = b_data.take(kPalBytes, 0x100);
        S.words = b_data.take(kWordBytes, 0x100);
        S.keep = b_data.take(kKeepBytes, 0x100);
        S.ovl = b_data.take(kW * kH * 4, 0x100);
        S.marks = b_time.take(GpuList::kMarks * sizeof(GpuMark), 0x40);
        S.ubo = b_data.take(kUboBytes + kCmdBytes, DK_UNIFORM_BUF_ALIGNMENT);   // the command memory follows the uniforms
        DkCmdBufMaker cm;
        dkCmdBufMakerDefaults(&cm, dev);
        S.cmd = dkCmdBufCreate(&cm);
    }

    // the descriptor sets, bound once
    Slot& S = slots[0];
    dkCmdBufAddMemory(S.cmd, b_data.mem, S.ubo + kUboBytes, kCmdBytes);
    dkCmdBufBindImageDescriptorSet(S.cmd, b_data.gpu(desc_img_off), IMG_COUNT);
    dkCmdBufBindSamplerDescriptorSet(S.cmd, b_data.gpu(desc_smp_off), 2);
    dkCmdBufBarrier(S.cmd, DkBarrier_None, DkInvalidateFlags_Descriptors);
    dkQueueSubmitCommands(queue, dkCmdBufFinishList(S.cmd));
    dkQueueWaitIdle(queue);
    queue_check();
    dkCmdBufClear(S.cmd);

    padConfigureInput(1, HidNpadStyleSet_NpadStandard);
    padInitializeDefault(&pad);
    hidInitializeTouchScreen();
    nds_note("display: deko3d, %ux%u, layout %s, 3D at %dx; + and - open the menu", out_w, out_h, kLayoutNames[g_set.layout], t_win->scale);
    return true;
}

void display_session_report() { aside.wait(Aside::DONE, 2000); session_report(); }

// The start screen. False: back to the Homebrew Menu.
bool display_start_screen() { return run_menu(false); }

void display_game_time(uint64_t ticks) { emu_time += ticks; }

#ifdef NDS_REPLAY
// The screen as it was last given to the console, into the log: its CRC-32, and it at half the size, 5, 6 and 5 bits a colour,
// in base64 (tools/shots.py makes pictures of them).
void log_shot() {
    static Block b;
    const uint32_t size = out_w * out_h * 4;
    if (!b.mem) b.create(dev, 1920 * 1080 * 4, DkMemBlockFlags_CpuCached | DkMemBlockFlags_GpuCached);
    wait_all();
    Slot& S = slots[cur];
    dkCmdBufClear(S.cmd);
    dkCmdBufAddMemory(S.cmd, b_data.mem, S.ubo + kUboBytes, kCmdBytes);
    dkCmdBufBarrier(S.cmd, DkBarrier_Full, DkInvalidateFlags_Image);
    DkImageView v = view(fb[out_h == 1080][last_image]);
    const DkImageRect all{0, 0, 0, out_w, out_h, 1};
    const DkCopyBuf to{b.gpu(0), 0, 0};
    dkCmdBufCopyImageToBuffer(S.cmd, &v, &all, &to, 0);
    submit(S, true, true);
    const uint8_t* p = (const uint8_t*)b.cpu(0);
    armDCacheFlush((void*)p, size);
    nds_note("shot: VBlank %llu, %ux%u, CRC %08X", (unsigned long long)nds_vblanks(), out_w, out_h, nds_crc32(p, size));
    static const char k64[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    std::string line;
    uint32_t bits = 0;
    int n = 0;
    auto byte = [&](uint32_t c) { bits = bits << 8 | c; for (n += 8; n >= 6; n -= 6) line += k64[bits >> (n - 6) & 63]; };
    for (uint32_t y = 0; y < out_h; y += 2) {
        line = "shot ";
        n = 0;
        // (the image's first row is the lowest)
        for (const uint8_t *q = p + (size_t)(out_h - 1 - y) * out_w * 4, *e = q + out_w * 4; q < e; q += 8) {
            const uint32_t c = (q[0] >> 3) << 11 | (q[1] >> 2) << 5 | q[2] >> 3;
            byte(c >> 8); byte(c & 255);
        }
        if (n) line += k64[bits << (6 - n) & 63];
        nds_line(line);
    }
}
#endif

bool display_frame() {
    settle();
#ifdef NDS_REPLAY
    // (the screen as it is before this frame is made: the last one's)
    if (g_set.shots && nds_vblanks() / g_set.shots != shot_at) { shot_at = nds_vblanks() / g_set.shots; log_shot(); }
#endif
    if (!appletMainLoop()) return false;
    if (g_cfg.input.empty() && read_input() == In::Menu && !run_menu(true)) return false;
    apply_settings();

    ++fps_count;                                      // the game's frames in the last second
    u64 now = armGetSystemTick();
    u64 gap = 0;
    if (frame_clock.frame(now, gap)) {
        worst_gap = std::max(worst_gap, gap);
        frame_times.add(armTicksToNs(gap));
        scene_window.frame(armTicksToNs(gap));
    }
    Ask A = ask_frame();
    if (g_set.show_fps || g_set.show_load) {          // (a look at the whole picture: only while it is shown)
        // the two screens' pixels, which engine is on top, and the 3D when engine A shows it (draw_frame)
        A.look = true;
        A.serial = (io_reg16(9, 0x04000000u) & 0x108) == 0x108 ? gx_job().serial : 0;   // DISPCNT: BG0 on, and the 3D
    }
    if (!fps_since) fps_since = now;
    if (armTicksToNs(now - fps_since) >= 1000000000ull) {
        fps_exact = fps_count * 1e9 / (double)armTicksToNs(now - fps_since);    // (the frames over the time they took)
        fps_frames = std::max(fps_count, 1);
        fps_shown = (int)std::lround(fps_exact);
        fps_count = 0;
        new_shown = (g_set.show_fps || g_set.show_load) ? new_count : -1;
        new_count = 0;
        worst_shown = worst_gap;
        worst_gap = 0;
        fps_since = now;
        watch_speed();
        load_tell();
        gpu_wait = aside_wait = 0;
        clocks_apply();
        if (g_set.show_fps || g_set.show_load) fps_draw();
    }
    if (aside.on()) {
        asked = A;
        aside.give();
        return true;
    }
    u64 t = armGetSystemTick();
    draw_frame(A);
    if (A.kept) gpu2d_kept(A.keep);
    draw_time += armGetSystemTick() - t;
    return true;
}

// The game's own wait for the last picture, in the middle of its frame.
static void settle_timed() {
    const u64 t = armGetSystemTick();
    aside.wait(Aside::DONE);
    settle_wait += armGetSystemTick() - t;          // (what settle does then, the log's lines too, is work)
    settle();
}

void display_read3d_soon(bool soon) {
    if (!dev || !(capturing || soon)) return;        // (nothing is held back, nor asked for: the last picture may still be made)
    settle_timed();
    capturing = soon;
    if (soon) read3d_start();
    // the last frame's picture, behind it (draw_frame); the game does not wait for the screen's image
    if (held.slot && aside.on()) { rest = true; aside.give(Aside::PIXELS); }
    else send_held();
}

bool display_read3d(uint32_t* out) {
    if (!dev) return false;
    settle_timed();
    // nothing drawn and a clear plane that lets all through (alpha 0, no clear image): a picture of nothing, with
    // no wait for the GPU (it would wait for all the GPU has before it)
    read3d(out);                        // (a picture of the clear plane alone: known with no wait, plain_clear)
    return true;
}

void display_shot(const std::string& path) {
    std::vector<uint32_t> p3(256 * 192);
    settle();
    read3d(p3.data());
    std::vector<uint8_t> rgb(256 * 384 * 3);
    bool a_top = gpu2d_top_is_a();
    for (int s = 0; s < 2; ++s) {
        int e = (s == 0) == a_top ? 0 : 1;
        for (int y = 0; y < 192; ++y)
            for (int x = 0; x < 256; ++x) {
                uint32_t c = gpu2d_compose(g_2d.px[e][y][x], e == 0 ? p3[y * 256 + x] : 0);
                uint8_t* p = &rgb[((size_t)(s * 192 + y) * 256 + x) * 3];
                p[0] = (uint8_t)(c >> 16); p[1] = (uint8_t)(c >> 8); p[2] = (uint8_t)c;
            }
    }
    write_png(path, 256, 384, rgb.data());
}

// On a thread about to be gone in the middle of its work (nds_worker_dead).
void display_thread_gone() { if (aside.mine()) aside.gone(); }

// Everything the GPU holds, given back before the game leaves: a homebrew that
// leaves with its swapchain and device still open takes the console down.
void display_close() {
    // The game's thread alone closes it: for another, which ends the run in its place, it may be in the middle of a call to the GPU,
    // or of this. Then all is left as it is, and so is the process (g_left_behind). So it is where a thread of ours stayed in such a
    // call. A fault in here (the GPU's, seen at the last wait) comes to this again out of itself: once more from the top then, with
    // what is given back already left out.
    static std::atomic<int> closing{0};              // 1: in here, 2: it is done
    static int times;
    static std::thread watch;
    if (!nds_at_home() || times == 2) { g_left_behind = true; return; }
    if (closing == 2) return;
    closing = 1;
    // A thread that broke down in a call of deko3d's keeps what it held, and what follows may wait for that. For no longer than
    // this: the save is written before (nds_closing, end_program).
    if (!times++) try {
        watch = std::thread([] {
            for (int ms = 0; ms < 20000; ms += 5) {
                if (closing != 1) return;
                std::this_thread::sleep_for(std::chrono::milliseconds(5));
            }
            nds_note("display: the GPU could not be given back: the program is closed");
            std::this_thread::sleep_for(std::chrono::milliseconds(300));     // (the line on its way to the card)
            svcExitProcess();
        });
    } catch (const std::system_error&) {
    }                                                // (nobody to watch over it: see below)
    struct Watched { ~Watched() { closing = 2; if (watch.joinable()) watch.join(); } } watched;
    gpu2d_threads(0);                                // no thread may outlive the program
    g_job_hook = g_lines_hook = nullptr;
    const bool ended = aside.stop(5000);
    if (ended) for (const std::string& s : std::exchange(told, {})) nds_note("%s", s.c_str());
    // One that stands in a call to the GPU would come back to memory given away. One that broke down is gone, and the GPU is given
    // back as ever.
    if ((!ended && !aside.is_gone()) || (g_worker_faulty && !watch.joinable())) { g_left_behind = true; clocks_stop(); return; }
    if (!ended) held.slot = nullptr;
    if (!dev) return;
    if (queue) wait_all();                           // (none yet: a crash while the display was being opened)
    if (b_time.mem) for (Slot& S : slots) list_done(S);     // (the ten seconds that ended last may still wait for theirs)
    if (swapchain) dkSwapchainDestroy(swapchain);
    swapchain = nullptr;
    for (Slot& S : slots) if (S.cmd) dkCmdBufDestroy(S.cmd);
    if (queue) dkQueueDestroy(queue);
    queue = nullptr;
    for (Held& h : blocks) if (h.mem) let_go(h);
    dkDeviceDestroy(dev);
    dev = nullptr;
    clocks_stop();
}
