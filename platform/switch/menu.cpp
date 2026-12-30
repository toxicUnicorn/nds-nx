// nds-nx — the start screen, the settings and the in-game menu (menu.h).
// All of it is drawn by the CPU, only when something changed, into a picture the
// size of the screen; display_dk.cpp lays that picture over the game.
#include "menu.h"
#include <switch.h>
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <vector>

Settings g_set;
const char* const kLayoutNames[] = {"Side by side", "Stacked", "Upper large", "Lower large", "Upper only", "Lower only"};
const int kLayoutCount = 6;
const char* const kGpuTests[] = {"Nothing", "Textures", "Translucent polygons", "Fog and edges", "The depth drawn first", "The short shaders"};

// ---- the settings file: key=value lines ----------------------------------------------------
namespace {
std::string g_path;

struct Key { const char* name; int (*get)(); void (*set)(int); int lo, hi; };
#define KEY(field, lo, hi) {#field, [] { return (int)g_set.field; }, [](int v) { g_set.field = v; }, lo, hi}
const Key kKeys[] = {
    KEY(layout, 0, kLayoutCount - 1), KEY(res_handheld, 1, 5), KEY(res_docked, 1, 6), KEY(auto_res, 0, 1),
    KEY(show_fps, 0, 1), KEY(show_load, 0, 1), KEY(cpu_boost, 0, 1), KEY(gpu_boost, 0, 1), KEY(stick_pointer, 0, 1),
    KEY(zl_action, 0, 2), KEY(swap, 0, 1), KEY(start_screen, 0, 1), KEY(gpu_time, 0, 1), KEY(gx_cores, 0, 1), KEY(draw_aside, 0, 1),
#ifdef NDS_REPLAY
    KEY(shots, 0, 100000), KEY(squeezed, 0, 1),
#endif
    KEY(slot, 1, kSlotCount),
};
#undef KEY
}  // namespace

void settings_load(const std::string& path) {
    g_path = path;
    FILE* f = std::fopen(path.c_str(), "r");
    if (!f) return;
    char line[128], key[64];
    int v;
    while (std::fgets(line, sizeof line, f)) {
        if (std::sscanf(line, "%63[^=]=%d", key, &v) != 2) continue;
        if (!std::strcmp(key, "res3d")) g_set.res_handheld = std::clamp(v, 1, 5);     // the first builds' one resolution
        for (const Key& k : kKeys)
            if (!std::strcmp(key, k.name)) k.set(std::clamp(v, k.lo, k.hi));
    }
    std::fclose(f);
}

void settings_save() {
    if (g_path.empty()) return;
    FILE* f = std::fopen(g_path.c_str(), "w");
    if (!f) return;
    for (const Key& k : kKeys) std::fprintf(f, "%s=%d\n", k.name, k.get());
    std::fclose(f);
}

std::string slot_path(int slot) {
    std::string dir = g_path.substr(0, g_path.find_last_of('/') + 1);
    return dir + (slot <= 1 ? "save.sav" : "save" + std::to_string(slot) + ".sav");
}

// ---- the canvas ------------------------------------------------------------------------------
void Canvas::touch(int x, int y, int w, int h) {
    x0 = std::max(0, std::min(x0, x)); y0 = std::max(0, std::min(y0, y));
    x1 = std::min(W, std::max(x1, x + w)); y1 = std::min(H, std::max(y1, y + h));
}

void Canvas::clear(int x, int y, int w, int h) { fill(x, y, w, h, 0); }

void Canvas::fill(int x, int y, int w, int h, uint32_t c) {
    int xa = std::max(0, x), ya = std::max(0, y), xb = std::min(W, x + w), yb = std::min(H, y + h);
    if (xa >= xb || ya >= yb) return;
    for (int j = ya; j < yb; ++j) std::fill(px + (size_t)j * W + xa, px + (size_t)j * W + xb, c);
    touch(xa, ya, xb - xa, yb - ya);
}

