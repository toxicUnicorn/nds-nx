// ndskit's render_gl.cpp fragment shader, for deko3d (uam).
// Differences from the OpenGL one: the uniforms are a uniform block, and the
// texture and palette slots are storage buffers of words (uam has no buffer
// textures), read as bytes and halfwords here. The DS's maths are the same.
// Built more than once (tools/build.py). Three for any polygon: with WBUFFER for the depth test "equal" in the frames whose depth is w, whose room only the
// shader can give (depth.h); with SOLID for the polygons all of whose pixels are seen (texels.h): nothing is thrown away, so
// the GPU may write the depth and the stencil before the shader, which runs for no hidden pixel; and with neither.
// And those with KIND, for most polygons: filled, no decal, its texture decoded (decoded.h). A layer's time on the
// GPU goes by the instructions it takes, and these take less than half. What they give is the same. KIND 0: no texture;
// 1: one with no alpha but 0 and 31; 2: one with an alpha of its own (or any). TURNED: turned over at each other repeat.
// TOON: toon shading and highlights (the vertices' red is a place in the toon table).
#version 460
layout(location = 0) in vec3 v_col;
layout(location = 1) in vec2 v_tc;
layout(location = 2) in float v_wraw;
layout(location = 4) flat in uvec4 v_poly;
layout(location = 5) noperspective in vec4 v_side;     // edge marking: how far the polygon's own sides are
layout(location = 6) noperspective in float v_side4;
layout(location = 7) flat in uvec4 v_tex;              // of its texture (render_vsh.glsl)
layout(location = 8) flat in uvec4 v_wrap;
layout(location = 9) flat in ivec4 v_last;
layout(std430, binding = 0) readonly buffer TexSlots { uint tex_w[]; };   // 512 KiB
layout(std430, binding = 1) readonly buffer PalSlots { uint pal_w[]; };   // 96 KiB
layout(std140, binding = 0) uniform Params {
    uint u_disp;                                    // DISP3DCNT
    uint u_alpharef;
    uint u_wbuf;
    float u_least;                                  // what a pixel's alpha has to be over: 0, or the alpha test's
    uvec4 u_toon[32];                               // an entry in each vector's x (fog_fsh.glsl says why); y, z, w: its colour, 0-63, as floats
};
layout(location = 10) flat in vec4 v_flat;
layout(location = 11) flat in uvec4 v_own;
layout(std430, binding = 2) readonly buffer Decoded { uint own_w[]; };
#ifdef SOLID
layout(early_fragment_tests) in;
#endif
layout(location = 0) out vec4 o_col;
layout(location = 1) out vec4 o_attr;               // r: the fog flag

#ifdef WBUFFER
float depth_w() { return 1.0 / max(v_wraw, 1.0); }
#endif
#ifndef KIND
// Colours and alphas are whole numbers in floats, exact far past what comes up here: the GPU multiplies a float in one
// instruction, an integer in three, and what is written is a float.
// (a palette's place is under C000h and what is added under C000h too: taken off once is as good as the remainder)
uint pal_word(uint i) { return pal_w[min(i, i - 0xC000u) >> 1]; }
uint pal(uint i) { return pal_word(i) >> ((i & 1u) << 4); }          // (bits 0-14 are looked at)
uint toon(uint i) { return u_toon[i].x; }
// a 15-bit colour, 6 bits each: 0 is 0, c is 2 c + 1
vec3 rgb6(uint c) {
    vec3 f = vec3(uvec3(c, c >> 5, c >> 10) & 31u);
    return f * 2.0 + min(f, 1.0);
}

// s or t in the texture: gone round or turned over, else kept to its sides
ivec2 wrap(ivec2 st) {
    uvec2 v = uvec2(st) & v_wrap.xy;
    v ^= mix(uvec2(0u), v_wrap.xy, notEqual(v & v_wrap.zw, uvec2(0u)));
    return clamp(ivec2(v), ivec2(0), v_last.xy);
}

