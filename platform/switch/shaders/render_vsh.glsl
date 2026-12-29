// ndskit's render_gl.cpp vertex shader, for deko3d (uam). The depth is the position's own z (straight across the screen:
// the DS's z, or 1 / w: depth.h), so the GPU tests it before the fragment shader. The viewport's depth range is -1..1:
// the depth buffer gets z / w as it is.
#version 460
layout(location = 0) in vec4 a_pos;     // screen x, y (pixels, y down), the depth, w (> 0)
layout(location = 1) in vec3 a_col;     // 0-31
layout(location = 2) in vec2 a_tc;      // texels
layout(location = 3) in float a_wraw;   // w as the DS keeps it (20.12, as an integer)
layout(location = 4) in uvec4 a_poly;   // POLYGON_ATTR, TEXIMAGE_PARAM, PLTT_BASE; which part of it (bits 0-1), its decoded texture's place
layout(location = 5) in vec4 a_side;    // edge marking: the distance to the polygon's own sides (edges.h) ...
layout(location = 6) in float a_side4;  // ... five of them; constant when the frame marks no edges
layout(location = 0) out vec3 v_col;
layout(location = 1) out vec2 v_tc;
layout(location = 2) out float v_wraw;
layout(location = 4) flat out uvec4 v_poly;
layout(location = 5) noperspective out vec4 v_side;
layout(location = 6) noperspective out float v_side4;
// what every pixel of the polygon has alike of its texture (render_fsh.glsl), worked out here once
layout(location = 7) flat out uvec4 v_tex;      // the slots' word it begins at, its palette's first colour, log2 of its width and of a texel's bits
layout(location = 8) flat out uvec4 v_wrap;     // x, y: the bits of s and t that count; z, w: the one that says the texture is turned over
layout(location = 10) flat out vec4 v_flat;     // the fog flag and the polygon ID as they are written; its alpha; that + 1, in 32nds
layout(location = 11) flat out uvec4 v_own;     // the least and the greatest alpha of a texel this draw is for; the decoded texture's first word
layout(location = 9) flat out ivec4 v_last;     // x, y: the last texel; z: a texel's bits; w: those of its colour
void main() {
    float w = a_pos.w;
    gl_Position = vec4((a_pos.x / 128.0 - 1.0) * w, (1.0 - a_pos.y / 96.0) * w, a_pos.z * w, w);
    v_col = a_col * 2.0;                 // (6 bits, as the shader wants them)
    v_tc = a_tc;
    v_wraw = a_wraw;
    uint part = a_poly.w & 3u;
    v_poly = uvec4(a_poly.xyz, part);
    v_side = a_side;
    v_side4 = a_side4;
    uint p = a_poly.y, fmt = p >> 26 & 7u;
    uvec2 size = uvec2(8u) << uvec2(p >> 20 & 7u, p >> 23 & 7u);
    bvec2 again = notEqual(uvec2(p) & uvec2(0x10000u, 0x20000u), uvec2(0u));
    bvec2 turned = bvec2(again.x && (p & 0x40000u) != 0u, again.y && (p & 0x80000u) != 0u);
    uint two = fmt == 2u ? 1u : fmt == 3u ? 2u : fmt == 7u ? 4u : 3u;
    // (gone round once at most; a remainder uam would make of floats, not exact)
    uint base = (a_poly.z & 0x1FFFu) << (fmt == 2u ? 2 : 3);
    v_tex = uvec4((p & 0xFFFFu) << 1, min(base, base - 0xC000u), 3u + (p >> 20 & 7u), two);
    v_wrap = uvec4(mix(uvec2(0xFFFFFFFFu), mix(size, size * 2u, turned) - 1u, again), mix(uvec2(0u), size, turned));
    uint bits = (1u << (1u << two)) - 1u;
    float alpha = float(a_poly.x >> 16 & 31u);
    v_flat = vec4((a_poly.x & 0x8000u) != 0u ? 1.0 : 0.0, float(a_poly.x >> 24 & 63u) / 63.0, alpha, (alpha + 1.0) * 0.03125);
    v_own = uvec4(part == 1u ? 31u : 1u, part == 2u ? 30u : 31u, a_poly.w >> 2, 0u);
    v_last = ivec4(size - 1u, bits, fmt == 1u ? 31u : fmt == 6u ? 7u : bits);
}
