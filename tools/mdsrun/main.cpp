// mdsrun: melonDS's core, run headless, as the runtime's headless host runs a game: the oracle
// tools/vsmelon.py compares the runtime with.
//
//     mdsrun GAME.nds FRAMES [INPUT]
//
// INPUT is ndskit's script ("VBL:BUTTONS[:FRAMES],VBL:tap:X:Y[:FRAMES],VBL:drag:X:Y:X2:Y2[:FRAMES]";
// ndskit/runtime/input.cpp). NDS_SHOTS: frames whose two screens are written as N.png (256x384, the
// screen shown on top first) into NDS_OUT; at the end, NDS_OUT/main.bin (main RAM). The firmware is
// melonDS's own, the BIOS its FreeBIOS, the boot direct: as the runtime does.
//
// melonDS is GPL-3.0 (Arisotura and its contributors); this file only calls it.
#include "NDS.h"
#include "NDSCart.h"
#include "Platform.h"
#include "GPU.h"
#include "Args.h"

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

// ---- what the core asks of its host ---------------------------------------------------------
namespace melonDS::Platform {
struct FileHandle { FILE* f; };
void SignalStop(StopReason, void*) {}
std::string GetLocalFilePath(const std::string& n) { return n; }
FileHandle* OpenFile(const std::string& path, FileMode mode) {
    if ((mode & NoCreate) && !FileExists(path)) return nullptr;
    const char* m = (mode & ReadWrite) == ReadWrite ? ((mode & Preserve) ? "r+b" : "w+b")
                  : (mode & Write) ? ((mode & Append) ? "ab" : (mode & Preserve) ? "r+b" : "wb") : "rb";
    FILE* f = std::fopen(path.c_str(), m);
    return f ? new FileHandle{f} : nullptr;
}
FileHandle* OpenLocalFile(const std::string& path, FileMode mode) { return OpenFile(path, mode); }
bool FileExists(const std::string& n) { FILE* f = std::fopen(n.c_str(), "rb"); if (f) std::fclose(f); return f != nullptr; }
bool LocalFileExists(const std::string& n) { return FileExists(n); }
bool CheckFileWritable(const std::string&) { return false; }
bool CheckLocalFileWritable(const std::string&) { return false; }
bool CloseFile(FileHandle* h) { if (!h) return false; std::fclose(h->f); delete h; return true; }
bool IsEndOfFile(FileHandle* h) { return std::feof(h->f); }
bool FileReadLine(char* s, int n, FileHandle* h) { return std::fgets(s, n, h->f) != nullptr; }
u64 FilePosition(FileHandle* h) { return (u64)std::ftell(h->f); }
bool FileSeek(FileHandle* h, s64 o, FileSeekOrigin w) {
    return std::fseek(h->f, (long)o, w == FileSeekOrigin::Start ? SEEK_SET : w == FileSeekOrigin::Current ? SEEK_CUR : SEEK_END) == 0;
}
void FileRewind(FileHandle* h) { std::rewind(h->f); }
u64 FileRead(void* d, u64 s, u64 c, FileHandle* h) { return std::fread(d, s, c, h->f); }
bool FileFlush(FileHandle* h) { return std::fflush(h->f) == 0; }
u64 FileWrite(const void* d, u64 s, u64 c, FileHandle* h) { return std::fwrite(d, s, c, h->f); }
u64 FileWriteFormatted(FileHandle* h, const char* fmt, ...) { va_list a; va_start(a, fmt); int n = std::vfprintf(h->f, fmt, a); va_end(a); return n < 0 ? 0 : (u64)n; }
u64 FileLength(FileHandle* h) { long at = std::ftell(h->f); std::fseek(h->f, 0, SEEK_END); long n = std::ftell(h->f); std::fseek(h->f, at, SEEK_SET); return (u64)n; }
void Log(LogLevel l, const char* fmt, ...) {
    if (l < Warn || !std::getenv("MDS_LOG")) return;
    va_list a; va_start(a, fmt); std::vfprintf(stderr, fmt, a); va_end(a);
}
struct Thread { std::thread t; };
Thread* Thread_Create(std::function<void()> f) { return new Thread{std::thread(std::move(f))}; }
void Thread_Free(Thread* t) { if (t->t.joinable()) t->t.detach(); delete t; }
void Thread_Wait(Thread* t) { if (t->t.joinable()) t->t.join(); }
struct Semaphore { std::mutex m; std::condition_variable cv; int n = 0; };
Semaphore* Semaphore_Create() { return new Semaphore; }
void Semaphore_Free(Semaphore* s) { delete s; }
void Semaphore_Reset(Semaphore* s) { std::lock_guard<std::mutex> g(s->m); s->n = 0; }
void Semaphore_Wait(Semaphore* s) { std::unique_lock<std::mutex> g(s->m); s->cv.wait(g, [&] { return s->n > 0; }); --s->n; }
bool Semaphore_TryWait(Semaphore* s, int ms) {
    std::unique_lock<std::mutex> g(s->m);
    if (!s->cv.wait_for(g, std::chrono::milliseconds(ms), [&] { return s->n > 0; })) return false;
    --s->n;
    return true;
}
void Semaphore_Post(Semaphore* s, int c) { { std::lock_guard<std::mutex> g(s->m); s->n += c; } s->cv.notify_all(); }
struct Mutex { std::mutex m; };
Mutex* Mutex_Create() { return new Mutex; }
void Mutex_Free(Mutex* m) { delete m; }
void Mutex_Lock(Mutex* m) { m->m.lock(); }
void Mutex_Unlock(Mutex* m) { m->m.unlock(); }
bool Mutex_TryLock(Mutex* m) { return m->m.try_lock(); }
void Sleep(u64 us) { std::this_thread::sleep_for(std::chrono::microseconds(us)); }
u64 GetMSCount() { return (u64)std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now().time_since_epoch()).count(); }
u64 GetUSCount() { return (u64)std::chrono::duration_cast<std::chrono::microseconds>(std::chrono::steady_clock::now().time_since_epoch()).count(); }
void WriteNDSSave(const u8*, u32, u32, u32, void*) {}
void WriteGBASave(const u8*, u32, u32, u32, void*) {}
void WriteFirmware(const Firmware&, u32, u32, void*) {}
void WriteDateTime(int, int, int, int, int, int, void*) {}
void MP_Begin(void*) {}
void MP_End(void*) {}
int MP_SendPacket(u8*, int, u64, void*) { return 0; }
int MP_RecvPacket(u8*, u64*, void*) { return 0; }
int MP_SendCmd(u8*, int, u64, void*) { return 0; }
int MP_SendReply(u8*, int, u64, u16, void*) { return 0; }
int MP_SendAck(u8*, int, u64, void*) { return 0; }
int MP_RecvHostPacket(u8*, u64*, void*) { return 0; }
u16 MP_RecvReplies(u8*, u64, u16, void*) { return 0; }
int Net_SendPacket(u8*, int, void*) { return 0; }
int Net_RecvPacket(u8*, void*) { return 0; }
void Camera_Start(int, void*) {}
void Camera_Stop(int, void*) {}
void Camera_CaptureFrame(int, u32*, int, int, bool, void*) {}
void Mic_Start(void*) {}
void Mic_Stop(void*) {}
int Mic_ReadInput(s16*, int, void*) { return 0; }
AACDecoder* AAC_Init() { return nullptr; }
void AAC_DeInit(AACDecoder*) {}
bool AAC_Configure(AACDecoder*, int, int) { return false; }
bool AAC_DecodeFrame(AACDecoder*, const void*, int, void*, int) { return false; }
bool Addon_KeyDown(KeyType, void*) { return false; }
void Addon_RumbleStart(u32, void*) {}
void Addon_RumbleStop(void*) {}
float Addon_MotionQuery(MotionQueryType, void*) { return 0; }
DynamicLibrary* DynamicLibrary_Load(const char*) { return nullptr; }
void DynamicLibrary_Unload(DynamicLibrary*) {}
void* DynamicLibrary_LoadFunction(DynamicLibrary*, const char*) { return nullptr; }
}  // namespace melonDS::Platform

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

