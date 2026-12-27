// ndskit's render_gl.cpp fragment shader, for deko3d (uam).
// Differences from the OpenGL one: the uniforms are a uniform block, and the
// texture and palette slots are storage buffers of words (uam has no buffer
// textures), read as bytes and halfwords here. The DS's maths are the same.
// Built twice (tools/build.py): with WBUFFER for the depth test "equal" in the frames whose depth is w, whose room only the
// shader can give (depth.h); without, the shader leaves the depth alone, and what is hidden is not shaded.
#version 460
layout(location = 0) in vec3 v_col;
layout(location = 1) in vec2 v_tc;
layout(location = 2) in float v_wraw;
layout(location = 4) flat in uvec4 v_poly;
layout(location = 5) noperspective in vec4 v_side;     // edge marking: how far the polygon's own sides are
layout(location = 6) noperspective in float v_side4;
layout(std430, binding = 0) readonly buffer TexSlots { uint tex_w[]; };   // 512 KiB
layout(std430, binding = 1) readonly buffer PalSlots { uint pal_w[]; };   // 96 KiB
layout(std140, binding = 0) uniform Params {
    uint u_disp;                                    // DISP3DCNT
    uint u_alpharef;
    uint u_wbuf;
    uint u_pad;
    uvec4 u_toon[8];                                // 32 entries, 4 per vector
};
layout(location = 0) out vec4 o_col;
layout(location = 1) out vec4 o_attr;               // r: the fog flag

uint rd8(uint a) { a &= 0x7FFFFu; return tex_w[a >> 2] >> ((a & 3u) * 8u) & 0xFFu; }
// a halfword and a word where they are aligned: one read each
uint rd16(uint a) { a &= 0x7FFFFu; return tex_w[a >> 2] >> ((a & 2u) * 8u) & 0xFFFFu; }
uint rd32(uint a) { return tex_w[(a & 0x7FFFFu) >> 2]; }
uint pal(uint i) { i = i % 0xC000u; return pal_w[i >> 1] >> ((i & 1u) * 16u) & 0xFFFFu; }
uint toon(uint i) { return u_toon[i >> 2][i & 3u]; }
uint c6(uint c5) { return c5 == 0u ? 0u : c5 * 2u + 1u; }
uvec3 rgb6(uint c) { return uvec3(c6(c & 31u), c6(c >> 5 & 31u), c6(c >> 10 & 31u)); }

int wrap(int v, int size, bool rep, bool flip) {
    if (!rep) return clamp(v, 0, size - 1);
    if (flip) {
        int m = v & (2 * size - 1);
        return m >= size ? 2 * size - 1 - m : m;
    }
    return v & (size - 1);
}

// a texel: rgb 0-63, alpha 0-31
uvec4 texel(uint p, uint pb, ivec2 st) {
    int w = 8 << int(p >> 20 & 7u), h = 8 << int(p >> 23 & 7u);
    int s = wrap(st.x, w, (p & 0x10000u) != 0u, (p & 0x40000u) != 0u);
    int t = wrap(st.y, h, (p & 0x20000u) != 0u, (p & 0x80000u) != 0u);
    uint fmt = p >> 26 & 7u;
    uint addr = (p & 0xFFFFu) << 3;
    uint i = uint(t * w + s);
    bool tr0 = (p & 0x20000000u) != 0u;
    uint pbase = pb << 3;
    if (fmt == 1u) {                                   // A3I5
        uint b = rd8(addr + i);
        uint a = b >> 5;
        return uvec4(rgb6(pal(pbase + (b & 31u))), a * 4u + (a >> 1));
    }
    if (fmt == 2u) {                                   // 4 colours
        uint x = rd8(addr + i / 4u) >> (2u * (i & 3u)) & 3u;
        if (tr0 && x == 0u) return uvec4(0u);
        return uvec4(rgb6(pal((pb << 2) + x)), 31u);
    }
    if (fmt == 3u) {                                   // 16 colours
        uint x = rd8(addr + i / 2u) >> (4u * (i & 1u)) & 15u;
        if (tr0 && x == 0u) return uvec4(0u);
        return uvec4(rgb6(pal(pbase + x)), 31u);
    }
    if (fmt == 4u) {                                   // 256 colours
        uint x = rd8(addr + i);
        if (tr0 && x == 0u) return uvec4(0u);
        return uvec4(rgb6(pal(pbase + x)), 31u);
    }
    if (fmt == 5u) {                                   // 4x4 compressed
        uint blk = addr + uint((t >> 2) * (w >> 2) + (s >> 2)) * 4u;
        uint x = rd32(blk) >> (uint(t & 3) * 8u + uint(s & 3) * 2u) & 3u;
        uint slot = blk >> 17;
        uint ia = 0x20000u + ((blk & 0x1FFFFu) >> 1) + (slot == 2u ? 0x10000u : 0u);
        uint pw = rd16(ia);
        uint mode = pw >> 14;
        // the block's colours are two pairs, each a word, for the first is always at an even place: one read, not two or three
        bool second = x >= 2u && (mode & 1u) == 0u;
        if (x == 3u && mode < 2u) return uvec4(0u);
        uint two = pal_w[((pbase + (pw & 0x3FFFu) * 2u + (second ? 2u : 0u)) % 0xC000u) >> 1];
        if (x < 2u || second) return uvec4(rgb6((x & 1u) == 0u ? two & 0xFFFFu : two >> 16), 31u);
        uvec3 a = rgb6(two & 0xFFFFu), b = rgb6(two >> 16);
        if (mode == 1u) return uvec4((a + b) / 2u, 31u);
        return uvec4((x == 2u ? a * 5u + b * 3u : a * 3u + b * 5u) / 8u, 31u);
    }
    if (fmt == 6u) {                                   // A5I3
        uint b = rd8(addr + i);
        return uvec4(rgb6(pal(pbase + (b & 7u))), b >> 3);
    }
    uint c = rd16(addr + i * 2u);                      // direct colour
    return uvec4(rgb6(c), (c & 0x8000u) != 0u ? 31u : 0u);
}