namespace {

// c over the pixel, as much of it as cov (0-1) says
void over(Canvas& cv, int x, int y, uint32_t c, float cov) {
    if (cov <= 0 || x < 0 || y < 0 || x >= Canvas::W || y >= Canvas::H) return;
    uint32_t& d = cv.px[(size_t)y * Canvas::W + x];
    uint32_t a = (uint32_t)((c >> 24) * std::min(cov, 1.0f) + 0.5f), out = 0;
    for (int s = 0; s < 24; s += 8) out |= ((d >> s & 255) * (255 - a) + (c >> s & 255) * a + 127) / 255 << s;
    d = out | (a + (d >> 24) * (255 - a) / 255) << 24;
}

// a rounded box, filled, or (line > 0) its outline that thick, inside its edge
void box(Canvas& cv, int x, int y, int w, int h, float r, uint32_t c, float line = 0) {
    float cx = x + w * 0.5f, cy = y + h * 0.5f, bx = w * 0.5f - r, by = h * 0.5f - r;
    for (int j = y; j < y + h; ++j)
        for (int i = x; i < x + w; ++i) {
            if (line > 0 && j - y > r && y + h - 1 - j > r && i - x == (int)line + 1) i = x + w - (int)line - 2;
            float dx = std::max(std::fabs(i + 0.5f - cx) - bx, 0.0f), dy = std::max(std::fabs(j + 0.5f - cy) - by, 0.0f);
            float d = (dx || dy ? std::sqrt(dx * dx + dy * dy) : std::max(std::fabs(i + 0.5f - cx) - bx, std::fabs(j + 0.5f - cy) - by)) - r;
            float cov = std::clamp(0.5f - d, 0.0f, 1.0f);
            if (line > 0) cov -= std::clamp(0.5f - d - line, 0.0f, 1.0f);
            over(cv, i, j, c, cov);
        }
    cv.touch(x, y, w, h);
}

// a triangle pointing left (dir < 0) or right, h high, its middle at (x, y)
void arrow(Canvas& cv, int x, int y, int h, int dir, uint32_t c) {
    int w = h * 7 / 8;
    for (int j = 0; j < h; ++j) {
        float half = 1.0f - std::fabs(j + 0.5f - h * 0.5f) / (h * 0.5f);
        for (int i = 0; i < w; ++i) over(cv, dir > 0 ? x - w / 2 + i : x + w / 2 - i, y - h / 2 + j, c, half * w - i);
    }
    cv.touch(x - w / 2 - 1, y - h / 2, w + 2, h);
}

const uint16_t* g_font;                             // 256 characters of 16 rows, bit 0 the left pixel... (font_open)
int g_font_first, g_font_count;

}  // namespace

// ---- the font ----------------------------------------------------------------------------------
bool font_open() {
    const ConsoleFont& f = consoleGetDefault()->font;
    if (!f.gfx || f.tileWidth != 16 || f.tileHeight != 16) return false;
    g_font = (const uint16_t*)f.gfx;
    g_font_first = f.asciiOffset;
    g_font_count = f.numChars;
    return true;
}

int text_width(const std::string& s, int scale) { return (int)s.size() * 16 * scale; }

int text(Canvas& cv, int x, int y, const std::string& s, int scale, uint32_t col) {
    if (!g_font) return 0;
    int at = x;
    for (unsigned char ch : s) {
        int k = ch - g_font_first;
        if (k >= 0 && k < g_font_count)
            for (int j = 0; j < 16; ++j) {
                uint16_t row = g_font[k * 16 + j];
                for (int i = 0; i < 16; ++i)
                    if (row >> (15 - i) & 1)
                        for (int v = 0; v < scale; ++v)
                            for (int u = 0; u < scale; ++u) over(cv, at + i * scale + u, y + j * scale + v, col, 1);
            }
        at += 16 * scale;
    }
    cv.touch(x, y, at - x, 16 * scale);
    return at - x;
}

