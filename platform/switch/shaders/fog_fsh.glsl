// ndskit's fog pass (render_gl.cpp), for deko3d (uam): uniforms in a block.
#version 460
layout(binding = 0) uniform sampler2D u_col;
layout(binding = 1) uniform sampler2D u_attr;
layout(binding = 2) uniform sampler2D u_depth;
layout(std430, binding = 0) readonly buffer TexSlots { uint tex_w[]; };   // the texture slots (the clear image)
layout(std140, binding = 0) uniform Params {
    uint u_disp;
    uint u_wbuf;
    uint u_fogcol;
    uint u_fogoff;
    uvec4 u_table[8];
    uvec4 u_edge[2];                                // the 8 edge colours
    uint u_clear_id;                                // the clear plane's polygon ID ...
    float u_clear_depth;                            // ... and depth: what lies beyond the picture's borders
    int u_scale;                                    // the picture's scale: a DS pixel's neighbour this far
    uint u_mode;                                    // 1: the clear image (DISP3DCNT bit 14) drawn, not the pass
};
layout(location = 0) out vec4 o_col;
layout(location = 1) out vec4 o_attr;
uint c6(uint c5) { return c5 == 0u ? 0u : c5 * 2u + 1u; }
uint table(uint i) { return u_table[i >> 2][i & 3u]; }
uint id_at(ivec2 q, out float d) {
    ivec2 size = textureSize(u_attr, 0);
    if (q.x < 0 || q.y < 0 || q.x >= size.x || q.y >= size.y) { d = u_clear_depth; return u_clear_id; }
    d = texelFetch(u_depth, q, 0).r;
    return uint(round(texelFetch(u_attr, q, 0).g * 63.0));
}

// W back out of the depth buffer's 1 / w, whole (depth.h's w_back, which says how near and is tested)
uint w_back(float d) {
    float r = 1.0 / d;
    if (r < 1048576.0) return uint(r + r * 4e-7);
    float s = round((r - 511.0) / 512.0) * 512.0 + 511.0;
    return uint(min(abs(floatBitsToInt(1.0 / s) - floatBitsToInt(d)) <= 1 ? s : r + 0.5, 16777215.0));
}

uint rd16(uint a) { a &= 0x7FFFFu; return tex_w[a >> 2] >> ((a & 2u) * 8u) & 0xFFFFu; }

// the clear image, as melonDS's software renderer reads it: colour from texture slot 2, depth and fog flag from
// slot 3, 256x256 each, scrolled by CLRIMAGE_OFFSET; the polygon ID the clear colour's
void clear_image() {
    ivec2 q = ivec2(gl_FragCoord.xy / float(u_scale));     // (a pixel's middle: never at a whole number, so no rounding tells. uam makes a division of integers of floats, not exact)
    uint x = (uint(q.x) + (u_fogoff >> 16)) & 255u, y = (uint(191 - q.y) + (u_fogoff >> 24)) & 255u;
    uint a = (y << 9) + (x << 1);
    uint c = rd16(0x40000u + a), d = rd16(0x60000u + a);
    o_col = vec4(vec3(c6(c & 31u), c6(c >> 5 & 31u), c6(c >> 10 & 31u)) / 63.0, (c & 0x8000u) != 0u ? 1.0 : 0.0);
    o_attr = vec4((d & 0x8000u) != 0u ? 1.0 : 0.0, float(u_clear_id) / 63.0, 0.0, 1.0);
    float z24 = float(d & 0x7FFFu) * 512.0 + 511.0;
    gl_FragDepth = u_wbuf != 0u ? 1.0 / z24 : ((z24 / 512.0 - 16383.0) / 16384.0) * 0.5 + 0.5;
}

void main() {
    gl_FragDepth = gl_FragCoord.z;
    o_attr = vec4(0.0);
    if (u_mode == 1u) { clear_image(); return; }
    ivec2 p = ivec2(gl_FragCoord.xy);
    vec4 c = texelFetch(u_col, p, 0);
    vec4 at = texelFetch(u_attr, p, 0);
    // edge marking (GPU3D_Soft): an opaque polygon's pixel on one of its own sides (at.b, render_fsh) next to one of
    // another ID that lies deeper takes the edge colour of its ID's group of 8
    if ((u_disp & 0x20u) != 0u && at.b > 0.5) {
        float d, dn;
        uint id = id_at(p, d);
        bool edge = false;
        for (int k = 0; k < 4; ++k) {
            ivec2 o = k == 0 ? ivec2(-u_scale, 0) : k == 1 ? ivec2(u_scale, 0) : k == 2 ? ivec2(0, -u_scale) : ivec2(0, u_scale);
            uint n = id_at(p + o, dn);
            if (n != id && (u_wbuf != 0u ? d > dn : d < dn)) edge = true;      // (it lies deeper: depth.h)
        }
        if (edge) {
            uint e = u_edge[id >> 5][(id >> 3) & 3u];
            c.rgb = vec3(c6(e & 31u), c6(e >> 5 & 31u), c6(e >> 10 & 31u)) / 63.0;
        }
    }
    o_col = c;
    if ((u_disp & 0x80u) == 0u || at.r < 0.5) return;
    float d = texelFetch(u_depth, p, 0).r;
    uint z = u_wbuf != 0u ? w_back(d)
                          : uint(clamp(((d * 2.0 - 1.0) * 16384.0 + 16383.0) * 512.0, 0.0, 16777215.0));
    uint off = (u_fogoff & 0x7FFFu) * 0x200u, id = 0u, frac = 0u;
    if (z >= off) {
        uint q = ((z - off) >> 2) << (u_disp >> 8 & 15u);
        id = q >> 17;
        frac = q & 0x1FFFFu;
        if (id >= 32u) { id = 32u; frac = 0u; }
    }
    uint d0 = table(id == 0u ? 0u : min(id - 1u, 31u)), d1 = table(min(id, 31u));
    uint den = (d0 * (0x20000u - frac) + d1 * frac) >> 17;
    if (den >= 127u) den = 128u;
    uvec3 rgb = uvec3(round(c.rgb * 63.0));
    uint a = uint(round(c.a * 31.0));
    uvec3 frgb = uvec3(c6(u_fogcol & 31u), c6(u_fogcol >> 5 & 31u), c6(u_fogcol >> 10 & 31u));
    uint fa = u_fogcol >> 16 & 31u;
    if ((u_disp & 0x40u) == 0u) rgb = (frgb * den + rgb * (128u - den)) >> 7;
    a = (fa * den + a * (128u - den)) >> 7;
    o_col = vec4(vec3(rgb) / 63.0, float(a) / 31.0);
}
