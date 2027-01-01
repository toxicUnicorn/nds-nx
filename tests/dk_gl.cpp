// The Switch's renderer itself (platform/switch/display_dk.cpp, its shaders with it) run on the PC: the deko3d calls its 3D
// makes, done with OpenGL 4.5 at once, in order, with no window (EGL's surfaceless platform; Mesa's llvmpipe will do).
//   dk_gl SHADERS {JOB.3d SCALE OUT.rgba}...
//   dk_gl SHADERS order STEPS [K]
// DK_GL_WORDS: the room for the decoded textures (platform/switch/decoded.h), in words; 0: none is.
// t among STEPS: from here on each 3D has twelve textures, others in each, and there is room for those of a few lists. What a
// list reads must be as it was when the list was written until the GPU is done with it: "written over" else. At the end:
// "read N lists, M older": so many lists were watched, and so many polygons found no room. T: the same, but the display
// forgets which lists are out (a fault: it must be seen).
// JOB.3d: a 3D job as gx_dump_job saves it. OUT.rgba: 256x192 times SCALE, 8 bits a component, top row first. For each:
// "job N shaded S passed P drawn V covered C decoded D older O": the fragments the shader ran for and those that passed (as this OpenGL counts them:
// llvmpipe leaves out what the shader throws away), the vertices of all its draws, and the DS's pixels its
// triangles cover, hidden ones and all. decoded: polygons drawn from a decoded texture; older: those whose texture had no room or no time.
//
// STEPS: what a game's frames ask of the display, a letter each: v a picture for the screen (VBlank), l line 215 with no
// capture expected, L with one, r the 3D read back (a capture). It says what the GPU is given, in order: "one N" the 3D of
// step N's job at the DS's size, "view N" its picture for the screen, "show" that picture's present; "wait" where the CPU
// waits for a list the GPU has not been given, which on the console would be for ever; "lost" a list written over before it
// was given; "twice" one given again; "another" an image presented that is not the last list's, or again.
// And the GPU's memory: k is a picture for the screen that the game captured, 1 to 5 the 3D's scale chosen in the menu, c the
// display closed. "closed, N blocks made, M left": M not given back before the device went; "in use" where one is given back
// while the GPU may still be at work, "again" one that is not there. K: the K-th block made is never given back (a fault).
// f: the GPU is stopped by the console, seen at the next wait for it; F: at the next list it is given. "ended by deko3d":
// a call after that, which ends the program there on the console.
// STEPS "!": closed while it was still being opened, two blocks made. "none": a block or a queue used that is not there.
//
// Only what the 3D uses is here; the rest of display_dk.cpp is compiled and dropped by the linker. What this cannot show:
// uam's shader code, barriers, memory, time. What it can: the vertices, the states, the passes and the shaders' maths.
// (libnx's clock is an ARM instruction: another one here, that stands still)
#define armGetSystemTick libnx_tick
#include <switch.h>
#undef armGetSystemTick
static inline u64 armGetSystemTick() { return 0; }
#define display_open dk_display_open
#define display_frame dk_display_frame
#define display_shot dk_display_shot
#define display_read3d_soon dk_soon
#include "../platform/switch/display_dk.cpp"
#include <GL/glcorearb.h>
#include <array>
#include <cstdarg>
#include <cstdlib>
#include <dlfcn.h>
#include <fstream>
#include <map>
#include <sstream>

Settings g_set;
const char* const kGpuTests[] = {"", "", "", "", "", ""};
void nds_note(const char* f, ...) { va_list a; va_start(a, f); std::vfprintf(stderr, f, a); va_end(a); std::fputc('\n', stderr); }
void nds_once(const char*, uint32_t, const char* f, ...) { va_list a; va_start(a, f); std::vfprintf(stderr, f, a); va_end(a); std::fputc('\n', stderr); }
static void (*g_fatal)();                           // what is done of the game's end (ndskit's g_exit_hook)
void nds_exit_kind(const char* kind) { std::printf("%s\n", kind); }
void nds_out_of_memory() {}
void nds_line(const std::string&) {}
bool nds_at_home() { return true; }
void nds_worker_dead(const char*, const char*) { std::abort(); }
bool g_left_behind;
int g_worker_faulty;                                // (one thread in here: tests/workers.py)
void nds_worker_check_now() {}
void nds_guarded_fault() { throw; }
void nds_fatal(const char* f, ...) { va_list a; va_start(a, f); std::vfprintf(stderr, f, a); va_end(a); std::fputc('\n', stderr); if (g_fatal) g_fatal(); std::exit(1); }

#define GL_ALL(X)                                                                                                             \
    X(PFNGLGETSTRINGPROC, glGetString) X(PFNGLGETERRORPROC, glGetError) X(PFNGLENABLEPROC, glEnable) X(PFNGLDISABLEPROC, glDisable) \
    X(PFNGLENABLEIPROC, glEnablei) X(PFNGLDISABLEIPROC, glDisablei) X(PFNGLVIEWPORTPROC, glViewport) X(PFNGLSCISSORPROC, glScissor) X(PFNGLDEPTHRANGEPROC, glDepthRange) \
    X(PFNGLCLIPCONTROLPROC, glClipControl) X(PFNGLDEPTHFUNCPROC, glDepthFunc) X(PFNGLDEPTHMASKPROC, glDepthMask)               \
    X(PFNGLSTENCILFUNCSEPARATEPROC, glStencilFuncSeparate) X(PFNGLSTENCILOPSEPARATEPROC, glStencilOpSeparate)                 \
    X(PFNGLSTENCILMASKPROC, glStencilMask) X(PFNGLCOLORMASKIPROC, glColorMaski) X(PFNGLBLENDEQUATIONSEPARATEIPROC, glBlendEquationSeparatei) \
    X(PFNGLBLENDFUNCSEPARATEIPROC, glBlendFuncSeparatei) X(PFNGLDRAWARRAYSPROC, glDrawArrays) X(PFNGLCREATESHADERPROC, glCreateShader) \
    X(PFNGLSHADERSOURCEPROC, glShaderSource) X(PFNGLCOMPILESHADERPROC, glCompileShader) X(PFNGLGETSHADERIVPROC, glGetShaderiv) \
    X(PFNGLGETSHADERINFOLOGPROC, glGetShaderInfoLog) X(PFNGLCREATEPROGRAMPROC, glCreateProgram) X(PFNGLATTACHSHADERPROC, glAttachShader) \
    X(PFNGLLINKPROGRAMPROC, glLinkProgram) X(PFNGLGETPROGRAMIVPROC, glGetProgramiv) X(PFNGLGETPROGRAMINFOLOGPROC, glGetProgramInfoLog) \
    X(PFNGLUSEPROGRAMPROC, glUseProgram) X(PFNGLCREATEBUFFERSPROC, glCreateBuffers) X(PFNGLDELETEBUFFERSPROC, glDeleteBuffers) X(PFNGLNAMEDBUFFERDATAPROC, glNamedBufferData) \
    X(PFNGLBINDBUFFERBASEPROC, glBindBufferBase) X(PFNGLCREATEVERTEXARRAYSPROC, glCreateVertexArrays) X(PFNGLBINDVERTEXARRAYPROC, glBindVertexArray) \
    X(PFNGLVERTEXARRAYVERTEXBUFFERPROC, glVertexArrayVertexBuffer) X(PFNGLENABLEVERTEXARRAYATTRIBPROC, glEnableVertexArrayAttrib) \
    X(PFNGLDISABLEVERTEXARRAYATTRIBPROC, glDisableVertexArrayAttrib) X(PFNGLVERTEXARRAYATTRIBFORMATPROC, glVertexArrayAttribFormat) \
    X(PFNGLVERTEXARRAYATTRIBIFORMATPROC, glVertexArrayAttribIFormat) X(PFNGLVERTEXARRAYATTRIBBINDINGPROC, glVertexArrayAttribBinding) \
    X(PFNGLCREATETEXTURESPROC, glCreateTextures) X(PFNGLDELETETEXTURESPROC, glDeleteTextures) X(PFNGLTEXTURESUBIMAGE2DPROC, glTextureSubImage2D) X(PFNGLTEXTURESTORAGE2DPROC, glTextureStorage2D) \
    X(PFNGLTEXTUREPARAMETERIPROC, glTextureParameteri) X(PFNGLBINDTEXTUREUNITPROC, glBindTextureUnit) X(PFNGLGETTEXTUREIMAGEPROC, glGetTextureImage) \
    X(PFNGLCREATEFRAMEBUFFERSPROC, glCreateFramebuffers) X(PFNGLNAMEDFRAMEBUFFERTEXTUREPROC, glNamedFramebufferTexture)       \
    X(PFNGLNAMEDFRAMEBUFFERDRAWBUFFERSPROC, glNamedFramebufferDrawBuffers) X(PFNGLBINDFRAMEBUFFERPROC, glBindFramebuffer)     \
    X(PFNGLCHECKNAMEDFRAMEBUFFERSTATUSPROC, glCheckNamedFramebufferStatus) X(PFNGLCLEARNAMEDFRAMEBUFFERFVPROC, glClearNamedFramebufferfv) \
    X(PFNGLCLEARNAMEDFRAMEBUFFERIVPROC, glClearNamedFramebufferiv) X(PFNGLGENQUERIESPROC, glGenQueries) X(PFNGLBEGINQUERYPROC, glBeginQuery) \
    X(PFNGLENDQUERYPROC, glEndQuery) X(PFNGLGETQUERYOBJECTUI64VPROC, glGetQueryObjectui64v) X(PFNGLPIXELSTOREIPROC, glPixelStorei) \
    X(PFNGLPOLYGONOFFSETPROC, glPolygonOffset) X(PFNGLDELETEQUERIESPROC, glDeleteQueries)
