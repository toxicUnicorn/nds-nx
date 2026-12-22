// ref3d: a frame's 3D job as the runtime saved it (gx_dump_job, NAME.3d: headless with NDS_DUMP_3D) drawn by
// melonDS's software renderer: what the DS would have drawn of exactly what the runtime asked for.
//
//     ref3d JOB.3d OUT.png
//
// Set against melonDS's own 3D of the same moment (mdsrun, NDS_3D_LAYER), a difference is in what the runtime's
// geometry engine made (vertices, colours, texture coordinates, the polygon list, the registers, the textures);
// set against the console's own 3D of that job, in its renderer. The polygons are finished as melonDS's
// SubmitPolygon finishes them after clipping (screen positions as the runtime rounded them, W normalised, Z).
// The picture: each pixel's colour where the 3D has alpha, black where it has none.
//
// melonDS is GPL-3.0 (Arisotura and its contributors); this file calls it and repeats a part of GPU3D.cpp.
#include "NDS.h"
#include "GPU.h"
#include "GPU3D.h"
#include "Args.h"
#include "common.h"

#include <cmath>
#include <cstdio>
#include <cstring>
#include <memory>
#include <vector>

using namespace melonDS;

struct Reader {
    std::vector<uint8_t> b;
    size_t at = 0;
    bool bad = false;
    template <class T> T get() {
        T v{};
        if (at + sizeof(T) > b.size()) { bad = true; return v; }
        std::memcpy(&v, &b[at], sizeof(T));
        at += sizeof(T);
        return v;
    }
};

