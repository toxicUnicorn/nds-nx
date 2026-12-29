// nds-nx — what alpha a texture's texels have, so that what none of them can show is not given to the GPU: a polygon
// whose texture is clear all over (a picture faded out, a place kept for one) covers the screen like any other, and the
// GPU works out every pixel of it before it throws it away; and a translucent polygon of alpha 31 is drawn in two parts
// (display_dk.cpp), one of which is often empty. The rules are the shader's own (shaders/render_fsh.glsl: texel, main).
// (render3d.h is included before it)
#pragma once
#include <algorithm>
#include <cstdint>
#include <unordered_map>

// DISP3DCNT as far as the pass over the whole picture goes (shaders/fog_fsh.glsl): its fog (bit 7) and edge marking (bit 5)
// only where they can change a pixel. A game may leave them on for good and give no polygon the fog flag, or a table with
// no fog in it; and only an opaque polygon has
// edges, or a translucent one of alpha 31, whose opaque pixels are drawn as one, or of alpha 0, a wireframe. (The fog's own sums with no fog round a colour to the DS's 6 bits and
// an alpha to its 5: whoever reads the picture does.)
inline uint32_t seen_after(const Render3dJob& J) {
    bool flag = (J.clear_color & 0x8000) || (J.disp3dcnt & 0x4000), opaque = false, any = false;     // (the clear image has flags of its own)
    for (const uint8_t t : J.fog_table) any = any || (t & 0x7F);
    if (J.valid)
        for (const GxPoly& p : J.polys) {
            const uint32_t alpha = p.attr >> 16 & 31;
            flag = flag || (p.attr & 0x8000);
            opaque = opaque || !p.translucent || alpha == 31 || !alpha;
        }
    return J.disp3dcnt & ~((flag && any ? 0u : 0x80u) | (opaque ? 0u : 0x20u));
}

enum : uint8_t { TEXEL_CLEAR = 1, TEXEL_PART = 2, TEXEL_FULL = 4, TEXEL_ANY = 7 };     // alpha 0, 1-30, 31

// The kinds of texel in a texture. tex: the 512 KiB of the slots; param: TEXIMAGE_PARAM, of a format (bits 26-28) not 0.
inline uint8_t texel_kinds(const uint8_t* tex, uint32_t param) {
    const uint32_t fmt = param >> 26 & 7, n = (8u << (param >> 20 & 7)) * (8u << (param >> 23 & 7)), addr = (param & 0xFFFF) << 3;
    const bool clear0 = param >> 29 & 1;
    if (fmt == 5) {                                    // 4x4: blocks of a word, each with a halfword in slot 1
        uint8_t kinds = 0;
        for (uint32_t blk = addr; blk != addr + n / 4 && kinds != (TEXEL_CLEAR | TEXEL_FULL); blk += 4) {
            const uint8_t* p = tex + (blk & 0x7FFFF);
            const uint32_t w = p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24;
            const uint32_t info = 0x20000 + ((blk & 0x1FFFF) >> 1) + (blk >> 17 == 2 ? 0x10000 : 0);
            const uint32_t clear = tex[info + 1] & 0x80 ? 0 : w & w >> 1 & 0x55555555;       // (modes 0 and 1: colour 3)
            kinds |= (clear ? TEXEL_CLEAR : 0) | (clear != 0x55555555 ? TEXEL_FULL : 0);
        }
        return kinds;
    }
    if (fmt >= 2 && fmt <= 4 && !clear0) return TEXEL_FULL;
    uint8_t kinds = 0;
    // (to the slots' end and on from their start, as the addresses go round; loops a compiler makes vectors of)
    auto over = [&](uint32_t bytes, auto kind) {
        for (uint32_t a = addr & 0x7FFFF; bytes;) {
            const uint32_t part = std::min(bytes, 0x80000 - a);
            uint8_t k = 0;
            for (const uint8_t *p = tex + a, *end = p + part; p != end; ++p) k |= kind(*p);
            kinds |= k;
            bytes -= part;
            a = 0;
        }
    };
    auto is = [](bool there, uint8_t kind) { return (uint8_t)(there ? kind : 0); };
    switch (fmt) {
    case 1: over(n, [&](uint8_t b) { return (uint8_t)(is(b < 0x20, TEXEL_CLEAR) | is(b >= 0x20 && b < 0xE0, TEXEL_PART) | is(b >= 0xE0, TEXEL_FULL)); }); break;
    case 6: over(n, [&](uint8_t b) { return (uint8_t)(is(b < 8, TEXEL_CLEAR) | is(b >= 8 && b < 0xF8, TEXEL_PART) | is(b >= 0xF8, TEXEL_FULL)); }); break;
    case 2: over(n / 4, [&](uint8_t b) { const uint8_t x = (b | b >> 1) & 0x55; return (uint8_t)(is(x != 0x55, TEXEL_CLEAR) | is(x != 0, TEXEL_FULL)); }); break;
    case 3: over(n / 2, [&](uint8_t b) { return (uint8_t)(is(!(b & 15) || !(b & 0xF0), TEXEL_CLEAR) | is(b != 0, TEXEL_FULL)); }); break;
    case 4: over(n, [&](uint8_t b) { return (uint8_t)(is(!b, TEXEL_CLEAR) | is(b != 0, TEXEL_FULL)); }); break;
    default:                                           // 7: a colour a halfword, its top bit
        for (uint32_t i = 0; i < n; ++i) kinds |= tex[(addr + 2 * i + 1) & 0x7FFFF] & 0x80 ? TEXEL_FULL : TEXEL_CLEAR;
    }
    return kinds;
}

