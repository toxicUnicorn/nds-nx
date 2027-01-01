// The compositor (ndskit's display.cpp kCompFS), for deko3d (uam), with
// screen layouts: each DS screen has its own rectangle on the Switch's
// screen, so they can sit side by side, stacked, or one large and one small.
#version 460
layout(binding = 0) uniform usampler2D u_words;   // 256x384: the upper screen's words, then the lower's
layout(binding = 1) uniform sampler2D u_3d;       // engine A's 3D, rows bottom first
// captured pictures kept at the 3D's own scale (ndskit's nds.h, gpu2d_keep): three slots
layout(binding = 2) uniform usampler2D u_kept_words;   // 256x576: engine A's words of slot 0, then slot 1's, slot 2's
layout(binding = 3) uniform sampler2D u_kept0;         // the 3D of each, rows bottom first
layout(binding = 4) uniform sampler2D u_kept1;
layout(binding = 5) uniform sampler2D u_kept2;
layout(std140, binding = 0) uniform Params {
    vec4 u_rect[2];                               // upper, lower screen: x, y (top), w, h, in pixels, y down
    float u_height;                               // the target's height (gl_FragCoord.y is up)
    int u_atop;                                   // engine A on the upper screen
    int u_kept;                                   // the slots that hold a picture, a bit each
    vec4 u_cursor;                                // the right stick's pointer on the lower screen: x, y, shown
};
layout(location = 0) out vec4 o_col;

// Colours are whole numbers in floats, 0-63 each, exact far past what comes up here: the GPU multiplies a float in one
// instruction, an integer in three (tests/dk_gl.cpp, screens, holds all of this to the same in integers).
vec3 rgb6(uint c) { return vec3(uvec3(c, c >> 6, c >> 12) & 63u); }
vec3 brighter(vec3 a, float evy) { return a + floor((63.0 - a) * evy * 0.0625); }
vec3 darker(vec3 a, float evy) { return a - floor((a * evy + 7.0) * 0.0625); }

// the 3D's pixel: its colour 0-63, and its alpha 0-31
vec4 sampled(vec4 t) { return round(t * vec4(63.0, 63.0, 63.0, 31.0)); }
// engine A's words with the 3D's pixel, before the master brightness
vec3 composed(uvec2 w, vec4 t) {
    vec3 c = rgb6(w.x);
    uint mode = w.x >> 24 & 3u;
    if (t.a != 0.0) {
        if (mode == 1u) {
            c = (w.x & (1u << 26)) != 0u ? floor((t.rgb * (t.a + 1.0) + c * (31.0 - t.a)) * 0.03125) : t.rgb;
            uint bm = w.y >> 21 & 3u;
            float evy = float(w.y >> 16 & 31u);
            if (bm == 2u) c = brighter(c, evy);
            else if (bm == 3u) c = darker(c, evy);
        } else if (mode == 2u) {
            c = min(floor((c * float(w.y & 31u) + t.rgb * float(w.y >> 8 & 31u) + 8.0) * 0.0625), 63.0);
        }
    }
    return c;
}

// the pixel at `ds` of the upper (0) or the lower screen
vec3 screen(int scr, vec2 ds) {
    bool upper = scr == 0;
    ivec2 p = ivec2(ds) + ivec2(0, upper ? 0 : 192);
    uvec2 w = texelFetch(u_words, p, 0).rg;
    uint mode = w.x >> 24 & 3u;
    vec3 c = rgb6(w.x);
    if (mode == 3u) {
        // a captured pixel: the same place in the picture it was captured from, with all its 6 bits a colour. (A capture has
        // 5: a screen shown live and captured in turn would be a step lighter and darker, 30 times a second)
        uint slot = w.y >> 16 & 3u;
        if ((u_kept >> slot & 1) != 0) {
            ivec2 at = ivec2(w.y & 255u, w.y >> 8 & 255u);
            vec2 in_it = vec2(at) + fract(ds);
            vec2 uv = vec2(in_it.x / 256.0, 1.0 - in_it.y / 192.0);
            vec4 t = sampled(slot == 0u ? texture(u_kept0, uv) : slot == 1u ? texture(u_kept1, uv) : texture(u_kept2, uv));
            if ((w.y & 0x40000u) != 0u) c = t.a != 0.0 ? t.rgb : c;    // the 3D alone was captured
            else c = composed(texelFetch(u_kept_words, at + ivec2(0, int(slot) * 192), 0).rg, t);
        }
    } else if (upper == (u_atop != 0) && mode != 0u) {                 // (engine A's)
        c = composed(w, sampled(texture(u_3d, vec2(ds.x / 256.0, 1.0 - ds.y / 192.0))));
    }
    uint mm = w.y >> 24 & 3u;
    if (mm != 0u) {
        float mf = float(w.y >> 26 & 31u);
        c = mm == 1u ? brighter(c, mf) : mm == 2u ? darker(c, mf) : c;
    }
    vec3 seen = (c * 4.0 + floor(c * 0.0625)) / 255.0;                 // (6 bits to 8)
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
    vec2 at = vec2(0.0), size = vec2(1.0);
    for (int i = 0; i < 2; ++i) {
        vec4 r = u_rect[i];
        vec2 q = px - r.xy;
        if (q.x >= 0.0 && q.y >= 0.0 && q.x < r.z && q.y < r.w) { scr = i; at = q; size = r.zw; }
    }
    // (no return from the middle: fog_fsh.glsl says why)
    vec3 seen = vec3(0.0);
    if (scr >= 0) seen = screen(scr, at / size * vec2(256.0, 192.0));
    o_col = vec4(seen, 1.0);
}