int main(int argc, char** argv) {
    if (argc < 3) { std::fprintf(stderr, "usage: %s JOB.3d OUT.png\n", argv[0]); return 2; }
    Reader in;
    if (FILE* f = std::fopen(argv[1], "rb")) {
        std::fseek(f, 0, SEEK_END);
        in.b.resize((size_t)std::ftell(f));
        std::fseek(f, 0, SEEK_SET);
        if (std::fread(in.b.data(), 1, in.b.size(), f) != in.b.size()) in.bad = true;
        std::fclose(f);
    } else { std::fprintf(stderr, "%s: cannot read\n", argv[1]); return 1; }
    if (in.b.size() < 8 || std::memcmp(in.b.data(), "NDS3D2\0\0", 8)) { std::fprintf(stderr, "%s: not a 3D job\n", argv[1]); return 1; }
    in.at = 8;
    const u32 nv = in.get<u32>(), np = in.get<u32>();
    const u16 disp = in.get<u16>();
    const bool wbuf = in.get<u8>() != 0;
    const u32 clear = in.get<u32>();
    const u16 cdepth = in.get<u16>(), coff = in.get<u16>();
    const u8 aref = in.get<u8>();
    u16 edge[8], toon[32];
    u8 fog[32];
    for (u16& e : edge) e = in.get<u16>();
    const u32 fogcol = in.get<u32>();
    const u16 fogoff = in.get<u16>();
    for (u8& t : fog) t = in.get<u8>();
    for (u16& t : toon) t = in.get<u16>();
    if (nv > 6144 * 2 || np > 2048) { std::fprintf(stderr, "%s: %u vertices, %u polygons: too many\n", argv[1], nv, np); return 1; }
    struct V { s32 x, y, z, w; s16 ix, iy; float r, g, b, s, t; };
    std::vector<V> vs(nv);
    for (V& v : vs) {
        v.x = in.get<s32>(); v.y = in.get<s32>(); v.z = in.get<s32>(); v.w = in.get<s32>();
        v.ix = in.get<s16>(); v.iy = in.get<s16>();
        v.r = in.get<float>(); v.g = in.get<float>(); v.b = in.get<float>(); v.s = in.get<float>(); v.t = in.get<float>();
    }
    struct P { u32 first, n, attr, tex, pal; bool tr, front; };
    std::vector<P> ps(np);
    for (P& p : ps) { p.first = in.get<u32>(); p.n = in.get<u32>(); p.attr = in.get<u32>(); p.tex = in.get<u32>(); p.pal = in.get<u32>(); p.tr = in.get<u8>() != 0; p.front = in.get<u8>() != 0; }
    std::vector<u8> tex(0x80000), pal(0x18000);
    for (u8& b : tex) b = in.get<u8>();
    for (u8& b : pal) b = in.get<u8>();
    if (in.bad || in.at != in.b.size()) { std::fprintf(stderr, "%s: cut short or longer than its counts say\n", argv[1]); return 1; }

    NDSArgs args{};
    args.JIT = std::nullopt;
    auto owned = std::make_unique<NDS>(std::move(args));
    NDS& nds = *owned;
    nds.Reset();
    // the texture slots in banks A-D, the palette slots in E (0-3), F (4) and G (5): written through the LCDC
    // mapping, then mapped as the renderer reads them
    const struct { u32 reg, lcdc; u8 cnt; u32 src, len; bool palette; } banks[] = {
        {0x240, 0x06800000, 0x83, 0x00000, 0x20000, false}, {0x241, 0x06820000, 0x8B, 0x20000, 0x20000, false},
        {0x242, 0x06840000, 0x93, 0x40000, 0x20000, false}, {0x243, 0x06860000, 0x9B, 0x60000, 0x20000, false},
        {0x244, 0x06880000, 0x83, 0x00000, 0x10000, true}, {0x245, 0x06890000, 0x93, 0x10000, 0x4000, true},
        {0x246, 0x06894000, 0x9B, 0x14000, 0x4000, true}};
    for (auto& k : banks) {
        nds.ARM9Write8(0x04000000 + k.reg, 0x80);
        const u8* from = (k.palette ? pal.data() : tex.data()) + k.src;
        for (u32 i = 0; i < k.len; i += 4) { u32 w; std::memcpy(&w, from + i, 4); nds.ARM9Write32(k.lcdc + i, w); }
    }
    for (auto& k : banks) nds.ARM9Write8(0x04000000 + k.reg, k.cnt);

    // the polygons, finished as GPU3D::SubmitPolygon finishes them after clipping
    static Vertex verts[6144 * 2];
    static Polygon polys[2048];
    u32 used = 0;
    GPU3D& g = nds.GPU.GPU3D;
    for (u32 i = 0; i < np; ++i) {
        const P& p = ps[i];
        Polygon& q = polys[i];
        q = Polygon{};
        const u32 n = std::min<u32>(p.n, 10);
        if (p.first > nv || n > nv - p.first || used + n > 6144 * 2) { std::fprintf(stderr, "polygon %u: its vertices are not there\n", i); return 1; }
        q.NumVertices = n;
        q.Attr = p.attr; q.TexParam = p.tex; q.TexPalette = p.pal;
        q.Translucent = p.tr;
        q.IsShadowMask = (p.attr & 0x3F000030) == 0x00000030;
        q.IsShadow = (p.attr & 0x30) == 0x30 && !q.IsShadowMask;
        q.WBuffer = wbuf;
        for (u32 k = 0; k < n; ++k) {
            const V& a = vs[p.first + k];
            Vertex& v = verts[used++];
            v = Vertex{};
            v.Position[0] = a.x; v.Position[1] = a.y; v.Position[2] = a.z; v.Position[3] = a.w & 0x00FFFFFF;
            v.FinalPosition[0] = a.ix & 0x1FF;
            v.FinalPosition[1] = a.iy & 0xFF;
            v.HiresPosition[0] = (a.ix << 4) & 0x1FFF;
            v.HiresPosition[1] = (a.iy << 4) & 0xFFF;
            v.FinalColor[0] = (s32)std::lround(a.r * 16); v.FinalColor[1] = (s32)std::lround(a.g * 16); v.FinalColor[2] = (s32)std::lround(a.b * 16);
            v.TexCoords[0] = (s16)std::lround(a.s * 16); v.TexCoords[1] = (s16)std::lround(a.t * 16);
            q.Vertices[k] = &v;
        }
        q.FacingView = p.front;                      // decided before clipping, as GPU3D::SubmitPolygon does
        u32 vtop = 0, vbot = 0, wsize = 0;
        s32 ytop = 192, ybot = 0, xtop = 256, xbot = 0;
        for (u32 k = 0; k < n; ++k) {
            const Vertex* v = q.Vertices[k];
            if (v->FinalPosition[1] < ytop) { xtop = v->FinalPosition[0]; ytop = v->FinalPosition[1]; vtop = k; }
            if (v->FinalPosition[1] > ybot || (v->FinalPosition[1] == ybot && v->FinalPosition[0] > xbot)) {
                xbot = v->FinalPosition[0]; ybot = v->FinalPosition[1]; vbot = k;
            }
            u32 w = (u32)v->Position[3];
            if (w == 0) q.Degenerate = true;
            while ((w >> wsize) && wsize < 32) wsize += 4;
        }
        q.VTop = vtop; q.VBottom = vbot; q.YTop = ytop; q.YBottom = ybot; q.XTop = xtop; q.XBottom = xbot;
        if (ybot > 192) q.Degenerate = true;
        q.SortKey = (u32)(ybot << 8 | ytop) | (q.Translucent ? 0x10000 : 0);
        for (u32 k = 0; k < n; ++k) {
            const Vertex* v = q.Vertices[k];
            s32 w, ws;
            if (wsize < 16) { w = v->Position[3] << (16 - wsize); ws = w >> (16 - wsize); }
            else { w = v->Position[3] >> (wsize - 16); ws = w << (wsize - 16); }
            s32 z;
            if (wbuf) z = ws;
            else if (v->Position[3]) z = (s32)((((s64)v->Position[2] * 0x4000) / v->Position[3]) + 0x3FFF) * 0x200;
            else z = 0x7FFE00;
            q.FinalZ[k] = z < 0 ? 0 : z > 0xFFFFFF ? 0xFFFFFF : z;
            q.FinalW[k] = w;
        }
        g.RenderPolygonRAM[i] = &q;
    }
    g.RenderNumPolygons = np;
    g.RenderDispCnt = disp;
    g.RenderAlphaRef = (disp & (1 << 2)) ? aref : 0;     // the test off: nothing is cut (GPU3D::Write32, 0x340)
    std::memcpy(g.RenderEdgeTable, edge, sizeof edge);
    std::memcpy(g.RenderToonTable, toon, sizeof toon);
    g.RenderFogColor = fogcol;
    g.RenderFogOffset = (u32)(fogoff & 0x7FFF) * 0x200;
    g.RenderFogShift = (disp >> 8) & 0xF;
    g.RenderFogDensityTable[0] = fog[0];
    std::memcpy(&g.RenderFogDensityTable[1], fog, 32);
    g.RenderFogDensityTable[33] = fog[31];
    g.RenderClearAttr1 = clear;
    g.RenderClearAttr2 = cdepth | (u32)coff << 16;
    g.RenderFrameIdentical = false;
    g.RenderXPos = 0;
    g.AbortFrame = false;

    Renderer& r = nds.GPU.GetRenderer();
    r.Start3DRendering();
    r.Finish3DRendering();
    static uint8_t rgb[256 * 192 * 3];
    picture3d(r, rgb);
    if (!write_png(argv[2], 256, 192, rgb)) { std::fprintf(stderr, "%s: cannot write\n", argv[2]); return 1; }
    std::printf("%u polygons, %u vertices drawn\n", np, used);
    return 0;
}