// ---- the cartridge's banner ----------------------------------------------------------------------
namespace {

std::string g_title = "nds-nx", g_maker;
uint32_t g_icon[32 * 32];                           // 0: nothing there
bool g_has_icon;

// a UTF-16 letter in the console font: Latin accents dropped, the rest a '?'
char plain(uint16_t c) {
    if (c >= 32 && c < 127) return (char)c;
    static const char* kBase = "AAAAAAACEEEEIIIIDNOOOOOxOUUUUYPsaaaaaaaceeeeiiiidnooooo/ouuuuypy";
    if (c >= 0xC0 && c <= 0xFF) return kBase[c - 0xC0];
    if (c == 0x2018 || c == 0x2019) return '\'';
    if (c == 0x2013 || c == 0x2014) return '-';
    return c == 0xA0 ? ' ' : c == 0x2122 || c == 0xAE || c == 0xA9 ? 0 : '?';
}

std::string cut(const std::string& s, size_t n) { return s.size() <= n ? s : s.substr(0, n - 3) + "..."; }

}  // namespace

void menu_read_banner(const std::string& rom) {
    FILE* f = std::fopen(rom.c_str(), "rb");
    if (!f) return;
    uint32_t at = 0;
    uint8_t b[0x840];
    bool ok = !std::fseek(f, 0x68, SEEK_SET) && std::fread(&at, 4, 1, f) == 1 && at &&
              !std::fseek(f, (long)at, SEEK_SET) && std::fread(b, 1, sizeof b, f) == sizeof b;
    std::fclose(f);
    if (!ok) return;
    std::vector<std::string> lines(1);
    for (int i = 0; i < 128; ++i) {                  // the English title: the name in one or two lines, then the maker
        uint16_t c = (uint16_t)(b[0x340 + i * 2] | b[0x341 + i * 2] << 8);
        if (!c) break;
        if (c == '\n') lines.emplace_back();
        else if (char p = plain(c)) lines.back() += p;
    }
    if (lines.size() > 1) { g_maker = lines.back(); lines.pop_back(); }
    std::string t;
    for (const std::string& l : lines) t += (t.empty() || l.empty() ? "" : " ") + l;
    if (!t.empty()) g_title = t;
    for (int y = 0; y < 32; ++y)
        for (int x = 0; x < 32; ++x) {
            int o = 0x20 + ((y / 8) * 4 + x / 8) * 32 + (y % 8) * 4 + (x % 8) / 2;
            int n = b[o] >> (x & 1 ? 4 : 0) & 15;
            uint16_t c = (uint16_t)(b[0x220 + n * 2] | b[0x221 + n * 2] << 8);
            auto e = [](uint32_t v) { return v << 3 | v >> 2; };
            g_icon[y * 32 + x] = n ? 0xFF000000 | e(c >> 10 & 31) << 16 | e(c >> 5 & 31) << 8 | e(c & 31) : 0;
        }
    g_has_icon = true;
}

