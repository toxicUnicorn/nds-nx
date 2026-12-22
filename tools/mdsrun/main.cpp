// mdsrun: melonDS's core, run headless, as the runtime's headless host runs a game: the oracle
// tools/vsmelon.py compares the runtime with.
//
//     mdsrun GAME.nds FRAMES [INPUT]
//
// INPUT is ndskit's script ("VBL:BUTTONS[:FRAMES],VBL:tap:X:Y[:FRAMES],VBL:drag:X:Y:X2:Y2[:FRAMES]";
// ndskit/runtime/input.cpp). NDS_SHOTS: frames whose two screens are written as N.png (256x384, the
// screen shown on top first) into NDS_OUT, and with NDS_3D_LAYER the 3D alone as N-3d.png; at the end,
// NDS_OUT/main.bin (main RAM). The firmware is
// melonDS's own, the BIOS its FreeBIOS, the boot direct: as the runtime does.
//
// melonDS is GPL-3.0 (Arisotura and its contributors); this file only calls it.
#include "NDS.h"
#include "NDSCart.h"
#include "Platform.h"
#include "GPU.h"
#include "Args.h"
#include "common.h"

#include <algorithm>
#include <chrono>
#include <condition_variable>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

using namespace melonDS;

// ---- the input script (ndskit/runtime/input.cpp's) --------------------------------------------
struct Press { uint64_t from, to; uint32_t keys; bool tap; int x, y, x2, y2; };

static std::vector<Press> parse(const std::string& s) {
    static const char* names[] = {"A", "B", "SELECT", "START", "RIGHT", "LEFT", "UP", "DOWN", "R", "L", "X", "Y"};
    std::vector<Press> out;
    std::stringstream ss(s);
    std::string item;
    while (std::getline(ss, item, ',')) {
        if (item.empty()) continue;
        std::vector<std::string> f;
        std::stringstream is(item);
        for (std::string x; std::getline(is, x, ':');) f.push_back(x);
        if (f.size() < 2) { std::fprintf(stderr, "input: %s is not VBL:WHAT\n", item.c_str()); std::exit(2); }
        Press p{};
        p.from = std::strtoull(f[0].c_str(), nullptr, 10);
        size_t dur = 2;
        if (f[1] == "tap" && f.size() >= 4) {
            p.tap = true; p.x = p.x2 = std::atoi(f[2].c_str()); p.y = p.y2 = std::atoi(f[3].c_str());
            dur = 4;
        } else if (f[1] == "drag" && f.size() >= 6) {
            p.tap = true; p.x = std::atoi(f[2].c_str()); p.y = std::atoi(f[3].c_str());
            p.x2 = std::atoi(f[4].c_str()); p.y2 = std::atoi(f[5].c_str());
            dur = 6;
        } else {
            std::stringstream ks(f[1]);
            for (std::string k; std::getline(ks, k, '+');) {
                int i = 0;
                while (i < 12 && k != names[i]) ++i;
                if (i == 12) { std::fprintf(stderr, "input: no button %s\n", k.c_str()); std::exit(2); }
                p.keys |= 1u << i;
            }
        }
        p.to = p.from + (f.size() > dur ? std::strtoull(f[dur].c_str(), nullptr, 10) : 9);
        out.push_back(p);
    }
    return out;
}