#define X(T, n) static T n;
GL_ALL(X)
#undef X

// ---- OpenGL, with no window ---------------------------------------------------------------------------------
static bool open_gl() {
    void* e = dlopen("libEGL.so.1", RTLD_NOW);
    if (!e) return false;
    auto of = (void* (*)(const char*))dlsym(e, "eglGetProcAddress");
    auto display = (void* (*)(int, void*, const int*))of("eglGetPlatformDisplayEXT");
    if (!display) return false;
    void* d = display(0x31DD, nullptr, nullptr);     // EGL_PLATFORM_SURFACELESS_MESA
    int a, b;
    if (!((unsigned (*)(void*, int*, int*))dlsym(e, "eglInitialize"))(d, &a, &b)) return false;
    ((unsigned (*)(unsigned))dlsym(e, "eglBindAPI"))(0x30A2);
    const int at[] = {0x3098, 4, 0x30FB, 5, 0x30FD, 1, 0x3038};    // 4.5, core
    void* c = ((void* (*)(void*, void*, void*, const int*))dlsym(e, "eglCreateContext"))(d, nullptr, nullptr, at);
    if (!c || !((unsigned (*)(void*, void*, void*, void*))dlsym(e, "eglMakeCurrent"))(d, nullptr, nullptr, c)) return false;
#define X(T, n) if (!(n = (T)of(#n))) return false;
    GL_ALL(X)
#undef X
    return true;
}

static std::string source(const std::string& folder, const char* name, const char* with = nullptr) {
    std::ifstream f(folder + "/" + name + ".glsl");
    std::stringstream s;
    s << f.rdbuf();
    std::string t = s.str();
    const size_t v = t.find("#version 460");         // (Mesa's llvmpipe has 4.5; nothing of 4.6 is used)
    if (v == std::string::npos) nds_fatal("%s/%s.glsl: not there", folder.c_str(), name);
    return t.replace(v, 12, std::string("#version 450") + (with ? with : ""));
}
static GLuint compiled(GLenum type, const std::string& text, const char* name) {
    GLuint s = glCreateShader(type);
    const char* t = text.c_str();
    glShaderSource(s, 1, &t, nullptr);
    glCompileShader(s);
    GLint ok = 0;
    glGetShaderiv(s, GL_COMPILE_STATUS, &ok);
    char log[4096] = "";
    glGetShaderInfoLog(s, sizeof log, nullptr, log);
    if (!ok) nds_fatal("%s: %s", name, log);
    return s;
}
static std::map<const DkShader*, GLuint> g_shaders;

// ---- deko3d's calls -------------------------------------------------------------------------------------------
// A memory block is the CPU's memory, an address on the GPU the same address. A buffer is copied as it is bound: whatever
// display_dk.cpp binds is written by then.
struct Img { GLuint tex; GLenum format; uint32_t w, h; };
static_assert(sizeof(Img) <= sizeof(DkImage));
static Img& of(const DkImage* i) { return *(Img*)i; }
struct Lay { DkImageFormat format; uint32_t w, h; };
static struct {
    GLuint fbo, vao, program;
    bool depth_alone = false;                         // no fragment shader bound
    DkDepthStencilState ds = [] { DkDepthStencilState s; dkDepthStencilStateDefaults(&s); return s; }();
    uint32_t write = 0xFF, ref = 0, mask = 0xFF;
    DkGpuAddr corners = 0;                          // buffer 0: each vertex begins with its place on the screen
    std::vector<DkVtxAttribState> attribs;
    std::vector<DkVtxBufferState> buffers;
    std::vector<GLuint> dead;
} G;
static std::map<uint32_t, GLuint> g_described;       // the image descriptors

static GLuint buffer(DkGpuAddr a, uint32_t size) {
    GLuint b;
    glCreateBuffers(1, &b);
    glNamedBufferData(b, size, (const void*)a, GL_STATIC_DRAW);
    return b;
}
static GLenum compare(DkCompareOp op) { return GL_NEVER + (op - DkCompareOp_Never); }
static GLenum stencil_op(DkStencilOp op) {
    static const GLenum k[] = {0, GL_KEEP, GL_ZERO, GL_REPLACE, GL_INCR, GL_DECR, GL_INVERT, GL_INCR_WRAP, GL_DECR_WRAP};
    return k[op];
}
static void on(GLenum what, bool yes) { yes ? glEnable(what) : glDisable(what); }