// The kinds of pixel a polygon can have, by the alpha that comes out (0: thrown away). Not for a wireframe.
struct PixelKinds {
    // solid: every one of them is seen (nothing for the shader to throw away)
    uint8_t of(const Render3dJob& J, const GxPoly& p, uint32_t disp3dcnt, bool& solid) {
        const uint32_t pa = p.attr >> 16 & 31;
        const bool textured = (disp3dcnt & 1) && (p.tex >> 26 & 7), decal = (p.attr >> 4 & 3) == 1;
        uint8_t k = TEXEL_FULL;                        // (its own alpha alone)
        if (textured && !decal) k = texels(J, p.tex);
        solid = k == TEXEL_FULL;
        const bool tested = disp3dcnt & 4;
        if (tested && J.alpha_ref >= 30) k &= (uint8_t)~TEXEL_PART;      // (none of them passes)
        // the greatest alpha: the polygon's own under a full texel, less under the others
        const uint32_t t = k & TEXEL_FULL ? 31 : k & TEXEL_PART ? 30 : 0, most = ((t + 1) * (pa + 1) - 1) >> 5;
        if (!most || (tested && most <= J.alpha_ref)) { solid = false; return TEXEL_CLEAR; }
        return pa == 31 ? k : (uint8_t)(TEXEL_PART | (k & TEXEL_CLEAR));
    }

private:
    std::unordered_map<uint32_t, uint8_t> known;       // by the parameter's address, size and format
    uint64_t serial = 0;                               // ... in the texture memory of this one
    uint32_t looked = 0;                               // bytes looked at in it
    uint8_t texels(const Render3dJob& J, uint32_t param) {
        if (J.tex.size() < 0x80000) return TEXEL_ANY;
        if (serial != J.tex_serial) { known.clear(); serial = J.tex_serial; looked = 0; }
        param &= 0x3FF0FFFF;                           // (not how it repeats)
        auto [it, added] = known.try_emplace(param, (uint8_t)TEXEL_ANY);
        // (as much as the slots hold is looked at, no more: textures laid over each other would be looked at for ever)
        const uint32_t size = 64u << ((param >> 20 & 7) + (param >> 23 & 7));
        const uint32_t fmt = param >> 26 & 7;
        if (added && looked + size <= 0x80000) {
            looked += size;
            it->second = texel_kinds(J.tex.data(), param);
        } else if (added && fmt != 1 && fmt != 6) it->second = TEXEL_CLEAR | TEXEL_FULL;     // (no alpha between in the format)
        return it->second;
    }
};