// ---- what the menu holds ---------------------------------------------------------------------------
namespace {

// 3ds-nx's colours (0xAABBGGRR)
const uint32_t kBack = 0xFF2D2D2D, kBackGame = 0xEC2D2D2D, kLine = 0xFF5A5A5A, kWhite = 0xFFFFFFFF, kDim = 0xFFA8A8A8,
               kHi = 0xFFC5FF00, kPill = 0xFF3C3C3C, kValue = 0xFFE3C300, kInk = 0xFF1A1412, kSlotUsed = 0xFF8CD681;

struct Option {
    const char* name;
    const char* desc;
    int (*get)();
    void (*set)(int);
    int count;
    std::string (*label)(int);
};

std::string on_off(int i) { return i ? "On" : "Off"; }
std::string yes_no(int i) { return i ? "Yes" : "No"; }
std::string res_label(int i) {
    return std::to_string(i + 1) + "x (" + std::to_string(256 * (i + 1)) + "x" + std::to_string(192 * (i + 1)) + ")";
}
std::string zl_label(int i) {
    static const char* n[] = {"Next layout", "Swap the screens", "Nothing"};
    return n[i];
}

const Option kSlot = {"Save slot", "Nine saves of the game, each on its own.",
    [] { return g_set.slot - 1; }, [](int v) { g_set.slot = v + 1; }, kSlotCount, [](int i) { return std::to_string(i + 1); }};
const Option kFps = {"Show FPS", "The frame rate, in a corner while the game plays.",
    [] { return (int)g_set.show_fps; }, [](int v) { g_set.show_fps = v; }, 2, on_off};
const Option kLoad = {"Show clocks and load", "How busy the CPU is, how long each frame waits for the GPU, and the clocks: CPU/GPU/memory. "
    "Above 100% the CPU is too slow for the game; a wait for the GPU asks for a lower resolution.",
    [] { return (int)g_set.show_load; }, [](int v) { g_set.show_load = v; }, 2, on_off};
const Option kResHand = {"Resolution (handheld)", "How many times the DS's 256x192 the 3D is drawn at with the console in your hands.",
    [] { return g_set.res_handheld - 1; }, [](int v) { g_set.res_handheld = v + 1; }, 5, res_label};
const Option kResDock = {"Resolution (docked)", "How many times the DS's 256x192 the 3D is drawn at on the TV, whose picture is 1920x1080.",
    [] { return g_set.res_docked - 1; }, [](int v) { g_set.res_docked = v + 1; }, 6, res_label};
const Option kAuto = {"Lower it when slow", "When the GPU does not keep up, the 3D goes down a step so that the game stays at full speed. "
    "Choose a resolution again to go back up.",
    [] { return (int)g_set.auto_res; }, [](int v) { g_set.auto_res = v; }, 2, on_off};
const Option kLayout = {"Screen layout", "Where the two DS screens are on this one. In the game, pressing the left stick goes to the next.",
    [] { return g_set.layout; }, [](int v) { g_set.layout = v; }, kLayoutCount, [](int i) { return std::string(kLayoutNames[i]); }};
const Option kSwap = {"Swap the screens", "The lower screen where the upper one is, and the upper where the lower is.",
    [] { return (int)g_set.swap; }, [](int v) { g_set.swap = v; }, 2, on_off};
const Option kStick = {"Right stick pointer", "The right stick moves a pointer over the lower screen, and ZR touches there.",
    [] { return (int)g_set.stick_pointer; }, [](int v) { g_set.stick_pointer = v; }, 2, on_off};
const Option kZl = {"ZL button", "What ZL does while the game plays.",
    [] { return g_set.zl_action; }, [](int v) { g_set.zl_action = v; }, 3, zl_label};
const Option kStart = {"Show the start screen", "The screen before the game, with its icon, the settings and the save slots. "
    "Without it the game starts at once.",
    [] { return (int)g_set.start_screen; }, [](int v) { g_set.start_screen = v; }, 2, yes_no};
const Option kCpu = {"CPU boost", "The CPU at 1785 MHz: for a game that is slow at every resolution. Horizon OC and sys-clk, when installed, set the clocks themselves: use theirs.",
    [] { return (int)g_set.cpu_boost; }, [](int v) { g_set.cpu_boost = v; }, 2, on_off};
const Option kGpu = {"GPU boost", "The GPU at 460 MHz in your hands and 768 MHz in the dock, the memory at 1600 MHz: for a high resolution. Horizon OC and sys-clk, when installed, set the clocks themselves.",
    [] { return (int)g_set.gpu_boost; }, [](int v) { g_set.gpu_boost = v; }, 2, on_off};
const Option kMeasure = {"Measure the GPU", "For a report of a slow game: how long the GPU works on each part of the picture, in log.txt every 10 seconds. It costs a little speed itself.",
    [] { return (int)g_set.gpu_time; }, [](int v) { g_set.gpu_time = v; }, 2, on_off};
const Option kTest = {"Leave out of the 3D", "For a measurement alone: the picture is wrong on purpose, so that the log shows what that part costs. Not kept: the next start draws everything.",
    [] { return g_set.gpu_test; }, [](int v) { g_set.gpu_test = v; }, TEST_N, [](int i) { return std::string(kGpuTests[i]); }};
const Option kThreads = {"3D geometry on more cores", "The 3D's vertices and polygons are worked out on the cores that draw the 2D, while the game goes on. "
    "The picture is the same, and a game with much 3D is faster. Off only to compare.",
    [] { return (int)g_set.gx_cores; }, [](int v) { g_set.gx_cores = v; }, 2, on_off};
const Option kDefaults = {"Restore the defaults", "Every setting as it was at first. The saves are not touched.",
    nullptr, nullptr, 0, nullptr};

struct Section { const char* name; std::vector<const Option*> opts; };
std::vector<Section> g_secs;
std::vector<const char*> g_buttons;

enum class Page { Title, Settings };
Page page;
bool in_game;
int sec, opt, col;            // the section (the buttons follow them), its option, the column in focus (0 sections, 1 options)
bool confirm_close, dirty = true;
const char* flash;            // said in place of the option's words
bool slot_used[kSlotCount];
std::string corner, status;

int nsec() { return (int)g_secs.size(); }
bool on_button() { return sec >= nsec(); }

// where things are
int sec_pitch() { return g_secs.size() > 5 || in_game ? 53 : 68; }
int row_pitch() { return !on_button() && g_secs[sec].opts.size() > 5 ? 56 : 68; }
const int kTop = 118, kRowX = 446, kRowW = 782;
int button_y(int i) { return 584 - ((int)g_buttons.size() - 1 - i) * 76; }

void look_at_slots() {
    for (int i = 0; i < kSlotCount; ++i) {
        FILE* f = std::fopen(slot_path(i + 1).c_str(), "rb");
        bool ok = f != nullptr;
        if (!f && (f = std::fopen((slot_path(i + 1) + ".new").c_str(), "rb"))) {   // cart_open takes it back if whole
            std::fseek(f, 0, SEEK_END);
            long m = std::ftell(f);
            ok = m >= 512 && m <= 0x800000 && !(m & (m - 1));
        }
        slot_used[i] = ok;
        if (f) std::fclose(f);
    }
}

void open_settings() {
    page = Page::Settings;
    sec = opt = col = 0;
    dirty = true;
}

void change(int d) {
    const Option& o = *g_secs[sec].opts[opt];
    flash = nullptr;
    if (!o.set) {
        Settings s;
        s.slot = g_set.slot;                         // which save is played is not a preference
        g_set = s;
        flash = "Every setting is as it was at first.";
    } else {
        o.set((o.get() + d + o.count) % o.count);
    }
    settings_save();
}

MenuResult press_button() {
    if (sec - nsec() == 0) return MenuResult::Leave;
    if (confirm_close) return MenuResult::CloseGame;
    confirm_close = true;
    return MenuResult::Stay;
}

MenuResult title_step(const MenuInput& in) {
    uint64_t d = in.down;
    if (in.tap && in.ty >= 630) d |= in.tx < 147 ? HidNpadButton_B : in.tx < 712 ? HidNpadButton_Y : HidNpadButton_A;
    if (d & (HidNpadButton_A | HidNpadButton_Plus)) return MenuResult::Leave;
    if (d & HidNpadButton_B) return MenuResult::CloseGame;
    if (d & (HidNpadButton_Y | HidNpadButton_X)) open_settings();
    return MenuResult::Stay;
}

}  // namespace