extern "C" {
static std::map<DkMemBlock, int> g_blocks;           // those there are, each with its number
static int g_blocks_made, g_block_kept;
static bool g_working;                              // the GPU was given something since it was last waited for
DkMemBlock dkMemBlockCreate(DkMemBlockMaker const* m) {
    DkMemBlock b = (DkMemBlock)m->storage;          // (the display's own memory: tests/render.py holds it to asking deko3d for none)
    if (!b || (uintptr_t)b % 0x1000 || m->size % 0x1000) { std::printf("none\n"); std::exit(1); }
    g_blocks[b] = ++g_blocks_made;
    return b;
}
void dkMemBlockDestroy(DkMemBlock m) {
    auto b = g_blocks.find(m);
    if (b == g_blocks.end()) { std::printf("again\n"); return; }
    if (g_working) std::printf("in use\n");
    if (b->second == g_block_kept) return;
    g_blocks.erase(b);
}
void* dkMemBlockGetCpuAddr(DkMemBlock m) { if (!m) std::printf("none\n"); return m; }
DkResult dkMemBlockFlushCpuCache(DkMemBlock, uint32_t, uint32_t) { return DkResult_Success; }
DkGpuAddr dkMemBlockGetGpuAddr(DkMemBlock m) { return (DkGpuAddr)m; }
void dkImageLayoutInitialize(DkImageLayout* l, DkImageLayoutMaker const* m) { *(Lay*)l = {m->format, m->dimensions[0], m->dimensions[1]}; }
uint64_t dkImageLayoutGetSize(DkImageLayout const*) { return 0x1000; }
uint32_t dkImageLayoutGetAlignment(DkImageLayout const*) { return 0x200; }
void dkImageInitialize(DkImage* i, DkImageLayout const* l, DkMemBlock, uint32_t) {
    const Lay& L = *(const Lay*)l;
    Img& I = of(i);
    I = {0, L.format == DkImageFormat_ZF32_X24S8 ? (GLenum)GL_DEPTH32F_STENCIL8 : L.format == DkImageFormat_RG32_Uint ? (GLenum)GL_RG32UI : (GLenum)GL_RGBA8, L.w, L.h};
    glCreateTextures(GL_TEXTURE_2D, 1, &I.tex);
    glTextureStorage2D(I.tex, 1, I.format, L.w, L.h);
    for (GLenum p : {GL_TEXTURE_MIN_FILTER, GL_TEXTURE_MAG_FILTER}) glTextureParameteri(I.tex, p, GL_NEAREST);
}
void dkImageDescriptorInitialize(DkImageDescriptor* d, DkImageView const* v, bool, bool) {
    g_described[(uint32_t)(((uint8_t*)d - (uint8_t*)b_data.cpu(desc_img_off)) / sizeof(DkImageDescriptor))] = of(v->pImage).tex;
}
static int g_reports, g_barriers;
void dkCmdBufBarrier(DkCmdBuf, DkBarrier, uint32_t) { ++g_barriers;}
void dkCmdBufReportCounter(DkCmdBuf, DkCounter, DkGpuAddr) { ++g_reports; }
void dkCmdBufBindRenderTargets(DkCmdBuf, DkImageView const* const* c, uint32_t n, DkImageView const* d) {
    GLenum to[4];
    for (uint32_t i = 0; i < 4; ++i) {
        glNamedFramebufferTexture(G.fbo, GL_COLOR_ATTACHMENT0 + i, i < n ? of(c[i]->pImage).tex : 0, 0);
        to[i] = i < n ? GL_COLOR_ATTACHMENT0 + i : GL_NONE;
    }
    glNamedFramebufferTexture(G.fbo, GL_DEPTH_STENCIL_ATTACHMENT, d ? of(d->pImage).tex : 0, 0);
    glNamedFramebufferDrawBuffers(G.fbo, 4, to);
    glBindFramebuffer(GL_FRAMEBUFFER, G.fbo);
    if (glCheckNamedFramebufferStatus(G.fbo, GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE) nds_fatal("the framebuffer is not complete");
}
void dkCmdBufSetViewports(DkCmdBuf, uint32_t, DkViewport const v[], uint32_t) {
    glViewport((GLint)v->x, (GLint)v->y, (GLsizei)v->width, (GLsizei)v->height);
    // (the device's depth is -1..1: near -1 and far 1 leave a position's depth as it is, which OpenGL has as a mode)
    if (v->near == -1 && v->far == 1) glClipControl(GL_LOWER_LEFT, GL_ZERO_TO_ONE);
    else if (v->near == 0 && v->far == 1) glClipControl(GL_LOWER_LEFT, GL_NEGATIVE_ONE_TO_ONE);
    else nds_fatal("a depth range not known here: %g to %g", v->near, v->far);
}
static uint64_t g_boxes;                            // how often a box was set to draw in, the whole picture among them
void dkCmdBufSetScissors(DkCmdBuf, uint32_t, DkScissor const s[], uint32_t) { ++g_boxes; glEnable(GL_SCISSOR_TEST); glScissor((GLint)s->x, (GLint)s->y, (GLsizei)s->width, (GLsizei)s->height); }
void dkCmdBufClearColor(DkCmdBuf, uint32_t id, uint32_t mask, const void* c) {
    for (int k = 0; k < 4; ++k) (void)mask;
    glColorMaski(id, 1, 1, 1, 1);
    glClearNamedFramebufferfv(G.fbo, GL_COLOR, (GLint)id, (const float*)c);
}
void dkCmdBufClearDepthStencil(DkCmdBuf, bool depth, float d, uint8_t mask, uint8_t s) {
    glDepthMask(1);
    glStencilMask(mask);
    if (depth) glClearNamedFramebufferfv(G.fbo, GL_DEPTH, 0, &d);
    const GLint v = s;
    if (mask) glClearNamedFramebufferiv(G.fbo, GL_STENCIL, 0, &v);
}
void dkCmdBufBindShaders(DkCmdBuf, uint32_t, DkShader const* const s[], uint32_t n) {
    static std::map<std::pair<GLuint, GLuint>, GLuint> made;
    const GLuint f = n > 1 ? g_shaders.at(s[1]) : 0;     // (none: the depth alone)
    GLuint& p = made[{g_shaders.at(s[0]), f}];
    if (!p) {
        p = glCreateProgram();
        glAttachShader(p, g_shaders.at(s[0]));
        if (f) glAttachShader(p, f);
        glLinkProgram(p);
        GLint ok = 0;
        glGetProgramiv(p, GL_LINK_STATUS, &ok);
        char log[2048] = "";
        glGetProgramInfoLog(p, sizeof log, nullptr, log);
        if (!ok) nds_fatal("the shaders do not link: %s", log);
    }
    glUseProgram(p);
    G.depth_alone = !f;
}
void dkCmdBufBindUniformBuffers(DkCmdBuf, DkStage, uint32_t first, DkBufExtents const b[], uint32_t n) {
    for (uint32_t i = 0; i < n; ++i) glBindBufferBase(GL_UNIFORM_BUFFER, first + i, buffer(b[i].addr, b[i].size));
}
void dkCmdBufBindStorageBuffers(DkCmdBuf, DkStage, uint32_t first, DkBufExtents const b[], uint32_t n) {
    static std::map<uint32_t, GLuint> bound;         // (the one before is given back: they are megabytes)
    for (uint32_t i = 0; i < n; ++i) {
        GLuint& was = bound[first + i];
        glDeleteBuffers(1, &was);
        glBindBufferBase(GL_SHADER_STORAGE_BUFFER, first + i, was = buffer(b[i].addr, b[i].size));
    }
}
void dkCmdBufBindTextures(DkCmdBuf, DkStage, uint32_t first, DkResHandle const h[], uint32_t n) {
    for (uint32_t i = 0; i < n; ++i) glBindTextureUnit(first + i, g_described.at(h[i] & 0xFFFFF));
}
void dkCmdBufBindRasterizerState(DkCmdBuf, DkRasterizerState const* r) {
    if (r->cullMode != DkFace_None) nds_fatal("culling: not known here");
    glDisable(GL_CULL_FACE);
    on(GL_DEPTH_CLAMP, r->depthClampEnable);
    on(GL_POLYGON_OFFSET_FILL, r->depthBiasEnableMask & DkPolygonFlag_Fill);
}
void dkCmdBufSetDepthBias(DkCmdBuf, float constant, float, float slope) { glPolygonOffset(slope, constant); }
void dkCmdBufBindDepthStencilState(DkCmdBuf, DkDepthStencilState const* s) { G.ds = *s; }
void dkCmdBufSetStencil(DkCmdBuf, DkFace, uint8_t write, uint8_t ref, uint8_t mask) { G.write = write; G.ref = ref; G.mask = mask; }
void dkCmdBufBindColorState(DkCmdBuf, DkColorState const* c) {
    for (uint32_t i = 0; i < 2; ++i) (c->blendEnableMask >> i & 1) ? glEnablei(GL_BLEND, i) : glDisablei(GL_BLEND, i);
}
void dkCmdBufBindColorWriteState(DkCmdBuf, DkColorWriteState const* c) {
    for (uint32_t i = 0; i < 2; ++i) { const uint32_t m = c->masks >> i * 4; glColorMaski(i, m & 1, m >> 1 & 1, m >> 2 & 1, m >> 3 & 1); }
}
void dkCmdBufBindBlendStates(DkCmdBuf, uint32_t first, DkBlendState const b[], uint32_t n) {
    static const GLenum op[] = {0, GL_FUNC_ADD, GL_FUNC_SUBTRACT, GL_FUNC_REVERSE_SUBTRACT, GL_MIN, GL_MAX};
    static const GLenum f[] = {0, GL_ZERO, GL_ONE, GL_SRC_COLOR, GL_ONE_MINUS_SRC_COLOR, GL_SRC_ALPHA, GL_ONE_MINUS_SRC_ALPHA, GL_DST_ALPHA, GL_ONE_MINUS_DST_ALPHA};
    for (uint32_t i = 0; i < n; ++i) {
        glBlendEquationSeparatei(first + i, op[b[i].colorBlendOp], op[b[i].alphaBlendOp]);
        glBlendFuncSeparatei(first + i, f[b[i].srcColorBlendFactor], f[b[i].dstColorBlendFactor], f[b[i].srcAlphaBlendFactor], f[b[i].dstAlphaBlendFactor]);
    }
}
void dkCmdBufBindVtxAttribState(DkCmdBuf, DkVtxAttribState const a[], uint32_t n) { G.attribs.assign(a, a + n); }
void dkCmdBufBindVtxBufferState(DkCmdBuf, DkVtxBufferState const b[], uint32_t n) { G.buffers.assign(b, b + n); }
void dkCmdBufBindVtxBuffers(DkCmdBuf, uint32_t first, DkBufExtents const b[], uint32_t n) {
    for (uint32_t i = 0; i < n; ++i) {
        const GLuint v = buffer(b[i].addr, b[i].size);
        if (first + i == 0) G.corners = b[i].addr;
        glVertexArrayVertexBuffer(G.vao, first + i, v, 0, (GLsizei)G.buffers.at(first + i).stride);
    }
}
static uint64_t g_drawn;                            // vertices
// The two counts of a job, stopped for a draw with no fragment shader and taken up again.
static std::vector<std::array<GLuint, 2>> g_counts;
static bool g_counting;
static void count_on(bool on) {
    static const GLenum what[2] = {GL_FRAGMENT_SHADER_INVOCATIONS, GL_SAMPLES_PASSED};
    if (on == g_counting) return;
    g_counting = on;
    if (on) { g_counts.push_back({}); glGenQueries(2, g_counts.back().data()); }
    for (int i = 0; i < 2; ++i) if (on) glBeginQuery(what[i], g_counts.back()[(size_t)i]); else glEndQuery(what[i]);
}
static std::array<uint64_t, 2> counted() {
    std::array<uint64_t, 2> n{};
    count_on(false);
    for (auto& q : g_counts) for (size_t i = 0; i < 2; ++i) { uint64_t c = 0; glGetQueryObjectui64v(q[i], GL_QUERY_RESULT, &c); n[i] += c; }
    for (auto& q : g_counts) glDeleteQueries(2, q.data());
    g_counts.clear();
    return n;
}
static double g_covered;
void dkCmdBufDraw(DkCmdBuf, DkPrimitive prim, uint32_t count, uint32_t, uint32_t first, uint32_t) {
    g_drawn += count;
    if (prim == DkPrimitive_Triangles && !G.attribs.empty())
        for (uint32_t k = first; k + 2 < first + count; k += 3) {
            auto at = [&](uint32_t i) { return (const float*)((const uint8_t*)G.corners + (size_t)(k + i) * G.buffers.at(0).stride); };
            const float *a = at(0), *b = at(1), *c = at(2);
            g_covered += std::fabs((double)(b[0] - a[0]) * (c[1] - a[1]) - (double)(c[0] - a[0]) * (b[1] - a[1])) / 2;
        }
    for (GLuint i = 0; i < 16; ++i) {
        if (i >= G.attribs.size() || G.attribs[i].isFixed) { glDisableVertexArrayAttrib(G.vao, i); continue; }
        const DkVtxAttribState& a = G.attribs[i];
        const GLint n = a.size == DkVtxAttribSize_4x32 ? 4 : a.size == DkVtxAttribSize_3x32 ? 3 : a.size == DkVtxAttribSize_2x32 ? 2 : 1;
        glEnableVertexArrayAttrib(G.vao, i);
        if (a.type == DkVtxAttribType_Uint) glVertexArrayAttribIFormat(G.vao, i, n, GL_UNSIGNED_INT, a.offset);
        else glVertexArrayAttribFormat(G.vao, i, n, GL_FLOAT, 0, a.offset);
        glVertexArrayAttribBinding(G.vao, i, a.bufferId);
    }
    const DkDepthStencilState& s = G.ds;
    // (OpenGL writes no depth where it tests none; deko3d's way is the same hardware's)
    on(GL_DEPTH_TEST, s.depthTestEnable);
    glDepthMask(s.depthWriteEnable);
    glDepthFunc(compare(s.depthCompareOp));
    on(GL_STENCIL_TEST, s.stencilTestEnable);
    glStencilMask(G.write);
    glStencilFuncSeparate(GL_FRONT, compare(s.stencilFrontCompareOp), (GLint)G.ref, G.mask);
    glStencilFuncSeparate(GL_BACK, compare(s.stencilBackCompareOp), (GLint)G.ref, G.mask);
    glStencilOpSeparate(GL_FRONT, stencil_op(s.stencilFrontFailOp), stencil_op(s.stencilFrontDepthFailOp), stencil_op(s.stencilFrontPassOp));
    glStencilOpSeparate(GL_BACK, stencil_op(s.stencilBackFailOp), stencil_op(s.stencilBackDepthFailOp), stencil_op(s.stencilBackPassOp));
    count_on(!G.depth_alone);                      // (with no fragment shader none is run, whatever this OpenGL counts)
    glDrawArrays((GLenum)prim, (GLint)first, (GLsizei)count);
}
}

// ---- a job from its file (gx.cpp, gx_dump_job) ------------------------------------------------------------------
struct Reader {
    std::string b;
    size_t at = 0;
    template <class T> T get() {
        T v{};
        if (at + sizeof(T) > b.size()) nds_fatal("a job cut short");
        std::memcpy(&v, &b[at], sizeof(T));
        at += sizeof(T);
        return v;
    }
};
static Render3dJob load(const char* path) {
    std::ifstream f(path, std::ios::binary);
    std::stringstream s;
    s << f.rdbuf();
    Reader in{s.str()};
    if (in.b.compare(0, 8, std::string("NDS3D2\0\0", 8))) nds_fatal("%s: not a 3D job", path);
    in.at = 8;
    Render3dJob J;
    J.valid = true;
    J.verts.resize(in.get<uint32_t>());
    J.polys.resize(in.get<uint32_t>());
    J.disp3dcnt = in.get<uint16_t>(); J.wbuffer = in.get<uint8_t>(); J.clear_color = in.get<uint32_t>();
    J.clear_depth = in.get<uint16_t>(); J.clrimage_offset = in.get<uint16_t>(); J.alpha_ref = in.get<uint8_t>();
    for (auto& e : J.edge) e = in.get<uint16_t>();
    J.fog_color = in.get<uint32_t>(); J.fog_offset = in.get<uint16_t>();
    for (auto& t : J.fog_table) t = in.get<uint8_t>();
    for (auto& t : J.toon) t = in.get<uint16_t>();
    for (GxVertex& v : J.verts) {
        v.x = in.get<int32_t>(); v.y = in.get<int32_t>(); v.z = in.get<int32_t>(); v.w = in.get<int32_t>();
        v.ix = in.get<int16_t>(); v.iy = in.get<int16_t>();
        v.r = in.get<float>(); v.g = in.get<float>(); v.b = in.get<float>(); v.s = in.get<float>(); v.t = in.get<float>();
        // the exact position is not in the file: worked out for a viewport of the whole screen, else the rounded one
        const double w = std::max(v.w, 1), x = (v.x + w) * 256 / (w * 2), y = (-v.y + w) * 192 / (w * 2);
        const bool whole = std::fabs(x - v.ix) <= 1.01 && std::fabs(y - v.iy) <= 1.01;
        v.sx = whole ? (float)x : v.ix;
        v.sy = whole ? (float)y : v.iy;
    }
    for (GxPoly& p : J.polys) {
        p.first = in.get<uint32_t>(); p.n = in.get<uint32_t>(); p.attr = in.get<uint32_t>(); p.tex = in.get<uint32_t>(); p.pal = in.get<uint32_t>();
        p.translucent = in.get<uint8_t>(); p.front = in.get<uint8_t>(); p.sortkey = 0;
        if ((size_t)p.first + p.n > J.verts.size()) nds_fatal("%s: a polygon with no vertices", path);
    }
    J.tex.assign(in.b.begin() + (long)in.at, in.b.begin() + (long)in.at + 0x80000);
    J.texpal.assign(in.b.begin() + (long)in.at + 0x80000, in.b.begin() + (long)in.at + 0x98000);
    return J;
}

// ---- the order of the lists ---------------------------------------------------------------------------------------
Gpu2dFrame g_2d;
uint64_t g_2d_wait_ns, g_capture_ns;
static Render3dJob g_now;
const Render3dJob& gx_job() { return g_now; }
static bool g_atop = true;
bool gpu2d_top_is_a() { return g_atop; }
static int g_keep = -1;                             // the slot the frame's capture is kept in
int gpu2d_keep() { return g_keep; }
const uint32_t* gpu2d_keep_words() { return nullptr; }
void gpu2d_kept(int) {}
void (*g_job_hook)();
void (*g_lines_hook)();
uint8_t g_io[2][0x2000];
void gpu2d_keeps_lost() {}
void gpu2d_threads(int) {}
void gx_deferred(bool, uint32_t) {}
bool gx_is_deferred() { return false; }
uint64_t nds_vblanks() { return g_now.serial; }
bool g_perf;
uint64_t g_perf_at;
std::string nds_perf_report() { return ""; }
// a slot's list as it is now: whose job, the screen's image it was given to draw into, and whether the GPU has it
struct List { uint64_t job; int image = -1; bool given = false, shown = false; };
static std::map<const DkFence*, List> g_lists;
static const DkFence* g_signalled;                  // the list being written ends with this one
static const DkFence* g_writing;
static const DkFence* g_last;                       // ... and the last one given
static char g_stops;                                // the GPU stopped: f at the next wait, F at the next list given; ! it is
extern "C" Result __real_nvGpuChannelGetErrorNotification(NvGpuChannel*, NvNotification* n) { *n = {0, 31, 0, 0xFFFF}; return 0; }
extern "C" {                                        // (only for a picture's thread that does not end: there is none in here)
void svcExitProcess(void) { std::exit(1); }
}
extern "C" void __real_diagAbortWithResult(Result) { std::printf("deko3d's own end\n"); std::exit(1); }
extern "C" Result __real_nvGpuChannelGetErrorInfo(NvGpuChannel*, NvError* e) { *e = {1, {0x11, 0x01, 0x23456789, 2}}; return 0; }
static void stops(char at) {                        // (deko3d asks the console then: Queue::checkError)
    if (g_stops != at) return;
    g_stops = '!';
    NvNotification n;
    NvError e;
    __wrap_nvGpuChannelGetErrorNotification(nullptr, &n);
    __wrap_nvGpuChannelGetErrorInfo(nullptr, &e);
}
// What the lists not done yet read of the decoded textures, and what stood there. A list is known by its number (Slot).
struct Reading { uint32_t at; std::vector<uint32_t> was; };
static std::map<uint64_t, std::vector<Reading>> g_reading;
static std::vector<uint64_t> g_order;               // the numbers of the lists given and not done, in the queue's order
static char g_textured;                             // t or T
static int g_read;
static const uint32_t* decoded_words() { return (const uint32_t*)b_tex.cpu(0); }
static void still_there() {
    for (auto& [number, all] : g_reading) for (const Reading& r : all)
        if (!std::equal(r.was.begin(), r.was.end(), decoded_words() + r.at)) { std::printf("written over\n"); all.clear(); break; }
}
static void done_to(const DkFence* f) {             // the GPU has done this list, and all given before it (null: all)
    if (!g_textured) return;
    still_there();
    uint64_t n = 0;
    for (const Slot& S : slots) if (&S.fence == f) n = S.number;
    if (f && std::find(g_order.begin(), g_order.end(), n) == g_order.end()) return;
    while (!g_order.empty()) {
        const uint64_t first = g_order.front();
        g_order.erase(g_order.begin());
        g_reading.erase(first);
        if (first == n) break;
    }
}
static uint64_t g_number;                           // the last list looked at
static void watch() {                               // after a step: the lists written in it
    if (!g_textured) return;
    still_there();
    std::vector<uint64_t> fresh;
    for (const Slot& S : slots) if (S.number > g_number) fresh.push_back(S.number);
    for (uint64_t n : fresh) {
        g_number = std::max(g_number, n);
        std::vector<Reading> all;
        g_decoded.drawn_by(n, [&](uint32_t at, uint32_t c) { all.push_back({at, {decoded_words() + at, decoded_words() + at + c}}); });
        if (all.empty()) continue;
        ++g_read;
        g_reading[n] = std::move(all);
    }
}
static void used() { if (g_stops == '!') std::printf("ended by deko3d\n"); }     // (what its release build does then)
extern "C" {
void dkCmdBufClear(DkCmdBuf c) {                    // (order() gives each slot itself for its command buffer)
    g_writing = &((Slot*)c)->fence;
    if (auto l = g_lists.find(g_writing); l != g_lists.end() && !l->second.given) std::printf("lost\n");
    g_lists[g_writing] = {g_now.serial};
}
void dkCmdBufAddMemory(DkCmdBuf, DkMemBlock, uint32_t, uint32_t) {}
void dkCmdBufCopyImageToBuffer(DkCmdBuf, DkImageView const*, DkImageRect const*, DkCopyBuf const*, uint32_t) {}
void dkCmdBufCopyBufferToImage(DkCmdBuf, DkCopyBuf const* b, DkImageView const* v, DkImageRect const* r, uint32_t) {
    if (of(v->pImage).format == GL_RG32UI)              // (the 2D's words; the overlay is not looked at here)
        glTextureSubImage2D(of(v->pImage).tex, 0, (GLint)r->x, (GLint)r->y, (GLsizei)r->width, (GLsizei)r->height, GL_RG_INTEGER, GL_UNSIGNED_INT, (const void*)b->addr);
}
void dkCmdBufCopyImage(DkCmdBuf, DkImageView const*, DkImageRect const*, DkImageView const*, DkImageRect const*, uint32_t) {}
void dkCmdBufSignalFence(DkCmdBuf, DkFence* f, bool) { g_signalled = f; }
DkCmdList dkCmdBufFinishList(DkCmdBuf) { return 1; }
bool dkQueueIsInErrorState(DkQueue) { return g_stops == '!'; }
void dkQueueSubmitCommands(DkQueue, DkCmdList) {
    used();
    stops('F');
    g_last = g_signalled;
    g_working = true;
    List& l = g_lists.at(g_last);
    std::printf("%s %llu\n", l.given ? "twice" : g_last == &slots[kSlots].fence ? "one" : "view", (unsigned long long)l.job);
    l.given = true;
    for (const Slot& S : slots) if (&S.fence == g_last) g_order.push_back(S.number);
}
void dkQueueFlush(DkQueue) { used(); }
void dkQueueWaitIdle(DkQueue q) { done_to(nullptr); if (!q) std::printf("none\n"); g_working = false; stops('f'); }
void dkQueueDestroy(DkQueue q) { if (!q) std::printf("none\n"); }
void dkCmdBufDestroy(DkCmdBuf) {}
void dkDeviceDestroy(DkDevice) { std::printf("closed, %d blocks made, %d left\n", g_blocks_made, (int)g_blocks.size()); }
DkSwapchain dkSwapchainCreate(DkSwapchainMaker const*) { return (DkSwapchain)&g_now; }
void dkSwapchainDestroy(DkSwapchain) {}
void dkSwapchainSetSwapInterval(DkSwapchain, uint32_t) {}
NWindow* nwindowGetDefault() { return nullptr; }
AppletOperationMode appletGetOperationMode() { return AppletOperationMode_Handheld; }
Result clkrstGetClockRate(ClkrstSession*, u32* hz) { *hz = 0; return 0; }     // (none is opened: never asked for)
Result clkrstSetClockRate(ClkrstSession*, u32) { return 0; }
void clkrstCloseSession(ClkrstSession*) {}
void clkrstExit() {}
Result svcSetThreadCoreMask(Handle, s32, u32) { return 0; }
Result svcSetThreadPriority(Handle, u32) { return 0; }
void dkQueuePresentImage(DkQueue, DkSwapchain, int image) {
    used();
    List& l = g_lists.at(g_last);
    std::printf(l.image == image && !l.shown ? "show\n" : "another\n");
    l.shown = true;
}
static int g_taken;
void dkSwapchainAcquireImage(DkSwapchain, int* slot, DkFence*) { used(); g_taken = (g_taken + 1) % kImages; *slot = g_taken; }
void dkCmdBufWaitFence(DkCmdBuf c, DkFence* f) {    // (deko3d keeps the address, and reads it as the list is given: it has to live as long as the slot)
    if (f != &((Slot*)c)->shown) std::printf("a fence that does not stay\n");
    g_lists.at(&((Slot*)c)->fence).image = g_taken;
}
DkResult dkFenceWait(DkFence* f, int64_t) {
    if (!g_lists[f].given) std::printf("wait\n");
    done_to(f);
    stops('f');
    return DkResult_Success;
}
uint64_t dkDeviceGetCurrentTimestamp(DkDevice) { return 0; }
}
// The screens put together (comp_fsh.glsl) of words, a 3D picture and kept ones made up, against the same in whole numbers: the
// shader works in floats. Every pixel of the console's screen; the layout, the engine on top and what is kept go by the seed.
static bool screens(uint32_t seed) {
    uint32_t r = seed * 2654435761u + 1;
    auto any = [&] { r ^= r << 13; r ^= r >> 17; r ^= r << 5; return r; };
    const int k = t_win->scale, W = 256 * k, H = 192 * k;
    // the images: the 3D's 6 bits a colour and 5 of alpha as the renderer leaves them; now and then clear or whole
    auto fill = [&](GLuint t) {
        std::vector<uint8_t> px((size_t)W * H * 4);
        for (size_t i = 0; i < px.size(); i += 4) {
            const uint32_t v = any(), a = v >> 18 & 3 ? v >> 20 & 31 : v >> 20 & 1 ? 31 : 0;
            for (int c = 0; c < 3; ++c) px[i + c] = (uint8_t)std::lround((v >> 6 * c & 63) / 63.0 * 255);
            px[i + 3] = (uint8_t)std::lround(a / 31.0 * 255);
        }
        glTextureSubImage2D(t, 0, 0, 0, W, H, GL_RGBA, GL_UNSIGNED_BYTE, px.data());
        return px;
    };
    auto word = [&](uint32_t& x, uint32_t& y) {
        x = any() & 0x070FFFFF;
        // (what the 2D gives: factors of 0-16, a kept pixel's place, the master brightness in 16ths)
        const uint32_t v = any(), place = (v & 255) | (v >> 8 & 255) % 192 << 8 | (v >> 16 & 3) % kKeeps << 16 | (v >> 18 & 1) << 18;
        y = ((x >> 24 & 3) == 3 ? place : (v & 31) % 17 | (v >> 8 & 31) % 17 << 8 | (v >> 16 & 31) % 17 << 16 | (v >> 21 & 3) << 21) | (any() % 3) << 24 | (any() % 17) << 26;
    };
    for (auto& e : g_2d.px) for (auto& row : e) for (auto& p : row) word(p[0], p[1]);
    const auto live = fill(g_described[(uint32_t)t_win->pic]);
    std::vector<uint8_t> kept_px[kKeeps];
    std::vector<uint32_t> kept_w(256 * 192 * kKeeps * 2);
    const int have = kept3d.mem.mem ? (int)(any() & ((1 << kKeeps) - 1)) : 0;
    if (kept3d.mem.mem) {
        for (int i = 0; i < kKeeps; ++i) kept_px[i] = fill(g_described[(uint32_t)kept3d.id[i]]);
        for (size_t i = 0; i < kept_w.size(); i += 2) word(kept_w[i], kept_w[i + 1]);
        glTextureSubImage2D(of(&kept3d.words).tex, 0, 0, 0, 256, 192 * kKeeps, GL_RG_INTEGER, GL_UNSIGNED_INT, kept_w.data());
        kept3d.have = have;
    }
    g_set.layout = (int)(any() % std::size(kLayouts));
    Ask A;
    A.atop = g_atop = any() & 1;
    draw_frame(A);
    std::vector<uint8_t> got(1280 * 720 * 4);
    glGetTextureImage(of(&fb[0][g_lists.at(g_last).image]).tex, 0, GL_RGBA, GL_UNSIGNED_BYTE, (GLsizei)got.size(), got.data());
    float rect[2][4];
    screen_rects(rect);
    auto on = [](auto f, uint32_t a, uint32_t b) { uint32_t o = 0; for (int s = 0; s < 18; s += 6) o |= f(a >> s & 63, b >> s & 63) << s; return o; };
    auto up = [&](uint32_t a, uint32_t e) { return on([e](uint32_t c, uint32_t) { return c + ((63 - c) * e >> 4); }, a, 0); };
    auto down = [&](uint32_t a, uint32_t e) { return on([e](uint32_t c, uint32_t) { return c - ((c * e + 7) >> 4); }, a, 0); };
    auto pixel = [&](const std::vector<uint8_t>& px, double u, double v, uint32_t& a) {       // (rows bottom first)
        const int x = std::min((int)(u * W), W - 1), y = std::clamp((int)std::floor(v * H), 0, H - 1);
        const uint8_t* p = &px[((size_t)y * W + x) * 4];
        a = (p[3] * 31u + 127) / 255;
        return (p[0] * 63u + 127) / 255 | (p[1] * 63u + 127) / 255 << 6 | (p[2] * 63u + 127) / 255 << 12;
    };
    auto composed = [&](const uint32_t* w, uint32_t c3, uint32_t a3) {
        uint32_t c = w[0] & 0x3FFFF, mode = w[0] >> 24 & 3;
        if (!a3) return c;
        if (mode == 1) {
            c = w[0] >> 26 & 1 ? on([a3](uint32_t t, uint32_t u) { return (t * (a3 + 1) + u * (31 - a3)) >> 5; }, c3, c) : c3;
            const uint32_t bm = w[1] >> 21 & 3, evy = w[1] >> 16 & 31;
            c = bm == 2 ? up(c, evy) : bm == 3 ? down(c, evy) : c;
        } else if (mode == 2) {
            const uint32_t ea = w[1] & 31, eb = w[1] >> 8 & 31;
            c = on([ea, eb](uint32_t t, uint32_t u) { return std::min((t * ea + u * eb + 8) >> 4, 63u); }, c, c3);
        }
        return c;
    };
    long bad = 0, near = 0;
    for (int Y = 0; Y < 720; ++Y)
        for (int X = 0; X < 1280; ++X) {
            int scr = -1;
            double dx = 0, dy = 0;
            for (int i = 0; i < 2; ++i) {
                const float* q = rect[i];
                const double x = X + 0.5 - q[0], y = Y + 0.5 - q[1];
                if (x >= 0 && y >= 0 && x < q[2] && y < q[3]) { scr = i; dx = x / q[2] * 256; dy = y / q[3] * 192; }
            }
            uint32_t want = 0;
            if (scr >= 0) {
                // (a pixel on the very border of two texels of the 3D, or of the DS: a float may fall on either side)
                auto edge = [](double v) { return std::fabs(v - std::round(v)) < 1e-3; };
                if (edge(dx * k) || edge(dy * k)) { ++near; continue; }
                const int e = (scr == 0) == A.atop ? 0 : 1;
                const uint32_t* w = g_2d.px[e][(int)dy][(int)dx];
                const uint32_t mode = w[0] >> 24 & 3;
                uint32_t c = w[0] & 0x3FFFF, a3 = 0;
                if (mode == 3) {
                    const int slot = (int)(w[1] >> 16 & 3);
                    if (have >> slot & 1) {
                        const uint32_t x = w[1] & 255, y = w[1] >> 8 & 255;
                        const uint32_t c3 = pixel(kept_px[slot], (x + dx - (int)dx) / 256, 1 - (y + dy - (int)dy) / 192, a3);
                        if (w[1] >> 18 & 1) c = a3 ? c3 : c;
                        else c = composed(&kept_w[((slot * 192 + y) * 256 + x) * 2], c3, a3);
                    }
                } else if (e == 0 && mode) {
                    const uint32_t c3 = pixel(live, dx / 256, 1 - dy / 192, a3);
                    c = composed(w, c3, a3);
                }
                const uint32_t mm = w[1] >> 24 & 3, mf = w[1] >> 26 & 31;
                want = mm == 1 ? up(c, mf) : mm == 2 ? down(c, mf) : c;
            }
            const uint8_t* p = &got[((size_t)(719 - Y) * 1280 + X) * 4];
            for (int c = 0; c < 3; ++c) { const uint32_t v = want >> 6 * c & 63; if (p[c] != (v << 2 | v >> 4)) { ++bad; break; } }
        }
    if (bad || near > 1280 * 720 / 2) std::printf("screens: %ld of them differ, %ld not looked at\n", bad, near);
    return !bad && near <= 1280 * 720 / 2;
}

static int order(const char* steps) {
    g_2d = {};
    canvas.x0 = Canvas::W; canvas.y0 = Canvas::H;
    b_code.create(dev, 0x1000, 0);
    if (*steps == '!') { dev = (DkDevice)&g_now; display_close(); return 0; }
    b_time.create(dev, 0x1000, 0);
    b_read.create(dev, 256 * 192 * 4, 0);
    b_img.create(dev, 1u << 20, 0);
    dev = (DkDevice)&g_now;                         // (any that is one)
    queue = (DkQueue)&g_now;
    g_fatal = [] { g_fatal = nullptr; display_close(); };
    image(words_img, DkImageFormat_RG32_Uint, 256, 384, 0);
    describe(IMG_WORDS, words_img);
    for (DkImage& f : fb[0]) image(f, DkImageFormat_RGBA8_Unorm, 1280, 720, 0);
    out_w = 1280; out_h = 720;
    make_target(t_one, 1, IMG_ONE_COL);
    make_target(t_view, 2, IMG_WIN_COL);
    t_win = &t_view;
    desc_dirty = false;
    for (Slot& S : slots) {
        S.cmd = (DkCmdBuf)&S;
        S.vtx = b_data.take(kVtxBytes, 0x100); S.tex = b_data.take(kTexBytes, 0x100); S.pal = b_data.take(kPalBytes, 0x100);
        S.words = b_data.take(kWordBytes, 0x100); S.ovl = b_data.take(0x1000, 0x100); S.ubo = b_data.take(kUboBytes, 0x100);
    }
    g_now.valid = true;
    g_now.clear_color = 31 << 16;                   // (opaque: a picture the GPU has to make)
    g_now.clear_depth = 0x7FFF;
    g_now.tex.assign(0x80000, 0); g_now.texpal.assign(0x18000, 0);
    std::vector<uint32_t> px(256 * 192);
    uint64_t older = 0, kept_is[kKeeps] = {};
    for (const char* s = steps; *s; ++s) {
        if (g_textured == 'T') for (Slot& S : slots) S.number = 0;
        if (*s == 'v') {
            draw_frame();
        } else if (*s == 'l' || *s == 'L') {
            ++g_now.serial;
            g_now.clear_color = 31 << 16 | ((uint32_t)g_now.serial % 31 + 1);
            g_now.tex_serial = g_textured ? g_now.serial : 1;
            if (g_textured) for (size_t i = g_now.serial % 64; i < g_now.tex.size(); i += 64) g_now.tex[i] += (uint8_t)(1 + i / 4096);
            dk_soon(*s == 'L');
        } else if (*s == 't' || *s == 'T') {
            g_textured = *s;
            g_now.disp3dcnt = 9;
            g_decoded.open((uint32_t*)b_tex.cpu(0), 12 * 1024 * 7 / 2);         // (three lists' and a half)
            for (uint32_t k = 0; k < 12; ++k) {
                GxPoly p{k * 3, 3, 0x001F80C0 | (k + 1) << 24, k << 11 | 2 << 20 | 2 << 23 | (k % 7 + 1) << 26, 0, false, true, 0};
                for (int i = 0; i < 3; ++i) {
                    const float x = i == 1 ? 256.0f : 0, y = i == 2 ? 192.0f : 0;
                    g_now.verts.push_back({(int32_t)(x * 32) - 4096, 4096 - (int32_t)(y * 4096 / 96), -(int32_t)k * 16, 4096, x, y, (int16_t)x, (int16_t)y, 31, 31, 31, x, y});
                }
                g_now.polys.push_back(p);
            }
        } else if (*s == 'r') {
            read3d(px.data());
        } else if (*s == 'x') {
            wait_all();
        } else if (*s == 'k') {
            g_keep = (g_keep + 1) % kKeeps;
            draw_frame();
            if (t_win->scale > 1) kept_is[g_keep] = g_now.serial;
            g_keep = -1;
        } else if (*s == 'C') {
            draw_frame();                           // (the 3D's picture is there: its serial stays)
            std::printf(screens((uint32_t)(s - steps)) ? "alike\n" : "differs\n");
        } else if (*s == 'h') {
            send_held();                            // (a picture held back is kept with its last pass)
            // each slot still holds the picture it was given, and the screen's is that of the job there is now
            // (its clear colour is made of its number)
            auto shows = [&](GLuint t, uint64_t serial) {
                std::vector<uint8_t> all((size_t)(256 * t_win->scale) * (192 * t_win->scale) * 4);
                glGetTextureImage(t, 0, GL_RGBA, GL_UNSIGNED_BYTE, (GLsizei)all.size(), all.data());
                const uint8_t* c = &all[all.size() / 2];
                const uint32_t want = (uint32_t)serial % 31 + 1;
                return (c[0] * 63 + 127) / 255 == (int)(2 * want + 1);
            };
            bool ok = shows(g_described[(uint32_t)t_win->pic], t_win->serial);
            for (int i = 0; i < kKeeps; ++i) if (kept3d.have >> i & 1) ok = ok && shows(g_described[(uint32_t)kept3d.id[i]], kept_is[i]) && of(&kept3d.pic[i]).tex == g_described[(uint32_t)kept3d.id[i]];
            std::printf(ok ? "held\n" : "lost\n");
        } else if (*s >= '1' && *s <= '5') {
            g_set.res_handheld = *s - '0';
            apply_settings();
        } else if (*s == 'f' || *s == 'F') {
            g_stops = *s;
        } else if (*s == 'c') {
            display_close();
        } else if (*s == 'm' || *s == 'M') {
            g_set.gpu_time = *s == 'm';
        } else if (*s == '#') {
            std::printf("asked %d barriers %d\n", g_reports, g_barriers);
            g_reports = g_barriers = 0;
        } else if (*s == 'g') {
            g_now.disp3dcnt = 0x80;                 // fog: one more pass, for the clear plane's flag (texels.h, seen_after)
            g_now.clear_color |= 0x8000;
            g_now.fog_table[0] = 1;
        } else nds_fatal("a step not known: %c", *s);
        watch();
        older = std::max(older, g_decoded.count.older[OLDER_ROOM]);
    }
    if (g_textured) std::printf("read %d lists, %llu older\n", g_read, (unsigned long long)older);
    return 0;
}

int main(int argc, char** argv) {
    const bool lists = (argc == 4 || argc == 5) && std::string(argv[2]) == "order";
    if (lists && argc == 5) g_block_kept = std::atoi(argv[4]);
    if (!lists && (argc < 5 || (argc - 2) % 3)) { std::fprintf(stderr, "usage: %s SHADERS {JOB.3d SCALE OUT.rgba}...\n", argv[0]); return 2; }
    setenv("LIBGL_ALWAYS_SOFTWARE", "1", 0);
    g_set.draw_aside = false;                       // (each picture asked for and looked at in turn)
    if (!open_gl()) { std::printf("no OpenGL 4.5 here\n"); return 77; }
    std::printf("%s\n", (const char*)glGetString(GL_RENDERER));
    const std::string dir = argv[1];
    g_shaders = {{&s_full.sh, compiled(GL_VERTEX_SHADER, source(dir, "full_vsh"), "full_vsh")},
                 {&s_render_v.sh, compiled(GL_VERTEX_SHADER, source(dir, "render_vsh"), "render_vsh")},
                 {&s_render_f.sh, compiled(GL_FRAGMENT_SHADER, source(dir, "render_fsh"), "render_fsh")},
                 {&s_render_w.sh, compiled(GL_FRAGMENT_SHADER, source(dir, "render_fsh", "\n#define WBUFFER 1"), "render_fsh, WBUFFER")},
                 {&s_render_s.sh, compiled(GL_FRAGMENT_SHADER, source(dir, "render_fsh", "\n#define SOLID 1"), "render_fsh, SOLID")},
                 {&s_clear.sh, compiled(GL_FRAGMENT_SHADER, source(dir, "fog_fsh", "\n#define CLEAR 1"), "fog_fsh, CLEAR")},
                 {&s_fog.sh, compiled(GL_FRAGMENT_SHADER, source(dir, "fog_fsh", "\n#define FOG 1"), "fog_fsh, FOG")},
                 {&s_edge.sh, compiled(GL_FRAGMENT_SHADER, source(dir, "fog_fsh", "\n#define EDGES 1"), "fog_fsh, EDGES")},
                 {&s_edge_fog.sh, compiled(GL_FRAGMENT_SHADER, source(dir, "fog_fsh", "\n#define EDGES 1\n#define FOG 1"), "fog_fsh, EDGES, FOG")},
                 {&s_comp.sh, compiled(GL_FRAGMENT_SHADER, source(dir, "comp_fsh"), "comp_fsh")}};
    static const char* const with[] = {"\n#define KIND 0\n#define SOLID 1", "\n#define KIND 1\n#define SOLID 1", "\n#define KIND 1\n#define SOLID 1\n#define TURNED 1", "\n#define KIND 1", "\n#define KIND 1\n#define TURNED 1", "\n#define KIND 2", "\n#define KIND 2\n#define TURNED 1", "\n#define KIND 2\n#define WBUFFER 1", "\n#define KIND 2\n#define WBUFFER 1\n#define TURNED 1"};      // (as s_kinds)
    // (each again with toon shading)
    constexpr size_t half = std::size(with);
    static_assert(std::size(s_kinds) == 2 * half);
    for (size_t i = 0; i < 2 * half; ++i)
        g_shaders[&s_kinds[i].s.sh] = compiled(GL_FRAGMENT_SHADER, source(dir, "render_fsh", (std::string(with[i % half]) + (i < half ? "" : "\n#define TOON 1")).c_str()), s_kinds[i].path);
    glCreateFramebuffers(1, &G.fbo);
    glCreateVertexArrays(1, &G.vao);
    glBindVertexArray(G.vao);
    glPixelStorei(GL_PACK_ALIGNMENT, 1);
    b_data.create(dev, (kSlots + 1) * (kVtxBytes + kTexBytes + kPalBytes + kWordBytes + kUboBytes + 0x2000) + 0x20000, 0);
    desc_img_off = b_data.take(IMG_COUNT * sizeof(DkImageDescriptor), 0x100);
    b_tex.create(dev, kDecodedBytes, 0);
    const char* const room = std::getenv("DK_GL_WORDS");
    g_decoded.open((uint32_t*)b_tex.cpu(0), room ? (uint32_t)std::atoi(room) : kDecodedBytes / 4);
    if (lists) return order(argv[3]);
    Slot& S = slots[0];
    S.vtx = b_data.take(kVtxBytes, 0x100); S.tex = b_data.take(kTexBytes, 0x100); S.pal = b_data.take(kPalBytes, 0x100); S.ubo = b_data.take(kUboBytes, 0x100);
    for (int k = 2, n = 1; k < argc; k += 3, ++n) {
        Render3dJob J = load(argv[k]);
        J.serial = J.tex_serial = (uint64_t)n;
        const int scale = std::atoi(argv[k + 1]);
        Target& T = scale == 1 ? t_one : t_view;
        if (T.scale != scale) make_target(T, scale, scale == 1 ? IMG_ONE_COL : IMG_WIN_COL);
        count_on(true);
        g_drawn = 0;
        g_covered = 0;
        g_boxes = 0;
        list_new(S);
        g_decoded.frame();
        g_decoded.told();
        const int id = render_draw(nullptr, S, J, T);
        const std::array<uint64_t, 2> c = counted();
        const size_t W = 256 * (size_t)scale, H = 192 * (size_t)scale;
        std::vector<uint8_t> px(W * H * 4);
        glGetTextureImage(of(&image_of(T, id)).tex, 0, GL_RGBA, GL_UNSIGNED_BYTE, (GLsizei)px.size(), px.data());
        std::ofstream o(argv[k + 2], std::ios::binary);
        for (size_t y = H; y--;) o.write((const char*)&px[y * W * 4], (std::streamsize)(W * 4));
        if (GLenum e = glGetError()) nds_fatal("OpenGL error %x", e);
        std::printf("job %d shaded %llu passed %llu drawn %llu covered %.0f boxes %llu decoded %llu older %llu\n", n, (unsigned long long)c[0], (unsigned long long)c[1], (unsigned long long)g_drawn, g_covered, (unsigned long long)g_boxes,
                    (unsigned long long)(g_decoded.count.hits + g_decoded.count.fresh + g_decoded.count.changed), (unsigned long long)g_decoded.count.older[OLDER_ROOM] + g_decoded.count.older[OLDER_TIME]);
    }
}