void main() {
    uint attr = v_poly.x, tp = v_poly.y;
    uint mode = attr >> 4 & 3u;
    uint pa = attr >> 16 & 31u;
    if (pa == 0u) pa = 31u;                            // wireframe: drawn as lines, opaque
    // the DS interpolates at a pixel's top left corner (y up here, as in OpenGL)
    vec3 col = interpolateAtOffset(v_col, vec2(-0.5, 0.5));
    vec2 tc = interpolateAtOffset(v_tc, vec2(-0.5, 0.5));
    uvec3 vc = uvec3(clamp(floor(col * 2.0), 0.0, 63.0));
    uvec3 rgb;
    uint a;
    if (mode == 2u) {
        uint tc5 = toon(vc.r >> 1);
        if ((u_disp & 2u) != 0u) vc = uvec3(vc.r);
        else vc = rgb6(tc5);
    }
    bool textured = (u_disp & 1u) != 0u && (tp >> 26 & 7u) != 0u;
    if (textured) {
        uvec4 t = texel(tp, v_poly.z, ivec2(floor(tc * 16.0 + 1.0 / 64.0)) >> 4);
        if (mode == 1u) {
            if (t.a == 0u) rgb = vc;
            else if (t.a == 31u) rgb = t.rgb;
            else rgb = (t.rgb * t.a + vc * (31u - t.a)) >> 5;
            a = pa;
        } else {
            rgb = ((t.rgb + 1u) * (vc + 1u) - 1u) >> 6;
            a = ((t.a + 1u) * (pa + 1u) - 1u) >> 5;
        }
    } else {
        rgb = vc;
        a = pa;
    }
    if (mode == 2u && (u_disp & 2u) != 0u) rgb = min(rgb + rgb6(toon(vc.r >> 1)), uvec3(63u));
    if (a == 0u) discard;
    if ((u_disp & 4u) != 0u && a <= u_alpharef) discard;
    // a translucent polygon of alpha 31 drawn in two parts, as melonDS's OpenGL renderer does: its opaque pixels
    // (v_poly.w 1), then its translucent ones (2)
    if (v_poly.w == 1u && a < 31u) discard;
    if (v_poly.w == 2u && a >= 31u) discard;
    o_col = vec4(vec3(rgb) / 63.0, float(a) / 31.0);
    // r: the fog flag; g: the polygon ID, b: an opaque polygon's pixel on one of its own sides, the only ones the DS
    // marks as edges (edges.h; not looked at in a frame that marks none). A translucent polygon's draw writes r
    // alone, as in melonDS's software renderer the opaque ID and the side stay under it
    float side = 1.0;
    if ((u_disp & 0x20u) != 0u)
        side = min(min(min(v_side.x, v_side.y), min(v_side.z, v_side.w)), v_side4) < 1.0 ? 1.0 : 0.0;
    o_attr = vec4((attr & 0x8000u) != 0u ? 1.0 : 0.0, float(attr >> 24 & 63u) / 63.0, side, 1.0);
#ifdef WBUFFER
    gl_FragDepth = 1.0 / max(v_wraw, 1.0);
#endif
}