void menu_status(const std::string& c, const std::string& line) {
    if (c != corner || line != status) { corner = c; status = line; dirty = true; }
}

void menu_begin(bool game) {
    in_game = game;
    page = game ? Page::Settings : Page::Title;
    sec = opt = col = 0;
    confirm_close = false;
    flash = nullptr;
    dirty = true;
    g_secs.clear();
    if (game) {
        g_secs = {{"General", {&kFps, &kLoad, &kCpu, &kGpu, &kDefaults}}, {"Graphics", {&kResHand, &kResDock, &kAuto}},
                  {"Screens", {&kLayout, &kSwap}}, {"Controls", {&kStick, &kZl}}, {"Start screen", {&kStart}},
                  {"Diagnostics", {&kMeasure, &kTest, &kThreads}}};
        g_buttons = {"Back to the game", "Close the game"};
    } else {
        look_at_slots();
        g_secs = {{"General", {&kSlot, &kFps, &kLoad, &kCpu, &kGpu, &kDefaults}}, {"Graphics", {&kResHand, &kResDock, &kAuto}},
                  {"Screens", {&kLayout, &kSwap}}, {"Controls", {&kStick, &kZl}}, {"Start screen", {&kStart}},
                  {"Diagnostics", {&kMeasure, &kTest, &kThreads}}};
        g_buttons = {"Start the game"};
    }
}