// a texel: rgb 0-63, alpha 0-31
vec4 texel(uint p, ivec2 st) {
    uint fmt = p >> 26 & 7u;
    st = wrap(st);
    if (fmt == 5u) {                                   // 4x4 compressed
        uint blk = v_tex.x + (uint(st.y >> 2) << (v_tex.z - 2u)) + uint(st.x >> 2);       // (its word)
        uint x = tex_w[blk & 0x1FFFFu] >> (uint(st.y & 3) * 8u + uint(st.x & 3) * 2u) & 3u;
        uint ia = 0x20000u + ((blk & 0x7FFFu) << 1) + (blk >> 15 == 2u ? 0x10000u : 0u);
        uint pw = tex_w[ia >> 2] >> ((ia & 2u) << 3);
        uint mode = pw >> 14 & 3u;
        // the block's colours are two pairs, each a word, for the first is always at an even place: one read, not two or three
        bool second = x >= 2u && (mode & 1u) == 0u;
        if (x == 3u && mode < 2u) return vec4(0.0);
        uint two = pal_word(v_tex.y + ((pw & 0x3FFFu) << 1) + (second ? 2u : 0u));
        if (x < 2u || second) return vec4(rgb6(two >> ((x & 1u) << 4)), 31.0);
        // between the two: the half, or 3 of 8 of the other
        float other = mode == 1u ? 4.0 : x == 2u ? 3.0 : 5.0;
        return vec4(floor((rgb6(two) * (8.0 - other) + rgb6(two >> 16) * other) * 0.125), 31.0);
    }
    uint at = ((uint(st.y) << v_tex.z) + uint(st.x)) << v_tex.w;                          // (in bits)
    uint x = tex_w[(v_tex.x + (at >> 5)) & 0x1FFFFu] >> (at & 31u);
    if (fmt == 7u) return vec4(rgb6(x), (x & 0x8000u) != 0u ? 31.0 : 0.0);               // direct colour
    // a palette's 4, 16 or 256 colours (colour 0 clear where bit 29 says so), A3I5 and A5I3
    x &= uint(v_last.z);
    uint a = fmt == 1u ? (x >> 5) * 4u + (x >> 6) : fmt == 6u ? x >> 3 : (x | ~p & 0x20000000u) != 0u ? 31u : 0u;
    return vec4(rgb6(pal(v_tex.y + (x & uint(v_last.w)))), float(a));
}