int main(int argc, char** argv) {
    if (argc < 3) { std::fprintf(stderr, "usage: %s GAME.nds FRAMES [INPUT]\n", argv[0]); return 2; }
    FILE* rf = std::fopen(argv[1], "rb");
    if (!rf) { std::fprintf(stderr, "%s: cannot read\n", argv[1]); return 1; }
    std::fseek(rf, 0, SEEK_END);
    u32 len = (u32)std::ftell(rf);
    std::fseek(rf, 0, SEEK_SET);
    auto rom = std::make_unique<u8[]>(len);
    if (std::fread(rom.get(), 1, len, rf) != len) return 1;
    std::fclose(rf);
    const int frames = std::atoi(argv[2]);
    std::vector<Press> script = argc > 3 ? parse(argv[3]) : std::vector<Press>{};
    std::string out = std::getenv("NDS_OUT") ? std::getenv("NDS_OUT") : ".";
    std::string shots = std::string(",") + (std::getenv("NDS_SHOTS") ? std::getenv("NDS_SHOTS") : "") + ",";
    // NDS_SHOTS_VBL="V:NAME,...": a picture NAME.png at the first frame the SDK's VBlank count is V or more
    std::vector<std::pair<uint32_t, std::string>> by_vbl;
    if (const char* e = std::getenv("NDS_SHOTS_VBL")) {
        std::stringstream ss(e);
        for (std::string it; std::getline(ss, it, ',');)
            if (size_t c = it.find(':'); c != std::string::npos) by_vbl.push_back({(uint32_t)std::strtoul(it.c_str(), nullptr, 10), it.substr(c + 1)});
    }
    std::stable_sort(by_vbl.begin(), by_vbl.end(), [](const auto& a, const auto& b) { return a.first < b.first; });
    size_t next_vbl = 0;

    NDSArgs args{};
    args.JIT = std::nullopt;
    auto owned = std::make_unique<NDS>(std::move(args));   // (too large for the stack)
    NDS& nds = *owned;
    auto cart = NDSCart::ParseROM(std::move(rom), len, nullptr, std::nullopt);
    if (!cart) { std::fprintf(stderr, "%s: not a DS ROM melonDS reads\n", argv[1]); return 1; }
    nds.Reset();
    nds.SetNDSCart(std::move(cart));
    nds.SetupDirectBoot(argv[1]);
    nds.Start();

    static uint8_t rgb[256 * 384 * 3];
    for (int n = 0; n < frames; ++n) {
        // as the runtime: at VBlank v (counted from 1, at the end of frame v - 1) what the script holds at v is set;
        // frame n runs with what VBlank n set (frame 0 with nothing)
        uint32_t keys = 0;
        bool pen = false;
        int x = 0, y = 0;
        for (const Press& p : script) {
            if (n == 0 || (uint64_t)n < p.from || (uint64_t)n >= p.to) continue;
            keys |= p.keys;
            if (p.tap) {
                const int64_t at = (int64_t)(n - p.from), k = (int64_t)std::max<uint64_t>(p.to - p.from - 1, 1);
                pen = true;
                x = (int)(p.x + (p.x2 - p.x) * at / k);
                y = (int)(p.y + (p.y2 - p.y) * at / k);
            }
        }
        nds.SetKeyMask(~keys & 0xFFF);
        if (pen) nds.TouchScreen((u16)x, (u16)y); else nds.ReleaseScreen();
        nds.RunFrame();
        std::vector<std::string> names;
        if (shots.find("," + std::to_string(n) + ",") != std::string::npos) names.push_back(std::to_string(n));
        uint32_t vnow = 0;
        std::memcpy(&vnow, nds.MainRAM + 0x3FFC3C, 4);
        while (next_vbl < by_vbl.size() && vnow >= by_vbl[next_vbl].first) names.push_back(by_vbl[next_vbl++].second);
        if (!names.empty()) {
            void *top, *bot;
            nds.GPU.GetFramebuffers(&top, &bot);
            for (int s = 0; s < 2; ++s) {
                const u32* px = (const u32*)(s ? bot : top);
                for (int i = 0; i < 256 * 192; ++i) {
                    uint8_t* q = &rgb[((size_t)s * 256 * 192 + i) * 3];
                    q[0] = (uint8_t)(px[i] >> 16); q[1] = (uint8_t)(px[i] >> 8); q[2] = (uint8_t)px[i];
                }
            }
            for (const std::string& name : names)
                if (!write_png(out + "/" + name + ".png", 256, 384, rgb)) { std::fprintf(stderr, "%s/%s.png: cannot write\n", out.c_str(), name.c_str()); return 1; }
            // (NDS_3D_LAYER: and the 3D alone, as NAME-3d.png, for ref3d's picture of the runtime's job)
            if (const char* l = std::getenv("NDS_3D_LAYER"); l && *l && std::strcmp(l, "0")) {
                static uint8_t rgb3[256 * 192 * 3];
                picture3d(nds.GPU.GetRenderer(), rgb3);
                for (const std::string& name : names)
                    if (!write_png(out + "/" + name + "-3d.png", 256, 192, rgb3)) { std::fprintf(stderr, "%s/%s-3d.png: cannot write\n", out.c_str(), name.c_str()); return 1; }
            }
        }
    }
    FILE* mf = std::fopen((out + "/main.bin").c_str(), "wb");
    if (!mf || std::fwrite(nds.MainRAM, 1, 0x400000, mf) != 0x400000 || std::fclose(mf) != 0) {
        std::fprintf(stderr, "%s/main.bin: cannot write\n", out.c_str());
        return 1;
    }
    if (next_vbl < by_vbl.size()) std::fprintf(stderr, "the SDK's VBlank count never got to %u: %zu pictures not taken\n", by_vbl[next_vbl].first, by_vbl.size() - next_vbl);
    u32 vbl = 0;
    std::memcpy(&vbl, nds.MainRAM + 0x3FFC3C, 4);
    std::printf("%d frames, SDK VBlank count %u\n", frames, vbl);
    return 0;
}