bool menu_dirty() { return dirty; }

MenuResult menu_step(const MenuInput& in) {
    if (in.down || in.tap) dirty = true;
    if (page == Page::Title) return title_step(in);
    uint64_t d = in.down;
    auto back = [] {                                 // out of the settings: to the game, or to the title
        if (in_game) return MenuResult::Leave;
        page = Page::Title;
        return MenuResult::Stay;
    };
    auto move = [](int by) {
        confirm_close = false;
        flash = nullptr;
        if (col) { int n = (int)g_secs[sec].opts.size(); opt = (opt + by + n) % n; }
        else { int n = nsec() + (int)g_buttons.size(); sec = (sec + by + n) % n; opt = 0; }
    };
    if (d & (HidNpadButton_Plus | HidNpadButton_Minus)) return MenuResult::Leave;
    if (d & (HidNpadButton_Up | HidNpadButton_StickLUp)) move(-1);
    if (d & (HidNpadButton_Down | HidNpadButton_StickLDown)) move(1);
    if (d & (HidNpadButton_Right | HidNpadButton_StickLRight)) {
        if (col) change(1);
        else if (!on_button()) col = 1, opt = 0;
    }
    if (d & (HidNpadButton_Left | HidNpadButton_StickLLeft) && col) change(-1);
    if (d & HidNpadButton_A) {
        if (on_button()) return press_button();
        if (col) change(1);
        else col = 1, opt = 0;
    }
    if (d & HidNpadButton_B) {
        if (!col) return back();
        col = 0;
        flash = nullptr;
    }
    if (!in.tap) return MenuResult::Stay;

    if (in.ty >= 672) return in.tx < 200 ? back() : MenuResult::Stay;
    if (in.tx < 410) {
        for (int i = 0; i < (int)g_buttons.size(); ++i)
            if (in.ty >= button_y(i) && in.ty < button_y(i) + 64) {
                if (sec != nsec() + i) confirm_close = false;
                sec = nsec() + i;
                col = 0;
                return press_button();
            }
        int i = in.ty < kTop ? -1 : (in.ty - kTop) / sec_pitch();
        if (i >= 0 && i < nsec()) { sec = i; opt = col = 0; confirm_close = false; flash = nullptr; }
    } else if (!on_button() && in.ty >= kTop) {
        int i = (in.ty - kTop) / row_pitch();
        if (i < (int)g_secs[sec].opts.size()) {
            col = 1;
            opt = i;
            int k = (in.tx - 646) / 36;
            if (g_secs[sec].opts[i] == &kSlot && in.tx >= 646 && k < kSlotCount) { g_set.slot = k + 1; settings_save(); }
            else change(1);                          // a tap on the row: the next value
        }
    }
    return MenuResult::Stay;
}