// ---- PNG, as the runtime writes it (stored blocks) -------------------------------------------
static uint32_t crc(const uint8_t* p, size_t n, uint32_t c = 0xFFFFFFFFu) {
    static uint32_t t[256];
    if (!t[1]) for (uint32_t i = 0; i < 256; ++i) { uint32_t v = i; for (int k = 0; k < 8; ++k) v = v & 1 ? 0xEDB88320u ^ (v >> 1) : v >> 1; t[i] = v; }
    for (size_t i = 0; i < n; ++i) c = t[(c ^ p[i]) & 0xFF] ^ (c >> 8);
    return c;
}
static void be32(std::vector<uint8_t>& o, uint32_t v) { for (int s = 24; s >= 0; s -= 8) o.push_back((uint8_t)(v >> s)); }
static void chunk(std::vector<uint8_t>& o, const char* type, const std::vector<uint8_t>& d) {
    be32(o, (uint32_t)d.size());
    size_t at = o.size();
    o.insert(o.end(), type, type + 4);
    o.insert(o.end(), d.begin(), d.end());
    be32(o, crc(&o[at], o.size() - at) ^ 0xFFFFFFFFu);
}
static bool write_png(const std::string& path, int w, int h, const uint8_t* rgb) {
    std::vector<uint8_t> raw;
    for (int y = 0; y < h; ++y) { raw.push_back(0); raw.insert(raw.end(), rgb + (size_t)y * w * 3, rgb + (size_t)(y + 1) * w * 3); }
    std::vector<uint8_t> z = {0x78, 0x01};
    uint32_t a = 1, b = 0;
    for (uint8_t v : raw) { a = (a + v) % 65521; b = (b + a) % 65521; }
    for (size_t at = 0; at < raw.size();) {
        size_t n = std::min<size_t>(65535, raw.size() - at);
        z.push_back(at + n == raw.size() ? 1 : 0);
        z.push_back((uint8_t)n); z.push_back((uint8_t)(n >> 8)); z.push_back((uint8_t)~n); z.push_back((uint8_t)(~n >> 8));
        z.insert(z.end(), raw.begin() + (long)at, raw.begin() + (long)(at + n));
        at += n;
    }
    be32(z, b << 16 | a);
    std::vector<uint8_t> png = {0x89, 'P', 'N', 'G', 0x0D, 0x0A, 0x1A, 0x0A}, ihdr;
    be32(ihdr, (uint32_t)w); be32(ihdr, (uint32_t)h);
    ihdr.insert(ihdr.end(), {8, 2, 0, 0, 0});
    chunk(png, "IHDR", ihdr);
    chunk(png, "IDAT", z);
    chunk(png, "IEND", {});
    FILE* f = std::fopen(path.c_str(), "wb");
    if (!f) return false;
    bool ok = std::fwrite(png.data(), 1, png.size(), f) == png.size();
    return std::fclose(f) == 0 && ok;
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