void main() {
    uint attr = v_poly.x, tp = v_poly.y;
    uint mode = attr >> 4 & 3u;
    uint pa = attr >> 16 & 31u;
    if (pa == 0u) pa = 31u;                            // wireframe: drawn as lines, opaque
    // the DS interpolates at a pixel's top left corner (y up here, as in OpenGL)
    vec3 col = interpolateAtOffset(v_col, vec2(-0.5, 0.5));
    vec2 tc = interpolateAtOffset(v_tc, vec2(-0.5, 0.5));
    vec3 vc = clamp(floor(col), 0.0, 63.0);
    vec3 rgb = vc;
    float a = float(pa);
    if (mode == 2u) {
        uint tc5 = toon(uint(vc.r) >> 1);
        if ((u_disp & 2u) != 0u) rgb = vec3(vc.r);
        else rgb = rgb6(tc5);
    }
    if ((u_disp & 1u) != 0u && (tp & 0x1C000000u) != 0u) {
        vec4 t = texel(tp, ivec2(floor(tc + 1.0 / 1024.0)));
        if (mode == 1u) {
            if (t.a == 31.0) rgb = t.rgb;
            else if (t.a != 0.0) rgb = floor((t.rgb * t.a + rgb * (31.0 - t.a)) * 0.03125);
        } else {
            rgb = floor((t.rgb * rgb + t.rgb + rgb) * 0.015625);
            a = floor((t.a * a + t.a + a) * 0.03125);
        }
    }
    if (mode == 2u && (u_disp & 2u) != 0u) rgb = min(rgb + rgb6(toon(uint(vc.r) >> 1)), 63.0);
#ifndef SOLID
    if (a == 0.0) discard;
    if ((u_disp & 4u) != 0u && a <= float(u_alpharef)) discard;
    // a translucent polygon of alpha 31 drawn in two parts, as melonDS's OpenGL renderer does: its opaque pixels
    // (v_poly.w 1), then its translucent ones (2)
    if (v_poly.w == 1u && a < 31.0) discard;
    if (v_poly.w == 2u && a >= 31.0) discard;
#endif
    o_col = vec4(rgb / 63.0, a / 31.0);
    // r: the fog flag; g: the polygon ID, b: an opaque polygon's pixel on one of its own sides, the only ones the DS
    // marks as edges (edges.h; not looked at in a frame that marks none). A translucent polygon's draw writes r
    // alone, as in melonDS's software renderer the opaque ID and the side stay under it
    float side = 1.0;
    if ((u_disp & 0x20u) != 0u)
        side = min(min(min(v_side.x, v_side.y), min(v_side.z, v_side.w)), v_side4) < 1.0 ? 1.0 : 0.0;
    o_attr = vec4((attr & 0x8000u) != 0u ? 1.0 : 0.0, float(attr >> 24 & 63u) / 63.0, side, 1.0);
#ifdef WBUFFER
    gl_FragDepth = depth_w();
#endif
}
#else
void main() {
    float a = v_flat.z;
    // the DS interpolates at a pixel's top left corner (y up here, as in OpenGL)
    vec3 col = clamp(floor(interpolateAtOffset(v_col, vec2(-0.5, 0.5))), 0.0, 63.0), rgb = vec3(0.0);
#ifdef TOON
    // toon: the table's colour in the place of the vertices'; a highlight: their red as a grey, and the table's added at the end
    bool high = (u_disp & 2u) != 0u;
    vec3 shade = uintBitsToFloat(u_toon[uint(col.r) >> 1].yzw);
    col = high ? col.rrr : shade;
#endif
#if KIND == 0
    rgb = col;
#else
    // s and t in the texture: gone round or turned over, else kept to its sides
    ivec2 st = ivec2(floor(interpolateAtOffset(v_tc, vec2(-0.5, 0.5)) + 1.0 / 1024.0));
    uvec2 v = uvec2(st) & v_wrap.xy;
#ifdef TURNED
    v ^= mix(uvec2(0u), v_wrap.xy, notEqual(v & v_wrap.zw, uvec2(0u)));
#endif
    st = clamp(ivec2(v), ivec2(0), v_last.xy);
    uint t = own_w[v_own.z + (uint(st.y) << v_tex.z) + uint(st.x)];
#ifndef SOLID
    // Whether the pixel is seen. (The polygon's own alpha passes the alpha test, or it would not be drawn: texels.h)
#if KIND == 1
    bool seen = t >> 24 != 0u;
#else
    uint own = t >> 24;
    a = floor((float(own) + 1.0) * v_flat.w - 0.03125);
    bool seen = own >= v_own.x && own <= v_own.y && a > u_least;
#endif
    if (!seen) discard;
#endif
    // floor((t v + t + v) / 64), as the DS mixes the texture's t and the vertices' v, is floor((t + 1) (v + 1) / 64 - 1 / 64)
    rgb = floor(vec3(float(t & 255u), float(t >> 8 & 255u), float(t >> 16 & 255u)) * (col * 0.015625 + 0.015625) - 0.015625);
#endif
#ifdef TOON
    rgb = high ? min(rgb + shade, 63.0) : rgb;
#endif
    o_col = vec4(rgb / 63.0, a / 31.0);
    float side = 1.0;                                  // (o_attr: as above)
    if ((u_disp & 0x20u) != 0u)
        side = min(min(min(v_side.x, v_side.y), min(v_side.z, v_side.w)), v_side4) < 1.0 ? 1.0 : 0.0;
    o_attr = vec4(v_flat.xy, side, 1.0);
#ifdef WBUFFER
    gl_FragDepth = depth_w();
#endif
}
#endif