// ---- drawing -----------------------------------------------------------------------------------------
namespace {

// words in lines of n letters; returns the y under them
int paragraph(Canvas& c, int x, int y, const std::string& s, size_t n, uint32_t col) {
    size_t at = 0;
    while (at < s.size()) {
        size_t end = s.size() - at <= n ? s.size() : s.rfind(' ', at + n);
        if (end == std::string::npos || end <= at) end = std::min(s.size(), at + n);
        text(c, x, y, s.substr(at, end - at), 1, col);
        y += 24;
        at = end + (end < s.size() && s[end] == ' ');
    }
    return y;
}

// a button's letter in a dot
void letter(Canvas& c, int x, int y, char ch, uint32_t dot, uint32_t ink) {
    box(c, x - 12, y - 12, 24, 24, 12, dot);
    text(c, x - 7, y - 8, std::string(1, ch), 1, ink);
}

void draw_title(Canvas& c, bool loading) {
    const uint32_t ink = 0xFF38322E;
    // the light ground: slanted tiles in two greys, a little darker downwards
    for (int y = 0; y < 628; ++y) {
        uint32_t* row = c.px + (size_t)y * Canvas::W;
        int ty = y / 64;
        for (int x = 0; x < Canvas::W; ++x) {
            int tx = (x + y / 2 + (Canvas::H)) / 96;
            uint32_t v = 240 - (uint32_t)y * 20 / 628 - ((tx + ty) & 1 ? 5 : 0);
            row[x] = 0xFF000000 | (v + 2) << 16 | v << 8 | v;
        }
    }
    c.touch(0, 0, Canvas::W, Canvas::H);
    std::string t = cut(g_title, 37);
    text(c, (Canvas::W - text_width(t, 2)) / 2, 30, t, 2, ink);
    if (g_has_icon) {
        const int k = 11, x0 = (Canvas::W - 32 * k) / 2, y0 = 128;
        for (int i = 10; i > 0; --i) box(c, x0 - 28 - i, y0 - 22 - i, 32 * k + 56 + 2 * i, 32 * k + 56 + 2 * i, 34 + (float)i, 0x05000000);
        box(c, x0 - 28, y0 - 28, 32 * k + 56, 32 * k + 56, 32, 0xFFFDFCFC);
        for (int y = 0; y < 32 * k; ++y)
            for (int x = 0; x < 32 * k; ++x)
                if (uint32_t p = g_icon[y / k * 32 + x / k]) c.px[(size_t)(y0 + y) * Canvas::W + x0 + x] = p;
    }
    std::string m = cut(g_maker, 70);
    text(c, (Canvas::W - text_width(m, 1)) / 2, 540, m, 1, 0xFF807A76);
    std::string s = "Save slot " + std::to_string(g_set.slot);
    if (g_set.slot > 1) text(c, (Canvas::W - text_width(s, 1)) / 2, 572, s, 1, 0xFF807A76);

    c.fill(0, 628, Canvas::W, 92, 0xFFD2CECC);
    c.fill(0, 628, Canvas::W, 2, 0xFFB4B0AE);
    if (loading) {
        text(c, (Canvas::W - text_width("Loading...", 2)) / 2, 660, "Loading...", 2, ink);
        return;
    }
    auto button = [&](int x, int w, uint32_t face, uint32_t edge) {
        box(c, x, 638, w, 74, 14, edge);
        box(c, x, 638, w, 71, 14, face);
    };
    button(8, 136, 0xFFF7F4F3, 0xFFB8B2B0);
    button(150, 559, 0xFFF7F4F3, 0xFFB8B2B0);
    button(715, 557, 0xFFE08A2B, 0xFFA8601A);
    arrow(c, 74, 674, 28, -1, ink);
    for (int i = 0; i < 3; ++i) {                    // the settings' sign: three sliders
        int y = 661 + i * 13, k = i == 1 ? 300 : 286;
        c.fill(275, y - 1, 36, 3, ink);
        box(c, k - 5, y - 5, 11, 11, 5.5f, ink);
        box(c, k - 2, y - 2, 5, 5, 2.5f, 0xFFF7F4F3);
    }
    text(c, 330, 658, "Settings", 2, ink);
    arrow(c, 906, 674, 32, 1, kWhite);
    text(c, 943, 658, "Start", 2, kWhite);
    letter(c, 123, 658, 'B', ink, kWhite);
    letter(c, 686, 658, 'Y', ink, kWhite);
    letter(c, 1249, 658, 'A', kWhite, 0xFFE08A2B);
}

}  // namespace

void menu_loading(Canvas& c) { draw_title(c, true); }

