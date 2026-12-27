// The compositor (ndskit's display.cpp kCompFS), for deko3d (uam), with
// screen layouts: each DS screen has its own rectangle on the Switch's
// screen, so they can sit side by side, stacked, or one large and one small.
#version 460
layout(binding = 0) uniform usampler2D u_words;   // 256x384: the upper screen's words, then the lower's
layout(binding = 1) uniform sampler2D u_3d;       // engine A's 3D, rows bottom first
// captured pictures kept at the 3D's own scale (ndskit's nds.h, gpu2d_keep): two slots
layout(binding = 2) uniform usampler2D u_kept_words;   // 256x384: engine A's words of slot 0, then slot 1's
layout(binding = 3) uniform sampler2D u_kept0;         // the 3D of each, rows bottom first
layout(binding = 4) uniform sampler2D u_kept1;
layout(std140, binding = 0) uniform Params {
    vec4 u_rect[2];                               // upper, lower screen: x, y (top), w, h, in pixels, y down
    float u_height;                               // the target's height (gl_FragCoord.y is up)
    int u_atop;                                   // engine A on the upper screen
    int u_kept;                                   // the slots that hold a picture, a bit each
    vec4 u_cursor;                                // the right stick's pointer on the lower screen: x, y, shown
};
layout(location = 0) out vec4 o_col;

uint blend(uint a, uint b, uint eva, uint evb) {
    uint o = 0u;
    for (int s = 0; s < 18; s += 6) o |= min(((a >> s & 63u) * eva + (b >> s & 63u) * evb + 8u) >> 4, 63u) << s;
    return o;
}
uint brighter(uint a, uint evy) {
    uint o = 0u;
    for (int s = 0; s < 18; s += 6) { uint c = a >> s & 63u; o |= (c + ((63u - c) * evy >> 4)) << s; }
    return o;
}
uint darker(uint a, uint evy) {
    uint o = 0u;
    for (int s = 0; s < 18; s += 6) { uint c = a >> s & 63u; o |= (c - ((c * evy + 7u) >> 4)) << s; }
    return o;
}

// the 3D's pixel: RGB666, and its alpha (0-31)
uint sampled(vec4 t, out uint a) {
    uvec3 q = uvec3(round(t.rgb * 63.0));
    a = uint(round(t.a * 31.0));
    return q.r | q.g << 6 | q.b << 12;
}
// engine A's words with the 3D's pixel, before the master brightness
uint composed(uvec2 w, uint c3, uint a3) {
    uint c = w.x & 0x3FFFFu, mode = w.x >> 24 & 3u;
    if (a3 == 0u) return c;
    if (mode == 1u) {
        if ((w.x & (1u << 26)) != 0u) {
            uint eva = a3 + 1u, evb = 32u - eva, o = 0u;
            for (int s = 0; s < 18; s += 6) o |= (((c3 >> s & 63u) * eva + (c >> s & 63u) * evb) >> 5) << s;
            c = o;
        } else {
            c = c3;
        }
        uint bm = w.y >> 21 & 3u, evy = w.y >> 16 & 31u;
        if (bm == 2u) c = brighter(c, evy);
        else if (bm == 3u) c = darker(c, evy);
    } else if (mode == 2u) {
        c = blend(c, c3, w.y & 31u, w.y >> 8 & 31u);
    }
    return c;
}

// the pixel at `ds` of the upper (0) or the lower screen
vec3 screen(int scr, vec2 ds) {
    bool upper = scr == 0;
    ivec2 p = ivec2(ds) + ivec2(0, upper ? 0 : 192);
    uvec2 w = texelFetch(u_words, p, 0).rg;
    bool isA = upper == (u_atop != 0);
    uint c = w.x & 0x3FFFFu, mode = w.x >> 24 & 3u;
    uint c3 = 0u, a3 = 0u;
    if (mode == 3u) {
        // a captured pixel: the same place in the picture it was captured from, with all its 6 bits a colour. (A capture has
        // 5: a screen shown live and captured in turn would be a step lighter and darker, 30 times a second)
        uint slot = w.y >> 16 & 1u;
        if ((u_kept >> slot & 1) != 0) {
            ivec2 at = ivec2(w.y & 255u, w.y >> 8 & 255u);
            vec2 in_it = vec2(at) + fract(ds);
            vec2 uv = vec2(in_it.x / 256.0, 1.0 - in_it.y / 192.0);
            c3 = sampled(slot == 0u ? texture(u_kept0, uv) : texture(u_kept1, uv), a3);
            if ((w.y & 0x20000u) != 0u) { if (a3 != 0u) c = c3; }      // the 3D alone was captured
            else c = composed(texelFetch(u_kept_words, at + ivec2(0, int(slot) * 192), 0).rg, c3, a3);
        }
    } else if (isA && mode != 0u) {
        c3 = sampled(texture(u_3d, vec2(ds.x / 256.0, 1.0 - ds.y / 192.0)), a3);
        c = composed(w, c3, a3);
    }
    uint mm = w.y >> 24 & 3u, mf = w.y >> 26 & 31u;
    if (mm == 1u) c = brighter(c, mf);
    else if (mm == 2u) c = darker(c, mf);
    uvec3 rgb = uvec3(c & 63u, c >> 6 & 63u, c >> 12 & 63u);
    rgb = rgb << 2 | rgb >> 4;
    vec3 seen = vec3(rgb) / 255.0;
    if (!upper && u_cursor.z > 0.0) {             // the pointer: a white ring with a dark edge
        float d = length(ds - u_cursor.xy);
        if (d >= 2.5 && d < 4.5) seen = vec3(1.0);
        else if (d >= 4.5 && d < 5.5) seen = vec3(0.0);
    }
    return seen;
}

void main() {
    vec2 px = vec2(gl_FragCoord.x, u_height - gl_FragCoord.y);
    int scr = -1;
    vec2 ds = vec2(0.0);
    for (int i = 0; i < 2; ++i) {
        vec4 r = u_rect[i];
        vec2 q = (px - r.xy) / r.zw;
        if (q.x >= 0.0 && q.y >= 0.0 && q.x < 1.0 && q.y < 1.0) { scr = i; ds = q * vec2(256.0, 192.0); }
    }
    // (no return from the middle: fog_fsh.glsl says why)
    vec3 seen = vec3(0.0);
    if (scr >= 0) seen = screen(scr, ds);
    o_col = vec4(seen, 1.0);
}