void menu_draw(Canvas& c) {
    dirty = false;
    if (page == Page::Title) { draw_title(c, false); return; }
    c.fill(0, 0, Canvas::W, Canvas::H, in_game ? kBackGame : kBack);

    // the head
    bool two = in_game && !status.empty();
    int right = 1210 - text_width("nds-nx", 1), ty = two ? 20 : 28;
    if (in_game) {
        text(c, right, ty + 9, "nds-nx", 1, kDim);
        right -= text_width(corner, 1) + 48;
        text(c, right, ty + 9, corner, 1, kDim);
    }
    text(c, 78, ty, cut(g_title, (size_t)((in_game ? right - 20 : 1210) - 78) / 32), 2, kWhite);
    if (two) text(c, 78, 63, status, 1, kDim);
    c.fill(40, 88, 1200, 1, kLine);

    // the sections and the buttons
    int sp = sec_pitch();
    for (int i = 0; i < nsec(); ++i) {
        int y = kTop + i * sp;
        bool here = i == sec;
        if (here && !col) box(c, 43, y + 1, 340, sp - 2, 10, kHi, 3);
        if (here) c.fill(58, y + sp / 2 - (sp > 60 ? 16 : 8), 4, sp > 60 ? 32 : 17, kHi);
        text(c, 78, y + sp / 2 - 9, g_secs[i].name, 1, here ? kHi : kWhite);
    }
    for (int i = 0; i < (int)g_buttons.size(); ++i) {
        bool here = sec == nsec() + i;
        std::string s = here && i == 1 && confirm_close ? "Press A again" : g_buttons[i];
        box(c, 49, button_y(i), 328, 64, 32, here ? kHi : kPill);
        text(c, 213 - text_width(s, 1) / 2, button_y(i) + 23, s, 1, here ? kInk : kWhite);
    }
    c.fill(410, 108, 1, 540, kLine);

    // the options
    int y = kTop;
    std::string words = flash ? flash : "";
    if (!on_button()) {
        const Section& s = g_secs[sec];
        int rp = row_pitch();
        for (int i = 0; i < (int)s.opts.size(); ++i, y += rp) {
            const Option& o = *s.opts[i];
            bool here = col && i == opt;
            int t = y + rp / 2 - 9;
            c.fill(450, y + rp, 774, 1, kLine);
            text(c, 472, t, o.name, 1, kWhite);
            std::string v = o.set ? o.label(o.get()) : ">";
            if (o.count > 2) v = "< " + v + " >";
            text(c, 1206 - text_width(v, 1), t, v, 1, kValue);
            if (&o == &kSlot)
                for (int k = 0; k < kSlotCount; ++k) {
                    int x = 650 + 36 * k;
                    box(c, x, t - 6, 28, 28, 6, slot_used[k] ? kSlotUsed : kPill);
                    text(c, x + 6, t, std::to_string(k + 1), 1, slot_used[k] ? kInk : kDim);
                    if (k + 1 == g_set.slot) box(c, x - 3, t - 9, 34, 34, 9, kHi, 3);
                }
            if (here) box(c, kRowX - 1, y + 2, kRowW + 2, rp - 4, 10, kHi, 3);
        }
        if (words.empty()) {
            const Option& o = *s.opts[opt];
            words = o.desc;
            if (&o == &kSlot)
                words += " Slot " + std::to_string(g_set.slot) + (slot_used[g_set.slot - 1] ? " has a save." : " is empty: the game starts new on it.");
        }
    } else if (sec == nsec() + 1) {
        words = "The save is written first, then back to the Homebrew Menu.";
    } else {
        words = in_game ? "The game goes on where it stopped." : "Play with these settings.";
    }
    paragraph(c, 472, y + 25, words, 45, kDim);

    // the foot
    c.fill(40, 672, 1200, 1, kLine);
    arrow(c, 60, 696, 19, -1, kWhite);
    text(c, 82, 687, "Back", 1, kWhite);
    std::string hint = col ? "Left/Right  Change     B  Back"
                           : in_game ? "A  OK     B  Back to the game" : "A  OK     B  Back     +  Start";
    text(c, 1210 - text_width(hint, 1), 687, hint, 1, kWhite);
}
